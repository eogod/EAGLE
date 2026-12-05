"""
Module for test reset password scenarios
"""

import pytest
from httpx import AsyncClient
from litestar import status_codes as status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security.password import verify_password
from app.main import app
from app.models import User

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def test_reset_current_user_password_is_changed_in_db(
    client: AsyncClient,
    default_user_headers: dict[str, str],
    default_user: User,
    session: AsyncSession,
) -> None:
    response = await client.post(
        app.route_reverse("reset_current_user_password"),
        headers=default_user_headers,
        json={"password": "test_pwd"},
    )

    assert response.status_code == status.HTTP_204_NO_CONTENT
    user = await session.scalar(
        select(User).where(User.user_id == default_user.user_id)
    )
    assert user is not None
    assert verify_password("test_pwd", user.hashed_password)

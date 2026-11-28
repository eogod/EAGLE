"""
Module for test delete self scenarios
"""

import pytest
from httpx import AsyncClient
from litestar import status_codes as status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.main import app
from app.models import User

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def test_delete_current_user_is_deleted_in_db(
    client: AsyncClient,
    default_user_headers: dict[str, str],
    default_user: User,
    session: AsyncSession,
) -> None:
    response = await client.delete(
        app.route_reverse("delete_current_user"),
        headers=default_user_headers,
    )

    assert response.status_code == status.HTTP_204_NO_CONTENT
    user = await session.scalar(
        select(User).where(User.user_id == default_user.user_id)
    )
    assert user is None

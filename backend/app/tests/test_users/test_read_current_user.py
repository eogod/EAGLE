"""
Module for test get data about current user scenarios
"""

import pytest
from httpx import AsyncClient
from litestar import status_codes as status

from app.main import app
from app.tests.conftest import (
    default_user_email,
    default_user_id,
)

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def test_read_current_user_response(
    client: AsyncClient, default_user_headers: dict[str, str]
) -> None:
    response = await client.get(
        app.route_reverse("read_current_user"),
        headers=default_user_headers,
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.json() == {
        "user_id": default_user_id,
        "email": default_user_email,
        "role": None,
        "username": None,
    }

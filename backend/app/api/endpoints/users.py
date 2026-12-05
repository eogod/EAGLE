"""Module for interactions with the user's account"""

from litestar import delete, get, post
from litestar import status_codes as status
from litestar.di import NamedDependency
from litestar.params import JSONBody
from sqlalchemy import delete as sql_delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security.password import get_password_hash
from app.models import RefreshToken, User
from app.schemas.requests import UserUpdatePasswordRequest
from app.schemas.responses import UserResponse
from app.services.auth_sessions import revoke_all_sessions


@get("/me", name="read_current_user", description="Get current user")
async def read_current_user(user: NamedDependency[User]) -> UserResponse:
    """get information about user by jwt"""
    return UserResponse.model_validate(user)


@delete(
    "/me",
    name="delete_current_user",
    status_code=status.HTTP_204_NO_CONTENT,
    description="Delete current user",
)
async def delete_current_user(
    user: NamedDependency[User], session: NamedDependency[AsyncSession]
) -> None:
    """delete user by id"""
    query = sql_delete(User).where(User.user_id == user.user_id)
    await session.execute(query)
    await session.commit()


@post(
    "/reset-password",
    name="reset_current_user_password",
    status_code=status.HTTP_204_NO_CONTENT,
    description="Update current user password",
)
async def reset_current_user_password(
    data: JSONBody[UserUpdatePasswordRequest],
    user: NamedDependency[User],
    session: NamedDependency[AsyncSession],
) -> None:
    """a password change burns every issued access, not only refresh rows"""
    user.hashed_password = get_password_hash(data.password)
    session.add(user)
    await revoke_all_sessions(session, user.user_id)
    await session.execute(
        sql_delete(RefreshToken).where(RefreshToken.user_id == user.user_id)
    )
    await session.commit()


route_handlers = [
    read_current_user,
    delete_current_user,
    reset_current_user_password,
]

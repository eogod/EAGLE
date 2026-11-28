"""
Module that handles all responsibilities and endpoints
that related to authentication, access tokens, registration
"""

import logging
import secrets
import time
from typing import Annotated

from litestar import Request, Response, post
from litestar import status_codes as status
from litestar.datastructures import Cookie
from litestar.di import NamedDependency
from litestar.enums import MediaType, RequestEncodingType
from litestar.exceptions import HTTPException
from litestar.params import Body, JSONBody
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import api_messages, deps
from app.core.config import get_settings
from app.core.security.jwt import create_jwt_token, verify_jwt_token
from app.core.security.password import (
    DUMMY_PASSWORD,
    get_password_hash,
    verify_password,
)
from app.models import AuthSession, RefreshToken, User
from app.schemas.requests import (
    OAuth2PasswordRequestForm,
    RefreshTokenRequest,
    UserCreateRequest,
)
from app.schemas.responses import AccessTokenResponse, UserResponse
from app.services.auth_sessions import (
    hash_refresh_token,
    revoke_all_sessions,
    revoke_session,
    session_expiry,
)

logger = logging.getLogger(__name__)


def _drop_legacy_refresh_cookie(response: Response) -> None:
    """old builds scoped the cookie to the refresh path only"""
    response.delete_cookie(
        deps.REFRESH_COOKIE,
        path="/api/auth/refresh-token",
    )


def _set_session_cookies(
    response: Response, access_token: str, refresh_token: str
) -> None:
    """HttpOnly, keep the tokens out of the frontend storage"""
    _drop_legacy_refresh_cookie(response)
    cfg = get_settings().security
    response.set_cookie(
        deps.ACCESS_COOKIE,
        access_token,
        max_age=cfg.jwt_access_token_expire_secs,
        httponly=True,
        secure=cfg.cookie_secure,
        samesite="strict",
    )
    response.set_cookie(
        deps.REFRESH_COOKIE,
        refresh_token,
        max_age=cfg.refresh_token_expire_secs,
        httponly=True,
        secure=cfg.cookie_secure,
        samesite="strict",
        path=deps.REFRESH_COOKIE_PATH,
    )


_LOGOUT_COOKIES = [
    Cookie(deps.ACCESS_COOKIE, max_age=0),
    Cookie(deps.REFRESH_COOKIE, path=deps.REFRESH_COOKIE_PATH, max_age=0),
    Cookie(deps.REFRESH_COOKIE, path="/api/auth/refresh-token", max_age=0),
]


def _token_response(
    access_token: str,
    refresh_token: str,
    expires_at: int,
    refresh_expires_at: int,
) -> Response:
    body = AccessTokenResponse(
        access_token=access_token,
        expires_at=expires_at,
        refresh_token=refresh_token,
        refresh_token_expires_at=refresh_expires_at,
    )
    response = Response(
        content=body.model_dump(mode="json"),
        status_code=status.HTTP_200_OK,
        media_type=MediaType.JSON,
    )
    _set_session_cookies(response, access_token, refresh_token)
    return response


@post(
    "/access-token",
    name="login_access_token",
    status_code=status.HTTP_200_OK,
    description="OAuth2 compatible token, get an access token "
    "for future requests using username and password",
)
async def login_access_token(
    request: Request,
    session: NamedDependency[AsyncSession],
    data: Annotated[
        OAuth2PasswordRequestForm, Body(media_type=RequestEncodingType.URL_ENCODED)
    ],
) -> Response:
    """get user by email -> compare hashed password
    return jwt token, cookies are set alongside the body for the browser"""
    query = select(User).where(User.email == data.username).with_for_update()
    user = await session.scalar(query)

    if user is None:
        # this is naive method to not return early
        verify_password(data.password, DUMMY_PASSWORD)

        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=api_messages.PASSWORD_INVALID,
        )

    if not verify_password(data.password, user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=api_messages.PASSWORD_INVALID,
        )

    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=api_messages.PASSWORD_INVALID,
        )

    raw_refresh = secrets.token_urlsafe(32)
    auth_session = AuthSession(
        user_id=user.user_id,
        expires_at=session_expiry(),
        created_at=int(time.time()),
        last_used_at=int(time.time()),
        user_agent=request.headers.get("user-agent", "")[:256] or None,
        ip=request.client.host if request.client else None,
    )
    session.add(auth_session)
    await session.flush()

    refresh_token_new = RefreshToken(
        user_id=user.user_id,
        session_id=auth_session.id,
        token_hash=hash_refresh_token(raw_refresh),
        exp=auth_session.expires_at,
    )
    session.add(refresh_token_new)
    await session.commit()

    jwt_token = create_jwt_token(user_id=user.user_id, session_id=auth_session.id)
    return _token_response(
        jwt_token.access_token,
        raw_refresh,
        jwt_token.payload.exp,
        refresh_token_new.exp,
    )


@post(
    "/refresh-token",
    name="refresh_token",
    status_code=status.HTTP_200_OK,
    description="OAuth2 compatible token, get an access token"
    "for future requests using refresh token",
)
async def refresh_token(
    request: Request,
    session: NamedDependency[AsyncSession],
    data: JSONBody[RefreshTokenRequest | None] = None,
) -> Response:
    """cookie first, json body second;
    replay of a rotated token wipes the whole family of that user"""
    if not data or not data.refresh_token:
        cookie_token = request.cookies.get(deps.REFRESH_COOKIE)
        if not cookie_token:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=api_messages.REFRESH_TOKEN_NOT_FOUND,
            )
        data = RefreshTokenRequest(refresh_token=cookie_token)
    now = int(time.time())
    token = await session.scalar(
        select(RefreshToken)
        .where(RefreshToken.token_hash == hash_refresh_token(data.refresh_token))
        .with_for_update(skip_locked=True)
    )

    if token is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=api_messages.REFRESH_TOKEN_NOT_FOUND,
        )
    # not elif cuz else raise
    if now > token.exp:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=api_messages.REFRESH_TOKEN_EXPIRED,
        )

    auth_session = await session.get(AuthSession, token.session_id)
    if (
        auth_session is None
        or auth_session.revoked_at is not None
        or auth_session.expires_at <= now
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=api_messages.REFRESH_TOKEN_ALREADY_USED,
        )

    if token.used_at is not None:
        grace = get_settings().security.refresh_rotation_grace_secs
        if now - token.used_at <= grace:
            # another tab rotated first; its cookie is already in the jar
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=api_messages.REFRESH_TOKEN_ALREADY_USED,
            )
        # a replay means the token leaked; revoke this session and leave other devices alone
        await revoke_session(session, auth_session)
        await session.execute(
            delete(RefreshToken).where(RefreshToken.session_id == auth_session.id)
        )
        await session.commit()
        logger.warning(
            "refresh token reuse for session %s, revoked that session",
            auth_session.id,
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=api_messages.REFRESH_TOKEN_ALREADY_USED,
        )

    token.used_at = now
    session.add(token)
    auth_session.last_used_at = now
    session.add(auth_session)

    raw_refresh = secrets.token_urlsafe(32)
    refresh_token_new = RefreshToken(
        user_id=token.user_id,
        session_id=auth_session.id,
        token_hash=hash_refresh_token(raw_refresh),
        exp=auth_session.expires_at,
    )
    session.add(refresh_token_new)
    await session.commit()

    jwt_token = create_jwt_token(user_id=token.user_id, session_id=auth_session.id)
    return _token_response(
        jwt_token.access_token,
        raw_refresh,
        jwt_token.payload.exp,
        refresh_token_new.exp,
    )


@post(
    "/logout",
    name="logout",
    status_code=status.HTTP_204_NO_CONTENT,
    description="Revoke the session and clear cookies, even after access expires",
    response_cookies=_LOGOUT_COOKIES,
)
async def logout(
    request: Request,
    session: NamedDependency[AsyncSession],
    data: JSONBody[RefreshTokenRequest | None] = None,
) -> None:
    """refresh cookie identifies the session; access is only a fallback"""
    raw_refresh = data.refresh_token if data and data.refresh_token else None
    raw_refresh = raw_refresh or request.cookies.get(deps.REFRESH_COOKIE)

    if raw_refresh:
        token = await session.scalar(
            select(RefreshToken).where(
                RefreshToken.token_hash == hash_refresh_token(raw_refresh)
            )
        )
        if token is not None:
            auth_session = await session.get(AuthSession, token.session_id)
            if auth_session is not None:
                await revoke_session(session, auth_session)
            await session.execute(
                delete(RefreshToken).where(RefreshToken.session_id == token.session_id)
            )
    else:
        raw_access = request.headers.get("authorization", "").removeprefix("Bearer ")
        raw_access = raw_access or request.cookies.get(deps.ACCESS_COOKIE)
        if raw_access:
            try:
                payload = verify_jwt_token(raw_access)
            except HTTPException:
                payload = None
            if payload is not None:
                await revoke_all_sessions(session, payload.sub)
                await session.execute(
                    delete(RefreshToken).where(RefreshToken.user_id == payload.sub)
                )

    await session.commit()


@post(
    "/register",
    name="register_new_user",
    description="Create new user",
    status_code=status.HTTP_201_CREATED,
    guards=[deps.auth_guard],
)
async def register_new_user(
    data: JSONBody[UserCreateRequest],
    user: NamedDependency[User],
    session: NamedDependency[AsyncSession],
) -> UserResponse:
    """open registration + bash tool on same box = anyone owns the machine"""
    # TODO: role system (admin/operator/auditor) + admin UI, for now only
    # the bootstrap admin from .env exists and registration stays closed
    if not get_settings().security.registration_enabled:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Registration is disabled, ask admin to create the account",
        )
    query = select(User).where(User.email == data.email)
    user = await session.scalar(query)
    if user is not None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=api_messages.EMAIL_ADDRESS_ALREADY_USED,
        )

    user = User(
        email=data.email,
        hashed_password=get_password_hash(data.password),
        role=data.role,
        username=data.username,
    )
    session.add(user)

    try:
        await session.commit()
    except IntegrityError as exc:  # pragma: no cover
        await session.rollback()

        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=api_messages.EMAIL_ADDRESS_ALREADY_USED,
        ) from exc

    return UserResponse.model_validate(user)


route_handlers = [
    login_access_token,
    refresh_token,
    logout,
    register_new_user,
]

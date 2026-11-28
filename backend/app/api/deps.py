"""
module for general dependencies
like all authenticated endpoints need user session & id
"""

import asyncio
import logging
from dataclasses import dataclass

from litestar import Request, WebSocket
from litestar import status_codes as status
from litestar.di import NamedDependency
from litestar.exceptions import HTTPException
from litestar.types import Scope
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import api_messages
from app.core.security.jwt import verify_jwt_token
from app.models import User
from app.services.agent_chat_service import AgentChatService
from app.services.agent_document_service import AgentDocumentService
from app.services.agent_draft_service import AgentDraftService
from app.services.auth_sessions import active_user_session
from app.services.chain_proposal_service import ChainProposalService

# cookies hold the same JWT as the header
ACCESS_COOKIE = "eagle_at"
REFRESH_COOKIE = "eagle_rt"
# scoped to auth routes so refresh and logout both see it
REFRESH_COOKIE_PATH = "/api/auth"


class ChainController:
    def __init__(self):
        self.active_chains: dict[int, asyncio.Event] = {}

    def cancel_chain(self, chain_id: int):
        if chain_id in self.active_chains:
            self.active_chains[chain_id].set()
        # direct bash steps of this chain are running right now, kill them
        from app.cmd.local_bash import kill_chain  # noqa: PLC0415

        killed = kill_chain(chain_id)
        if killed:
            logging.getLogger(__name__).info(
                "chain %s cancel: killed %s bash process(es)", chain_id, killed
            )


class AgentRunController:
    """in-memory cancellation flags for document-analysis runs.

    A run is a single SSE request; the flag is only meaningful while it is open,
    which matches how ChainController treats chain runs.
    """

    def __init__(self) -> None:
        self.active_runs: dict[int, asyncio.Event] = {}

    def start(self, run_id: int) -> asyncio.Event:
        event = asyncio.Event()
        self.active_runs[run_id] = event
        return event

    def cancel(self, run_id: int) -> bool:
        event = self.active_runs.get(run_id)
        if event is None:
            return False
        event.set()
        return True

    def finish(self, run_id: int) -> None:
        self.active_runs.pop(run_id, None)


def get_session(scope: Scope) -> AsyncSession:
    """the middleware opened one database session for this request"""
    session = scope.get("state", {}).get("db_session")
    if session is None:
        raise ValueError("database session middleware did not run")
    return session


def _access_token(connection: Request | WebSocket) -> str | None:
    """Bearer header first, HttpOnly cookie second"""
    header = connection.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    return connection.cookies.get(ACCESS_COOKIE)


async def auth_guard(connection: Request | WebSocket, _: object) -> None:
    """authenticate every protected route before body and path validation.

    The user is kept on connection state so handlers stay plain functions and
    the same guard protects both HTTP and websocket routes.
    """
    token = _access_token(connection)
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=api_messages.JWT_ERROR_USER_REMOVED,
        )
    token_payload = verify_jwt_token(token)

    # the session row is part of the lookup, so a revoked or expired login stops
    # working on the next request
    session = get_session(connection.scope)
    found = await active_user_session(session, token_payload.sid, token_payload.sub)
    if found is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=api_messages.JWT_ERROR_USER_REMOVED,
        )

    user, auth_session = found
    connection.state.auth_session_id = auth_session.id
    connection.state.auth_user_id = user.user_id
    connection.state.current_user = user


def get_current_user(scope: Scope) -> User:
    """the guard already resolved the user for this connection"""
    user = scope.get("state", {}).get("current_user")
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=api_messages.JWT_ERROR_USER_REMOVED,
        )
    return user


@dataclass(frozen=True)
class AuthContext:
    session_id: int
    user_id: str


def get_auth_context(scope: Scope) -> AuthContext:
    state = scope.get("state", {})
    return AuthContext(
        session_id=state["auth_session_id"],
        user_id=state["auth_user_id"],
    )


def get_mythic_client(scope: Scope):
    """inject MythicClient from app.state"""
    from app.cmd.c2_tool import MythicClient  # noqa: PLC0415

    client = scope["app"].state.mythic_client
    if not isinstance(client, MythicClient):
        raise ValueError("cannot get Mythic client")
    return client


def get_events_service(scope: Scope):
    """inject MythicEventsService from app.state"""
    from app.cmd.mythic_events import MythicEventsService  # noqa: PLC0415

    service = scope["app"].state.events_service
    if not isinstance(service, MythicEventsService):
        raise ValueError("cannot get MythicEvents service")
    return service


def get_chain_controller(scope: Scope) -> ChainController:
    """inject ChainController from app.state"""
    controller = scope["app"].state.chain_controller
    if not isinstance(controller, ChainController):
        raise ValueError("cannot get ChainController")
    return controller


def get_agent_run_controller(scope: Scope) -> AgentRunController:
    """inject AgentRunController from app.state"""
    controller = scope["app"].state.agent_run_controller
    if not isinstance(controller, AgentRunController):
        raise ValueError("cannot get AgentRunController")
    return controller


async def get_agent_chat_service(
    session: NamedDependency[AsyncSession],
) -> AgentChatService:
    """inject AgentChatService bound to the request session"""
    return AgentChatService(session)


async def get_agent_document_service(
    session: NamedDependency[AsyncSession],
) -> AgentDocumentService:
    """inject AgentDocumentService bound to the request session"""
    return AgentDocumentService(session)


async def get_agent_draft_service(
    session: NamedDependency[AsyncSession],
) -> AgentDraftService:
    """inject AgentDraftService bound to the request session"""
    return AgentDraftService(session)


async def get_chain_proposal_service(
    session: NamedDependency[AsyncSession],
) -> ChainProposalService:
    return ChainProposalService(session)

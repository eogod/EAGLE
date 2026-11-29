"""module for route http paths, format http responses"""

import mimetypes
from pathlib import Path

from litestar import MediaType, Response, Router, get
from litestar import status_codes as status
from litestar.di import Provide
from litestar.params import FromPath
from litestar.response import File

from app.api import deps
from app.api.endpoints import (
    agent_chat,
    agent_drafts,
    agent_proposals,
    agent_sessions,
    auth,
    kill_chain,
    llm,
    tasks,
    users,
)
from app.services import s_deps

_dependencies = {
    "session": Provide(deps.get_session, sync_to_thread=False),
    "user": Provide(deps.get_current_user, sync_to_thread=False),
    "ctx": Provide(deps.get_auth_context, sync_to_thread=False),
    "mythic_client": Provide(deps.get_mythic_client, sync_to_thread=False),
    "events_service": Provide(deps.get_events_service, sync_to_thread=False),
    "chain_controller": Provide(deps.get_chain_controller, sync_to_thread=False),
    "agent_run_controller": Provide(
        deps.get_agent_run_controller, sync_to_thread=False
    ),
    "chain_service": Provide(s_deps.get_chain_service),
    "command_service": Provide(s_deps.get_command_service),
    "bash_service": Provide(s_deps.get_bash_service),
    "payload_service": Provide(s_deps.get_agent_payload_service),
    "chain_execution_service": Provide(s_deps.get_chain_execution_service),
    "chat": Provide(deps.get_agent_chat_service),
    "documents": Provide(deps.get_agent_document_service),
    "drafts": Provide(deps.get_agent_draft_service),
    "proposals": Provide(deps.get_chain_proposal_service),
    "provider": Provide(agent_chat.get_agent_provider, sync_to_thread=False),
    "services": Provide(tasks.get_step_run_deps, sync_to_thread=False),
}

auth_router = Router(
    path="/api/auth",
    tags=["auth"],
    route_handlers=auth.route_handlers,
    dependencies={
        "session": Provide(deps.get_session, sync_to_thread=False),
        "user": Provide(deps.get_current_user, sync_to_thread=False),
    },
)

api_router = Router(
    path="/api",
    guards=[deps.auth_guard],
    dependencies=_dependencies,
    security=[{"BearerAuth": []}],
    route_handlers=[
        Router(
            path="/users",
            tags=["users"],
            route_handlers=users.route_handlers,
        ),
        Router(
            path="/cmd",
            tags=["tasks"],
            route_handlers=tasks.route_handlers,
        ),
        Router(
            path="/llm",
            tags=["llm"],
            route_handlers=llm.route_handlers,
        ),
        Router(
            path="/export-chain",
            tags=["kill-chain"],
            route_handlers=kill_chain.route_handlers,
        ),
        Router(
            path="/agent",
            tags=["agent"],
            route_handlers=[
                *agent_sessions.route_handlers,
                *agent_chat.route_handlers,
                *agent_drafts.route_handlers,
                *agent_proposals.route_handlers,
            ],
        ),
    ],
)

# since same repo
_frontend_dist = (
    Path(__file__).resolve().parent.parent.parent.parent / "frontend" / "dist"
)


def _bundle_file(parts: list[str]) -> Path | None:
    """match the request to real entries, so it never reaches a filesystem path."""
    current = _frontend_dist

    for part in parts:
        try:
            entry = next(
                (child for child in current.iterdir() if child.name == part), None
            )
        except OSError:
            return None

        # a link can resolve outside the bundle and would be served dereferenced
        if entry is None or entry.is_symlink():
            return None

        current = entry

    return current if current.is_file() else None


def _index_response() -> Response:
    """SPA shell, or a build hint when dist is missing"""
    index = _frontend_dist / "index.html"
    if not index.exists():
        return Response(
            content=(
                "<!doctype html><meta charset='utf-8'>"
                "<title>EAGLE</title>"
                "<p>frontend is not built, RTFM bro</p>"
            ),
            media_type=MediaType.HTML,
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        )
    return Response(
        content=index.read_text(encoding="utf-8"),
        media_type=MediaType.HTML,
        status_code=status.HTTP_200_OK,
    )


@get("/", include_in_schema=False, name="serve_frontend_root")
async def serve_frontend_root() -> Response:
    """the :path catch-all cannot match an empty path, so root needs its own route"""
    return _index_response()


@get("/{full_path:path}", include_in_schema=False, name="serve_frontend")
async def serve_frontend(full_path: FromPath[str]) -> Response | File:
    # litestar hands path params over with a leading slash, so split would
    # start with an empty part and never match a real file
    clean_path = full_path.lstrip("/")
    if clean_path.startswith("api/"):
        return Response(
            content={"detail": "Not Found"},
            status_code=status.HTTP_404_NOT_FOUND,
        )

    if clean_path:
        parts = clean_path.split("/")

        # probes get a plain 404, client-side routes need the SPA shell
        if ".." in parts:
            return Response(
                content={"detail": "Not Found"},
                status_code=status.HTTP_404_NOT_FOUND,
            )

        bundle_file = _bundle_file(parts)
        if bundle_file is not None:
            # built js/css must arrive with a browser-friendly type, otherwise
            # module scripts are rejected and the SPA stays blank
            return File(
                bundle_file,
                media_type=mimetypes.guess_type(bundle_file.name)[0],
                content_disposition_type="inline",
            )

    return _index_response()


frontend_router = Router(path="/", route_handlers=[serve_frontend_root, serve_frontend])

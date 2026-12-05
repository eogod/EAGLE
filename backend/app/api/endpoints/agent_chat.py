"""Agent chat stream, run cancellation and provider listing.

SSE helpers live here because this is the only router that streams.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from litestar import Request, get, post
from litestar import status_codes as status
from litestar.di import NamedDependency
from litestar.exceptions import HTTPException
from litestar.params import FromPath, JSONBody
from litestar.response import Stream

from app.agent.pipeline import (
    AnalysisRequest,
    EditCall,
    RunCancelled,
    analyze,
    answer_question,
    edit_chain,
)
from app.api.deps import AgentRunController
from app.core.config import (
    AGENT_DEFAULT_PROVIDER,
    CHUNK_CHARS,
    MAX_CHUNKS,
    get_settings,
    phases,
)
from app.models import AgentRun, AgentSession, User
from app.schemas.agent import AgentMessageIn
from app.services.agent_chat_service import AgentChatService
from app.services.agent_document_service import AgentDocumentService
from app.services.agent_draft_service import AgentDraftService
from app.services.auth_guard import StreamGuard, guarded_stream
from app.services.chain_proposal_service import ChainProposalService, ProposalInput
from app.services.llm_service import AgentLLMError, ChatStreamProvider
from app.services.ttp_info_service import UKC_PHASE_DESCRIPTIONS

logger = logging.getLogger(__name__)

_SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


def get_agent_provider(chat: NamedDependency[AgentChatService]) -> ChatStreamProvider:
    """overridable in tests; a missing provider raises 503 in AgentChatService"""
    return chat.get_provider()


def _sse(event: str, data: dict[str, Any], seq: int) -> str:
    payload = json.dumps(data, default=str, ensure_ascii=False)

    return f"id: {seq}\nevent: {event}\ndata: {payload}\n\n"


def _phase_hints() -> str:
    return "\n".join(
        f"- {name}: {UKC_PHASE_DESCRIPTIONS.get(name, '')}".rstrip() for name in phases
    )


def _apply_event(parts: list[dict[str, Any]], name: str, data: dict[str, Any]) -> None:
    """reduce one SSE event into assistant-ui content parts (also used for storage)."""
    if name == "assistant.delta":
        text = str(data.get("text") or "")
        if not text:
            return
        if parts and parts[-1].get("type") == "text":
            parts[-1]["text"] = f"{parts[-1]['text']}{text}"
        else:
            parts.append({"type": "text", "text": text})
        return

    if name == "tool.started":
        args = data.get("args") or {}
        parts.append(
            {
                "type": "tool-call",
                "toolCallId": str(data.get("toolCallId") or ""),
                "toolName": str(data.get("toolName") or ""),
                "args": args,
                "argsText": json.dumps(args, default=str),
                "isPreliminary": True,
            }
        )
        return

    if name == "tool.completed":
        tool_id = str(data.get("toolCallId") or "")
        for part in parts:
            if part.get("type") == "tool-call" and part.get("toolCallId") == tool_id:
                part.pop("isPreliminary", None)
                part["result"] = data.get("result")
                part["isError"] = data.get("status") == "error"
                return

    if name == "edit.proposed":
        proposal_id = str(data.get("public_id") or "")
        if not proposal_id:
            return
        if any(
            part.get("type") == "edit-proposal"
            and part.get("proposalId") == proposal_id
            for part in parts
        ):
            return
        parts.append(
            {
                "type": "edit-proposal",
                "proposalId": proposal_id,
                "kind": data.get("kind") or "edit",
                "status": data.get("status") or "proposed",
            }
        )


async def _event_stream(
    queue: asyncio.Queue,
    task: asyncio.Task,
    start_frame: str,
    run_id: int,
    agent_run_controller: AgentRunController,
) -> AsyncIterator[str]:
    """SSE frames for one run; a disconnected client cancels the worker."""
    seq = 0
    try:
        yield start_frame
        while True:
            item = await queue.get()
            if item is None:
                break
            seq += 1
            yield _sse(item[0], item[1], seq)
    finally:
        if not task.done():
            agent_run_controller.cancel(run_id)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:  # pragma: no cover - defensive on disconnect
                logger.warning("agent run task failed after client disconnect")


Emit = Callable[[str, dict[str, Any]], Awaitable[None]]


@dataclass(frozen=True)
class ModeContext:
    request: AnalysisRequest
    payload: AgentMessageIn
    session_row: AgentSession
    user: User
    chat: AgentChatService
    drafts: AgentDraftService
    proposals: ChainProposalService
    emit: Emit
    cancel_event: asyncio.Event
    session_id: int
    run: AgentRun


async def _run_mode(ctx: ModeContext) -> str:
    if ctx.payload.mode == "ask":
        await answer_question(
            ctx.request,
            question=ctx.payload.content,
            emit=ctx.emit,
            cancel_event=ctx.cancel_event,
        )
        return "completed"

    if ctx.payload.mode in ("edit", "execute"):
        kind = "run" if ctx.payload.mode == "execute" else "edit"
        await ctx.drafts.chain_for_edit(ctx.session_row, ctx.user)

        async def propose(
            operations: list[dict[str, Any]], summary: str
        ) -> dict[str, Any]:
            proposal = await ctx.proposals.propose(
                ProposalInput(
                    session_row=ctx.session_row,
                    user=ctx.user,
                    kind=kind,
                    raw_ops=operations,
                    summary=summary,
                    run_id=ctx.run.id,
                    provider=ctx.request.provider.name,
                    model=ctx.request.provider.model,
                )
            )
            return ctx.proposals.preview(proposal)

        await edit_chain(
            ctx.request,
            EditCall(
                instruction=ctx.payload.content,
                propose_ops=propose,
                kind=kind,
                cancel_event=ctx.cancel_event,
            ),
            ctx.emit,
        )
        return "completed"

    result = await analyze(
        ctx.request,
        emit=ctx.emit,
        save_finding=ctx.chat.make_finding_saver(ctx.run),
        cancel_event=ctx.cancel_event,
    )
    saved = await ctx.drafts.save_draft(
        session_id=ctx.session_id,
        run_id=ctx.run.id,
        user=ctx.user,
        payload=result.draft,
        name=result.draft.get("name") or ctx.request.draft_name,
    )
    await ctx.emit(
        "draft.ready",
        {"draft": {**result.draft, "draft_id": saved.id}, "warnings": result.warnings},
    )
    return "completed"


@post("/sessions/{session_id:int}/messages", status_code=status.HTTP_200_OK)
async def post_message(  # noqa: PLR0913, PLR0917 - request dependencies
    session_id: FromPath[int],
    data: JSONBody[AgentMessageIn],
    user: NamedDependency[User],
    chat: NamedDependency[AgentChatService],
    documents: NamedDependency[AgentDocumentService],
    drafts: NamedDependency[AgentDraftService],
    proposals: NamedDependency[ChainProposalService],
    provider: NamedDependency[ChatStreamProvider],
    request: Request,
    agent_run_controller: NamedDependency[AgentRunController],
) -> Stream:
    session_row = await chat.get_session(session_id, user)
    document, pages = await _load_session_document(
        documents, session_id, user, data.document_id
    )

    # per-request provider/model override from the picker
    if data.provider or data.model:
        provider = chat.get_provider(provider=data.provider, model=data.model)

    user_message = await chat.add_user_message(session_id, data.content)
    run = await chat.create_run(session_id, document.id if document else None)
    await chat.attach_message_to_run(user_message.id, run.id)
    cancel_event = agent_run_controller.start(run.id)

    parts: list[dict[str, Any]] = []
    queue: asyncio.Queue[tuple[str, dict[str, Any]] | None] = asyncio.Queue()

    async def emit(name: str, data: dict[str, Any]) -> None:
        _apply_event(parts, name, data)
        await queue.put((name, data))

    async def runner() -> None:
        terminal = "failed"
        error: str | None = None
        try:
            analysis_request = AnalysisRequest(
                filename=document.filename if document else "operator brief",
                pages=pages,
                provider=provider,
                phase_names=phases,
                phase_hints=_phase_hints(),
                risky_patterns=get_settings().local_bash.reject,
                chunk_chars=CHUNK_CHARS,
                max_chunks=MAX_CHUNKS,
                draft_name=(document.filename if document else "Operator brief"),
                mode=data.mode,
                brief=data.content,
                chain_context=await drafts.chain_context(session_row, user),
                research=get_settings().webtools.enabled,
            )
            terminal = await _run_mode(
                ModeContext(
                    request=analysis_request,
                    payload=data,
                    session_row=session_row,
                    user=user,
                    chat=chat,
                    drafts=drafts,
                    proposals=proposals,
                    emit=emit,
                    cancel_event=cancel_event,
                    session_id=session_id,
                    run=run,
                )
            )
        except RunCancelled:
            terminal = "cancelled"
        except AgentLLMError as exc:
            error = str(exc)
            await queue.put(("run.error", {"code": "llm_error", "message": error}))
        except Exception as exc:  # keep the stream well-formed on any failure
            error = f"{type(exc).__name__}: {exc}"
            await queue.put(("run.error", {"code": "internal", "message": error}))
        finally:
            await chat.finish_run(run.id, status=terminal, error=error)
            message = await chat.save_assistant_message(
                session_id, run.id, parts or [{"type": "text", "text": ""}]
            )
            agent_run_controller.finish(run.id)
            await queue.put(
                (
                    "run.completed" if terminal == "completed" else f"run.{terminal}",
                    {
                        "run_id": run.id,
                        "message_id": message.id,
                        "status": terminal,
                        "error": error,
                    },
                )
            )
            await queue.put(None)

    task = asyncio.create_task(runner())
    started = _sse(
        "run.started",
        {
            "run_id": run.id,
            "session_id": session_id,
            "mode": data.mode,
            "provider": getattr(provider, "name", ""),
            "model": getattr(provider, "model", ""),
        },
        0,
    )

    inner = _event_stream(queue, task, started, run.id, agent_run_controller)
    revoked = _sse(
        "auth.revoked",
        {"run_id": run.id, "session_id": session_id},
        0,
    )
    guarded = guarded_stream(
        inner,
        StreamGuard(
            session_id=request.state.auth_session_id,
            user_id=request.state.auth_user_id,
            interval=get_settings().security.stream_auth_recheck_secs,
            terminal=revoked,
            on_revoke=lambda: agent_run_controller.cancel(run.id),
        ),
    )
    return Stream(
        guarded,
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
        status_code=status.HTTP_200_OK,
    )


@get("/providers", status_code=status.HTTP_200_OK)
async def list_providers(
    user: NamedDependency[User], chat: NamedDependency[AgentChatService]
) -> dict[str, Any]:
    """what the operator actually has: ollama tags, openrouter catalog, g4f pool."""
    found = await chat.list_providers()
    cfg = get_settings().llmservice
    labels = {"ollama": "Ollama", "openrouter": "OpenRouter", "g4f": "g4f (free)"}
    providers = [
        {
            "id": name,
            "label": labels[name],
            "available": data["available"],
            "models": data["models"],
            "default": data["default"],
            "error": data["error"],
        }
        for name, data in found.items()
    ]

    return {
        "providers": providers,
        "default": {
            "provider": AGENT_DEFAULT_PROVIDER,
            "model": cfg.default_model,
            "mode": "plan",
        },
    }


@post("/runs/{run_id:int}/cancel", status_code=status.HTTP_200_OK)
async def cancel_run(
    run_id: FromPath[int],
    user: NamedDependency[User],
    chat: NamedDependency[AgentChatService],
    agent_run_controller: NamedDependency[AgentRunController],
) -> dict[str, Any]:
    run = await chat.get_run(run_id, user)
    requested = agent_run_controller.cancel(run_id)
    if not requested:
        # the stream may already be gone; mark the row so a retry is not left hanging
        await chat.request_cancel(run.id)

    return {"status": "cancelling", "run_id": run.id}


async def _load_session_document(
    documents: AgentDocumentService,
    session_id: int,
    user: User,
    document_id: int | None,
):
    """load the session's document; an id from another session is a 400."""
    if document_id is None:
        return None, []

    document, _ = await documents.get_document(document_id, user)
    if document.session_id != session_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="document belongs to another session",
        )
    if document.parse_status != "parsed":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="document is not parsed"
        )

    return document, documents.load_pages(document)


route_handlers = [
    post_message,
    list_providers,
    cancel_run,
]

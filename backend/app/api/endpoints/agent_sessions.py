"""Agent session CRUD and document upload."""

from __future__ import annotations

from typing import Annotated

from litestar import delete, get, patch, post
from litestar import status_codes as status
from litestar.datastructures import UploadFile
from litestar.di import NamedDependency
from litestar.enums import RequestEncodingType
from litestar.exceptions import HTTPException
from litestar.params import Body, FromPath, JSONBody

from app.core.config import MAX_DOCUMENT_MB
from app.models import User
from app.schemas.agent import (
    AgentDocumentOut,
    AgentDraftOut,
    AgentMessageOut,
    AgentSessionCreate,
    AgentSessionDetail,
    AgentSessionOut,
    AgentSessionUpdate,
)
from app.services.agent_chat_service import AgentChatService
from app.services.agent_document_service import AgentDocumentService
from app.services.agent_draft_service import AgentDraftService


@post(
    "/sessions",
    status_code=status.HTTP_201_CREATED,
)
async def create_session(
    data: JSONBody[AgentSessionCreate],
    user: NamedDependency[User],
    chat: NamedDependency[AgentChatService],
) -> AgentSessionOut:
    row = await chat.create_session(user, chain_id=data.chain_id, title=data.title)

    return AgentSessionOut.model_validate(row)


@get("/sessions", status_code=status.HTTP_200_OK)
async def list_sessions(
    user: NamedDependency[User], chat: NamedDependency[AgentChatService]
) -> list[AgentSessionOut]:
    rows = await chat.list_sessions(user)

    return [AgentSessionOut.model_validate(row) for row in rows]


@get("/sessions/{session_id:int}", status_code=status.HTTP_200_OK)
async def get_session(
    session_id: FromPath[int],
    user: NamedDependency[User],
    chat: NamedDependency[AgentChatService],
    documents: NamedDependency[AgentDocumentService],
    drafts: NamedDependency[AgentDraftService],
) -> AgentSessionDetail:
    row = await chat.get_session(session_id, user)
    messages = await chat.list_messages(session_id)
    documents_rows = await documents.list_documents(session_id)
    draft = await drafts.get_latest_draft(session_id)

    return AgentSessionDetail(
        **AgentSessionOut.model_validate(row).model_dump(),
        messages=[AgentMessageOut.model_validate(m) for m in messages],
        documents=[AgentDocumentOut.model_validate(d) for d in documents_rows],
        draft=AgentDraftOut.model_validate(draft) if draft else None,
    )


@patch("/sessions/{session_id:int}", status_code=status.HTTP_200_OK)
async def update_session(
    session_id: FromPath[int],
    data: JSONBody[AgentSessionUpdate],
    user: NamedDependency[User],
    chat: NamedDependency[AgentChatService],
) -> AgentSessionOut:
    row = await chat.update_session(session_id, user, title=data.title)

    return AgentSessionOut.model_validate(row)


@delete("/sessions/{session_id:int}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_session(
    session_id: FromPath[int],
    user: NamedDependency[User],
    chat: NamedDependency[AgentChatService],
) -> None:
    await chat.delete_session(session_id, user)


@post(
    "/sessions/{session_id:int}/documents",
    status_code=status.HTTP_201_CREATED,
)
async def upload_document(
    session_id: FromPath[int],
    user: NamedDependency[User],
    documents: NamedDependency[AgentDocumentService],
    data: Annotated[
        dict[str, UploadFile], Body(media_type=RequestEncodingType.MULTI_PART)
    ],
) -> AgentDocumentOut:
    file = data["file"]
    limit = MAX_DOCUMENT_MB * 1024 * 1024
    content = await _read_limited(file, limit)
    row = await documents.add_document(
        session_id, user, filename=file.filename or "upload", data=content
    )

    return AgentDocumentOut.model_validate(row)


async def _read_limited(file: UploadFile, limit: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await file.read(1024 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail=f"document is larger than {limit // (1024 * 1024)} MB",
            )
        chunks.append(chunk)

    if not chunks:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="empty upload"
        )

    return b"".join(chunks)


route_handlers = [
    create_session,
    list_sessions,
    get_session,
    update_session,
    delete_session,
    upload_document,
]

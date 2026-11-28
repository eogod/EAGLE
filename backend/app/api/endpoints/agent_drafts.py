"""Agent draft lookup and import into the chain canvas."""

from __future__ import annotations

from litestar import get, post
from litestar import status_codes as status
from litestar.di import NamedDependency
from litestar.params import FromPath, JSONBody

from app.models import User
from app.schemas.agent import AgentDraftOut, DraftImportRequest, DraftImportResponse
from app.services.agent_draft_service import AgentDraftService


@get("/drafts/{draft_id:int}", status_code=status.HTTP_200_OK)
async def get_draft(
    draft_id: FromPath[int],
    user: NamedDependency[User],
    drafts: NamedDependency[AgentDraftService],
) -> AgentDraftOut:
    row = await drafts.get_draft(draft_id, user)

    return AgentDraftOut.model_validate(row)


@post("/drafts/{draft_id:int}/import", status_code=status.HTTP_200_OK)
async def import_draft(
    draft_id: FromPath[int],
    data: JSONBody[DraftImportRequest],
    user: NamedDependency[User],
    drafts: NamedDependency[AgentDraftService],
) -> DraftImportResponse:
    row = await drafts.get_draft(draft_id, user)
    result = await drafts.import_draft(row, user, chain_name=data.chain_name)

    return DraftImportResponse(**result)


route_handlers = [
    get_draft,
    import_draft,
]

"""review and approval endpoints for agent proposals"""

from __future__ import annotations

from litestar import Request, get, post
from litestar import status_codes as status
from litestar.di import NamedDependency
from litestar.exceptions import HTTPException
from litestar.params import FromPath, FromQuery, JSONBody

from app.models import ChainProposal, User
from app.schemas.agent import (
    AgentProposalOut,
    ProposalApplyIn,
    ProposalApproveIn,
    ProposalExecuteIn,
    ProposalRejectIn,
)
from app.services.chain_proposal_service import ChainProposalService
from app.services.chain_service import ChainService
from app.services.step_runner import make_step_runner


def _out(proposals: ChainProposalService, proposal: ChainProposal) -> AgentProposalOut:
    return AgentProposalOut(**proposals.preview(proposal))


def _in_session(proposal: ChainProposal, session_id: int) -> None:
    if proposal.session_id != session_id:
        raise HTTPException(status_code=404, detail="proposal not found")


@get(
    "/sessions/{session_id:int}/proposals",
    status_code=status.HTTP_200_OK,
)
async def list_proposals(
    session_id: FromPath[int],
    user: NamedDependency[User],
    proposals: NamedDependency[ChainProposalService],
    status: FromQuery[str] = "proposed,approved",
) -> list[AgentProposalOut]:
    names = tuple(item.strip() for item in status.split(",") if item.strip())
    rows = await proposals.list_for_session(session_id, user, names or ("proposed",))
    return [_out(proposals, row) for row in rows]


@get(
    "/sessions/{session_id:int}/proposals/{public_id:str}",
    status_code=status.HTTP_200_OK,
)
async def get_proposal(
    session_id: FromPath[int],
    public_id: FromPath[str],
    user: NamedDependency[User],
    proposals: NamedDependency[ChainProposalService],
) -> AgentProposalOut:
    proposal = await proposals.get(public_id, user)
    _in_session(proposal, session_id)
    return _out(proposals, proposal)


@post(
    "/sessions/{session_id:int}/proposals/{public_id:str}/approve",
    status_code=status.HTTP_200_OK,
)
async def approve_proposal(
    session_id: FromPath[int],
    public_id: FromPath[str],
    data: JSONBody[ProposalApproveIn],
    user: NamedDependency[User],
    proposals: NamedDependency[ChainProposalService],
) -> AgentProposalOut:
    _in_session(await proposals.get(public_id, user), session_id)
    proposal = await proposals.approve(
        public_id, user, acknowledge_dangerous=data.acknowledge_dangerous
    )
    return _out(proposals, proposal)


@post(
    "/sessions/{session_id:int}/proposals/{public_id:str}/apply",
    status_code=status.HTTP_200_OK,
)
async def apply_proposal(
    session_id: FromPath[int],
    public_id: FromPath[str],
    data: JSONBody[ProposalApplyIn],
    user: NamedDependency[User],
    proposals: NamedDependency[ChainProposalService],
) -> AgentProposalOut:
    _in_session(await proposals.get(public_id, user), session_id)
    proposal = await proposals.apply(
        public_id, user, acknowledge_dangerous=data.acknowledge_dangerous
    )
    return _out(proposals, proposal)


@post(
    "/sessions/{session_id:int}/proposals/{public_id:str}/reject",
    status_code=status.HTTP_200_OK,
)
async def reject_proposal(
    session_id: FromPath[int],
    public_id: FromPath[str],
    data: JSONBody[ProposalRejectIn],
    user: NamedDependency[User],
    proposals: NamedDependency[ChainProposalService],
) -> AgentProposalOut:
    _in_session(await proposals.get(public_id, user), session_id)
    proposal = await proposals.reject(public_id, user, reason=data.reason)
    return _out(proposals, proposal)


@post(
    "/sessions/{session_id:int}/proposals/{public_id:str}/execute",
    status_code=status.HTTP_200_OK,
)
async def execute_proposal(  # noqa: PLR0913, PLR0917
    session_id: FromPath[int],
    public_id: FromPath[str],
    data: JSONBody[ProposalExecuteIn],
    request: Request,
    user: NamedDependency[User],
    proposals: NamedDependency[ChainProposalService],
    chain_service: NamedDependency[ChainService],
) -> AgentProposalOut:
    proposal = await proposals.get(public_id, user)
    _in_session(proposal, session_id)
    chain = await chain_service.owned_chain(proposal.chain_id, user)
    events = getattr(request.app.state, "events_service", None)
    mythic = getattr(request.app.state, "mythic_client", None)
    runner = make_step_runner(proposals.session, chain, user, events, mythic)
    result = await proposals.execute(
        public_id,
        user,
        runner,
        acknowledge_dangerous=data.acknowledge_dangerous,
    )
    return _out(proposals, result)


route_handlers = [
    list_proposals,
    get_proposal,
    approve_proposal,
    apply_proposal,
    reject_proposal,
    execute_proposal,
]

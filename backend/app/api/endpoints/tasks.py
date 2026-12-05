"""
Module for tasks endpoints, also might repeat tasks
based on chain id or commands and payloads from exported chain
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from typing import Any

from litestar import (
    WebSocket,
    delete,
    get,
    patch,
    post,
    websocket,
)
from litestar import (
    status_codes as status,
)
from litestar.di import NamedDependency
from litestar.exceptions import HTTPException, WebSocketDisconnect
from litestar.params import FromPath, FromQuery, JSONBody
from litestar.response import Stream
from sqlalchemy import select

from app.agent.edit_plan import StepSnapshot, step_fingerprint
from app.api.deps import AuthContext, ChainController
from app.cmd.c2_tool import MythicClient
from app.cmd.mythic_events import MythicEventsService
from app.core.config import get_settings
from app.models import Agent, User
from app.schemas.requests import (
    ActionApprovalRequest,
    ActionExecutionRequest,
    AgentCommandRequest,
    BashCommandRequest,
    DraftStepCreate,
    LocalCommandRequest,
    MoveStepRequest,
    NewAgentRequest,
    NewChainRequest,
    RunStepRequest,
    StepUpdate,
)
from app.schemas.responses import (
    AttackStepResponse,
    BashCommandResponse,
    ChainOverviewResponse,
    ChainWithStepsResponse,
    GetChainPhaseResponse,
    LocalCommandResponse,
    NewAgentResponse,
    NewChainResponse,
    NewPayloadResponse,
    NewPhaseResponse,
)
from app.services.auth_guard import StreamGuard, guarded_stream, session_active
from app.services.bash_service import BashCommandService
from app.services.c2_service import CommandsC2ExecService
from app.services.chain_exec_service import ChainExecutionService
from app.services.chain_service import ChainService
from app.services.payload_service import AgentPayloadService


@dataclass(frozen=True)
class StepRunDeps:
    """one dependency so the endpoint signature stays readable"""

    chain: ChainService
    command: CommandsC2ExecService
    bash: BashCommandService


def get_step_run_deps(
    chain_service: NamedDependency[ChainService],
    command_service: NamedDependency[CommandsC2ExecService],
    bash_service: NamedDependency[BashCommandService],
) -> StepRunDeps:
    return StepRunDeps(chain=chain_service, command=command_service, bash=bash_service)


@get(
    "/chains",
    description="List all chains for current user",
)
async def list_chains(
    user: NamedDependency[User],
    chain_service: NamedDependency[ChainService],
) -> list[ChainOverviewResponse]:
    chains = await chain_service.list_chains(user)
    return [ChainOverviewResponse(**chain) for chain in chains]


@delete(
    "/chains/{chain_id:int}",
    status_code=status.HTTP_200_OK,
    description="Delete chain",
)
async def delete_chain(
    chain_id: FromPath[int],
    user: NamedDependency[User],
    chain_service: NamedDependency[ChainService],
) -> dict[str, Any]:
    await chain_service.delete_chain(chain_id, user)
    return {"status": "deleted", "chain_id": chain_id}


@post("/new-chain", status_code=status.HTTP_200_OK, description="Create new chain")
async def create_new_chain(
    data: JSONBody[NewChainRequest],
    user: NamedDependency[User],
    chain_service: NamedDependency[ChainService],
) -> NewChainResponse:
    chain_id, chain_name, phase = await chain_service.create_chain(
        data.chain_name, user
    )
    return NewChainResponse(
        chain_id=chain_id, chain_name=chain_name, current_phase_name=phase
    )


@post(
    "/run-command",
    status_code=status.HTTP_200_OK,
    description="Run shell command on zero agent",
)
async def run_local_command(
    data: JSONBody[LocalCommandRequest],
    user: NamedDependency[User],
    chain_service: NamedDependency[ChainService],
    command_service: NamedDependency[CommandsC2ExecService],
) -> LocalCommandResponse:
    chain_name, chain_id, phase_name = await chain_service.get_chain_n_phase(
        data.chain_name, user
    )
    result = await command_service.run_local_command(
        data.command,
        data.callback_display_id,
        chain_id,
        phase_name,
        user,
        data.is_analyze_llm,
        step_id=data.step_id,
    )
    return LocalCommandResponse(
        chain_name=chain_name,
        **result,
    )


@post(
    "/run-bash",
    status_code=status.HTTP_200_OK,
    description="Run bash command directly on EAGLE host (no C2), "
    "ticket now, output & status live in redis events of bash_task",
)
async def run_bash_command(
    data: JSONBody[BashCommandRequest],
    user: NamedDependency[User],
    chain_service: NamedDependency[ChainService],
    bash_service: NamedDependency[BashCommandService],
) -> BashCommandResponse:
    chain_name, _chain_id, _phase = await chain_service.get_chain_n_phase(
        data.chain_name, user
    )
    result = await bash_service.start(
        data.command, chain_name, user, data.timeout, step_id=data.step_id
    )
    return BashCommandResponse(step_type="bash", **result)


@post(
    "/run-agent-command",
    status_code=status.HTTP_200_OK,
    description="Run agent command on remote agent like libinject",
)
async def run_agent_command(
    data: JSONBody[AgentCommandRequest],
    user: NamedDependency[User],
    chain_service: NamedDependency[ChainService],
    command_service: NamedDependency[CommandsC2ExecService],
) -> LocalCommandResponse:
    chain_name, chain_id, phase_name = await chain_service.get_chain_n_phase(
        data.chain_name, user
    )
    result = await command_service.run_agent_command(
        data.command_params or "",
        data.callback_display_id,
        data.tool or "shell",
        chain_id,
        phase_name,
        user,
        data.is_analyze_llm,
        step_id=data.step_id,
    )
    return LocalCommandResponse(
        chain_name=chain_name,
        **result,
    )


@post(
    "/new-agent",
    status_code=status.HTTP_200_OK,
    description="Create new mythic agent payload, return download url",
)
async def new_agent(
    data: JSONBody[NewAgentRequest],
    user: NamedDependency[User],
    chain_service: NamedDependency[ChainService],
    payload_service: NamedDependency[AgentPayloadService],
) -> NewPayloadResponse:
    chain_name, chain_id, phase_name = await chain_service.get_chain_n_phase(
        data.chain_name, user
    )
    result = await payload_service.create_payload(
        chain_id, phase_name, data.payload_type, data.os_type
    )
    return NewPayloadResponse(**result)


@post(
    "/update-agents",
    status_code=status.HTTP_200_OK,
    description="Add agent to chain with save as AttackStep, Agent",
)
async def update_agent(
    rhost: FromQuery[str],
    chain_name: FromQuery[str],
    user: NamedDependency[User],
    chain_service: NamedDependency[ChainService],
    payload_service: NamedDependency[AgentPayloadService],
) -> NewAgentResponse:
    _, chain_id, phase_name = await chain_service.get_chain_n_phase(chain_name, user)
    result = await payload_service.register_agent(rhost, chain_id, phase_name)
    return NewAgentResponse(**result)


@get(
    "/mythic-status",
    status_code=status.HTTP_200_OK,
    description="Mythic connection state as seen by this backend process",
)
async def read_mythic_status(
    mythic_client: NamedDependency[MythicClient],
) -> dict[str, Any]:
    """no probe here: the lifespan already owns the single connection attempt"""
    cfg = get_settings().mythic
    return {
        "connected": mythic_client.connected,
        "server": f"{cfg.server_ip}:{cfg.server_port}",
    }


@get(
    "/status/{display_id:int}", description="Get status of agent by callback_display_id"
)
async def read_agent_status(
    display_id: FromPath[int],
    user: NamedDependency[User],  # noqa: ARG001
    command_service: NamedDependency[CommandsC2ExecService],
) -> str:
    """user is only the auth gate"""
    return await command_service.get_agent_status(display_id)


@get(
    "/step/{step_id:int}",
    description="Snapshot of step & mythic task statuses from db",
)
async def read_step_snapshot(
    step_id: FromPath[int],
    user: NamedDependency[User],
    chain_service: NamedDependency[ChainService],
    command_service: NamedDependency[CommandsC2ExecService],
) -> dict[str, Any]:
    await chain_service.owned_step(step_id, user)
    return await command_service.get_step_with_tasks(step_id)


@get(
    "/step/{step_id:int}/events",
    description="Live events of step & mythic tasks via redis stream,"
    " ndjson, ends after output & analysis got calm",
)
async def step_events(  # noqa: PLR0913, PLR0917
    step_id: FromPath[int],
    user: NamedDependency[User],
    ctx: NamedDependency[AuthContext],
    chain_service: NamedDependency[ChainService],
    command_service: NamedDependency[CommandsC2ExecService],
    events_service: NamedDependency[MythicEventsService],
) -> Stream:
    await chain_service.owned_step(step_id, user)
    snapshot = await command_service.get_step_with_tasks(step_id)
    # stream protocol (terminal/grace/idle) lives in the events service
    inner = events_service.stream_step_events(step_id, snapshot)
    terminal = json.dumps({"event": "auth.revoked", "step_id": step_id})
    return Stream(
        guarded_stream(
            inner,
            StreamGuard(
                session_id=ctx.session_id,
                user_id=ctx.user_id,
                interval=get_settings().security.stream_auth_recheck_secs,
                terminal=terminal,
            ),
        ),
        media_type="application/json",
        status_code=status.HTTP_200_OK,
    )


@post(
    "/step/{step_id:int}/analyze",
    status_code=status.HTTP_200_OK,
    description="Explicit llm analysis of the step output,"
    " result saved to db & mirrored to the events stream",
)
async def analyze_step(
    step_id: FromPath[int],
    user: NamedDependency[User],
    command_service: NamedDependency[CommandsC2ExecService],
    events_service: NamedDependency[MythicEventsService],
) -> dict[str, Any]:
    result = await command_service.analyze_step(step_id, user)
    if events_service.available:
        await events_service.emit_analysis(step_id, result["llm_analysis"])
    return result


@get(
    "/chain-phase/{chain_id:int}",
    description="Get chain info and UCKC phase, last attack step",
)
async def read_chain_info(
    chain_id: FromPath[int],
    user: NamedDependency[User],
    chain_service: NamedDependency[ChainService],
) -> GetChainPhaseResponse:
    info = await chain_service.read_chain_info(chain_id, user)
    last_step = info.pop("last_attack_step")
    return GetChainPhaseResponse(
        **info,
        last_attack_step=AttackStepResponse.from_orm(last_step) if last_step else None,
    )


@get(
    "/chain/{chain_id:int}",
    description="Get full chain with all steps",
)
async def read_chain_with_steps(
    chain_id: FromPath[int],
    user: NamedDependency[User],
    chain_service: NamedDependency[ChainService],
) -> ChainWithStepsResponse:
    info = await chain_service.get_chain_with_steps(chain_id, user)
    steps = info.pop("steps", [])

    return ChainWithStepsResponse(
        chain_id=info["chain_id"],
        chain_name=info["chain_name"],
        current_phase_name=info["current_phase_name"],
        steps=[AttackStepResponse.from_orm(s) for s in steps],
    )


@delete(
    "/step/{step_id:int}",
    status_code=status.HTTP_200_OK,
    description="Delete a specific step from the chain",
)
async def delete_step(
    step_id: FromPath[int],
    user: NamedDependency[User],
    chain_service: NamedDependency[ChainService],
) -> dict[str, Any]:
    await chain_service.delete_step(step_id, user)
    return {"status": "deleted", "step_id": step_id}


@post(
    "/chain/{chain_id:int}/steps/{step_id:int}/move",
    status_code=status.HTTP_200_OK,
    description="Move a step inside its phase or into another phase",
)
async def move_step(
    chain_id: FromPath[int],
    step_id: FromPath[int],
    data: JSONBody[MoveStepRequest],
    user: NamedDependency[User],
    chain_service: NamedDependency[ChainService],
) -> dict[str, Any]:
    return await chain_service.move_step(
        chain_id, step_id, user, data.phase, data.before_step_id
    )


@patch(
    "/step/{step_id:int}",
    description="Edit a specific step fields",
)
async def edit_step(
    step_id: FromPath[int],
    data: JSONBody[StepUpdate],
    user: NamedDependency[User],
    chain_service: NamedDependency[ChainService],
) -> dict[str, Any]:
    step = await chain_service.edit_step(
        step_id, user, data.model_dump(exclude_unset=True)
    )
    return {
        "id": step.id,
        "chain_id": step.chain_id,
        "phase": step.phase,
        "step_type": step.step_type,
        "tool_name": step.tool_name,
        "command": step.command,
        "status": step.status,
        "raw_log": step.raw_log,
        "delay_before_secs": step.delay_before_secs,
        "delay_reason": step.delay_reason,
        "delay_enabled": step.delay_enabled,
    }


@patch(
    "/chain/{chain_id:int}/delay",
    description="Enable or disable dwell for every step of one phase",
)
async def set_phase_timing(
    chain_id: FromPath[int],
    phase: FromQuery[str],
    enabled: FromQuery[bool],
    user: NamedDependency[User],
    chain_service: NamedDependency[ChainService],
) -> dict[str, Any]:
    updated = await chain_service.set_phase_timing(chain_id, phase, enabled, user)
    return {
        "chain_id": chain_id,
        "phase": phase,
        "enabled": enabled,
        "updated": updated,
    }


@post(
    "/next-phase/{chain_id:int}",
    status_code=status.HTTP_200_OK,
    description="Switch to the next chain phase",
)
async def next_phase(
    chain_id: FromPath[int],
    user: NamedDependency[User],
    chain_service: NamedDependency[ChainService],
) -> NewPhaseResponse:
    c_id, phase = await chain_service.next_phase(chain_id, user)
    return NewPhaseResponse(chain_id=c_id, current_phase_name=phase)


@post(
    "/set-phase/{chain_id:int}",
    status_code=status.HTTP_200_OK,
    description="Switch to the specific chain phase",
)
async def set_phase(
    chain_id: FromPath[int],
    phase_name: FromQuery[str],
    user: NamedDependency[User],
    chain_service: NamedDependency[ChainService],
) -> NewPhaseResponse:
    c_id, phase = await chain_service.set_phase(chain_id, phase_name, user)
    return NewPhaseResponse(chain_id=c_id, current_phase_name=phase)


@post(
    "/reject-s/{chain_name:str}",
    status_code=status.HTTP_200_OK,
    description="Reject the last suggested step in the current chain",
)
async def reject_last_step_or_cmd(
    chain_name: FromPath[str],
    user: NamedDependency[User],
    chain_service: NamedDependency[ChainService],
) -> AttackStepResponse:
    step = await chain_service.reject_last_step(chain_name, user)
    return AttackStepResponse.from_orm(step)


@post(
    "/chain/{chain_id:int}/draft-steps",
    status_code=status.HTTP_200_OK,
    description="Create an operator draft step; it is not executable until promoted",
)
async def create_draft_step(
    chain_id: FromPath[int],
    data: JSONBody[DraftStepCreate],
    user: NamedDependency[User],
    chain_service: NamedDependency[ChainService],
) -> AttackStepResponse:
    step = await chain_service.create_draft_step(chain_id, user, data)
    return AttackStepResponse.from_orm(step)


@patch(
    "/chain/{chain_id:int}/draft-steps/{step_id:int}",
    description="Edit a draft step only; real steps are a different route",
)
async def edit_draft_step(
    chain_id: FromPath[int],
    step_id: FromPath[int],
    data: JSONBody[StepUpdate],
    user: NamedDependency[User],
    chain_service: NamedDependency[ChainService],
) -> AttackStepResponse:
    step = await chain_service.edit_draft_step(
        chain_id, step_id, user, data.model_dump(exclude_unset=True)
    )
    return AttackStepResponse.from_orm(step)


@delete(
    "/chain/{chain_id:int}/draft-steps/{step_id:int}",
    status_code=status.HTTP_200_OK,
    description="Delete a draft step only; real steps are a different route",
)
async def delete_draft_step(
    chain_id: FromPath[int],
    step_id: FromPath[int],
    user: NamedDependency[User],
    chain_service: NamedDependency[ChainService],
) -> dict[str, Any]:
    await chain_service.delete_draft_step(chain_id, step_id, user)
    return {"status": "deleted", "step_id": step_id}


@post(
    "/steps/{step_id:int}/run",
    status_code=status.HTTP_200_OK,
    description="Run one stored step; the command always comes from the database",
)
async def run_stored_step(
    step_id: FromPath[int],
    data: JSONBody[RunStepRequest],
    user: NamedDependency[User],
    services: NamedDependency[StepRunDeps],
) -> dict[str, Any]:
    step = await services.chain.owned_step(step_id, user)
    if step.status not in ("planned", "pending"):
        raise HTTPException(status_code=409, detail="Step is already executed")
    if not step.command.strip():
        raise HTTPException(status_code=422, detail="Step has no command")
    if data.expected_step_fingerprint:
        current = step_fingerprint(
            StepSnapshot(
                id=step.id,
                phase=step.phase,
                step_type=step.step_type,
                tool_name=step.tool_name,
                command=step.command,
                status=step.status,
                mythic_task_id=step.mythic_task_id,
                mythic_payload_id=step.mythic_payload_id,
                mythic_payload_uuid=str(step.mythic_payload_uuid),
                delay_before_secs=step.delay_before_secs,
            )
        )
        if current != data.expected_step_fingerprint:
            raise HTTPException(status_code=409, detail="Step changed; review again")
    chain = await services.chain.owned_chain(step.chain_id, user)
    if step.is_draft:
        step.is_draft = False
        await services.chain.session.commit()

    if step.step_type == "bash":
        result = await services.bash.start(
            step.command,
            chain.chain_name,
            user,
            timeout=get_settings().local_bash.timeout,
            step_id=step.id,
        )
        return {"step_type": "bash", **result}

    agent = await services.chain.session.scalar(
        select(Agent).where(Agent.step_id == step.id)
    )
    display_id = agent.callback_display_id if agent else 0
    if step.step_type == "agent":
        result = await services.command.run_agent_command(
            step.command,
            display_id,
            step.tool_name,
            chain.id,
            step.phase,
            user,
            step_id=step.id,
        )
    else:
        result = await services.command.run_local_command(
            step.command,
            display_id,
            chain.id,
            step.phase,
            user,
            step_id=step.id,
        )
    return result


@post(
    "/run-chain/{chain_id:int}",
    status_code=status.HTTP_200_OK,
    description="Run attack chain from db by id",
)
async def run_chain(  # noqa: PLR0913, PLR0917
    chain_id: FromPath[int],
    zero_display_id: FromQuery[int],
    user: NamedDependency[User],
    ctx: NamedDependency[AuthContext],
    chain_service: NamedDependency[ChainService],
    chain_execution_service: NamedDependency[ChainExecutionService],
    chain_controller: NamedDependency[ChainController],
    timing: FromQuery[bool] = False,
) -> Stream:
    await chain_service.owned_chain(chain_id, user)
    await chain_service.promote_drafts(chain_id)
    steps = await chain_service.steps_for_execution(chain_id)
    sorted_steps = chain_execution_service.get_sorted_steps(steps)
    cancel_event = asyncio.Event()
    chain_controller.active_chains[chain_id] = cancel_event
    inner = chain_execution_service.perform_chain_step(
        sorted_steps, zero_display_id, cancel_event, timing
    )
    terminal = json.dumps({"event": "auth.revoked", "chain_id": chain_id})
    return Stream(
        guarded_stream(
            inner,
            StreamGuard(
                session_id=ctx.session_id,
                user_id=ctx.user_id,
                interval=get_settings().security.stream_auth_recheck_secs,
                terminal=terminal,
                on_revoke=lambda: chain_controller.cancel_chain(chain_id),
            ),
        ),
        media_type="application/json",
        status_code=status.HTTP_200_OK,
    )


@websocket("/ws/cancel-chain/{chain_id:int}")
async def cancel_chain_ws(
    socket: WebSocket,
    chain_id: FromPath[int],
    user: NamedDependency[User],
    chain_service: NamedDependency[ChainService],
    chain_controller: NamedDependency[ChainController],
) -> None:
    """cookies ride the ws upgrade; the name is a confirmation, not a secret"""
    await socket.accept()
    interval = get_settings().security.stream_auth_recheck_secs
    try:
        while True:
            try:
                chain_name = await asyncio.wait_for(
                    socket.receive_text(), timeout=interval
                )
            except TimeoutError:
                if not await session_active(
                    socket.state.auth_session_id,
                    socket.state.auth_user_id,
                ):
                    chain_controller.cancel_chain(chain_id)
                    await socket.close(code=4401)
                    return
                continue
            verified = await chain_service.verify_chain_name(chain_id, chain_name, user)
            if verified:
                chain_controller.cancel_chain(chain_id)
            return
    except WebSocketDisconnect:
        pass


@post("/cancel-chain/{chain_id:int}", status_code=status.HTTP_200_OK)
async def cancel_chain_a_http(
    chain_id: FromPath[int],
    chain_name: FromQuery[str],
    user: NamedDependency[User],
    chain_service: NamedDependency[ChainService],
    chain_controller: NamedDependency[ChainController],
) -> dict[str, str]:
    verified = await chain_service.verify_chain_name(chain_id, chain_name, user)
    if verified:
        chain_controller.cancel_chain(chain_id)
    return {"status": "canceled", "chain_name": chain_name}


@post("/approve-action", status_code=status.HTTP_200_OK)
async def approve_action_from_llm(
    data: JSONBody[ActionApprovalRequest],
    user: NamedDependency[User],
    chain_service: NamedDependency[ChainService],
    command_service: NamedDependency[CommandsC2ExecService],
) -> dict[str, Any]:
    step = await chain_service.owned_step(data.step_id, user, drafts=False)
    agent = await chain_service.session.scalar(
        select(Agent).where(Agent.step_id == step.id)
    )
    try:
        result = await command_service.approve_action(
            command=step.command,
            chain_id=step.chain_id,
            phase=step.phase,
            agent_id=agent.callback_display_id if agent else 0,
            type_cmd=step.step_type,
            type_tool=step.tool_name,
            target_os_type=agent.os_type if agent else "",
        )
        return {
            "success": True,
            "step_id": result.get("attack_step_id"),
            "status": result.get("status"),
            "mythic_task_id": result.get("mythic_task_id"),
            "llm_analysis": result.get("llm_analysis"),
            "message": "Action submitted, track by step events stream",
        }
    except Exception as e:
        raise HTTPException(
            status_code=500, detail=f"Error executing approved action: {str(e)}"
        ) from e


@post("/api/llm/action/execute", status_code=status.HTTP_200_OK)
async def execute_approved_action(
    data: JSONBody[ActionExecutionRequest],
    user: NamedDependency[User],
    chain_service: NamedDependency[ChainService],
    command_service: NamedDependency[CommandsC2ExecService],
) -> dict[str, Any]:
    step = await chain_service.owned_step(data.step_id, user, drafts=False)
    agent = await chain_service.session.scalar(
        select(Agent).where(Agent.step_id == step.id)
    )
    try:
        result = await command_service.execute_approved_action(
            command=step.command,
            agent_display_id=agent.callback_display_id if agent else 0,
            chain_id=step.chain_id,
            phase=step.phase,
        )
        return {
            "success": True,
            "attack_step": result["attack_step"],
            "message": "Action executed and saved to AttackStep successfully",
            "llm analysis": str(result["llm_analysis"]),
        }
    except Exception as e:
        raise HTTPException(
            status_code=500, detail=f"Failed to execute approved action: {str(e)}"
        ) from e


route_handlers = [
    list_chains,
    delete_chain,
    create_new_chain,
    run_local_command,
    run_bash_command,
    run_agent_command,
    new_agent,
    update_agent,
    read_mythic_status,
    read_agent_status,
    read_step_snapshot,
    step_events,
    analyze_step,
    read_chain_info,
    read_chain_with_steps,
    delete_step,
    move_step,
    edit_step,
    set_phase_timing,
    next_phase,
    set_phase,
    reject_last_step_or_cmd,
    create_draft_step,
    edit_draft_step,
    delete_draft_step,
    run_stored_step,
    run_chain,
    cancel_chain_ws,
    cancel_chain_a_http,
    approve_action_from_llm,
    execute_approved_action,
]

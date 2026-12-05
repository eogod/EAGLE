"""service factories used by the API dependency map"""

from litestar.di import NamedDependency
from sqlalchemy.ext.asyncio import AsyncSession

from app.cmd.c2_tool import MythicClient
from app.cmd.mythic_events import MythicEventsService
from app.services.bash_service import BashCommandService
from app.services.c2_service import CommandsC2ExecService
from app.services.chain_exec_service import ChainExecutionService
from app.services.chain_service import ChainService
from app.services.payload_service import AgentPayloadService


async def get_chain_service(session: NamedDependency[AsyncSession]) -> ChainService:
    return ChainService(session)


async def get_command_service(
    session: NamedDependency[AsyncSession],
    mythic_client: NamedDependency[MythicClient],
) -> CommandsC2ExecService:
    return CommandsC2ExecService(session, mythic_client)


async def get_bash_service(
    session: NamedDependency[AsyncSession],
    events_service: NamedDependency[MythicEventsService],
) -> BashCommandService:
    return BashCommandService(session, events_service)


async def get_agent_payload_service(
    session: NamedDependency[AsyncSession],
    mythic_client: NamedDependency[MythicClient],
) -> AgentPayloadService:
    return AgentPayloadService(session, mythic_client)


async def get_chain_execution_service(
    session: NamedDependency[AsyncSession],
    mythic_client: NamedDependency[MythicClient],
) -> ChainExecutionService:
    return ChainExecutionService(session, mythic_client)


__all__ = [
    "get_agent_payload_service",
    "get_bash_service",
    "get_chain_execution_service",
    "get_chain_service",
    "get_command_service",
]

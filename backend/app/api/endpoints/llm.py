"""
Module only for llm endpoints
to simplify the creation of a chain relative to the user
"""

import json
from typing import Any

from litestar import get, post
from litestar import status_codes as status
from litestar.di import NamedDependency
from litestar.exceptions import HTTPException
from litestar.params import JSONBody
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.llm_templ import LLMTemplates
from app.models import (
    AttackChain,
    AttackStep,
    CurrentAttackPhase,
    User,
)
from app.schemas.requests import (
    ChatRequest,
    CodeAnalysisRequest,
    PayloadRequest,
    QueryRequest,
    SuggestActionRequest,
)
from app.schemas.responses import SuggestActionResponse
from app.services.agent_chat_service import AgentChatService


@post("/query", status_code=status.HTTP_200_OK, description="General questions to LLM")
async def llm_query(
    data: JSONBody[QueryRequest], chat: NamedDependency[AgentChatService]
) -> dict[str, Any]:
    """
    Основной эндпоинт для запросов к LLM
    """
    try:
        result = await chat.query_llm(data.prompt, data.provider)
        return {"success": True, "response": result, "prompt": data.prompt}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@post("/generate/payload", status_code=status.HTTP_200_OK)
async def generate_payload(
    data: JSONBody[PayloadRequest], chat: NamedDependency[AgentChatService]
) -> dict[str, Any]:
    """
    Генерирует пейлоады для penetration testing
    """
    try:
        # Используем шаблон из конфигурации
        prompt = LLMTemplates.PAYLOAD_GENERATION.format(
            language=data.language, description=data.description
        )
        result = await chat.query_llm(prompt)

        # Используем шаблон для генерации команд
        commands_prompt = LLMTemplates.COMMANDS_GENERATION.format(
            language=data.language, script=result
        )

        commands_result = await chat.query_llm(commands_prompt)

        # Пытаемся распарсить команды
        try:
            commands_data = json.loads(commands_result)
        except json.JSONDecodeError:
            commands_data = {
                "setup_commands": [],
                "execution_commands": [],
                "verification_commands": [],
                "cleanup_commands": [],
            }

        return {
            "success": True,
            "payload": result,
            "commands": commands_data,
            "language": data.language,
            "description": data.description,
        }
    except Exception as e:
        raise HTTPException(
            status_code=500, detail=f"generation error: {str(e)}"
        ) from e


@post("/suggest-action", status_code=status.HTTP_200_OK)
async def suggest_action_from_llm(
    data: JSONBody[SuggestActionRequest],
    chat: NamedDependency[AgentChatService],
    session: NamedDependency[AsyncSession],
    user: NamedDependency[User],
) -> SuggestActionResponse:
    """suggest action for approve based on process_approved_cmd
    then user fix and send to cmd approve by hand"""
    chain_ca_list: list[AttackChain] = await session.execute(
        select(AttackChain).where(
            AttackChain.id == data.chain_id,
        )
    )
    chain_ca: AttackChain = chain_ca_list.scalars().first()
    await session.commit()
    chain_c_phase_list: list[CurrentAttackPhase] = await session.execute(
        select(CurrentAttackPhase).where(CurrentAttackPhase.chain_id == chain_ca.id)
    )
    chain_c_phase = chain_c_phase_list.scalars().first()
    current_phase_n = chain_c_phase.phase or "Reconnaissance"
    res_l_step = await session.execute(
        select(AttackStep)
        .where(AttackStep.chain_id == data.chain_id)
        .order_by(desc(AttackStep.update_time))
        .limit(3)
    )
    last_attack_steps = [
        {
            "id": step.id,
            "phase": step.phase,
            "tool_name": step.tool_name,
            "command": step.command,
            "raw_log": step.raw_log,
            "status": step.status,
        }
        for step in res_l_step.scalars().all()
    ]
    pre_dict = {
        "chain_id": chain_ca.id,
        "user_id": chain_ca.user_id,
        "chain_name": chain_ca.chain_name,
        "user_email": user.email,
        "final_status": chain_ca.final_status,
        "current_phase_name": current_phase_n,
        "last_attack_step": last_attack_steps or "no last step",
    }
    st: str = json.dumps(pre_dict, indent=2)
    prompt = LLMTemplates.SUGGEST_ACTION_CMD.format(p_command=data.p_command, step=st)
    llm_raw: str = await chat.query_llm(prompt)

    try:
        llm_json = json.loads(llm_raw)
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail=f"LLM returned invalid JSON: {str(exc)} — raw: {llm_raw}",
        ) from exc

    return SuggestActionResponse(
        chain_id=data.chain_id,
        agent_id=data.display_id,
        command=llm_json.get("command"),
        phase=llm_json.get("phase"),
        target_os_type=llm_json.get("target_os_type"),
        type_cmd=llm_json.get("type_cmd"),
        type_tool=llm_json.get("type_tool"),
    )


@post(
    "/analyze/code",
    status_code=status.HTTP_200_OK,
    description="Analyze and explain code via LLM",
)
async def analyze_code(
    data: JSONBody[CodeAnalysisRequest], chat: NamedDependency[AgentChatService]
) -> dict[str, Any]:
    """
    Анализирует код с помощью LLM
    """
    try:
        prompt = f"analyze this code and explain it to me\n\n{data.code}"
        result = await chat.query_llm(prompt)
        return {"success": True, "analysis": result, "code": data.code}
    except Exception as e:
        raise HTTPException(
            status_code=500, detail=f"error code analysis {str(e)}"
        ) from e


@get("/providers", description="Return list of LLM providers")
async def get_providers(chat: NamedDependency[AgentChatService]) -> dict[str, Any]:
    """
    Возвращает список доступных провайдеров
    """
    try:
        providers_list = chat.llm_providers()
        return {
            "success": True,
            "providers": [
                {"name": name, "class": class_name}
                for name, class_name in providers_list.items()
            ],
        }
    except Exception as e:
        raise HTTPException(
            status_code=500, detail=f"error retrieving provider: {str(e)}"
        ) from e


@post(
    "/chat",
    status_code=status.HTTP_200_OK,
    description="Chat with llm in context of chain",
)
async def chat_conversation(
    data: JSONBody[ChatRequest], chat: NamedDependency[AgentChatService]
) -> dict[str, Any]:
    """
    Эндпоинт для ведения диалога
    """
    if not data.messages:
        raise HTTPException(status_code=400, detail="messages list is required")

    result = await chat.query_llm_chat(data.messages, data.provider)
    return {
        "success": True,
        "response": result,
    }


route_handlers = [
    llm_query,
    generate_payload,
    suggest_action_from_llm,
    analyze_code,
    get_providers,
    chat_conversation,
]

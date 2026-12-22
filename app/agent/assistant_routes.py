"""In-app assistant. Same tools as the MCP endpoint, answered by the local model."""

import json
import logging
import os
from typing import Any, Literal
from uuid import UUID

import httpx
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from app.agent.prompt import build_scope
from app.agent.tools import ToolRunner, openai_tools, tool_text
from app.api.dependencies import CurrentUserDep, PGSessionDep

router = APIRouter(prefix="/assistant", tags=["assistant"])

OLLAMA_BASE = os.environ.get("FAMILYOS_OLLAMA_BASE", "http://127.0.0.1:11434")
OLLAMA_MODEL = os.environ.get("FAMILYOS_CHAT_MODEL", "qwen3.5:4b-q4_K_M")
OLLAMA_CTX = int(os.environ.get("FAMILYOS_CHAT_CTX", "16384"))
MAX_ROUNDS = 5
logger = logging.getLogger(__name__)


class ChatMessage(BaseModel):
    role: str
    content: str = ""


class AssistantContext(BaseModel):
    workspace: Literal["FAMILY", "PERSONAL"] = "PERSONAL"
    family_id: UUID | None = None
    page: str | None = Field(default=None, max_length=200)
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)


class ChatRequest(BaseModel):
    messages: list[ChatMessage] = Field(default_factory=list)
    context: AssistantContext | str | None = None


def _context(raw: AssistantContext | str | None) -> AssistantContext:
    if isinstance(raw, AssistantContext):
        return raw
    if isinstance(raw, str) and raw.startswith("Family workspace "):
        try:
            return AssistantContext(workspace="FAMILY", family_id=UUID(raw.removeprefix("Family workspace ").strip()))
        except ValueError:
            pass
    return AssistantContext()


@router.post("/chat")
async def chat(body: ChatRequest, request: Request, current_user: CurrentUserDep, session: PGSessionDep) -> dict:
    if not body.messages:
        raise HTTPException(status_code=422, detail="Send at least one message")
    ctx = _context(body.context)
    built = await build_scope(session, current_user, ctx.workspace, ctx.family_id)
    runner = ToolRunner(
        session,
        current_user.id,
        read_only=bool(getattr(request.state, "pat_read_only", False)),
        default_scope=built.scope,
        default_family_id=built.family_id,
    )
    messages: list[dict[str, Any]] = [{"role": "system", "content": built.system}]
    for message in body.messages[-12:]:
        if message.role not in {"user", "assistant"}:
            continue
        messages.append({"role": message.role, "content": message.content})

    actions: list[dict] = []
    reply = ""
    async with httpx.AsyncClient(timeout=180) as client:
        for _ in range(MAX_ROUNDS):
            # The model can take up to the full timeout. End the transaction first so
            # the connection goes back to the pool while we wait. Tools commit their
            # own writes, so this only drops the read transaction (and anything a
            # failed tool left half-done).
            await session.rollback()
            try:
                response = await client.post(
                    f"{OLLAMA_BASE}/api/chat",
                    json={
                        "model": OLLAMA_MODEL,
                        "messages": messages,
                        "tools": openai_tools(),
                        "stream": False,
                        "think": False,
                        "options": {"num_ctx": OLLAMA_CTX, "temperature": 0.2},
                    },
                )
            except httpx.HTTPError as exc:
                raise HTTPException(status_code=503, detail=f"The assistant model is not reachable: {exc}") from exc
            if response.status_code >= 400:
                logger.warning("Assistant model returned %s: %s", response.status_code, response.text[:500])
                detail = "The assistant model rejected the request"
                if "context length" in response.text:
                    detail = "This chat is too long for the assistant. Start a new chat and ask again."
                raise HTTPException(status_code=503, detail=detail)
            message = response.json().get("message") or {}
            tool_calls = message.get("tool_calls") or []
            if not tool_calls:
                reply = message.get("content") or ""
                break
            messages.append({"role": "assistant", "content": message.get("content") or "", "tool_calls": tool_calls})
            for call in tool_calls:
                function = call.get("function") or {}
                name = function.get("name") or ""
                raw = function.get("arguments") or {}
                if isinstance(raw, str):
                    try:
                        raw = json.loads(raw)
                    except json.JSONDecodeError:
                        raw = {}
                try:
                    result = await runner.call(name, raw if isinstance(raw, dict) else {})
                    actions.append({"tool": name, "ok": True})
                    text = tool_text(result)
                except Exception as exc:
                    # Drop whatever the failed tool left pending, so a later
                    # tool's commit in this round cannot persist half of it.
                    await session.rollback()
                    detail = getattr(exc, "detail", None) or str(exc)
                    actions.append({"tool": name, "ok": False})
                    text = json.dumps({"error": str(detail)})
                messages.append({"role": "tool", "tool_name": name, "content": text})
        else:
            reply = reply or "I could not finish that. Try a smaller request."
    return {"reply": reply, "actions": actions}

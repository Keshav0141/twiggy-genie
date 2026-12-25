"""Genie chat over Server-Sent Events, plus live order tracking (also SSE)."""

import asyncio
import json
import logging
import os
import secrets
from functools import lru_cache

import anyio
import openai
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.api.deps import current_user
from app.db import session_scope
from app.errors import NotFound
from app.genie.agent import GenieTurn
from app.genie.llm import PROVIDERS, ChatLLM, build_llm
from app.models import GenieSession, User
from app.services import orders as order_svc
from app.services.users import bearer_from_header

router = APIRouter(prefix="/api")
log = logging.getLogger("twiggy.genie")


@lru_cache(maxsize=1)
def _default_llm() -> ChatLLM:
    return build_llm()


def get_llm() -> ChatLLM:
    """FastAPI dependency; tests override it with a scripted model."""
    try:
        return _default_llm()
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    session_id: str | None = None


def _sse(event: dict) -> str:
    return f"data: {json.dumps(event, ensure_ascii=False, default=str)}\n\n"


def _load_session(user_id: int, session_id: str | None) -> tuple[str, list, dict]:
    with session_scope() as db:
        if session_id:
            s = db.get(GenieSession, session_id)
            if s is None or s.user_id != user_id:
                raise NotFound("Unknown chat session")
            return s.id, list(s.messages or []), dict(s.state or {})
        s = GenieSession(id="chat_" + secrets.token_urlsafe(12), user_id=user_id, messages=[], state={})
        db.add(s)
        return s.id, [], {}


def _save_session(session_id: str, messages: list, state: dict) -> None:
    with session_scope() as db:
        s = db.get(GenieSession, session_id)
        s.messages = messages
        s.state = state


@router.get("/genie/status")
def genie_status():
    provider = (os.getenv("LLM_PROVIDER") or "gemini").lower()
    key_env = PROVIDERS.get(provider, ("", "", ""))[1]
    return {
        "llm_configured": bool(os.getenv(key_env) or os.getenv("LLM_API_KEY")),
        "provider": provider,
        "model": os.getenv("LLM_MODEL") or PROVIDERS.get(provider, ("", "", "?"))[2],
        "fallback_provider": (os.getenv("LLM_FALLBACK_PROVIDER") or "").strip().lower() or None,
    }


def _root_cause(exc: BaseException) -> BaseException:
    """The MCP client runs inside anyio task groups, which wrap the real error in ExceptionGroups."""
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    return exc


def _describe_error(exc: BaseException) -> str:
    cause = _root_cause(exc)
    if isinstance(cause, openai.RateLimitError):
        return "The language model is rate-limited right now. Please wait a few seconds and try again."
    if isinstance(cause, openai.APIStatusError):
        return f"The language model returned an error ({cause.status_code}). Please try again."
    if isinstance(cause, openai.APIConnectionError):
        return "Couldn't reach the language model. Please try again."
    if isinstance(cause, openai.APIError):  # reported in the middle of the stream, so it has no status code
        return "The language model returned an error. Please try again."
    return f"Genie hit an error: {type(cause).__name__}: {cause}"


@router.post("/genie/chat")
async def chat(
    body: ChatIn,
    request: Request,
    authorization: str | None = Header(default=None),
    user: User = Depends(current_user),
    llm: ChatLLM = Depends(get_llm),
):
    token = bearer_from_header(authorization)
    session_id, history, state = await anyio.to_thread.run_sync(_load_session, user.id, body.session_id)
    turn = GenieTurn(user.id, token, state, history, llm, asgi_app=request.app)

    async def events():
        yield _sse({"type": "session", "session_id": session_id})
        try:
            async for ev in turn.run(body.message.strip()):
                yield _sse(ev)
        except Exception as exc:  # report, don't hang the stream
            log.exception("genie turn failed")
            yield _sse({"type": "error", "message": _describe_error(exc)})
            yield _sse({"type": "done", "metrics": turn.metrics})
        finally:
            _save_session(session_id, turn.history, turn.state)

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get("/genie/sessions/{session_id}")
def get_session(session_id: str, user: User = Depends(current_user)):
    """Visible history (user and assistant text) for reloading the chat page."""
    _, messages, state = _load_session(user.id, session_id)
    visible = [{"role": m["role"], "content": m["content"]} for m in messages
               if m["role"] in ("user", "assistant") and m.get("content") and not m.get("tool_calls")]
    return {"session_id": session_id, "messages": visible, "pending": state.get("pending")}


@router.get("/orders/{order_id}/events")
async def order_events(order_id: str, user: User = Depends(current_user)):
    """Push status changes for one order until it is delivered or cancelled (G3)."""
    user_id = user.id

    def read_status() -> dict:
        with session_scope() as db:
            u = db.get(User, user_id)
            return order_svc.track_order(db, u, order_id).model_dump(mode="json")

    first = await anyio.to_thread.run_sync(read_status)  # 404 before streaming if not theirs

    async def events():
        last = None
        current = first
        for _ in range(900):  # at most ~30 minutes
            if current["status"] != last:
                last = current["status"]
                yield _sse({"type": "order_status", "order": current})
            if last in ("DELIVERED", "CANCELLED"):
                return
            await asyncio.sleep(2)
            current = await anyio.to_thread.run_sync(read_status)

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

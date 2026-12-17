import asyncio
import json
import logging
import os
from contextlib import asynccontextmanager
from uuid import UUID

import httpx
from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware

from kgp_student_assistant.agent.kitchen import create_my_agent
from kgp_student_assistant.api.auth import require_user_id
from kgp_student_assistant.api.chat_store import ChatStore
from kgp_student_assistant.api.gmail import router as gmail_router
from kgp_student_assistant.api.schemas import ChatRequest, ChatResponse
from kgp_student_assistant.memory import (
    ContextMemoryStore,
    empty_profile,
    load_model_context,
    update_memory_after_turn,
)

logger = logging.getLogger(__name__)
conversation_locks: dict[str, asyncio.Lock] = {}
pending_memory_updates: dict[str, asyncio.Future[None]] = {}


def _conversation_lock(conversation_id: str) -> asyncio.Lock:
    return conversation_locks.setdefault(conversation_id, asyncio.Lock())


async def _run_memory_update(
    done: asyncio.Future[None],
    user_id: str,
    conversation_id: str,
    previous_short: dict | None,
    long_snapshot: dict,
    relevant_archive: list[dict],
    user_message: str,
    assistant_reply: str,
) -> None:
    try:
        await update_memory_after_turn(
            user_id,
            conversation_id,
            previous_short,
            long_snapshot,
            relevant_archive,
            user_message,
            assistant_reply,
        )
    except Exception:
        logger.exception("Conversation memory update failed for conversation %s", conversation_id)
    finally:
        if not done.done():
            done.set_result(None)
        if pending_memory_updates.get(conversation_id) is done:
            pending_memory_updates.pop(conversation_id, None)


async def _run_compaction(user_id: str, closed_session: dict | None) -> None:
    try:
        from kgp_student_assistant.memory import compact_user_memory

        await compact_user_memory(user_id, closed_session)
    except Exception:
        logger.exception("Long-term memory compaction failed for user %s", user_id)


@asynccontextmanager
async def lifespan(app: FastAPI):
    from kgp_student_assistant.core.config import settings
    from kgp_student_assistant.knowledge.gmail_worker import run_workers

    worker_task = (
        asyncio.create_task(run_workers(), name="gmail-index-worker")
        if settings.gmail_worker_enabled
        else None
    )
    try:
        yield
    finally:
        if worker_task is not None:
            worker_task.cancel()
            await asyncio.gather(worker_task, return_exceptions=True)


app = FastAPI(title="DucKGP API", lifespan=lifespan)
app.include_router(gmail_router)
origins = ["http://localhost:5173", "http://127.0.0.1:5173"]
if production_origin := os.getenv("FRONTEND_ORIGIN"):
    origins.append(production_origin.rstrip("/"))

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_methods=["POST", "GET", "DELETE"],
    allow_headers=["Content-Type", "Authorization"],
)


@app.get("/health")
async def health():
    return {"status": "healthy"}


@app.post("/chat", response_model=ChatResponse)
async def chat(
    payload: ChatRequest,
    http_request: Request,
    background_tasks: BackgroundTasks,
    user_id: str = Depends(require_user_id)
):
    try:
        conversation_id = str(UUID(payload.conversation_id))
    except ValueError as exc:
        raise HTTPException(422, "Invalid conversation ID") from exc
    authorization = http_request.headers.get("Authorization", "")

    if not authorization.startswith("Bearer "):
        raise HTTPException(
            status_code=401,
            detail="Authentication required"
        )

    access_token = authorization.split(" ", 1)[1].strip()

    if not access_token:
        raise HTTPException(
            status_code=401,
            detail="Missing access token"
        )

    try:
        async with _conversation_lock(conversation_id):
            previous_update = pending_memory_updates.get(conversation_id)
            if previous_update is not None and not previous_update.done():
                await previous_update

            agent = await create_my_agent(access_token)
            async with httpx.AsyncClient(timeout=15.0) as client:
                store = ChatStore(client, access_token)
                await store.verify_profile(user_id)
                is_new_conversation = await store.ensure_conversation(
                    conversation_id, user_id, payload.message
                )
                try:
                    memory_store = ContextMemoryStore(client)
                    if is_new_conversation:
                        try:
                            closed_session = await memory_store.previous_session(user_id, conversation_id)
                            if closed_session:
                                background_tasks.add_task(_run_compaction, user_id, closed_session)
                        except Exception:
                            logger.exception("Could not load previous session for memory compaction")
                    model_input, long_snapshot, relevant_archive = await load_model_context(
                        memory_store, user_id, conversation_id, payload.message
                    )
                    previous_short = model_input["context"]["session"]
                except Exception:
                    # Memory is optional for chat availability; fall back to empty context.
                    logger.exception("Could not load assistant memory; using empty context")
                    model_input = {
                        "context": {"profile": empty_profile(), "relevant_memory": [], "session": None},
                        "current_message": payload.message,
                    }
                    long_snapshot = {"version": 0, "profile": empty_profile(), "archive": []}
                    relevant_archive = []
                    previous_short = None

                await store.save_message(conversation_id, "user", payload.message)
                response = await agent.ainvoke(
                    {"messages": [{"role": "user", "content": json.dumps(model_input, ensure_ascii=False)}]}
                )

                reply = str(response["messages"][-1].content)
                await store.save_message(conversation_id, "assistant", reply)
                await store.touch_conversation(conversation_id)

                done: asyncio.Future[None] = asyncio.get_running_loop().create_future()
                pending_memory_updates[conversation_id] = done
                background_tasks.add_task(
                    _run_memory_update,
                    done,
                    user_id,
                    conversation_id,
                    previous_short,
                    long_snapshot,
                    relevant_archive,
                    payload.message,
                    reply,
                )
                return ChatResponse(reply=reply)
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Chat request failed")
        raise HTTPException(500, "Unable to process your request") from exc

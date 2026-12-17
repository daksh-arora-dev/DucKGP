"""OAuth authorization-code flow, bound to the verified DucKGP user."""
import logging
import secrets
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import Literal
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

from kgp_student_assistant.api.auth import require_user_id
from kgp_student_assistant.core.config import settings
from kgp_student_assistant.integrations.gmail import admin_db, cipher

router = APIRouter(prefix="/gmail", tags=["Gmail"])
SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
logger = logging.getLogger(__name__)


class GmailIndexRequest(BaseModel):
    consent: Literal[True]
    months_back: int = Field(default=6, ge=1, le=120)


@router.post("/connect")
async def connect_gmail(user_id: str = Depends(require_user_id)):
    state = secrets.token_urlsafe(32)
    await admin_db("POST", "gmail_oauth_states", payload={
        "state_hash": sha256(state.encode()).hexdigest(),
        "user_id": user_id,
        "expires_at": (datetime.now(UTC) + timedelta(minutes=10)).isoformat(),
    })
    params = {
        "client_id": settings.google_client_id,
        "redirect_uri": settings.google_redirect_uri,
        "response_type": "code",
        "scope": SCOPE,
        "access_type": "offline",
        "prompt": "consent",
        "state": state,
    }
    return {"url": "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode(params)}


@router.get("/callback")
async def gmail_callback(state: str = "", code: str = "", error: str = ""):
    frontend = settings.gmail_frontend_url.rstrip("/")
    if error or not state or not code:
        return RedirectResponse(f"{frontend}/?gmail=denied")

    # Atomic one-time state consumption prevents forged/replayed callbacks.
    rows = await admin_db("DELETE", "gmail_oauth_states", params={
        "state_hash": f"eq.{sha256(state.encode()).hexdigest()}",
        "expires_at": f"gt.{datetime.now(UTC).isoformat()}",
    })
    if not rows:
        return RedirectResponse(f"{frontend}/?gmail=expired")

    async with httpx.AsyncClient(timeout=20) as client:
        result = await client.post("https://oauth2.googleapis.com/token", data={
            "code": code,
            "client_id": settings.google_client_id,
            "client_secret": settings.google_client_secret,
            "redirect_uri": settings.google_redirect_uri,
            "grant_type": "authorization_code",
        })
        if result.status_code != 200:
            raise HTTPException(400, "Google authorization code could not be exchanged")
        tokens = result.json()
        if SCOPE not in tokens.get("scope", "").split():
            raise HTTPException(400, "Gmail read permission was not granted")
        if not tokens.get("refresh_token"):
            raise HTTPException(400, "Google did not issue a refresh token; retry consent")

        profile = await client.get(
            "https://gmail.googleapis.com/gmail/v1/users/me/profile",
            headers={"Authorization": f"Bearer {tokens['access_token']}"},
        )
        profile.raise_for_status()

    await admin_db("POST", "gmail_connections", params={"on_conflict": "user_id"}, payload={
        "user_id": rows[0]["user_id"],
        "email": profile.json()["emailAddress"],
        "encrypted_refresh_token": cipher().encrypt(
            tokens["refresh_token"].encode()
        ).decode(),
        "connected_at": datetime.now(UTC).isoformat(),
    })
    return RedirectResponse(f"{frontend}/?gmail=connected")


@router.get("/status")
async def gmail_status(user_id: str = Depends(require_user_id)):
    rows = await admin_db(
        "GET", "gmail_connections",
        params={"user_id": f"eq.{user_id}", "select": "email"},
    )
    return {"connected": bool(rows), "email": rows[0]["email"] if rows else None}


@router.post("/indexing")
async def start_gmail_indexing(
    payload: GmailIndexRequest,
    user_id: str = Depends(require_user_id),
):
    """Start a private Gmail backfill after explicit user consent."""
    connections = await admin_db(
        "GET", "gmail_connections",
        params={"user_id": f"eq.{user_id}", "select": "user_id"},
    )
    if not connections:
        raise HTTPException(409, "Connect Gmail before enabling email indexing.")
    try:
        jobs = await admin_db(
            "POST", "rpc/start_gmail_indexing",
            payload={"p_user_id": user_id, "p_scope_months": payload.months_back},
        )
    except httpx.HTTPStatusError as exc:
        logger.warning("Could not enqueue Gmail indexing (%s)", exc.response.status_code)
        raise HTTPException(503, "Could not start Gmail indexing.") from exc
    if not jobs:
        raise HTTPException(503, "Could not start Gmail indexing.")
    job = jobs[0] if isinstance(jobs, list) else jobs
    states = await admin_db(
        "GET", "gmail_sync_state",
        params={"user_id": f"eq.{user_id}", "select": "scope_months"},
    )
    return {
        "job_id": job.get("job_id"),
        "status": job.get("job_status", "queued"),
        "months_back": states[0].get("scope_months", payload.months_back) if states else payload.months_back,
    }


@router.get("/indexing/status")
async def gmail_indexing_status(user_id: str = Depends(require_user_id)):
    rows = await admin_db(
        "GET", "gmail_sync_state",
        params={
            "user_id": f"eq.{user_id}",
            "select": "scope_months,status,last_synced_at,last_error,updated_at",
        },
    )
    if not rows:
        return {"enabled": False, "status": "not_enabled"}
    state = rows[0]
    running_jobs = await admin_db(
        "GET", "jobs",
        params={
            "user_id": f"eq.{user_id}",
            "job_type": "eq.gmail_sync",
            "status": "eq.running",
            "select": "id",
            "limit": "1",
        },
    )
    return {
        "enabled": True,
        "scope_months": state["scope_months"],
        "status": state["status"],
        "last_synced_at": state.get("last_synced_at"),
        "last_error": state.get("last_error"),
        "updated_at": state["updated_at"],
        "worker_stopping": state["status"] == "paused" and bool(running_jobs),
    }


@router.post("/indexing/pause")
async def pause_gmail_indexing(user_id: str = Depends(require_user_id)):
    """Pause an in-progress index. Previously saved messages remain searchable."""
    try:
        result = await admin_db(
            "POST", "rpc/pause_gmail_indexing", payload={"p_user_id": user_id}
        )
    except httpx.HTTPStatusError as exc:
        logger.warning("Could not pause Gmail indexing (%s)", exc.response.status_code)
        raise HTTPException(503, "Could not pause Gmail indexing.") from exc
    return {"status": "paused", "result": result}


@router.post("/indexing/resume")
async def resume_gmail_indexing(user_id: str = Depends(require_user_id)):
    """Resume the interrupted Gmail backfill from its saved page token."""
    try:
        result = await admin_db(
            "POST", "rpc/resume_gmail_indexing", payload={"p_user_id": user_id}
        )
    except httpx.HTTPStatusError as exc:
        logger.warning("Could not resume Gmail indexing (%s)", exc.response.status_code)
        if exc.response.status_code == 409:
            raise HTTPException(409, "Wait a few seconds for the current worker to stop, then retry.") from exc
        raise HTTPException(503, "Could not resume Gmail indexing.") from exc
    job = result[0] if isinstance(result, list) and result else result
    return {"status": job.get("job_status", "queued"), "job_id": job.get("job_id")}


@router.post("/indexing/disconnect-and-delete")
@router.delete("/disconnect")
async def gmail_disconnect(user_id: str = Depends(require_user_id)):
    """Revoke Gmail access, then delete this user's index, state, and jobs."""
    revoke_failed = False
    connections = await admin_db(
        "GET", "gmail_connections",
        params={"user_id": f"eq.{user_id}", "select": "encrypted_refresh_token"},
    )
    if connections:
        refresh_token = cipher().decrypt(
            connections[0]["encrypted_refresh_token"].encode()
        ).decode()
        try:
            async with httpx.AsyncClient(timeout=15) as client:
                response = await client.post(
                    "https://oauth2.googleapis.com/revoke",
                    data={"token": refresh_token},
                )
            response.raise_for_status()
        except (httpx.HTTPError, OSError) as exc:
            revoke_failed = True
            logger.warning("Google token revocation failed (%s)", type(exc).__name__)

    # Delete private local data even if Google's revocation endpoint is unavailable.
    await admin_db("DELETE", "jobs", params={
        "user_id": f"eq.{user_id}", "job_type": "eq.gmail_sync",
    })
    await admin_db("DELETE", "email_chunks", params={"user_id": f"eq.{user_id}"})
    await admin_db("DELETE", "gmail_sync_state", params={"user_id": f"eq.{user_id}"})
    await admin_db("DELETE", "gmail_oauth_states", params={"user_id": f"eq.{user_id}"})
    await admin_db("DELETE", "gmail_connections", params={"user_id": f"eq.{user_id}"})
    return {
        "connected": False,
        "indexing_enabled": False,
        "deleted": True,
        "google_revocation_confirmed": not revoke_failed,
    }

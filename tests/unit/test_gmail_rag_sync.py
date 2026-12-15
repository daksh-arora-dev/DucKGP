"""Focused Gmail indexing tests without Google or Supabase network calls."""

import base64
from pathlib import Path

import httpx
import pytest

from kgp_student_assistant.api import gmail as gmail_api
from kgp_student_assistant.knowledge import gmail_sync
from kgp_student_assistant.knowledge.gmail_sync import email_chunk_rows


def _b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


def test_email_chunk_prefers_plain_text_and_removes_quoted_reply():
    message = {
        "id": "mail-1",
        "threadId": "thread-1",
        "internalDate": "1790000000000",
        "labelIds": ["INBOX", "UNREAD"],
        "payload": {
            "mimeType": "multipart/alternative",
            "headers": [
                {"name": "Subject", "value": "Exam timetable"},
                {"name": "From", "value": "Office <office@example.edu>"},
                {"name": "To", "value": "Student <student@example.edu>"},
            ],
            "parts": [
                {"mimeType": "text/html", "body": {"data": _b64("<p>HTML fallback</p>")}},
                {
                    "mimeType": "text/plain",
                    "body": {"data": _b64("Timetable is attached.\nOn Monday, someone wrote:\nold quoted text")},
                },
            ],
        },
    }
    rows = email_chunk_rows(message)
    assert len(rows) == 1
    assert rows[0]["content"] == "Timetable is attached."
    assert rows[0]["subject"] == "Exam timetable"
    assert rows[0]["sender"] == "Office <office@example.edu>"
    assert rows[0]["recipients"] == ["student@example.edu"]
    assert rows[0]["labels"] == ["INBOX", "UNREAD"]
    assert rows[0]["message_id"] == "mail-1"
    assert rows[0]["content_hash"]


def test_email_chunk_falls_back_to_html_and_skips_empty():
    html_only = {"id": "mail-2", "payload": {
        "mimeType": "text/html", "body": {"data": _b64("<html><style>bad</style><p>Hello <b>student</b></p></html>")}
    }}
    assert email_chunk_rows(html_only)[0]["content"] == "Hello student"
    assert email_chunk_rows({"id": "mail-3", "payload": {"mimeType": "text/plain"}}) == []


@pytest.mark.asyncio
async def test_incremental_sync_indexes_added_deletes_removed_and_advances_history(monkeypatch):
    api_calls = []
    indexed = []
    deleted = []
    state_updates = []

    async def fake_api(_client, _token, resource, params=None):
        api_calls.append((resource, params))
        return {
            "historyId": "history-22",
            "history": [{
                "messagesAdded": [{"message": {"id": "new-1"}}],
                "messagesDeleted": [{"message": {"id": "old-1"}}],
            }],
        }

    async def fake_index(_client, _token, _user_id, ids, scope_months=None):
        assert scope_months == 6
        indexed.extend(ids)
        return len(ids)

    async def fake_delete(_user_id, ids):
        deleted.extend(ids)

    async def fake_embed(_user_id, _job_id):
        return 1

    async def fake_patch_state(_user_id, values):
        state_updates.append(values)

    async def fake_patch_job(_job_id, values):
        return None

    async def fake_get_state(_user_id):
        return {"status": "active"}

    monkeypatch.setattr(gmail_sync, "gmail_api_get", fake_api)
    monkeypatch.setattr(gmail_sync, "_index_messages", fake_index)
    monkeypatch.setattr(gmail_sync, "_delete_message_chunks", fake_delete)
    monkeypatch.setattr(gmail_sync, "_embed_pending_user_mail", fake_embed)
    monkeypatch.setattr(gmail_sync, "_patch_sync_state", fake_patch_state)
    monkeypatch.setattr(gmail_sync, "_patch_job", fake_patch_job)
    monkeypatch.setattr(gmail_sync, "_get_sync_state", fake_get_state)

    async with httpx.AsyncClient() as client:
        await gmail_sync._run_incremental(
            client,
            "opaque-token",
            {"id": "job-1", "user_id": "user-a", "payload": {"mode": "incremental"}},
            {"history_id": "history-11", "scope_months": 6},
        )
    assert api_calls[0][0] == "history"
    assert api_calls[0][1]["startHistoryId"] == "history-11"
    assert api_calls[0][1]["historyTypes"] == ["messageAdded", "messageDeleted"]
    assert indexed == ["new-1"]
    assert deleted == ["old-1"]
    assert state_updates[-1]["history_id"] == "history-22"
    assert state_updates[-1]["status"] == "active"


@pytest.mark.asyncio
async def test_backfill_resumes_from_saved_page_token(monkeypatch):
    calls = []
    indexed = []
    state_updates = []

    async def fake_api(_client, _token, resource, params=None):
        calls.append((resource, params))
        return {"messages": [{"id": "mail-resume"}]}

    async def fake_index(_client, _token, _user_id, ids, scope_months=None):
        assert scope_months == 6
        indexed.extend(ids)
        return len(ids)

    async def fake_embed(_user_id, _job_id):
        return 1

    async def fake_patch_state(_user_id, values):
        state_updates.append(values)

    async def fake_patch_job(_job_id, _values):
        return None

    async def fake_get_state(_user_id):
        return {"status": "backfilling"}

    monkeypatch.setattr(gmail_sync, "gmail_api_get", fake_api)
    monkeypatch.setattr(gmail_sync, "_index_messages", fake_index)
    monkeypatch.setattr(gmail_sync, "_embed_pending_user_mail", fake_embed)
    monkeypatch.setattr(gmail_sync, "_patch_sync_state", fake_patch_state)
    monkeypatch.setattr(gmail_sync, "_patch_job", fake_patch_job)
    monkeypatch.setattr(gmail_sync, "_get_sync_state", fake_get_state)

    async with httpx.AsyncClient() as client:
        await gmail_sync._run_backfill(
            client,
            "opaque-token",
            {"id": "job-2", "user_id": "user-a"},
            {"status": "backfilling", "history_id": "history-1", "scope_months": 6,
             "backfill_page_token": "saved-page-token"},
        )
    assert calls[0][0] == "messages"
    assert calls[0][1]["pageToken"] == "saved-page-token"
    assert calls[0][1]["q"] == "newer_than:6m"
    assert indexed == ["mail-resume"]
    assert state_updates[-1]["status"] == "active"
    assert state_updates[-1]["backfill_page_token"] is None


@pytest.mark.asyncio
async def test_start_indexing_uses_verified_user_id_and_requires_connection(monkeypatch):
    calls = []

    async def fake_db(method, table, *, params=None, payload=None):
        calls.append((method, table, params, payload))
        if table == "gmail_connections":
            return [{"user_id": "user-a"}]
        return [{"job_id": "job-9", "job_status": "queued"}]

    monkeypatch.setattr(gmail_api, "admin_db", fake_db)
    result = await gmail_api.start_gmail_indexing(
        gmail_api.GmailIndexRequest(consent=True, months_back=8), user_id="user-a"
    )
    assert result == {"job_id": "job-9", "status": "queued", "months_back": 8}
    rpc_call = next(call for call in calls if call[1] == "rpc/start_gmail_indexing")
    assert rpc_call[3] == {"p_user_id": "user-a", "p_scope_months": 8}
    with pytest.raises(ValueError):
        gmail_api.GmailIndexRequest(consent=False)


@pytest.mark.asyncio
async def test_disconnect_deletes_sync_rows_chunks_and_queued_jobs(monkeypatch):
    calls = []

    async def fake_db(method, table, *, params=None, payload=None):
        calls.append((method, table, params))
        return []

    monkeypatch.setattr(gmail_api, "admin_db", fake_db)
    result = await gmail_api.gmail_disconnect(user_id="user-a")
    deleted_tables = {
        table for method, table, _params in calls if method == "DELETE"
    }
    assert deleted_tables == {
        "jobs", "email_chunks", "gmail_sync_state", "gmail_oauth_states", "gmail_connections"
    }
    assert result["deleted"] is True


def test_gmail_migration_has_user_id_rls_and_service_only_functions():
    migration = Path(
        "src/kgp_student_assistant/supabase/migrations/20261217110000_gmail_rag.sql"
    ).read_text(encoding="utf-8").lower()
    for table in ("jobs", "gmail_sync_state", "email_chunks"):
        assert f"alter table public.{table} enable row level security" in migration
        assert "auth.uid() = user_id" in migration
    assert "where e.user_id = p_user_id" in migration
    assert "for update skip locked" in migration
    assert "on delete cascade" in migration

    scope_migration = Path(
        "src/kgp_student_assistant/supabase/migrations/20261217130000_gmail_scope_reindex.sql"
    ).read_text(encoding="utf-8").lower()
    assert "delete from public.email_chunks where user_id = p_user_id" in scope_migration
    assert "gmail_connections c" in scope_migration

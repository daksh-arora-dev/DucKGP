"""Persistent two-tier assistant memory, stored privately in Supabase."""

import copy
import json
import logging
import re
from datetime import UTC, datetime
from typing import Any

import httpx
from langchain_core.messages import HumanMessage, SystemMessage

from kgp_student_assistant.agent.llm import get_llm
from kgp_student_assistant.core.config import settings
from kgp_student_assistant.prompts.context_memory import (
    CONTEXT_COMPACTION_PROMPT,
    context_updater_prompt,
)

logger = logging.getLogger(__name__)

PROFILE_SECTIONS = (
    "identity",
    "goals",
    "preferences",
    "skills_and_background",
    "constraints",
    "recurring_topics",
    "other_facts",
)
SHORT_KEYS = (
    "session_summary",
    "active_task",
    "open_threads",
    "recent_facts",
    "user_corrections",
    "last_exchange",
)
STOPWORDS = {
    "a", "about", "after", "again", "all", "also", "am", "an", "and", "any", "are",
    "as", "at", "be", "because", "been", "before", "being", "between", "both", "but",
    "by", "can", "could", "did", "do", "does", "doing", "down", "during", "each",
    "few", "for", "from", "further", "had", "has", "have", "he", "her", "here", "hers",
    "him", "his", "how", "i", "if", "in", "into", "is", "it", "its", "just", "me",
    "more", "most", "my", "no", "nor", "not", "of", "on", "once", "only", "or", "other",
    "our", "ours", "out", "over", "own", "same", "she", "should", "so", "some", "such",
    "than", "that", "the", "their", "them", "then", "there", "these", "they", "this",
    "those", "through", "to", "too", "under", "until", "up", "very", "was", "we", "were",
    "what", "when", "where", "which", "while", "who", "why", "will", "with", "would", "you",
    "your", "yours",
}
SENSITIVE_VALUE = re.compile(
    r"(?i)\b(password|passcode|otp|one.time.code|access[_ -]?token|refresh[_ -]?token|"
    r"api[_ -]?key|secret[_ -]?key)\s*[:=]\s*[^\s,;]+"
)


def empty_profile() -> dict[str, list[str]]:
    return {section: [] for section in PROFILE_SECTIONS}


def empty_short_context() -> dict[str, Any]:
    return {
        "session_summary": "",
        "active_task": "",
        "open_threads": [],
        "recent_facts": [],
        "user_corrections": [],
        "last_exchange": {"user_message": "", "assistant_reply_gist": ""},
    }


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _tokens(value: str) -> set[str]:
    return {
        token
        for token in re.findall(r"[^\W_]+", value.casefold())
        if len(token) > 1 and token not in STOPWORDS
    }


def _recency_boost(entry: dict[str, Any]) -> float:
    raw = entry.get("last_used_at") or entry.get("updated_at")
    if not raw:
        return 0.0
    try:
        stamp = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=UTC)
        age_days = max(0.0, (datetime.now(UTC) - stamp.astimezone(UTC)).total_seconds() / 86400)
        return 0.25 * max(0.0, 1.0 - age_days / 30.0)
    except (TypeError, ValueError):
        return 0.0


def select_relevant_archive(
    current_message: str, short_context: dict[str, Any], archive: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Select relevant archive entries deterministically within the configured text budget."""
    terms = _tokens(current_message)
    terms |= _tokens(str(short_context.get("active_task", "")))
    terms |= _tokens(" ".join(str(x) for x in short_context.get("open_threads", [])))
    ranked: list[tuple[float, dict[str, Any]]] = []
    for entry in archive:
        searchable = _tokens(str(entry.get("topic", "")))
        searchable |= _tokens(" ".join(str(x) for x in entry.get("tags", [])))
        overlap = len(terms & searchable)
        score = overlap * (1 + 0.25 * int(entry.get("salience", 1))) + _recency_boost(entry)
        if score > 0:
            ranked.append((score, entry))
    ranked.sort(
        key=lambda pair: (
            -pair[0],
            str(pair[1].get("updated_at", "")),
            str(pair[1].get("id", "")),
        )
    )

    selected: list[dict[str, Any]] = []
    budget = settings.archive_inject_max_chars
    for _, entry in ranked:
        text = str(entry.get("text", ""))
        candidate = selected + [
            {"id": str(entry.get("id", "")), "topic": str(entry.get("topic", "")), "text": text}
        ]
        if len(_json([item["text"] for item in candidate])) > budget:
            continue
        selected = candidate
    return selected


class ContextMemoryStore:
    """Small PostgREST store using the backend-only Supabase secret key."""

    def __init__(self, client: httpx.AsyncClient):
        if not settings.supabase_url or not settings.supabase_secret_key:
            raise RuntimeError("SUPABASE_URL and SUPABASE_SECRET_KEY are required for assistant memory.")
        self.client = client
        self.base_url = settings.supabase_url.rstrip("/") + "/rest/v1"
        self.headers = {
            "apikey": settings.supabase_secret_key,
            "Authorization": f"Bearer {settings.supabase_secret_key}",
            "Content-Type": "application/json",
        }

    async def request(
        self,
        method: str,
        table: str,
        *,
        params: dict[str, str] | None = None,
        payload: Any = None,
        prefer: str | None = None,
    ) -> tuple[Any, httpx.Response]:
        headers = dict(self.headers)
        if prefer:
            headers["Prefer"] = prefer
        response = await self.client.request(
            method,
            f"{self.base_url}/{table}",
            headers=headers,
            params=params,
            json=payload,
        )
        response.raise_for_status()
        body = response.json() if response.content else []
        return body, response

    async def get_long(self, user_id: str) -> dict[str, Any]:
        rows, _ = await self.request(
            "GET", "user_contexts", params={"select": "user_id,version,profile,archive", "user_id": f"eq.{user_id}"}
        )
        if not rows:
            await self.request(
                "POST",
                "user_contexts",
                params={"on_conflict": "user_id"},
                payload={"user_id": user_id, "version": 0, "profile": empty_profile(), "archive": []},
                prefer="resolution=ignore-duplicates,return=minimal",
            )
            rows, _ = await self.request(
                "GET", "user_contexts",
                params={"select": "user_id,version,profile,archive", "user_id": f"eq.{user_id}"},
            )
        if not rows:
            raise RuntimeError("Could not initialize long-term memory row.")
        return {
            "user_id": user_id,
            "version": int(rows[0].get("version", 0)),
            "profile": rows[0].get("profile") or empty_profile(),
            "archive": rows[0].get("archive") or [],
        }

    async def get_short(self, conversation_id: str, user_id: str) -> dict[str, Any] | None:
        rows, _ = await self.request(
            "GET", "conversation_contexts",
            params={"select": "short_context", "conversation_id": f"eq.{conversation_id}"},
        )
        if rows:
            return rows[0].get("short_context") or empty_short_context()
        await self.request(
            "POST", "conversation_contexts", params={"on_conflict": "conversation_id"},
            payload={"conversation_id": conversation_id, "user_id": user_id, "short_context": empty_short_context()},
            prefer="resolution=ignore-duplicates,return=minimal",
        )
        rows, _ = await self.request(
            "GET", "conversation_contexts",
            params={"select": "short_context", "conversation_id": f"eq.{conversation_id}"},
        )
        if not rows:
            raise RuntimeError("Could not initialize short-term memory row.")
        value = rows[0].get("short_context") or empty_short_context()
        return value if value != empty_short_context() else None

    async def save_short(self, conversation_id: str, context: dict[str, Any]) -> None:
        await self.request(
            "PATCH", "conversation_contexts",
            params={"conversation_id": f"eq.{conversation_id}"},
            payload={"short_context": context, "updated_at": datetime.now(UTC).isoformat()},
            prefer="return=minimal",
        )

    async def save_long_if_version(
        self, user_id: str, version: int, profile: dict[str, list[str]], archive: list[dict[str, Any]]
    ) -> bool:
        rows, _ = await self.request(
            "PATCH", "user_contexts",
            params={"user_id": f"eq.{user_id}", "version": f"eq.{version}"},
            payload={
                "version": version + 1,
                "profile": profile,
                "archive": archive,
                "updated_at": datetime.now(UTC).isoformat(),
            },
            prefer="return=representation",
        )
        return bool(rows)

    async def previous_session(self, user_id: str, exclude_conversation_id: str) -> dict[str, Any] | None:
        rows, _ = await self.request(
            "GET", "conversations",
            params={
                "select": "id",
                "user_id": f"eq.{user_id}",
                "id": f"neq.{exclude_conversation_id}",
                "order": "updated_at.desc",
                "limit": "1",
            },
        )
        if not rows:
            return None
        previous_id = rows[0]["id"]
        contexts, _ = await self.request(
            "GET", "conversation_contexts",
            params={"select": "short_context", "conversation_id": f"eq.{previous_id}"},
        )
        return contexts[0].get("short_context") if contexts else None


async def load_model_context(
    store: ContextMemoryStore, user_id: str, conversation_id: str, current_message: str
) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    short = await store.get_short(conversation_id, user_id)
    long = await store.get_long(user_id)
    relevant = select_relevant_archive(current_message, short or empty_short_context(), long["archive"])
    model_input = {
        "context": {
            "profile": long["profile"],
            "relevant_memory": [entry["text"] for entry in relevant],
            "session": short,
        },
        "current_message": current_message,
    }
    return model_input, long, relevant


def _extract_text(response: Any) -> str:
    content = getattr(response, "content", response)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            item.get("text", "") for item in content if isinstance(item, dict)
        )
    return str(content)


def _parse_json(raw: str) -> dict[str, Any]:
    value = raw.strip()
    if value.startswith("```"):
        value = re.sub(r"^```(?:json)?\s*|\s*```$", "", value, flags=re.IGNORECASE)
    parsed = json.loads(value)
    if not isinstance(parsed, dict):
        raise ValueError("Memory model output must be one JSON object.")
    return parsed


async def _call_json(system_prompt: str, data: dict[str, Any]) -> dict[str, Any]:
    model_name = settings.context_updater_model or settings.llm_model
    model = get_llm(model_name).bind(temperature=0)
    messages = [SystemMessage(content=system_prompt), HumanMessage(content=_json(data))]
    try:
        response = await model.bind(response_format={"type": "json_object"}).ainvoke(messages)
    except Exception as exc:
        message = str(exc).casefold()
        if "response_format" not in message and "json_object" not in message:
            raise
        logger.info("Selected model does not support JSON mode; retrying with prompt-only JSON guidance")
        response = await model.ainvoke(messages)
    return _parse_json(_extract_text(response))


def _valid_short(value: Any) -> bool:
    if not isinstance(value, dict) or set(value) != set(SHORT_KEYS):
        return False
    for key in ("session_summary", "active_task"):
        if not isinstance(value.get(key), str):
            return False
    for key in ("open_threads", "recent_facts", "user_corrections"):
        if not isinstance(value.get(key), list) or not all(isinstance(x, str) for x in value[key]):
            return False
    exchange = value.get("last_exchange")
    return (
        isinstance(exchange, dict)
        and set(exchange) == {"user_message", "assistant_reply_gist"}
        and all(isinstance(x, str) for x in exchange.values())
    )


def _section_valid(section: Any) -> bool:
    return section in PROFILE_SECTIONS


def _valid_ops(raw_ops: Any, existing_archive_ids: set[str]) -> list[dict[str, Any]]:
    if not isinstance(raw_ops, list):
        raise ValueError("long_ops must be a list.")
    valid: list[dict[str, Any]] = []
    for index, op in enumerate(raw_ops):
        okay = isinstance(op, dict) and isinstance(op.get("op"), str)
        if okay:
            name = op["op"]
            if name in {"profile_add", "profile_replace", "profile_remove"}:
                okay = _section_valid(op.get("section"))
                if name == "profile_add":
                    okay = okay and isinstance(op.get("value"), str)
                elif name == "profile_replace":
                    okay = okay and isinstance(op.get("old"), str) and isinstance(op.get("new"), str)
                else:
                    okay = okay and isinstance(op.get("value"), str)
            elif name == "archive_add":
                okay = (
                    isinstance(op.get("topic"), str)
                    and isinstance(op.get("text"), str)
                    and isinstance(op.get("tags"), list)
                    and all(isinstance(tag, str) for tag in op.get("tags", []))
                    and type(op.get("salience")) is int
                    and 1 <= op["salience"] <= 3
                    and len(op["text"]) <= settings.entry_max_chars
                )
            elif name == "archive_update":
                okay = (
                    isinstance(op.get("id"), str)
                    and op.get("id") in existing_archive_ids
                    and isinstance(op.get("text"), str)
                    and isinstance(op.get("tags"), list)
                    and all(isinstance(tag, str) for tag in op.get("tags", []))
                    and len(op["text"]) <= settings.entry_max_chars
                )
            elif name == "archive_remove":
                okay = isinstance(op.get("id"), str) and op.get("id") in existing_archive_ids
            else:
                okay = False
        if okay and len(valid) < settings.max_ops_per_turn:
            valid.append(op)
        else:
            logger.warning("Dropping invalid or excess memory operation at index %s", index)
    return valid


def _new_archive_id(archive: list[dict[str, Any]]) -> str:
    numbers = [
        int(match.group(1))
        for entry in archive
        if (match := re.fullmatch(r"a(\d+)", str(entry.get("id", ""))))
    ]
    return f"a{max(numbers, default=0) + 1}"


def _apply_ops(
    profile: dict[str, list[str]], archive: list[dict[str, Any]], ops: list[dict[str, Any]], injected_ids: set[str]
) -> tuple[dict[str, list[str]], list[dict[str, Any]]]:
    profile = copy.deepcopy(profile)
    archive = copy.deepcopy(archive)
    now = datetime.now(UTC).isoformat()
    for op in ops:
        name = op["op"]
        if name == "profile_add":
            section, value = op["section"], op["value"].strip()
            if value and len(value.split()) <= 20 and not SENSITIVE_VALUE.search(value) and value not in profile[section]:
                candidate = copy.deepcopy(profile)
                candidate[section].append(value)
                if len(_json(candidate)) <= settings.profile_max_chars:
                    profile = candidate
                else:
                    logger.warning("Skipping profile_add because it exceeds PROFILE_MAX_CHARS")
        elif name == "profile_replace":
            section = op["section"]
            old, new = op["old"], op["new"].strip()
            if old in profile[section] and new and len(new.split()) <= 20 and not SENSITIVE_VALUE.search(new):
                candidate = copy.deepcopy(profile)
                candidate[section][candidate[section].index(old)] = new
                if len(_json(candidate)) <= settings.profile_max_chars:
                    profile = candidate
                else:
                    logger.warning("Skipping profile_replace because it exceeds PROFILE_MAX_CHARS")
        elif name == "profile_remove":
            section, value = op["section"], op["value"]
            if value in profile[section]:
                profile[section].remove(value)
        elif name == "archive_add":
            text_value = op["text"].strip()
            sensitive_material = " ".join([op["topic"], text_value, *op["tags"]])
            if not text_value or SENSITIVE_VALUE.search(sensitive_material):
                continue
            archive.append({
                "id": _new_archive_id(archive),
                "topic": op["topic"].strip(),
                "tags": op["tags"],
                "text": text_value,
                "salience": op["salience"],
                "created_at": now,
                "updated_at": now,
                "last_used_at": None,
            })
        elif name == "archive_update":
            for entry in archive:
                if entry.get("id") == op["id"]:
                    sensitive_material = " ".join([op["text"], *op["tags"]])
                    if SENSITIVE_VALUE.search(sensitive_material):
                        break
                    entry["text"] = op["text"].strip()
                    entry["tags"] = op["tags"]
                    entry["updated_at"] = now
                    break
        elif name == "archive_remove":
            archive = [entry for entry in archive if entry.get("id") != op["id"]]

    for entry in archive:
        if str(entry.get("id", "")) in injected_ids:
            entry["last_used_at"] = now
    return profile, archive


async def _apply_long_ops(
    store: ContextMemoryStore,
    user_id: str,
    ops: list[dict[str, Any]],
    injected_ids: set[str],
) -> dict[str, Any]:
    for attempt in range(2):
        current = await store.get_long(user_id)
        profile, archive = _apply_ops(current["profile"], current["archive"], ops, injected_ids)
        if profile == current["profile"] and archive == current["archive"]:
            return current
        if await store.save_long_if_version(user_id, current["version"], profile, archive):
            return {"version": current["version"] + 1, "profile": profile, "archive": archive}
        logger.info("Long memory version changed during write; retrying once (attempt %s)", attempt + 1)
    raise RuntimeError("Long memory changed concurrently twice; leaving this update unapplied.")


def _validate_compacted(value: dict[str, Any], current: dict[str, Any]) -> tuple[dict[str, list[str]], list[dict[str, Any]]]:
    profile = value.get("profile")
    if not isinstance(profile, dict) or set(profile) != set(PROFILE_SECTIONS):
        raise ValueError("Compacted profile has the wrong sections.")
    if not all(isinstance(profile[s], list) and all(isinstance(x, str) for x in profile[s]) for s in PROFILE_SECTIONS):
        raise ValueError("Compacted profile sections must contain strings.")
    if any(
        len(item.split()) > 20 or SENSITIVE_VALUE.search(item)
        for section in PROFILE_SECTIONS
        for item in profile[section]
    ):
        raise ValueError("Compacted profile contains an invalid or sensitive item.")
    if len(_json(profile)) > settings.profile_max_chars:
        raise ValueError("Compacted profile exceeds PROFILE_MAX_CHARS.")

    raw_archive = value.get("archive")
    if not isinstance(raw_archive, list):
        raise ValueError("Compacted archive must be a list.")
    existing = {entry.get("id"): entry for entry in current["archive"]}
    archive: list[dict[str, Any]] = []
    used_ids: set[str] = set()
    now = datetime.now(UTC).isoformat()
    for item in raw_archive:
        if not isinstance(item, dict):
            raise ValueError("Compacted archive entries must be objects.")
        topic, text_value, tags = item.get("topic"), item.get("text"), item.get("tags")
        salience, entry_id = item.get("salience"), item.get("id")
        if (
            not isinstance(topic, str)
            or not isinstance(text_value, str)
            or len(text_value) > settings.entry_max_chars
            or not isinstance(tags, list)
            or not all(isinstance(tag, str) for tag in tags)
            or type(salience) is not int
            or not 1 <= salience <= 3
            or SENSITIVE_VALUE.search(" ".join([topic, text_value, *tags]))
        ):
            raise ValueError("Compacted archive entry failed validation.")
        if entry_id is not None and (not isinstance(entry_id, str) or entry_id not in existing):
            raise ValueError("Compaction returned an unknown archive id.")
        if entry_id is None:
            entry_id = _new_archive_id(archive + [entry for key, entry in existing.items() if key not in used_ids])
        if entry_id in used_ids:
            raise ValueError("Compaction returned a duplicate archive id.")
        used_ids.add(entry_id)
        previous = existing.get(entry_id, {})
        archive.append({
            "id": entry_id,
            "topic": topic,
            "tags": tags,
            "text": text_value,
            "salience": salience,
            "created_at": previous.get("created_at") or now,
            "updated_at": now if any(previous.get(k) != item.get(k) for k in ("topic", "tags", "text", "salience")) else previous.get("updated_at", now),
            "last_used_at": previous.get("last_used_at"),
        })
    if len(_json(archive)) > settings.archive_store_max_chars:
        raise ValueError("Compacted archive exceeds ARCHIVE_STORE_MAX_CHARS.")
    return profile, archive


async def compact_user_memory(user_id: str, closed_session: dict[str, Any] | None = None) -> None:
    """Compact long memory with optimistic versioning; failures preserve the stored row."""
    async with httpx.AsyncClient(timeout=45) as client:
        store = ContextMemoryStore(client)
        for attempt in range(2):
            current = await store.get_long(user_id)
            data = {
                "profile": current["profile"],
                "archive": [
                    {
                        "id": entry.get("id", ""),
                        "topic": entry.get("topic", ""),
                        "tags": entry.get("tags", []),
                        "text": entry.get("text", ""),
                        "salience": entry.get("salience", 1),
                        "updated_at": entry.get("updated_at", ""),
                        "last_used_at": entry.get("last_used_at", ""),
                    }
                    for entry in current["archive"]
                ],
                "closed_session": closed_session,
                "profile_max_chars": settings.profile_max_chars,
                "archive_max_chars": settings.archive_store_max_chars,
                "entry_max_chars": settings.entry_max_chars,
            }
            candidate = await _call_json(CONTEXT_COMPACTION_PROMPT, data)
            profile, archive = _validate_compacted(candidate, current)
            if await store.save_long_if_version(user_id, current["version"], profile, archive):
                return
            logger.info("Memory compaction lost a version race; retrying once (attempt %s)", attempt + 1)
        raise RuntimeError("Long memory changed concurrently twice; compaction was not saved.")


async def update_memory_after_turn(
    user_id: str,
    conversation_id: str,
    previous_short: dict[str, Any] | None,
    long_snapshot: dict[str, Any],
    relevant_archive: list[dict[str, Any]],
    user_message: str,
    assistant_reply: str,
) -> None:
    """Run the second model call and persist validated short context and LONG ops."""
    async with httpx.AsyncClient(timeout=45) as client:
        store = ContextMemoryStore(client)
        data = {
            "short_context": previous_short,
            "long_profile": long_snapshot["profile"],
            "relevant_archive": relevant_archive,
            "archive_topics": [
                {"id": str(entry.get("id", "")), "topic": str(entry.get("topic", ""))}
                for entry in long_snapshot["archive"]
            ],
            "user_message": user_message,
            "assistant_reply": assistant_reply,
        }
        prompt = context_updater_prompt()
        candidate = await _call_json(prompt, data)
        if "short_context" not in candidate or "long_ops" not in candidate:
            raise ValueError("Memory updater output is missing required keys.")
        short = candidate["short_context"]
        if not _valid_short(short):
            raise ValueError("Memory updater returned an invalid short_context schema.")
        serialized_short = _json(short)
        if len(serialized_short) > settings.short_max_chars:
            retry_prompt = (
                prompt
                + f"\nYour last output was {len(serialized_short)} chars. Compress to under {settings.short_max_chars} chars."
            )
            candidate = await _call_json(retry_prompt, data)
            if "short_context" not in candidate or "long_ops" not in candidate:
                raise ValueError("Memory updater retry output is missing required keys.")
            short = candidate["short_context"]
            if not _valid_short(short) or len(_json(short)) > settings.short_max_chars:
                raise ValueError("Memory updater retry returned invalid or oversized short_context.")

        ops = _valid_ops(
            candidate["long_ops"],
            {str(entry.get("id", "")) for entry in long_snapshot["archive"]},
        )
        injected_ids = {entry["id"] for entry in relevant_archive if entry.get("id")}
        await _apply_long_ops(store, user_id, ops, injected_ids)
        await store.save_short(conversation_id, short)

        latest = await store.get_long(user_id)
        if len(_json(latest["archive"])) > int(settings.archive_store_max_chars * 0.85):
            try:
                await compact_user_memory(user_id)
            except Exception:
                logger.exception("Automatic long-memory compaction failed for user %s", user_id)

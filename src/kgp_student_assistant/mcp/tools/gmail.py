import httpx
from fastmcp.server.dependencies import get_http_headers

from kgp_student_assistant.core.config import settings
from kgp_student_assistant.integrations.gmail import search_messages


async def get_authenticated_user() -> str:
    """Identify the student making this MCP request."""

    headers = get_http_headers(include_all=True)
    authorization = headers.get("authorization", "")

    if not authorization.startswith("Bearer "):
        raise ValueError("Authentication required")

    token = authorization.split(" ", 1)[1]

    # Independently verify the student with Supabase.
    async with httpx.AsyncClient(timeout=10) as client:
        response = await client.get(
            f"{settings.supabase_url.rstrip('/')}/auth/v1/user",
            headers={
                "apikey": settings.supabase_publishable_key,
                "Authorization": f"Bearer {token}",
            },
        )

    if response.status_code != 200:
        raise ValueError("Invalid or expired authentication")

    user_id = response.json().get("id")

    if not user_id:
        raise ValueError("Authenticated user not found")

    return user_id


async def search_gmail(
    query: str,
    limit: int = 5,
) -> list[dict]:
    """Search the current student's connected Gmail mailbox for matching messages.

    Use this only when the student asks about their own email, such as finding a
    message, checking its sender/date/subject, or retrieving relevant email text.
    This searches Gmail with Google's query syntax; useful operators include
    ``in:inbox``, ``in:sent``, ``is:unread``, ``from:address``, ``to:address``,
    ``subject:words``, ``after:YYYY/MM/DD`` and ``before:YYYY/MM/DD``. Combine
    operators with ordinary keywords for narrower results.

    Args:
        query: Gmail search expression. Pass the student's intent as search terms
            and Gmail operators; do not invent an address or date filter.
        limit: Requested number of messages. This tool returns at most 3 messages.

    Returns:
        A list of matching messages with id, sender, recipient, subject, date and
        plain-text body (or Gmail snippet when no plain text is available). Bodies
        are truncated to 2,500 characters each. An empty list means no messages
        matched the query.

    This is a read-only search: it does not send, delete, label, archive or mark
    messages as read. Results come from the authenticated student's connected
    account only. If Gmail is not connected or its permission expired, ask the
    student to connect/reconnect it; do not claim that no matching email exists.
    """

    user_id = await get_authenticated_user()

    return await search_messages(
        user_id=user_id,
        query=query,
        limit=min(limit, 3),
    )

"""Simple tool, safe to test without external systems."""


def ping() -> dict[str, str]:
    """Check whether the DucKGP MCP tool server is responding.

    Use only to diagnose MCP service availability, not to answer questions about
    IIT Kharagpur or a student's account.

    Returns:
        A small status object with ``status: ok`` and the service name if this
        tool can be called. It does not check Supabase, the LLM provider, or the
        availability/freshness of any external data source.

    This check is read-only and has no side effects.
    """
    return {"status": "ok", "service": "kgp-student-assistant"}

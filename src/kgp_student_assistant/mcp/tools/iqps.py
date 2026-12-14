"""LLM-callable MCP IQPS search tool."""
from typing import Any

from kgp_student_assistant.integrations.iqps import IQPSClient


async def search_pyqs(query: str, exam: str = "") -> list[dict[str, Any]]:
    """Find previous-year question papers in the IIT KGP IQPS collection.

    Use for requests to locate past exam papers for an IIT KGP course. Search by
    the exact course code when known (for example ``CH21207``), or by a distinctive
    part of the course name. This searches paper metadata and returns PDF links; it
    does not summarize or read the contents of those PDFs.

    Args:
        query: Required course code or course-name keywords. Must not be blank.
        exam: Optional exam-type filter: ``midsem``, ``endsem``, ``ct``, or a
            numbered class test such as ``ct1`` or ``ct2``. Multiple types can be
            comma-separated, for example ``midsem,endsem``. Leave blank when the
            student did not specify an exam type.

    Returns:
        Matching paper records, typically including course code/name, year,
        semester, exam type, notes, and a ``filelink`` PDF URL. An empty list means
        no matching papers were returned by IQPS.

    This is a read-only search of IQPS. Do not use it for current course offerings,
    official regulations, or general website facts; use the relevant source/tool.
    """
    query = query.strip()
    if not query:
        raise ValueError("query must not be blank")
    return await IQPSClient().search(query, exam.strip() or None)

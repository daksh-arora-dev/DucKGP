"""MetaKGP MCP tools for DucKGP."""

from kgp_student_assistant.integrations.metakgp import (
    get_empty_classrooms,
    get_professor_schedule,
)


async def find_empty_classrooms(
    day: str | None = None,
    at_time: str | None = None,
    complex_name: str = "Any",
    floor: int | None = None,
    limit: int = 20,
) -> dict:
    """Find rooms with no class scheduled in the published IIT KGP timetable.

    Use when a student asks for a classroom that appears free for studying,
    meeting, or another activity. Data comes from MetaKGP Chillzone's timetable,
    not sensors or live room checks. A free timetable slot does not guarantee that
    a room is unlocked, unused, or available for booking.

    Args:
        day: Weekday to check, Monday through Friday. Accept a full name or common
            three-letter abbreviation. If omitted, use today's IIT KGP weekday.
        at_time: Start time in IIT KGP local time (IST), such as ``10:00``,
            ``14:00``, or ``3pm``. ``now`` or omission uses the current local hour.
            Only published teaching slots are supported: 08:00–13:00 and
            14:00–18:00.
        complex_name: ``Any`` (default), ``NC``, ``NR``, or ``Vikramshila``.
        floor: Optional floor filter from 1 to 4. Only supported for rooms whose
            code identifies a floor; omit it if unsure.
        limit: Maximum number of room records to return; the implementation caps
            this at 30.

    Returns:
        The requested day and time slot, matching rooms, whether each is also free
        in the next teaching slot or all day, and the data source. Errors are
        returned in an ``error`` field when the day, time, filters, or data source
        cannot be used.

    This is a read-only timetable lookup. Never describe a listed room as
    confirmed empty or reserved; advise the student to check it in person.
    """

    return await get_empty_classrooms(
        day=day,
        at_time=at_time,
        complex_name=complex_name,
        floor=floor,
        limit=limit,
    )


async def where_is_my_prof(
    professor_name: str,
    day: str | None = None,
    at_time: str | None = None,
    department: str | None = None,
) -> dict:
    """Look up a professor's published teaching schedule in MetaKGP WIMP.

    Use when a student asks what classes a professor is scheduled to teach or
    which possible classroom is listed for a class. This is a timetable lookup,
    not live location tracking; it cannot establish where a professor is now.

    Args:
        professor_name: Full or partial professor name, with at least 3 characters.
            Use the name supplied by the student; avoid guessing among people with
            similar names.
        day: Optional weekday, Monday through Friday; accepts a full name or
            three-letter abbreviation. If omitted, uses today's IIT KGP weekday.
        at_time: Optional time in IST, such as ``10:00`` or ``3pm``. ``now`` or
            omission uses the current local hour. Only published teaching slots
            are supported.
        department: Optional department name/code to narrow matching professors.

    Returns:
        Matching professor records with department/profile, classes for the day,
        possible rooms, and classes scheduled in the requested slot. If there is
        no name match, the result may include suggestions. Data errors are
        reported in an ``error`` field.

    This is a read-only lookup. Describe rooms as timetable-listed possibilities,
    not confirmed current locations; class schedules may be outdated or changed.
    """

    return await get_professor_schedule(
        professor_name=professor_name,
        day=day,
        at_time=at_time,
        department=department,
    )

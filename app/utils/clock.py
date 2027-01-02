# app/utils/clock.py
from datetime import datetime, timezone


def utcnow() -> datetime:
    """
    The current time in UTC without tzinfo, like the deprecated datetime.utcnow().
    The database columns are naive, and naive and aware datetimes cannot be compared.
    """
    return datetime.now(timezone.utc).replace(tzinfo=None)

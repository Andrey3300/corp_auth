"""Stable sortable keys for ESI dates, including offsets and fractional seconds.

History contents remain encrypted and unchanged. Only the already-plaintext
sort metadata is normalized. Unknown formats retain their previous raw key.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone


# ESI timestamps are RFC 3339; mining also uses a date without a time. Keep
# fractional digits as text instead of losing precision through float/datetime.
_DATE = re.compile(
    r'^(\d{4}-\d{2}-\d{2})(?:[Tt](\d{2}:\d{2}:\d{2})(?:\.(\d+))?([Zz]|[+-]\d{2}:\d{2}))?$'
)


def chronological_key(value: str) -> str:
    """Return a lexicographically sortable UTC key, or the original unknown key.

    All canonical dates use a decimal separator even at whole seconds. Removing
    trailing zeroes makes the decimal fraction sort correctly as a string, with
    no fixed-precision loss. A date without a time sorts at UTC midnight.
    Invalid/unknown forms and numeric ID fallbacks are kept, not discarded.
    """
    value = value[:64]
    match = _DATE.fullmatch(value)
    if not match:
        return value
    day, clock, fraction, offset = match.groups()
    # RFC 3339's -00:00 represents an unknown offset, not an asserted UTC time.
    if offset == '-00:00':
        return value
    try:
        zone = '+00:00' if not offset or offset.lower() == 'z' else offset
        instant = datetime.fromisoformat(f'{day}T{clock or "00:00:00"}{zone}').astimezone(timezone.utc)
        seconds = instant.replace(tzinfo=None).isoformat(timespec='seconds')
    except (ValueError, OverflowError):
        return value
    return seconds + '.' + (fraction or '').rstrip('0')

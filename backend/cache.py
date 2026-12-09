"""Conservative cache deadline for received ESI responses."""
from __future__ import annotations

import math
import re
import time
from email.utils import parsedate_to_datetime
from typing import Mapping

MAX_CACHE_SECONDS = 30 * 86400


def single_page_response(headers: Mapping, data) -> bool:
    """Refuse unexpected pages where the pinned endpoint has no page query.

    A missing header is normal there. An explicitly advertised zero pages is
    accepted only for an empty list; larger or malformed counts are not a
    complete response. Headers may be plain dicts or case-insensitive maps.
    """
    value = next((v for k, v in headers.items() if str(k).lower() == 'x-pages'), None)
    if value is None:
        return True
    if type(value) not in (str, int):
        return False
    try:
        pages = int(value)
    except (TypeError, ValueError, OverflowError):
        return False
    return pages == 1 or (pages == 0 and isinstance(data, list) and not data)


def cache_deadline(headers: Mapping, now: float | None = None) -> int:
    """Latest observed expiry, capped against an unreasonable upstream value.

    Do not subtract Age from max-age: using the time of receipt is conservative.
    The longer of Expires and max-age is used for scheduling; pagination uses a
    separate, earliest-expiry calculation to detect an inconsistent snapshot.
    """
    current = time.time() if now is None else now
    lowered = {str(key).lower(): str(value) for key, value in headers.items()}
    deadlines = [0]
    match = re.search(r'(?:^|,)\s*max-age\s*=\s*(\d+)', lowered.get('cache-control', ''), re.I)
    if match:
        value = match.group(1).lstrip('0') or '0'
        seconds = MAX_CACHE_SECONDS if len(value) > 9 else min(int(value), MAX_CACHE_SECONDS)
        deadlines.append(math.ceil(current) + seconds)
    if lowered.get('expires'):
        try:
            deadlines.append(min(int(parsedate_to_datetime(lowered['expires']).timestamp()),
                                 math.ceil(current) + MAX_CACHE_SECONDS))
        except (ValueError, TypeError, OverflowError, OSError, AttributeError):
            pass
    return max(deadlines)

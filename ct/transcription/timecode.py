"""`00:00:17,260` text timecodes (ported from the old app's timecode.py, text-HMS part only)."""

import re

CLOCK = re.compile(r"(\d{2,}):([0-5]\d):([0-5]\d)([,.])(\d{3})")


def parse(value):
    """'00:01:02,345' -> 62345 ms. Raises ValueError for anything else."""
    if not isinstance(value, str) or not (match := CLOCK.fullmatch(value.strip())):
        raise ValueError(f"시간 형식이 아니에요: {value!r} (예: 00:00:17,260)")
    hour, minute, second, _, milli = match.groups()
    return ((int(hour) * 60 + int(minute)) * 60 + int(second)) * 1000 + int(milli)


def is_comma_text(value):
    """True only for the delivery format: text with a comma before milliseconds."""
    return (
        isinstance(value, str)
        and bool(match := CLOCK.fullmatch(value))
        and match[4] == ","
    )


def format_ms(ms):
    if ms < 0:
        raise ValueError("음수 시간은 쓸 수 없어요.")
    seconds, milli = divmod(int(ms), 1000)
    return f"{seconds // 3600:02}:{seconds // 60 % 60:02}:{seconds % 60:02},{milli:03}"

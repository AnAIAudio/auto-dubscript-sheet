"""00:00:17,260 형식의 텍스트 타임코드를 처리한다. 이전 앱 timecode.py의 텍스트 시·분·초 처리 부분만 옮겼다."""

import re

CLOCK = re.compile(r"(\d{2,}):([0-5]\d):([0-5]\d)([,.])(\d{3})")


def parse(value):
    """'00:01:02,345'를 62345밀리초로 바꾼다. 형식이 맞지 않으면 ValueError를 발생시킨다."""
    if not isinstance(value, str) or not (match := CLOCK.fullmatch(value.strip())):
        raise ValueError(f"시간 형식이 아니에요: {value!r} (예: 00:00:17,260)")
    hour, minute, second, _, milli = match.groups()
    return ((int(hour) * 60 + int(minute)) * 60 + int(second)) * 1000 + int(milli)


def is_comma_text(value):
    """밀리초 앞에 쉼표가 있는 납품용 텍스트 형식일 때만 True를 반환한다."""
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

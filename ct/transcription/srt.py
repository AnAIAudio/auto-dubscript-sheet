"""SRT reading (ported from the old app's subtitles.read_srt)."""

import re
from pathlib import Path

from ct.transcription.timecode import parse

TIME_LINE = re.compile(
    r"^\s*(\d{2,}:\d\d:\d\d[,.]\d{3})\s*-->\s*(\d{2,}:\d\d:\d\d[,.]\d{3})(?:\s+.*)?$"
)


def read_srt(path):
    raw = Path(path).read_bytes()
    order = (
        ("utf-8-sig", "utf-8", "cp949", "cp1252")
        if raw.startswith(b"\xef\xbb\xbf")
        else ("utf-8", "utf-8-sig", "cp949", "cp1252")
    )
    for encoding in order:
        try:
            contents = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ValueError(f"SRT 인코딩을 판별하지 못했어요: {path}")
    cues = []
    for block in re.split(r"\r?\n[ \t]*\r?\n", contents.strip()):
        lines = block.splitlines()
        for index, line in enumerate(lines[:2]):
            if match := TIME_LINE.fullmatch(line):
                start, end = (
                    parse(value.replace(".", ",")) for value in match.groups()
                )
                if end < start:
                    raise ValueError(f"SRT 종료 시간이 시작보다 빨라요: {line}")
                text = re.sub(r"<[^>]*>", "", "\n".join(lines[index + 1 :])).strip()
                cues.append(
                    {"n": len(cues) + 1, "start_ms": start, "end_ms": end, "text": text}
                )
                break
    if not cues:
        raise ValueError(f"SRT에서 자막을 찾지 못했어요: {path}")
    return cues

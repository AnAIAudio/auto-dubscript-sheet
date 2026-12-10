"""Small shared helpers: atomic JSON, hashing, ffmpeg."""

import hashlib
import json
import re
import subprocess
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
JOBS = ROOT / "jobs"


def load(path, default=None):
    path = Path(path)
    return json.loads(path.read_text("utf-8")) if path.exists() else default


def dump(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    temporary.write_text(
        json.dumps(data, indent=1, ensure_ascii=False, default=str), "utf-8"
    )
    temporary.replace(path)


def sha256(path):
    with Path(path).open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def ffmpeg_exe():
    import imageio_ffmpeg

    return imageio_ffmpeg.get_ffmpeg_exe()


def ffmpeg(*args):
    result = subprocess.run(
        [ffmpeg_exe(), "-nostdin", "-hide_banner", "-y", *map(str, args)],
        capture_output=True,
        text=True,
        errors="replace",
    )
    if result.returncode:
        raise RuntimeError(f"ffmpeg 실패: {result.stderr[-1500:].strip()}")
    return result.stderr


def media_duration_ms(path):
    """Container duration from `ffmpeg -i` (no ffprobe needed)."""
    result = subprocess.run(
        [ffmpeg_exe(), "-hide_banner", "-i", str(path)],
        capture_output=True,
        text=True,
        errors="replace",
    )
    match = re.search(r"Duration:\s*(\d+):(\d\d):(\d\d)\.(\d+)", result.stderr)
    if not match:
        raise ValueError(f"영상 길이를 읽지 못했어요: {path}")
    h, m, s, frac = match.groups()
    return ((int(h) * 60 + int(m)) * 60 + int(s)) * 1000 + round(
        int(frac) * 1000 / 10 ** len(frac)
    )

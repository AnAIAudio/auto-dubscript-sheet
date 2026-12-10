"""Startup checks shared by the web server and episode worker."""

from pathlib import Path


def require_image():
    if not Path("/etc/auto-dubscript-sheet-image").is_file():
        raise SystemExit(
            "이 프로젝트는 Docker 이미지에서 실행합니다. docker compose up --build 를 사용하세요."
        )


def prepare_data():
    for name in ("jobs", "shows", "models", "usage", "codex_review"):
        (Path("/data") / name).mkdir(parents=True, exist_ok=True)

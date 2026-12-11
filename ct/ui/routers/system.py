import json
import re
import time
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from ct.core import workspace
from ct.core.util import ROOT, load
from ct.shows import agent, show
from ct.translation import lang
from ct.ui.job_files import outputs
from ct.ui.job_queue import LOCK, OPTIONS, QUEUE, RUNNING

UI_DIR = Path(__file__).resolve().parents[1]
STATIC = UI_DIR / "static"
_status_cache = {}

router = APIRouter()


@router.get("/healthz")
def health():
    return {"status": "ok"}


@router.get("/", response_class=HTMLResponse)
def index():
    # 파일 수정 시각을 버전으로 사용해 업데이트 후 브라우저가 새 스크립트를 받게 한다.
    version = int(
        max((STATIC / name).stat().st_mtime for name in ("app.js", "style.css"))
    )
    return (
        (STATIC / "index.html")
        .read_text("utf-8")
        .replace('.js"', f'.js?v={version}"')
        .replace('.css"', f'.css?v={version}"')
    )


@router.get("/api/design")
def design():
    """ct/ui/design_notes.json과 현재 코드의 설정값을 합쳐 설계 노트 화면에 표시한다."""
    from ct.media import audio, sound_cues
    from ct.translation import emotion, fit

    notes = json.loads((UI_DIR / "design_notes.json").read_text("utf-8"))
    limit = load(ROOT / "rules" / "common_checks.json", {}).get("max_chars_per_second")
    live = {
        "track": f"표본 {audio.SAMPLE_S}초 × {len(audio.SAMPLE_AT)}곳 · 0번 유지 기준 {audio.KEEP_FIRST:.0%}",
        "fit": f"최대 {fit.MAX_CUT:.0%}까지만 줄임 · 기준 초당 {limit}자",
        "emotion": f"한 줄 태그 최대 {emotion.MAX_TAGS}개 · 소리 종류 모델 "
        f"{'있음' if sound_cues.CHECKPOINT.is_file() else '없음 (음량만)'}",
        "rules": f"길이 기준 초당 {limit}자",
    }
    for group in notes["groups"]:
        for item in group["items"]:
            if item.get("live") in live:
                item["value"] = live[item["live"]]
            if item.get("switch"):
                item["switch_label"] = OPTIONS[item["switch"]]
    return notes


@router.get("/api/status")
def status(request: Request):
    now = time.time()
    if now - _status_cache.get("t", 0) > 300:
        from ct.services.setup import service_status

        _status_cache.update(t=now, services=service_status())
    shows, jobs = [], []
    with LOCK:
        queue = [(slug, ep) for owner, slug, ep in QUEUE if owner == workspace.owner()]
        running = RUNNING.get("job")
    for slug in show.all_slugs():
        current = show.get(slug)
        shows.append(
            {
                "slug": slug,
                "title": current.title,
                "cast": current.names,
                "lang": current.lang,
                "voices": (current.voices / "centroids.npz").is_file(),
            }
        )
        for folder in sorted(current.jobs.glob("EP*")):
            if not folder.is_dir() or not re.fullmatch(r"EP\d+", folder.name):
                continue
            ep = int(folder.name[2:])
            st = load(folder / "web_state.json", {})
            if not st and (folder / "final.json").is_file():
                st = {"status": "done"}
            jobs.append(
                {
                    "show": slug,
                    "title": current.title,
                    "ep": ep,
                    "status": st.get("status", "none"),
                    "outputs": outputs(slug, ep),
                    "queued": (slug, ep) in queue,
                    "stats": load(folder / "review_stats.json"),
                }
            )
    agents = []  # 에이전트가 만들었거나 작성 중인 모든 작품 카드(왼쪽 메뉴)
    for path in sorted(workspace.root(show.SHOWS).glob("*/agent/status.json")):
        slug, st = path.parent.parent.name, load(path, {})
        agents.append(
            {
                "slug": slug,
                "title": st.get("title", slug),
                "status": st.get("status"),
                "stage": st.get("stage"),
                "approved": (path.parent.parent / "profile.json").is_file(),
                "at": st.get("finished") or st.get("started"),
            }
        )
    return {
        "user": request.state.user,
        "services": _status_cache["services"],
        "shows": shows,
        "langs": lang.choices(),
        "pending_shows": agent.pending(),
        "jobs": jobs,
        "running": running[1:] if running and running[0] == workspace.owner() else None,
        "queue": queue,
        "agents": agents,
    }

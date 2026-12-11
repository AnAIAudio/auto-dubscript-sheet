import json
import time
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from ct.core.util import ROOT, load
from ct.services import catalog
from ct.translation import lang
from ct.ui.job_queue import OPTIONS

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
    cards, episodes = catalog.lists()
    shows, agents, pending = [], [], []
    titles = {}
    for slug, profile, info, voices in cards:
        title = profile.get("title") or info.get("title") or slug
        titles[slug] = title
        if profile:
            shows.append(
                {
                    "slug": slug,
                    "title": title,
                    "cast": {c["code"]: c["display"] for c in profile["cast"]},
                    "lang": lang.code(profile.get("lang") or lang.DEFAULT),
                    "voices": voices,
                }
            )
        else:
            pending.append(slug)
        if info:
            agents.append(
                {
                    "slug": slug,
                    "title": info.get("title", title),
                    "status": info.get("status"),
                    "stage": info.get("stage"),
                    "approved": bool(profile),
                    "at": info.get("finished") or info.get("started"),
                }
            )
    jobs = [
        {
            "show": slug,
            "title": titles[slug],
            "ep": ep,
            "status": state,
            "outputs": outputs,
            "queued": state == "queued",
            "stats": stats,
        }
        for slug, ep, state, stats, outputs in episodes
    ]
    return {
        "user": request.state.user,
        "services": _status_cache["services"],
        "shows": shows,
        "langs": lang.choices(),
        "pending_shows": pending,
        "jobs": jobs,
        "running": next(
            ([j["show"], j["ep"]] for j in jobs if j["status"] == "running"), None
        ),
        "queue": [[j["show"], j["ep"]] for j in jobs if j["queued"]],
        "agents": agents,
    }

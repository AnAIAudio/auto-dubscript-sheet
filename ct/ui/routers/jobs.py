import json
import re
from pathlib import Path

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse

from ct.core import workspace
from ct.core.util import dump, load
from ct.review import review_apply
from ct.shows import show
from ct.ui.job_files import (
    episode_from,
    job_dir,
    outputs,
    staged_episode,
)
from ct.ui.job_queue import APPROVAL_LOCK, LOCK, OPTIONS, QUEUE, RUNNING, queue_job

router = APIRouter(prefix="/api/jobs")


STEPS = [
    ("inputs", "입력 검사"),
    ("audio", "오디오"),
    ("asr", "한국어 받아쓰기"),
    ("timing", "타임코드 보정"),
    ("attach", "대사 붙이기"),
    ("enroll", "목소리 자동 등록"),
    ("speaker", "목소리로 화자"),
    ("briefing", "회차 브리핑"),
    ("translate", "번역·화자 판단"),
    ("gemini", "Gemini 교차검증"),
    ("captions", "화면 자막 확인"),
    ("critic", "화자 비평(선택)"),
    ("tcritic", "번역 비평"),
    ("fit", "길이 맞춤"),
    ("emotion", "감정 태그"),
    ("rules", "규칙 검수"),
    ("export", "최종 엑셀"),
    ("review", "확인 목록"),
]


def progress(slug, ep):
    log_path = job_dir(slug, ep) / "run.log"
    text = log_path.read_text("utf-8", errors="replace") if log_path.is_file() else ""
    done = re.findall(r"^✓ (\w+)", text, re.MULTILINE)
    status = load(job_dir(slug, ep) / "web_state.json", {}).get("status", "none")
    current, detail = None, ""
    for key, _ in STEPS:
        if key not in done:
            current = key
            break
    batch = re.findall(r"묶음 (\d+)/(\d+)", text)
    vector = re.findall(r"^\s+(\d+)/(\d+)$", text, re.MULTILINE)
    if current == "translate" and batch:
        detail = f"{batch[-1][0]}/{batch[-1][1]} 묶음"
    elif current == "speaker" and vector:
        detail = f"{vector[-1][0]}/{vector[-1][1]}"
    failed = re.search(r"^✗ (.*)$", text, re.MULTILINE)
    lines = [
        line
        for line in text.splitlines()
        if line.strip()
        and not re.match(r"^\s+\d+/\d+$", line)
        and "Warning" not in line
    ]
    skipped = [key for key, _ in STEPS if key not in done] if status == "done" else []
    return {
        "status": status,
        "done": done,
        "skipped": skipped,
        "current": current if status == "running" else None,
        "detail": detail,
        "error": (
            failed[1]
            if failed
            else load(job_dir(slug, ep) / "web_state.json", {}).get("error")
        ),
        "log": lines[-14:],
        "steps": [{"key": k, "label": label} for k, label in STEPS],
    }


@router.post("")
async def create_job(
    files: list[UploadFile] = File(...),
    ep: str = Form(""),
    gemini: bool = Form(False),
    slug: str = Form(show.DEFAULT),
    options: str = Form("{}"),
):
    if not (workspace.show_dir(show.SHOWS, slug) / "profile.json").is_file():
        raise HTTPException(
            400,
            "작품 카드가 승인되지 않았어요. 먼저 '새 작품 준비'에서 정보 수집과 승인을 끝내 주세요.",
        )
    names = [f.filename or "" for f in files]
    episode = int(ep) if ep.strip().isdigit() else episode_from(names)
    if not episode:
        raise HTTPException(
            400, "회차 번호를 파일 이름에서 찾지 못했어요. 회차 번호를 적어 주세요."
        )
    try:
        settings = json.loads(options or "{}")
        if not isinstance(settings, dict):
            raise ValueError()
    except ValueError:
        raise HTTPException(400, "회차 옵션을 확인해 주세요.")
    async with staged_episode(slug, files) as stage:
        with APPROVAL_LOCK:
            return queue_job(stage, slug, episode, gemini, settings)


@router.post("/{slug}/{ep}/options")
def set_options(slug: str, ep: int, body: dict):
    """이 회차의 단계를 켜거나 끈다. ‘다시 돌리기’ 등 다음 실행부터 적용한다."""
    folder = job_dir(slug, ep)
    if not folder.is_dir():
        raise HTTPException(404, "없는 회차예요.")
    state = load(folder / "web_state.json", {})
    dump(
        folder / "web_state.json",
        {**state, **{k: bool(body[k]) for k in OPTIONS if k in body}},
    )
    return {k: bool(load(folder / "web_state.json", {}).get(k)) for k in OPTIONS}


@router.post("/{slug}/{ep}/rerun")
def rerun(slug: str, ep: int):
    if not (job_dir(slug, ep) / "inputs").is_dir():
        raise HTTPException(404, "입력 파일이 없어요.")
    item = (workspace.owner(), slug, ep)
    with LOCK:
        if RUNNING.get("job") == item:
            return {"ok": True, "running": True}
        if item not in QUEUE:
            state = load(job_dir(slug, ep) / "web_state.json", {})
            dump(job_dir(slug, ep) / "web_state.json", {**state, "status": "queued"})
            QUEUE.append(item)
    return {"ok": True}


@router.get("/{slug}/{ep}")
def job(slug: str, ep: int):
    folder = job_dir(slug, ep)
    if not folder.is_dir():
        raise HTTPException(404, "없는 회차예요.")
    st = load(folder / "web_state.json", {})
    return {
        "show": slug,
        "title": show.get(slug).title,
        "cast": show.get(slug).names,
        "guide": show.get(slug).guide_code,
        "ep": ep,
        **progress(slug, ep),
        "files": st.get("files"),
        "outputs": outputs(slug, ep),
        "timing": load(folder / "timing_report.json"),
        "rules": load(folder / "rules_report.json", {}).get("summary"),
        "stats": load(folder / "review_stats.json"),
        "reviewable": (folder / "final.json").is_file(),
        "review_counts": review_counts(folder),
        "briefing": (load(folder / "briefing.json") or {}).get("briefing"),
        "codex": _codex_state(folder),
        "options": {k: bool(st.get(k)) for k in OPTIONS},
        "option_labels": OPTIONS,
        "fit": _fit_summary(folder),
    }


def _fit_summary(folder):
    r = load(folder / "fit_report.json")
    return r and {
        "long": r["long"],
        "kept": len(r["kept"]),
        "rejected": len(r["rejected"]),
        "slot": len(r["slot_too_short"]),
        "missed": len(r["gave_up"]) + len(r["still_over"]),
    }


def _codex_state(folder):
    exported, imported = load(folder / "codex_export.json"), load(folder / "codex.json")
    if not exported and not imported:
        return None
    current = load(folder / "rows_signature.json")
    return {
        "export": exported,
        "import": {k: v for k, v in (imported or {}).items() if k != "suggestions"}
        or None,
        "stale": bool(imported) and imported.get("rows_signature") != current,
    }


def review_counts(folder):
    """수정 반영 이후의 현재 확인 목록 건수를 구한다. 최초 실행 로그의 건수와 다를 수 있다."""
    if not (folder / "final.json").is_file():
        return None
    corrected = {int(k) for k in load(folder / "corrections.json", {})}
    counts = {1: 0, 2: 0, 3: 0}
    for item in review_apply.items(folder, 3):
        if item["n"] not in corrected:
            counts[item["priority"]] += 1
    return counts


@router.get("/{slug}/{ep}/files/{name}")
def download(slug: str, ep: int, name: str):
    path = job_dir(slug, ep) / "out" / Path(name).name
    if not path.is_file():
        raise HTTPException(404)
    return FileResponse(path, filename=path.name)

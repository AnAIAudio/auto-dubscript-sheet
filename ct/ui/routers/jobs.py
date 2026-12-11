import json
import re

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import RedirectResponse

from ct.core.util import load
from ct.review import review_apply
from ct.services import catalog, database
from ct.shows import show
from ct.ui.job_files import (
    episode_from,
    staged_episode,
)
from ct.ui.job_queue import OPTIONS, queue_job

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


def progress(folder, state):
    log_path = folder / "run.log"
    text = log_path.read_text("utf-8", errors="replace") if log_path.is_file() else ""
    done = re.findall(r"^✓ (\w+)", text, re.MULTILINE)
    status = state.get("status", "none")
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
        "error": (failed[1] if failed else state.get("error")),
        "log": lines[-14:],
        "steps": [{"key": k, "label": label} for k, label in STEPS],
    }


@router.post("")
def create_job(
    files: list[UploadFile] = File(...),
    ep: str = Form(""),
    gemini: bool = Form(False),
    slug: str = Form(show.DEFAULT),
    options: str = Form("{}"),
):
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
    with staged_episode(slug, files) as stage:
        return queue_job(stage, slug, episode, gemini, settings)


@router.post("/{slug}/{ep}/options")
def set_options(slug: str, ep: int, body: dict):
    """이 회차의 단계를 켜거나 끈다. ‘다시 돌리기’ 등 다음 실행부터 적용한다."""
    st = catalog.update_state(
        slug, ep, {k: bool(body[k]) for k in OPTIONS if k in body}
    )
    return {k: bool(st.get(k)) for k in OPTIONS}


@router.post("/{slug}/{ep}/rerun")
def rerun(slug: str, ep: int):
    key = (*catalog.identity(slug), ep)
    with database.connect() as db:
        row = db.execute(
            "SELECT state->>'status' FROM dubnote.episodes WHERE owner=%s AND slug=%s AND ep=%s FOR UPDATE",
            key,
        ).fetchone()
        if not row or row[0] == "waiting":
            raise HTTPException(404, "없는 회차예요.")
        if row[0] == "running":
            return {"ok": True, "running": True}
        if row[0] != "queued":
            db.execute(
                """UPDATE dubnote.episodes SET state=state || '{"status":"queued"}', queued_at=now()
                          WHERE owner=%s AND slug=%s AND ep=%s""",
                key,
            )
    return {"ok": True}


@router.get("/{slug}/{ep}")
def job(slug: str, ep: int):
    record = catalog.get_episode(slug, ep)
    folder = catalog.restore_episode(slug, ep, record)
    st = record["state"]
    return {
        "show": slug,
        "title": show.get(slug).title,
        "cast": show.get(slug).names,
        "guide": show.get(slug).guide_code,
        "ep": ep,
        **progress(folder, st),
        "files": st.get("files"),
        "outputs": sorted(
            p[4:]
            for p in record["files"]
            if p.startswith("out/") and p.endswith(".xlsx")
        ),
        "timing": load(folder / "timing_report.json"),
        "rules": load(folder / "rules_report.json", {}).get("summary"),
        "stats": record["stats"],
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
    return RedirectResponse(
        catalog.signed_asset(slug, ep, "out/" + name), status_code=303
    )

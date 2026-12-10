"""Local web screen for the pipeline:  docker compose up  →  http://127.0.0.1:8790

One flow only: drop files → the engine (ct.pipeline.run) runs in the background → download + review.
The screen never re-implements a pipeline step; it starts ct.pipeline.run and reads its log and outputs.
"""

import io
import json
import re
import shutil
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from ct.core.container_runtime import prepare_data
from ct.core.util import JOBS, ROOT, dump, load
from ct.review import codex_review, learning, review_apply, style_learning
from ct.shows import agent, show
from ct.speakers import samples
from ct.translation import lang

prepare_data()

STATIC = Path(__file__).parent / "static"
VIDEO = {".mp4", ".mov", ".mkv", ".m4v"}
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

app = FastAPI(title="auto-dubscript-sheet")
app.mount("/static", StaticFiles(directory=STATIC), name="static")
QUEUE, RUNNING, LOCK = [], {}, threading.Lock()
# steps that can be switched off per episode (web_state.json key → ct.pipeline.run --no-xxx); on by default
OPTIONS = {"no_tcritic": "번역 비평", "no_fit": "길이 맞춤", "no_emotion": "감정 태그"}


# ---------- helpers ----------


def episode_from(names):
    for name in names:
        for pattern in (
            r"(\d{1,2})\s*회",
            r"EP\s*0*(\d{1,2})",
            r"^0*(\d{1,3})_",
            r"_0*(\d{1,3})_",
            r"_0*(\d{1,3})\.srt$",
        ):
            if match := re.search(pattern, name, re.IGNORECASE):
                return int(match[1])
    return None


def text_language(text):
    text = text.lower()
    spanish = len(
        re.findall(
            r"[áéíóúñ¿¡ãõçâêô]|\b(que|qué|está|vamos|muy|pero|não|você|muito|isso)\b",
            text,
        )
    )
    english = len(re.findall(r"\b(the|you|what|this|is|are|we)\b", text))
    return "es" if spanish > english else "en"


def sheet_language(path):
    """Language of a sheet's text column: an English sheet is the template, a Spanish one is a draft translation."""
    from openpyxl import load_workbook

    try:
        book = load_workbook(path, read_only=True)
        texts = [
            str(r[4] or "")
            for r in book.worksheets[0].iter_rows(
                min_row=2, max_row=400, values_only=True
            )
            if len(r) > 4
        ]
        book.close()
    except Exception:
        return "en"
    return text_language(" ".join(texts))


def sheet_to_srt(sheet, target):
    """Spanish draft sheet → SRT, so the translation step can use its lines as hints (its speakers are not used)."""
    from openpyxl import load_workbook

    book = load_workbook(sheet, read_only=True)
    cues = [
        f"{r[0]}\n{r[2]} --> {r[3]}\n{str(r[4] or '').strip()}\n"
        for r in book.worksheets[0].iter_rows(min_row=2, values_only=True)
        if r and r[0] is not None and r[2] and r[3]
    ]
    book.close()
    Path(target).write_text("\n".join(cues), "utf-8")
    return Path(target)


def srt_language(path):
    text = Path(path).read_bytes()[:20000].decode("utf-8", errors="ignore").lower()
    spanish = len(
        re.findall(
            r"[áéíóúñ¿¡ãõçâêô]|\b(que|qué|está|vamos|muy|pero|não|você|muito|isso)\b",
            text,
        )
    )
    english = len(re.findall(r"\b(the|you|what|this|is|are|we)\b", text))
    return "es" if spanish > english else "en"


def kind_of_name(name):
    ext = Path(name).suffix.lower()
    return (
        "video"
        if ext in VIDEO
        else "template" if ext == ".xlsx" else "srt" if ext == ".srt" else "other"
    )


def _slot(path):
    kind = kind_of_name(path.name)
    if kind == "srt":
        return kind, srt_language(path)
    if kind == "template":
        return kind, sheet_language(path)
    return kind, None


def replace_older(folder, saved):
    """A newly added video/template/SRT replaces the older file in the same slot (SRT: same language)."""
    new_slots = {_slot(p) for p in saved}
    keep = {p.name for p in saved}
    for old in list(Path(folder).iterdir()):
        if old.name not in keep and _slot(old) in new_slots:
            old.unlink()


def _peek(path):
    """A little text of a .docx/.txt to tell a Korean script from other documents."""
    try:
        if path.suffix.lower() == ".docx":
            import zipfile

            return re.sub(
                r"<[^>]+>",
                "",
                zipfile.ZipFile(path)
                .read("word/document.xml")[:20000]
                .decode("utf-8", "ignore"),
            )
        return path.read_text("utf-8", errors="ignore")[:5000]
    except Exception:
        return ""


def classify(folder):
    found = {
        "video": None,
        "template": None,
        "en_srt": None,
        "es_srt": None,
        "es_sheet": None,
        "ko_script": None,
        "unknown": [],
    }
    for path in sorted(Path(folder).iterdir()):
        ext = path.suffix.lower()
        if ext in VIDEO:
            found["video"] = path
        elif ext == ".xlsx":
            found["es_sheet" if sheet_language(path) == "es" else "template"] = path
        elif ext == ".srt":
            found["es_srt" if srt_language(path) == "es" else "en_srt"] = path
        elif ext in (".docx", ".txt") and re.search(
            r"[가-힣]", path.stem + _peek(path)
        ):
            found["ko_script"] = (
                path  # Korean script (대본): Korean text + speaker per line, no times
            )
        else:
            found["unknown"].append(path.name)
    return found


def job_dir(slug, ep):
    """Also makes <slug> the current show for the rest of this request (pipeline code reads show.current())."""
    try:
        show.use(slug)
    except KeyError as error:
        raise HTTPException(404, str(error))
    return show.get(slug).job(ep)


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


def outputs(slug, ep):
    out = job_dir(slug, ep) / "out"
    return sorted(p.name for p in out.glob("*.xlsx")) if out.is_dir() else []


# ---------- runner ----------


def _run(slug, ep):
    job = job_dir(slug, ep)
    state = load(job / "web_state.json")
    files = classify(job / "inputs")
    args = [
        sys.executable,
        "-u",
        "-m",
        "ct.pipeline.run",
        "--show",
        slug,
        "--ep",
        str(ep),
        "--video",
        str(files["video"]),
    ]
    if (
        files["es_sheet"] and not files["es_srt"]
    ):  # a Spanish draft sheet serves as the Spanish hint
        files["es_srt"] = sheet_to_srt(
            files["es_sheet"], job / "es_draft_from_sheet.srt"
        )
    for flag, key in (
        ("--template", "template"),
        ("--en-srt", "en_srt"),
        ("--es-srt", "es_srt"),
        ("--ko-script", "ko_script"),
    ):
        if files[key]:
            args += [flag, str(files[key])]
    if state.get("gemini"):
        args.append("--gemini")
    if state.get("no_briefing") or files.get(
        "ko_script"
    ):  # the script already says who is who and what happens
        args.append("--no-briefing")
    if state.get("no_emotion"):  # per episode: no emotion tags in front of the Spanish
        args.append("--no-emotion")
    for (
        key
    ) in (
        OPTIONS
    ):  # per-episode switches on the episode page (e.g. usage nearly used up)
        if state.get(key):
            args.append("--" + key.replace("_", "-"))
    dump(
        job / "web_state.json",
        {
            **state,
            "status": "running",
            "started": time.time(),
            "files": {
                k: (v.name if isinstance(v, Path) else v) for k, v in files.items()
            },
        },
    )
    import fcntl

    with (job / ".run.lock").open(
        "a"
    ) as probe:  # already running (e.g. a run left from a restart): leave it alone,
        try:  # do not wipe its log or mark it failed
            fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(probe, fcntl.LOCK_UN)
        except BlockingIOError:
            dump(
                job / "web_state.json",
                {**load(job / "web_state.json", {}), "status": "running"},
            )
            return
    with (job / "run.log").open("w", encoding="utf-8") as log:
        code = subprocess.run(
            args, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT
        ).returncode
    state = load(job / "web_state.json")
    dump(
        job / "web_state.json",
        {
            **state,
            "status": "done" if code == 0 else "failed",
            "exit": code,
            "finished": time.time(),
        },
    )


def _worker():
    while True:
        with LOCK:
            item = QUEUE.pop(0) if QUEUE else None
        if item is None:
            time.sleep(1)
            continue
        slug, ep = item
        RUNNING["job"] = item
        try:
            _run(slug, ep)
        except Exception as error:  # keep the queue alive; show the reason on screen
            state = load(job_dir(slug, ep) / "web_state.json", {})
            dump(
                job_dir(slug, ep) / "web_state.json",
                {**state, "status": "failed", "error": str(error)},
            )
        RUNNING.pop("job", None)


def _resume_jobs():
    """Episodes queued or running when the server stopped go back in the queue (finished steps are cached)."""
    for state in sorted(JOBS.glob("*/EP*/web_state.json")):
        if load(state, {}).get("status") in ("queued", "running"):
            QUEUE.append((state.parent.parent.name, int(state.parent.name[2:])))


_resume_jobs()
threading.Thread(target=_worker, daemon=True).start()


# ---------- API ----------


@app.get("/healthz")
def health():
    return {"status": "ok"}


@app.get("/", response_class=HTMLResponse)
def index():
    # file times as version: after an update the browser loads the new script, never a cached old one
    version = int(
        max((STATIC / name).stat().st_mtime for name in ("app.js", "style.css"))
    )
    return (
        (STATIC / "index.html")
        .read_text("utf-8")
        .replace('.js"', f'.js?v={version}"')
        .replace('.css"', f'.css?v={version}"')
    )


_status_cache = {}


@app.get("/api/design")
def design():
    """설계 노트 화면: ct/ui/design_notes.json + the values the code uses right now (so the page never goes stale)."""
    from ct.media import audio, sound_cues
    from ct.translation import emotion, fit

    notes = json.loads((Path(__file__).parent / "design_notes.json").read_text("utf-8"))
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


@app.get("/api/status")
def status():
    now = time.time()
    if now - _status_cache.get("t", 0) > 300:
        from ct.services.setup import service_status

        _status_cache.update(t=now, services=service_status())
    shows, jobs = [], []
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
                    "queued": (slug, ep) in QUEUE,
                    "stats": load(folder / "review_stats.json"),
                }
            )
    agents = []  # every show card the agent made or is making (left menu)
    for path in sorted(show.SHOWS.glob("*/agent/status.json")):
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
        "services": _status_cache["services"],
        "shows": shows,
        "langs": lang.choices(),
        "pending_shows": agent.pending(),
        "jobs": jobs,
        "running": RUNNING.get("job"),
        "queue": QUEUE,
        "agents": agents,
    }


async def _store(files, folder):
    folder.mkdir(parents=True, exist_ok=True)
    saved = []
    for upload in files:
        if not upload.filename:
            continue
        name = Path(upload.filename).name
        with (folder / name).open("wb") as dest:
            while chunk := await upload.read(8 * 1024 * 1024):
                dest.write(chunk)
        saved.append(folder / name)
    return saved


def _queue(slug, episode, gemini=False, options=None):
    """Inputs are in jobs/<slug>/EPxx/inputs: check them and put the episode in the queue."""
    found = classify(job_dir(slug, episode) / "inputs")
    if not found["video"]:
        raise HTTPException(400, "영상 파일(mp4 등)이 필요해요.")
    files = {k: (v.name if isinstance(v, Path) else v) for k, v in found.items()}
    dump(
        job_dir(slug, episode) / "web_state.json",
        {
            "status": "queued",
            "gemini": gemini,
            "files": files,
            **{k: bool((options or {}).get(k)) for k in OPTIONS},
        },
    )
    with LOCK:
        if (slug, episode) not in QUEUE and RUNNING.get("job") != (slug, episode):
            QUEUE.append((slug, episode))
    return {
        "show": slug,
        "ep": episode,
        "files": files,
        "warning": (
            None
            if found["template"]
            else "템플릿이 없어요: 번호·시간을 음성으로 만들어 검토용 파일만 나와요."
        ),
    }


@app.post("/api/jobs")
async def create_job(
    files: list[UploadFile] = File(...),
    ep: str = Form(""),
    gemini: bool = Form(False),
    slug: str = Form(show.DEFAULT),
    options: str = Form("{}"),
):
    if not (show.SHOWS / slug / "profile.json").is_file():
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
    folder = job_dir(slug, episode) / "inputs"
    saved = await _store(files, folder)
    replace_older(folder, saved)
    return _queue(slug, episode, gemini, json.loads(options or "{}"))


@app.post("/api/jobs/{slug}/{ep}/options")
def set_options(slug: str, ep: int, body: dict):
    """Switch steps off/on for this episode; used from the next run (다시 돌리기)."""
    folder = job_dir(slug, ep)
    if not folder.is_dir():
        raise HTTPException(404, "없는 회차예요.")
    state = load(folder / "web_state.json", {})
    dump(
        folder / "web_state.json",
        {**state, **{k: bool(body[k]) for k in OPTIONS if k in body}},
    )
    return {k: bool(load(folder / "web_state.json", {}).get(k)) for k in OPTIONS}


@app.post("/api/jobs/{slug}/{ep}/rerun")
def rerun(slug: str, ep: int):
    if not (job_dir(slug, ep) / "inputs").is_dir():
        raise HTTPException(404, "입력 파일이 없어요.")
    with LOCK:
        if RUNNING.get("job") == (
            slug,
            ep,
        ):  # pressed again while it runs: leave the running state alone
            return {"ok": True, "running": True}
        if (slug, ep) not in QUEUE:
            QUEUE.append((slug, ep))
    state = load(job_dir(slug, ep) / "web_state.json", {})
    dump(job_dir(slug, ep) / "web_state.json", {**state, "status": "queued"})
    return {"ok": True}


@app.get("/api/jobs/{slug}/{ep}")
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
    """Current check-list size (after any apply), not the numbers in the first run's log."""
    if not (folder / "final.json").is_file():
        return None
    corrected = {int(k) for k in load(folder / "corrections.json", {})}
    counts = {1: 0, 2: 0, 3: 0}
    for item in review_apply.items(folder, 3):
        if item["n"] not in corrected:
            counts[item["priority"]] += 1
    return counts


@app.get("/api/jobs/{slug}/{ep}/files/{name}")
def download(slug: str, ep: int, name: str):
    path = job_dir(slug, ep) / "out" / Path(name).name
    if not path.is_file():
        raise HTTPException(404)
    return FileResponse(path, filename=path.name)


@app.get("/api/jobs/{slug}/{ep}/review")
def review(slug: str, ep: int, priority: int = 1):
    if not (job_dir(slug, ep) / "final.json").is_file():
        raise HTTPException(404, "아직 결과가 없어요.")
    return {"items": review_apply.items(job_dir(slug, ep), priority)}


@app.get("/api/jobs/{slug}/{ep}/samples")
def sample_offers(slug: str, ep: int):
    if not (job_dir(slug, ep) / "final.json").is_file():
        raise HTTPException(404, "아직 결과가 없어요.")
    return {"items": samples.items(job_dir(slug, ep))}


@app.post("/api/jobs/{slug}/{ep}/samples/skip/{n}")
def sample_skip(slug: str, ep: int, n: int):
    samples.skip(job_dir(slug, ep), n)
    return {"ok": True}


@app.get("/api/jobs/{slug}/{ep}/clip/{n}.wav")
def clip(slug: str, ep: int, n: int):
    return FileResponse(review_apply.clip(job_dir(slug, ep), n), media_type="audio/wav")


class Correction(BaseModel):
    n: int
    speaker: str | None = None
    es: str | None = None
    action: str = "change"
    sample: bool = False


@app.post("/api/jobs/{slug}/{ep}/corrections")
def correction(slug: str, ep: int, body: Correction):
    return review_apply.save_correction(
        job_dir(slug, ep), body.n, body.speaker, body.es, body.action, body.sample
    )


@app.post("/api/jobs/{slug}/{ep}/apply")
def apply(slug: str, ep: int):
    return review_apply.apply(job_dir(slug, ep), ep)


@app.post("/api/jobs/{slug}/{ep}/codex/export")
def codex_export(slug: str, ep: int):
    try:
        folder = codex_review.export(job_dir(slug, ep), ep)
    except ValueError as error:
        raise HTTPException(400, str(error))
    return {
        "folder": str(folder),
        "files": sorted(p.name for p in folder.iterdir() if not p.name.startswith(".")),
    }


@app.get("/api/jobs/{slug}/{ep}/codex/archive")
def codex_archive(slug: str, ep: int):
    job_dir(slug, ep)
    folder = codex_review.export_folder(slug, ep)
    if not folder.is_dir():
        raise HTTPException(404, "검수 파일을 먼저 생성하세요.")
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(folder.iterdir()):
            if path.is_file() and not path.name.startswith("."):
                archive.write(path, path.name)
    return Response(
        output.getvalue(),
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="review_EP{ep:02d}.zip"'
        },
    )


@app.post("/api/jobs/{slug}/{ep}/codex/import")
async def codex_import(slug: str, ep: int, file: UploadFile = File(...)):
    folder = job_dir(slug, ep) / "codex_inputs"
    folder.mkdir(exist_ok=True)
    name = Path(file.filename or "검수결과.xlsx").name
    if Path(name).suffix.lower() not in (".xlsx", ".csv"):
        raise HTTPException(400, "검수결과.xlsx 또는 .csv 파일을 넣어 주세요.")
    target = folder / f"{time.strftime('%Y%m%d-%H%M%S')}_{name}"
    target.write_bytes(await file.read())
    try:
        return codex_review.import_results(job_dir(slug, ep), target)
    except (ValueError, KeyError) as error:
        raise HTTPException(400, str(error))


@app.get("/api/jobs/{slug}/{ep}/learning")
def learning_state(slug: str, ep: int):
    return {
        "report": load(job_dir(slug, ep) / "learning_report.json"),
        "style": load(job_dir(slug, ep) / "style_suggestions.json"),
        "calibration": load(show.voices() / "calibration.json"),
    }


@app.post("/api/jobs/{slug}/{ep}/learning/force")
def learning_force(slug: str, ep: int):
    """The test said 'worse', but the reviewer stands by the samples: save them anyway (remembered for re-applies)."""
    dump(
        job_dir(slug, ep) / "learning_force.json",
        {"force": True, "at": time.strftime("%Y-%m-%d %H:%M")},
    )
    return learning.run(job_dir(slug, ep), force=True)


@app.post("/api/jobs/{slug}/{ep}/style/{suggestion_id}")
def style_apply(slug: str, ep: int, suggestion_id: str):
    try:
        return style_learning.apply_suggestion(job_dir(slug, ep), suggestion_id)
    except ValueError as error:
        raise HTTPException(400, str(error))


# ---------- new show (agent) ----------


def _draft_in_background(slug):
    _, _, folder = agent.folders(slug)
    status = load(folder / "status.json", {})
    dump(
        folder / "status.json",
        {**status, "status": "drafting", "error": None, "started": time.time()},
    )

    def work():
        try:
            agent.draft(
                slug,
                status.get("title", slug),
                status.get("kind", ""),
                log=lambda m: None,
            )
            dump(
                folder / "status.json",
                {**status, "status": "ready", "error": None, "finished": time.time()},
            )
        except Exception as error:
            text = str(error)
            limit = re.search(r"hit your .*?limit.*?resets ([^)\n]*\))", text)
            if limit:
                text = f"Claude 사용 한도에 걸렸어요. {limit[1]}에 풀려요. 그 뒤 '다시 시도'를 누르면 이어서 해요 (끝난 단계는 건너뜀)."
            dump(
                folder / "status.json",
                {
                    **load(folder / "status.json", {}),
                    "status": "failed",
                    "error": text[:500],
                },
            )

    threading.Thread(target=work, daemon=True).start()


async def _save_materials(slug, links, notes, files):
    _, materials, _ = agent.folders(slug)
    materials.mkdir(parents=True, exist_ok=True)
    if links.strip():
        with (materials / "links.txt").open("a", encoding="utf-8") as f:
            f.write("\n" + links.strip() + "\n")
    if notes.strip():
        with (materials / "notes.txt").open("a", encoding="utf-8") as f:
            f.write("\n\n" + notes.strip() + "\n")
    for upload in files or []:
        if not upload.filename:
            continue
        with (materials / Path(upload.filename).name).open("wb") as dest:
            while chunk := await upload.read(8 * 1024 * 1024):
                dest.write(chunk)


@app.post("/api/shows")
async def create_show(
    title: str = Form(...),
    kind: str = Form(""),
    slug: str = Form(""),
    links: str = Form(""),
    notes: str = Form(""),
    files: list[UploadFile] = File(default=[]),
    lang_code: str = Form("es-MX"),
):
    slug = agent.slug_for(slug or title)
    if (show.SHOWS / slug / "profile.json").is_file():
        raise HTTPException(
            400, f"'{slug}' 작품이 이미 있어요. 다른 영문 이름을 써 주세요."
        )
    await _save_materials(slug, links, notes, files)
    _, _, folder = agent.folders(slug)
    dump(
        folder / "status.json",
        {
            "title": title.strip(),
            "kind": kind,
            "lang": lang.code(lang_code),
            "created": time.time(),
        },
    )
    _draft_in_background(slug)
    return {"slug": slug}


@app.post("/api/shows/{slug}/materials")
async def add_materials(
    slug: str,
    links: str = Form(""),
    notes: str = Form(""),
    files: list[UploadFile] = File(default=[]),
):
    if not agent.folders(slug)[2].is_dir():
        raise HTTPException(404, "없는 작품이에요.")
    await _save_materials(slug, links, notes, files)
    _draft_in_background(slug)
    return {"ok": True}


@app.get("/api/shows/{slug}")
def show_state(slug: str):
    if not (show.SHOWS / slug).is_dir():
        raise HTTPException(404, "없는 작품이에요.")
    st = agent.state(slug)
    profile = load(show.SHOWS / slug / "profile.json", {})
    st["lang"] = lang.code(profile.get("lang") or st.get("lang") or lang.DEFAULT)
    st["lang_label"] = lang.info(st["lang"])["label"]
    st["lang_ko"] = lang.ko(st["lang"])
    st["waiting_episode"] = load(
        agent.folders(slug)[2] / "waiting_episode" / "episode.json"
    )
    if st.get("draft") and st.get("approved"):
        st["draft"]["draft"] = _live_card(slug, st["draft"]["draft"])
    if st.get("draft"):
        st["problems"] = agent.check_draft(st["draft"]["draft"])
    elif (
        profile
    ):  # a show made before the agent: shown read-only (approving would rebuild its card)
        st["title"] = profile.get("title", slug)
        st["profile_view"] = {
            "program": profile.get("program", ""),
            "relations": profile.get("relations", ""),
            "non_cast": profile.get("non_cast", ""),
            "guide_code": show.get(slug).guide_code,
            "cast": [
                {
                    "code": c["code"],
                    "name_ko": c.get("name_ko", ""),
                    "es": c.get("es", ""),
                    "aliases": c.get("aliases", []),
                    "description_ko": c.get("description", ""),
                    "main": c.get("main", True),
                }
                for c in profile.get("cast", [])
            ],
        }
    return st


def _live_card(slug, draft):
    """An approved show is shown as it is NOW (profile.json + style.md, edits after approval included),
    with the agent's sources and confidence kept for each person."""
    profile = load(show.SHOWS / slug / "profile.json", {})
    by_name = {c.get("name_ko"): c for c in draft.get("cast", [])}
    cast = []
    for c in profile.get("cast", []):
        origin = by_name.get(c.get("name_ko"), {})
        cast.append(
            {
                "code": c["code"],
                "name_ko": c.get("name_ko", ""),
                "aliases": c.get("aliases", []),
                "es": c.get("es", ""),
                "description_ko": c.get("description")
                or origin.get("description_ko", ""),
                "main": c.get("main", True),
                "sources": origin.get("sources", []),
                "confidence": origin.get("confidence", "alta"),
            }
        )
    style = show.SHOWS / slug / "style.md"
    return {
        **draft,
        "cast": cast,
        "program_es": profile.get("program", draft.get("program_es", "")),
        "relations_es": profile.get("relations", draft.get("relations_es", "")),
        "non_cast_es": profile.get("non_cast", draft.get("non_cast_es", "")),
        "guide_code": profile.get("guide_code", draft.get("guide_code", "")),
        "style_md": (
            style.read_text("utf-8") if style.is_file() else draft.get("style_md", "")
        ),
    }


@app.post("/api/shows/{slug}/episode")
async def show_episode(
    slug: str, files: list[UploadFile] = File(...), ep: str = Form("")
):
    """First episode for a show being prepared: kept aside until the card is approved, then it starts by itself."""
    if not agent.folders(slug)[2].is_dir():
        raise HTTPException(404, "없는 작품이에요.")
    names = [f.filename or "" for f in files]
    episode = int(ep) if ep.strip().isdigit() else episode_from(names) or 1
    if (
        show.SHOWS / slug / "profile.json"
    ).is_file():  # already approved: same as the home screen
        folder = job_dir(slug, episode) / "inputs"
        replace_older(folder, await _store(files, folder))
        return {**_queue(slug, episode), "waiting": False}
    folder = agent.folders(slug)[2] / "waiting_episode"
    if folder.is_dir():
        shutil.rmtree(folder)
    await _store(files, folder / "inputs")
    if not classify(folder / "inputs")["video"]:
        shutil.rmtree(folder)
        raise HTTPException(400, "영상 파일(mp4 등)이 필요해요.")
    dump(
        folder / "episode.json",
        {"ep": episode, "files": sorted(p.name for p in (folder / "inputs").iterdir())},
    )
    return {"ep": episode, "waiting": True}


@app.post("/api/shows/{slug}/approve")
def approve_show(slug: str, body: dict):
    try:
        profile = agent.approve(slug, body)
    except ValueError as error:
        raise HTTPException(400, str(error))
    started = None
    waiting = agent.folders(slug)[2] / "waiting_episode"
    if (
        waiting / "episode.json"
    ).is_file():  # the episode put in before approval starts now
        episode = load(waiting / "episode.json")["ep"]
        target = job_dir(slug, episode) / "inputs"
        target.mkdir(parents=True, exist_ok=True)
        for path in (waiting / "inputs").iterdir():
            shutil.move(str(path), target / path.name)
        shutil.rmtree(waiting)
        started = _queue(slug, episode)
    return {"ok": True, "profile": profile, "started": started}


def _resume_drafts():
    """A drafting run cut off by a server restart continues on the next start (finished steps are cached)."""
    for status in show.SHOWS.glob("*/agent/status.json"):
        if load(status, {}).get("status") == "drafting":
            _draft_in_background(status.parent.parent.name)


_resume_drafts()

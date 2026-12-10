"""파이프라인용 로컬 웹 화면. docker compose up으로 시작하고 http://127.0.0.1:8790에서 접속한다.

파일을 올리면 ct.pipeline.run이 백그라운드에서 처리하고 화면에서 결과를 내려받아 검토한다. 웹 화면은 파이프라인 단계를 다시 구현하지 않고
실행 로그와 결과물을 읽는다.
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
# 회차별로 끌 수 있는 단계. web_state.json의 키를 ct.pipeline.run의 --no-xxx 옵션으로 전달하며 기본값은 켜짐이다.
OPTIONS = {"no_tcritic": "번역 비평", "no_fit": "길이 맞춤", "no_emotion": "감정 태그"}


# ---------- 공통 함수 ----------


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
    """시트의 대사 열에서 언어를 구분한다. 영어 시트는 템플릿, 스페인어 시트는 번역 초안이다."""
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
    """스페인어 초안 시트를 SRT로 변환해 대사를 번역 참고 자료로 쓴다. 초안의 화자는 사용하지 않는다."""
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
    """새로 추가한 영상·템플릿·SRT로 같은 종류의 기존 파일을 교체한다. SRT는 언어가 같아야 한다."""
    new_slots = {_slot(p) for p in saved}
    keep = {p.name for p in saved}
    for old in list(Path(folder).iterdir()):
        if old.name not in keep and _slot(old) in new_slots:
            old.unlink()


def _peek(path):
    """.docx나 .txt 앞부분을 읽어 한국어 대본과 다른 문서를 구별한다."""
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
                path  # 한국어 대본에는 행마다 화자와 대사가 있고 시간 정보는 없다.
            )
        else:
            found["unknown"].append(path.name)
    return found


def job_dir(slug, ep):
    """이 요청의 나머지 처리에서 <slug>를 현재 작품으로 사용한다. 파이프라인은 show.current()로 읽는다."""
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


# ---------- 회차 실행 ----------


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
    ):  # 스페인어 초안 시트를 스페인어 참고 대사로 사용한다.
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
    ):  # 대본에 등장인물과 사건이 이미 적혀 있다.
        args.append("--no-briefing")
    if state.get("no_emotion"):  # 이 회차의 스페인어 대사 앞에 감정 태그를 붙이지 않는다.
        args.append("--no-emotion")
    for (
        key
    ) in (
        OPTIONS
    ):  # 회차 화면에서 선택한 단계별 옵션(예: 잔여 사용량이 적을 때)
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
    ) as probe:  # 서버 재시작 전에 시작한 회차 등이 이미 실행 중이면 그대로 둔다.
        try:  # 진행 중인 로그를 지우거나 실패로 표시하지 않는다.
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
        except Exception as error:  # 대기열을 계속 처리하고 실패 사유는 화면에 표시한다.
            state = load(job_dir(slug, ep) / "web_state.json", {})
            dump(
                job_dir(slug, ep) / "web_state.json",
                {**state, "status": "failed", "error": str(error)},
            )
        RUNNING.pop("job", None)


def _resume_jobs():
    """서버 중단 당시 대기 또는 실행 중이던 회차를 다시 대기열에 넣는다. 완료된 단계는 캐시를 사용한다."""
    for state in sorted(JOBS.glob("*/EP*/web_state.json")):
        if load(state, {}).get("status") in ("queued", "running"):
            QUEUE.append((state.parent.parent.name, int(state.parent.name[2:])))


_resume_jobs()
threading.Thread(target=_worker, daemon=True).start()


# ---------- 웹 API ----------


@app.get("/healthz")
def health():
    return {"status": "ok"}


@app.get("/", response_class=HTMLResponse)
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


_status_cache = {}


@app.get("/api/design")
def design():
    """ct/ui/design_notes.json과 현재 코드의 설정값을 합쳐 설계 노트 화면에 표시한다."""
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
    agents = []  # 에이전트가 만들었거나 작성 중인 모든 작품 카드(왼쪽 메뉴)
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
    """jobs/<slug>/EPxx/inputs에 있는 입력을 확인하고 회차를 대기열에 넣는다."""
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


@app.post("/api/jobs/{slug}/{ep}/rerun")
def rerun(slug: str, ep: int):
    if not (job_dir(slug, ep) / "inputs").is_dir():
        raise HTTPException(404, "입력 파일이 없어요.")
    with LOCK:
        if RUNNING.get("job") == (
            slug,
            ep,
        ):  # 실행 중 다시 눌러도 현재 실행 상태를 유지한다.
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
    """수정 반영 이후의 현재 확인 목록 건수를 구한다. 최초 실행 로그의 건수와 다를 수 있다."""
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
    """평가 점수가 떨어져도 검토자가 견본을 확신하면 저장한다. 다시 반영할 때도 이 선택을 유지한다."""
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


# ---------- 새 작품 등록 에이전트 ----------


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
    ):  # 에이전트 도입 전에 만든 작품은 읽기 전용으로 표시한다. 승인 시 카드를 다시 작성하기 때문이다.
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
    """승인된 작품은 현재 profile.json과 style.md의 값으로 표시해 승인 이후 편집도 반영한다.
    출연자마다 에이전트가 기록한 출처와 신뢰도는 유지한다.
    """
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
    """준비 중인 작품의 첫 회차를 보관했다가 카드가 승인되면 자동으로 시작한다."""
    if not agent.folders(slug)[2].is_dir():
        raise HTTPException(404, "없는 작품이에요.")
    names = [f.filename or "" for f in files]
    episode = int(ep) if ep.strip().isdigit() else episode_from(names) or 1
    if (
        show.SHOWS / slug / "profile.json"
    ).is_file():  # 이미 승인된 작품은 홈 화면과 같은 방식으로 처리한다.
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
    ).is_file():  # 승인 전에 등록해 둔 회차를 시작한다.
        episode = load(waiting / "episode.json")["ep"]
        target = job_dir(slug, episode) / "inputs"
        target.mkdir(parents=True, exist_ok=True)
        for path in (waiting / "inputs").iterdir():
            shutil.move(str(path), target / path.name)
        shutil.rmtree(waiting)
        started = _queue(slug, episode)
    return {"ok": True, "profile": profile, "started": started}


def _resume_drafts():
    """서버 재시작으로 중단된 카드 초안 작성을 이어서 실행한다. 완료된 단계는 캐시를 사용한다."""
    for status in show.SHOWS.glob("*/agent/status.json"):
        if load(status, {}).get("status") == "drafting":
            _draft_in_background(status.parent.parent.name)


_resume_drafts()

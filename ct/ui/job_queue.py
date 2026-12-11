import subprocess
import sys
import threading
import time
from pathlib import Path

from fastapi import HTTPException

from ct.core.util import JOBS, ROOT, dump, load
from ct.ui.job_files import classify, job_dir, sheet_to_srt

QUEUE, RUNNING, LOCK = [], {}, threading.Lock()
# 회차별로 끌 수 있는 단계. web_state.json의 키를 ct.pipeline.run의 --no-xxx 옵션으로 전달하며 기본값은 켜짐이다.
OPTIONS = {"no_tcritic": "번역 비평", "no_fit": "길이 맞춤", "no_emotion": "감정 태그"}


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
    if state.get(
        "no_emotion"
    ):  # 이 회차의 스페인어 대사 앞에 감정 태그를 붙이지 않는다.
        args.append("--no-emotion")
    for key in OPTIONS:  # 회차 화면에서 선택한 단계별 옵션(예: 잔여 사용량이 적을 때)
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
        except (
            Exception
        ) as error:  # 대기열을 계속 처리하고 실패 사유는 화면에 표시한다.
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


def start_worker():
    _resume_jobs()
    threading.Thread(target=_worker, daemon=True).start()


def queue_job(slug, episode, gemini=False, options=None):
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

import logging
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from fastapi import HTTPException

from ct.core import workspace
from ct.core.util import ROOT
from ct.services import catalog, database
from ct.ui.job_files import classify, job_dir, publish_episode, sheet_to_srt

# 회차별로 끌 수 있는 단계. web_state.json의 키를 ct.pipeline.run의 --no-xxx 옵션으로 전달하며 기본값은 켜짐이다.
OPTIONS = {"no_tcritic": "번역 비평", "no_fit": "길이 맞춤", "no_emotion": "감정 태그"}


def _run(slug, ep):
    job = job_dir(slug, ep)
    state = catalog.get_episode(slug, ep)["state"]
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
    catalog.update_state(
        slug,
        ep,
        {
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
        # 이전 서버가 시작한 자식 프로세스가 끝나면 캐시를 이어서 실행한다.
        fcntl.flock(probe, fcntl.LOCK_EX)
        fcntl.flock(probe, fcntl.LOCK_UN)
    with (job / "run.log").open("w", encoding="utf-8") as log:
        env = os.environ.copy()
        if workspace.owner():
            env[workspace.OWNER_ENV] = workspace.owner()
        code = subprocess.run(
            args, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT
        ).returncode

    with catalog.edit_episode(slug, ep):
        pass
    with catalog.edit_show(slug):
        pass
    catalog.update_state(
        slug,
        ep,
        {
            "status": "done" if code == 0 else "failed",
            "exit": code,
            "finished": time.time(),
        },
    )


def _worker(stop):
    while not stop.is_set():
        try:
            with database.connect() as db:
                db.autocommit = True
                if db.execute("SELECT pg_try_advisory_lock(49738127)").fetchone()[0]:
                    while not stop.is_set():
                        row = db.execute(
                            """SELECT owner::text,slug,ep FROM dubnote.episodes
                            WHERE state->>'status' IN ('queued','running') ORDER BY
                            (state->>'status'='running') DESC, queued_at LIMIT 1"""
                        ).fetchone()
                        if row is None:
                            stop.wait(2)
                            continue
                        owner, slug, ep = row
                        with workspace.for_owner(owner):
                            try:
                                _run(slug, ep)
                            except Exception as error:
                                catalog.update_state(
                                    slug, ep, {"status": "failed", "error": str(error)}
                                )
        except Exception:
            logging.getLogger(__name__).warning("작업 DB 연결을 다시 시도합니다.")
        stop.wait(2)


def start_worker():
    stop = threading.Event()
    threading.Thread(target=_worker, args=(stop,), daemon=True).start()
    return stop


def queue_job(stage, slug, episode, gemini=False, options=None, allow_waiting=False):
    found = classify(stage / "inputs")
    files = {k: (v.name if isinstance(v, Path) else v) for k, v in found.items()}
    with database.connect() as db:
        row = db.execute(
            "SELECT profile FROM dubnote.shows WHERE owner=%s AND slug=%s FOR UPDATE",
            catalog.identity(slug),
        ).fetchone()
        if row is None:
            raise HTTPException(404, "없는 작품이에요.")
        waiting = not row[0]
        if waiting and not allow_waiting:
            raise HTTPException(400, "작품 카드를 먼저 승인해 주세요.")
        state = {
            "status": "waiting" if waiting else "queued",
            "gemini": gemini,
            "files": files,
            **{k: bool((options or {}).get(k)) for k in OPTIONS},
        }
        target = catalog.episode_folder(slug, episode)
        if target.exists():
            raise HTTPException(409, "이미 등록한 회차예요. 기존 파일을 보존했어요.")
        catalog.register_episode(stage, slug, episode, state, db=db)
    # DB와 S3에 저장을 마쳤으므로 워커가 이미 로컬 작업 사본을 복구했을 수 있다.
    if not target.exists():
        try:
            publish_episode(stage, target)
        except (HTTPException, OSError):
            pass
    return {
        "show": slug,
        "ep": episode,
        "files": files,
        "waiting": waiting,
        "warning": None if found["template"] else "템플릿이 없어 검토용 파일만 나와요.",
    }

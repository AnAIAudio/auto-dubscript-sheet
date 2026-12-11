"""파이프라인용 로컬 웹 화면. docker compose up으로 시작하고 http://127.0.0.1:8790에서 접속한다.

파일을 올리면 ct.pipeline.run이 백그라운드에서 처리하고 화면에서 결과를 내려받아 검토한다. 웹 화면은 파이프라인 단계를 다시 구현하지 않고
실행 로그와 결과물을 읽는다.
"""

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from ct.core.container_runtime import prepare_data
from ct.ui.job_queue import start_worker
from ct.ui.routers import codex, jobs, learning, review, shows, system

prepare_data()

app = FastAPI(title="auto-dubscript-sheet")
app.mount("/static", StaticFiles(directory=system.STATIC), name="static")
app.include_router(system.router)
app.include_router(jobs.router)
app.include_router(review.router)
app.include_router(codex.router)
app.include_router(learning.router)
app.include_router(shows.router)

start_worker()
shows.resume_drafts()

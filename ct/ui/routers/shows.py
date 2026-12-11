import re
import shutil
import threading
import time
from contextvars import copy_context

from fastapi import APIRouter, File, Form, HTTPException, UploadFile

from ct.core import workspace
from ct.core.util import dump, load
from ct.shows import agent, show
from ct.translation import lang
from ct.ui.job_files import (
    episode_from,
    publish_episode,
    staged_episode,
    store_uploads,
)
from ct.ui.job_queue import APPROVAL_LOCK, queue_job

router = APIRouter(prefix="/api/shows")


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

    threading.Thread(target=copy_context().run, args=(work,), daemon=True).start()


async def _save_materials(slug, links, notes, files):
    _, materials, _ = agent.folders(slug)
    materials.mkdir(parents=True, exist_ok=True)
    if links.strip():
        with (materials / "links.txt").open("a", encoding="utf-8") as f:
            f.write("\n" + links.strip() + "\n")
    if notes.strip():
        with (materials / "notes.txt").open("a", encoding="utf-8") as f:
            f.write("\n\n" + notes.strip() + "\n")
    await store_uploads(files or [], materials)


@router.post("")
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
    base, _, folder = agent.folders(slug)
    try:
        base.mkdir(parents=True)
    except FileExistsError:
        raise HTTPException(
            409, f"'{slug}' 작품이 이미 있어요. 다른 영문 이름을 써 주세요."
        )
    try:
        await _save_materials(slug, links, notes, files)
    except BaseException:
        shutil.rmtree(base)
        raise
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


@router.post("/{slug}/materials")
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


@router.get("/{slug}")
def show_state(slug: str):
    base, _, _ = agent.folders(slug)
    if not base.is_dir():
        raise HTTPException(404, "없는 작품이에요.")
    st = agent.state(slug)
    profile = load(base / "profile.json", {})
    st["lang"] = lang.code(profile.get("lang") or st.get("lang") or lang.DEFAULT)
    st["lang_label"] = lang.info(st["lang"])["label"]
    st["lang_ko"] = lang.ko(st["lang"])
    st["waiting_episode"] = load(
        workspace.show_dir(show.JOBS, slug) / ".waiting" / "episode.json"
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
    base, _, _ = agent.folders(slug)
    profile = load(base / "profile.json", {})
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
    style = base / "style.md"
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


@router.post("/{slug}/episode")
async def show_episode(
    slug: str, files: list[UploadFile] = File(...), ep: str = Form("")
):
    """준비 중인 작품의 첫 회차를 보관했다가 카드가 승인되면 자동으로 시작한다."""
    if not agent.folders(slug)[2].is_dir():
        raise HTTPException(404, "없는 작품이에요.")
    names = [f.filename or "" for f in files]
    episode = int(ep) if ep.strip().isdigit() else episode_from(names) or 1
    async with staged_episode(slug, files) as stage:
        with APPROVAL_LOCK:
            if (agent.folders(slug)[0] / "profile.json").is_file():
                return {**queue_job(stage, slug, episode), "waiting": False}
            dump(
                stage / "episode.json",
                {
                    "ep": episode,
                    "files": sorted(p.name for p in (stage / "inputs").iterdir()),
                },
            )
            publish_episode(stage, workspace.show_dir(show.JOBS, slug) / ".waiting")
    return {"ep": episode, "waiting": True}


@router.post("/{slug}/approve")
def approve_show(slug: str, body: dict):
    if not agent.folders(slug)[0].is_dir():
        raise HTTPException(404, "없는 작품이에요.")
    with APPROVAL_LOCK:
        try:
            profile = agent.approve(slug, body)
        except ValueError as error:
            raise HTTPException(400, str(error))
        started = None
        waiting = workspace.show_dir(show.JOBS, slug) / ".waiting"
        if (waiting / "episode.json").is_file():
            episode = load(waiting / "episode.json")["ep"]
            started = queue_job(waiting, slug, episode)
    return {"ok": True, "profile": profile, "started": started}


def resume_drafts():
    """서버 재시작으로 중단된 카드 초안 작성을 이어서 실행한다. 완료된 단계는 캐시를 사용한다."""
    for status in show.SHOWS.glob("*/*/agent/status.json"):
        owner, slug, _, _ = status.relative_to(show.SHOWS).parts
        if workspace.is_owner(owner) and load(status, {}).get("status") == "drafting":
            with workspace.for_owner(owner):
                _draft_in_background(slug)

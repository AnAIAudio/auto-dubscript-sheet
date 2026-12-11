from fastapi import APIRouter, HTTPException
from fastapi.responses import RedirectResponse
from pydantic import BaseModel

from ct.review import review_apply
from ct.services import catalog
from ct.speakers import samples
from ct.ui.job_files import job_dir

router = APIRouter(prefix="/api/jobs/{slug}/{ep}")


@router.get("/review")
def review(slug: str, ep: int, priority: int = 1):
    if not (job_dir(slug, ep) / "final.json").is_file():
        raise HTTPException(404, "아직 결과가 없어요.")
    return {"items": review_apply.items(job_dir(slug, ep), priority)}


@router.get("/samples")
def sample_offers(slug: str, ep: int):
    if not (job_dir(slug, ep) / "final.json").is_file():
        raise HTTPException(404, "아직 결과가 없어요.")
    return {"items": samples.items(job_dir(slug, ep))}


@router.post("/samples/skip/{n}")
def sample_skip(slug: str, ep: int, n: int):
    with catalog.edit_episode(slug, ep, "skip_sample", {"n": n}) as folder:
        samples.skip(folder, n)
    return {"ok": True}


@router.get("/clip/{n}.wav")
def clip(slug: str, ep: int, n: int):
    name = f"clips/{n:04d}.wav"
    if name not in catalog.get_episode(slug, ep)["files"]:
        with catalog.edit_episode(slug, ep) as folder:
            review_apply.clip(folder, n)
    return RedirectResponse(
        catalog.signed_asset(slug, ep, name, inline=True), status_code=303
    )


class Correction(BaseModel):
    n: int
    speaker: str | None = None
    es: str | None = None
    action: str = "change"
    sample: bool = False


@router.post("/corrections")
def correction(slug: str, ep: int, body: Correction):
    with catalog.edit_episode(slug, ep, "correction", body.model_dump()) as folder:
        return review_apply.save_correction(
            folder, body.n, body.speaker, body.es, body.action, body.sample
        )


@router.post("/apply")
def apply(slug: str, ep: int):
    with (
        catalog.edit_show(slug) as db,
        catalog.edit_episode(slug, ep, "apply", db=db) as folder,
    ):
        return review_apply.apply(folder, ep)

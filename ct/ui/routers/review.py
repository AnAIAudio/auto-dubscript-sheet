from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from ct.review import review_apply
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
    samples.skip(job_dir(slug, ep), n)
    return {"ok": True}


@router.get("/clip/{n}.wav")
def clip(slug: str, ep: int, n: int):
    return FileResponse(review_apply.clip(job_dir(slug, ep), n), media_type="audio/wav")


class Correction(BaseModel):
    n: int
    speaker: str | None = None
    es: str | None = None
    action: str = "change"
    sample: bool = False


@router.post("/corrections")
def correction(slug: str, ep: int, body: Correction):
    return review_apply.save_correction(
        job_dir(slug, ep), body.n, body.speaker, body.es, body.action, body.sample
    )


@router.post("/apply")
def apply(slug: str, ep: int):
    return review_apply.apply(job_dir(slug, ep), ep)

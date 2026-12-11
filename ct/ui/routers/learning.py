import time

from fastapi import APIRouter, HTTPException

from ct.core.util import dump, load
from ct.review import learning, style_learning
from ct.services import catalog
from ct.shows import show
from ct.ui.job_files import job_dir

router = APIRouter(prefix="/api/jobs/{slug}/{ep}")


@router.get("/learning")
def learning_state(slug: str, ep: int):
    return {
        "report": load(job_dir(slug, ep) / "learning_report.json"),
        "style": load(job_dir(slug, ep) / "style_suggestions.json"),
        "calibration": load(show.voices() / "calibration.json"),
    }


@router.post("/learning/force")
def learning_force(slug: str, ep: int):
    """평가 점수가 떨어져도 검토자가 견본을 확신하면 저장한다. 다시 반영할 때도 이 선택을 유지한다."""
    with (
        catalog.edit_show(slug) as db,
        catalog.edit_episode(slug, ep, "force_learning", db=db) as folder,
    ):
        dump(
            folder / "learning_force.json",
            {"force": True, "at": time.strftime("%Y-%m-%d %H:%M")},
        )
        return learning.run(folder, force=True)


@router.post("/style/{suggestion_id}")
def style_apply(slug: str, ep: int, suggestion_id: str):
    try:
        with (
            catalog.edit_show(slug) as db,
            catalog.edit_episode(
                slug, ep, "apply_style", {"id": suggestion_id}, db=db
            ) as folder,
        ):
            return style_learning.apply_suggestion(folder, suggestion_id)
    except ValueError as error:
        raise HTTPException(400, str(error))

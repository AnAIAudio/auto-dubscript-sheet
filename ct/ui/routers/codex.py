import zipfile
from pathlib import Path
from shutil import copyfileobj
from uuid import uuid4

from fastapi import APIRouter, File, HTTPException, UploadFile
from fastapi.responses import RedirectResponse

from ct.review import codex_review
from ct.services import catalog

router = APIRouter(prefix="/api/jobs/{slug}/{ep}/codex")


@router.post("/export")
def codex_export(slug: str, ep: int):
    try:
        with catalog.edit_episode(slug, ep, "codex_export") as job:
            folder = codex_review.export(job, ep)
            pack_archive(folder, job, ep)
    except ValueError as error:
        raise HTTPException(400, str(error))
    return {
        "folder": str(folder),
        "files": sorted(p.name for p in folder.iterdir() if not p.name.startswith(".")),
    }


def pack_archive(folder, job, ep):
    target = job / f"review_EP{ep:02d}.zip"
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(folder.iterdir()):
            if path.is_file() and not path.name.startswith("."):
                archive.write(path, path.name)


@router.get("/archive")
def codex_archive(slug: str, ep: int):
    name = f"review_EP{ep:02d}.zip"
    return RedirectResponse(catalog.signed_asset(slug, ep, name), status_code=303)


@router.post("/import")
def codex_import(slug: str, ep: int, file: UploadFile = File(...)):
    name = Path(file.filename or "검수결과.xlsx").name
    if Path(name).suffix.lower() not in (".xlsx", ".csv"):
        raise HTTPException(400, "검수결과.xlsx 또는 .csv 파일을 넣어 주세요.")
    try:
        with catalog.edit_episode(slug, ep, "codex_import", {"name": name}) as job:
            folder = job / "codex_inputs"
            folder.mkdir(exist_ok=True)
            target = folder / f"{uuid4().hex}_{name}"
            with target.open("wb") as stream:
                copyfileobj(file.file, stream)
            return codex_review.import_results(job, target)
    except (ValueError, KeyError) as error:
        raise HTTPException(400, str(error))

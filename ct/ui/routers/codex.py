import io
import time
import zipfile
from pathlib import Path

from fastapi import APIRouter, File, HTTPException, UploadFile
from fastapi.responses import Response

from ct.review import codex_review
from ct.ui.job_files import job_dir

router = APIRouter(prefix="/api/jobs/{slug}/{ep}/codex")


@router.post("/export")
def codex_export(slug: str, ep: int):
    try:
        folder = codex_review.export(job_dir(slug, ep), ep)
    except ValueError as error:
        raise HTTPException(400, str(error))
    return {
        "folder": str(folder),
        "files": sorted(p.name for p in folder.iterdir() if not p.name.startswith(".")),
    }


@router.get("/archive")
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


@router.post("/import")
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

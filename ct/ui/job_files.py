import re
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi import HTTPException

from ct.core import workspace
from ct.shows import show

VIDEO = {".mp4", ".mov", ".mkv", ".m4v"}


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


def outputs(slug, ep):
    out = job_dir(slug, ep) / "out"
    return sorted(p.name for p in out.glob("*.xlsx")) if out.is_dir() else []


async def store_uploads(files, folder):
    folder.mkdir(parents=True, exist_ok=True)
    saved = []
    for upload in files:
        if not upload.filename:
            continue
        name = Path(upload.filename.replace("\\", "/")).name
        if not name or name in {".", ".."} or "\x00" in name:
            raise HTTPException(400, "파일 이름을 확인해 주세요.")
        if folder / name in saved:
            raise HTTPException(409, "같은 이름의 파일이 두 개 있어요.")
        with (folder / name).open("wb") as dest:
            while chunk := await upload.read(8 * 1024 * 1024):
                dest.write(chunk)
        saved.append(folder / name)
    return saved


@asynccontextmanager
async def staged_episode(slug, files):
    root = workspace.show_dir(show.JOBS, slug)
    root.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=root, prefix=".upload-") as temporary:
        stage = Path(temporary) / "episode"
        saved = await store_uploads(files, stage / "inputs")
        if not any(kind_of_name(path.name) == "video" for path in saved):
            raise HTTPException(400, "영상 파일(mp4 등)이 필요해요.")
        yield stage


def publish_episode(stage, target):
    if target.exists():
        raise HTTPException(409, "이미 등록한 회차예요. 기존 파일을 보존했어요.")
    try:
        stage.rename(target)
    except OSError:
        if target.exists():
            raise HTTPException(409, "이미 등록한 회차예요. 기존 파일을 보존했어요.")
        raise

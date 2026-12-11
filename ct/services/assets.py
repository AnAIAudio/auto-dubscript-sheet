"""작업 공간별 파일 목록은 PostgreSQL에 저장하고 파일 내용은 변경 불가능한 S3 객체로 관리한다."""

import hashlib
import mimetypes
import os
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote

import boto3
from botocore.config import Config

from ct.core.util import dump, load
from ct.services.database import production


def bucket():
    return os.getenv("DUBSCRIPT_S3_BUCKET") or (
        "anai-dubnote-assets-prod" if production() else "anai-dubnote-assets-dev"
    )


@lru_cache
def client():
    return boto3.client(
        "s3",
        region_name=os.getenv("DUBSCRIPT_S3_REGION", "ap-northeast-1"),
        config=Config(signature_version="s3v4"),
    )


def snapshot(folder, prefix, previous):
    files = {}
    for path in folder.rglob("*"):
        rel = path.relative_to(folder)
        if (
            (
                any(part.startswith(".") for part in rel.parts)
                and rel.parts[0] not in {"inputs", "materials", "codex_inputs"}
            )
            or not path.is_file()
            or path.is_symlink()
        ):
            continue
        name = rel.as_posix()
        if name == "web_state.json":
            continue
        info = path.stat()
        old = previous.get(name, {})
        if (old.get("mtime"), old.get("size")) == (info.st_mtime_ns, info.st_size):
            files[name] = old
            continue
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        key = f"{prefix}/{digest}/{name}"
        if old.get("key") != key:
            client().upload_file(str(path), bucket(), key)
        files[name] = {"key": key, "size": info.st_size, "mtime": info.st_mtime_ns}
    return files


def restore(folder, files):
    """다른 프로세스가 새 파일 목록을 저장하면 로컬 작업 사본을 갱신한다.

    DB에 저장된 객체 키가 그대로인 파일은 로컬에서 진행 중인 작업을 보존한다.
    다운로드가 끝난 임시 파일로 작업 파일을 교체해 읽는 쪽에 완성된 파일만 보이게 한다.
    """
    folder.mkdir(parents=True, exist_ok=True)
    marker = folder / ".dubnote-files.json"
    cached = load(marker, {})
    keys = {name: info["key"] for name, info in files.items()}
    with TemporaryDirectory(dir=folder, prefix=".restore-") as temp:
        for name, asset in files.items():
            path = folder / name
            if not path.resolve().is_relative_to(folder.resolve()):
                raise ValueError("Invalid asset path")
            if path.is_file():
                if cached.get(name) == asset["key"]:
                    continue
                stat = path.stat()
                if (stat.st_size, stat.st_mtime_ns) == (asset["size"], asset["mtime"]):
                    continue
            staged = Path(temp) / "asset"
            client().download_file(bucket(), asset["key"], str(staged))
            os.utime(staged, ns=(asset["mtime"], asset["mtime"]))
            path.parent.mkdir(parents=True, exist_ok=True)
            staged.replace(path)
        for name in cached.keys() - keys.keys():
            path = folder / name
            if path.resolve().is_relative_to(folder.resolve()):
                path.unlink(missing_ok=True)
        if keys != cached:
            dump(marker, keys)


@contextmanager
def track_edit(folder, previous):
    """롤백 후 다음 조회에서 변경된 파일을 DB에 저장된 파일 목록에 맞춰 복구한다."""
    existing = {
        p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file()
    }
    try:
        yield
    except BaseException:
        changed = {
            p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file()
        }
        marker = {
            p: "uncommitted"
            for p in set(previous) | (changed - existing)
            if not p.startswith(".")
        }
        dump(folder / ".dubnote-files.json", marker)
        raise


def download_url(asset, filename, inline=False):
    disposition = "inline" if inline else "attachment"
    return client().generate_presigned_url(
        "get_object",
        Params={
            "Bucket": bucket(),
            "Key": asset["key"],
            "ResponseContentType": mimetypes.guess_type(filename)[0]
            or "application/octet-stream",
            "ResponseContentDisposition": f"{disposition}; filename*=UTF-8''{quote(filename, safe='')}",
        },
        ExpiresIn=300,
    )

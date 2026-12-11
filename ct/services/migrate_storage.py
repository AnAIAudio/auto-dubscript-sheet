"""기존 Docker 볼륨의 사용자별 데이터를 설정된 PostgreSQL과 S3로 이관한다."""

import re

from psycopg.types.json import Jsonb

from ct.core import workspace
from ct.core.util import load
from ct.review import codex_review
from ct.services import catalog, database
from ct.shows import show
from ct.ui.routers.codex import pack_archive


def import_episode(slug, ep, folder, state):
    with database.connect() as db:
        key = (*catalog.identity(slug), ep)
        if db.execute(
            "SELECT 1 FROM dubnote.episodes WHERE owner=%s AND slug=%s AND ep=%s", key
        ).fetchone():
            return
        archive = codex_review.export_folder(slug, ep)
        if archive.is_dir():
            pack_archive(archive, folder, ep)
        catalog.register_episode(folder, slug, ep, state, db=db)
        for n, data in load(folder / "corrections.json", {}).items():
            db.execute(
                "INSERT INTO dubnote.review_history(owner,slug,ep,action,detail) VALUES (%s,%s,%s,'correction',%s)",
                (*key, Jsonb({"n": int(n), **data})),
            )


def import_volume():
    for base in sorted(show.SHOWS.glob("*/*")):
        owner, slug = base.parent.name, base.name
        if not workspace.is_owner(owner) or not base.is_dir():
            continue
        with workspace.for_owner(owner):
            with database.connect() as db:
                exists = db.execute(
                    "SELECT 1 FROM dubnote.shows WHERE owner=%s AND slug=%s",
                    catalog.identity(slug),
                ).fetchone()
            if not exists:
                with catalog.edit_show(slug, create=True):
                    pass
            jobs = workspace.show_dir(show.JOBS, slug)
            for folder in sorted(jobs.glob("EP*")):
                if folder.is_dir() and re.fullmatch(r"EP\d+", folder.name):
                    default = {
                        "status": "done" if (folder / "final.json").exists() else "none"
                    }
                    import_episode(
                        slug,
                        int(folder.name[2:]),
                        folder,
                        load(folder / "web_state.json", default),
                    )
            waiting = jobs / ".waiting"
            details = load(waiting / "episode.json")
            if details:
                import_episode(
                    slug,
                    details["ep"],
                    waiting,
                    {"status": "waiting", "files": details["files"]},
                )


def main():
    database.initialize()
    import_volume()
    # 세션 저장소를 전환하면 사용자는 다시 로그인해야 한다.
    # 이관을 재시도할 때 전환 후 폐기한 세션이 되살아날 수 있어 기존 세션은 가져오지 않는다.


if __name__ == "__main__":
    main()

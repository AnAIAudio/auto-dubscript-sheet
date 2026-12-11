"""웹 데이터를 사용자별로 관리하고 로컬 디렉터리는 파이프라인 작업 사본으로 사용한다."""

from contextlib import contextmanager, nullcontext

from fastapi import HTTPException
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from ct.core import workspace
from ct.core.util import load
from ct.services import assets, database
from ct.shows import show


def identity(slug):
    workspace.show_dir(show.SHOWS, slug)
    owner = workspace.owner()
    if not workspace.is_owner(owner):
        raise ValueError("A web workspace requires an owner")
    return owner, slug


def show_folder(slug):
    return workspace.show_dir(show.SHOWS, slug)


def episode_folder(slug, ep):
    return workspace.show_dir(show.JOBS, slug) / f"EP{ep:02d}"


def require_show(slug):
    with database.connect() as db:
        row = db.execute(
            "SELECT files FROM dubnote.shows WHERE owner=%s AND slug=%s", identity(slug)
        ).fetchone()
    if row is None:
        raise HTTPException(404, "없는 작품이에요.")
    assets.restore(show_folder(slug), row[0])


@contextmanager
def edit_show(slug, create=False):
    owner, slug = identity(slug)
    folder = show_folder(slug)
    with database.connect() as db:
        if create:
            if not db.execute(
                "INSERT INTO dubnote.shows(owner,slug) VALUES (%s,%s) ON CONFLICT DO NOTHING",
                (owner, slug),
            ).rowcount:
                raise HTTPException(409, "이미 등록한 작품이에요.")
        row = db.execute(
            "SELECT files FROM dubnote.shows WHERE owner=%s AND slug=%s FOR UPDATE",
            (owner, slug),
        ).fetchone()
        if row is None:
            raise HTTPException(404, "없는 작품이에요.")
        if not create:
            assets.restore(folder, row[0])
        with nullcontext() if create else assets.track_edit(folder, row[0]):
            yield db
            files = assets.snapshot(folder, f"shows/{owner}/{slug}", row[0])
            db.execute(
                "UPDATE dubnote.shows SET files=%s, profile=%s, status=%s WHERE owner=%s AND slug=%s",
                (
                    Jsonb(files),
                    Jsonb(load(folder / "profile.json", {})),
                    Jsonb(load(folder / "agent/status.json", {})),
                    owner,
                    slug,
                ),
            )


def get_episode(slug, ep):
    with database.connect() as db:
        db.row_factory = dict_row
        row = db.execute(
            "SELECT state, files, stats FROM dubnote.episodes WHERE owner=%s AND slug=%s AND ep=%s",
            (*identity(slug), ep),
        ).fetchone()
    if row is None or row["state"]["status"] == "waiting":
        raise HTTPException(404, "없는 회차예요.")
    return row


def restore_episode(slug, ep, row=None):
    require_show(slug)
    folder = episode_folder(slug, ep)
    if row is None:
        row = get_episode(slug, ep)
    assets.restore(folder, row["files"])
    show.use(slug)
    return folder


def update_state(slug, ep, delta):
    with database.connect() as db:
        row = db.execute(
            "UPDATE dubnote.episodes SET state=state || %s WHERE owner=%s AND slug=%s AND ep=%s AND state->>'status' <> 'waiting' RETURNING state",
            (Jsonb(delta), *identity(slug), ep),
        ).fetchone()
    if row is None:
        raise HTTPException(404, "없는 회차예요.")
    return row[0]


@contextmanager
def edit_episode(slug, ep, action=None, detail=None, *, db=None):
    owner, slug = identity(slug)
    folder = episode_folder(slug, ep)
    require_show(slug)
    show.use(slug)
    with database.connect() if db is None else nullcontext(db) as db:
        row = db.execute(
            "SELECT files FROM dubnote.episodes WHERE owner=%s AND slug=%s AND ep=%s AND state->>'status' <> 'waiting' FOR UPDATE",
            (owner, slug, ep),
        ).fetchone()
        if row is None:
            raise HTTPException(404, "없는 회차예요.")
        assets.restore(folder, row[0])
        with assets.track_edit(folder, row[0]):
            yield folder
            files = assets.snapshot(folder, f"jobs/{owner}/{slug}/EP{ep:02d}", row[0])
            db.execute(
                "UPDATE dubnote.episodes SET files=%s, stats=%s WHERE owner=%s AND slug=%s AND ep=%s",
                (
                    Jsonb(files),
                    Jsonb(load(folder / "review_stats.json")),
                    owner,
                    slug,
                    ep,
                ),
            )
            if action:
                db.execute(
                    "INSERT INTO dubnote.review_history(owner,slug,ep,action,detail) VALUES (%s,%s,%s,%s,%s)",
                    (owner, slug, ep, action, Jsonb(detail or {})),
                )


def signed_asset(slug, ep, name, inline=False):
    with database.connect() as db:
        row = db.execute(
            """SELECT files -> %s::text FROM dubnote.episodes
               WHERE owner=%s AND slug=%s AND ep=%s AND state->>'status' <> 'waiting'""",
            (name, *identity(slug), ep),
        ).fetchone()
    if not row or not row[0]:
        raise HTTPException(404, "파일을 찾을 수 없어요.")
    return assets.download_url(row[0], name.rsplit("/", 1)[-1], inline)


def register_episode(stage, slug, ep, state, *, db):
    owner, slug = identity(slug)
    # S3 업로드 전에 회차를 등록해 중복을 막는다. 업로드가 실패하면 회차 등록도 롤백한다.
    row = db.execute(
        "INSERT INTO dubnote.episodes(owner,slug,ep,state) VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING ep",
        (owner, slug, ep, Jsonb(state)),
    ).fetchone()
    if not row:
        raise HTTPException(409, "이미 등록한 회차예요. 기존 파일을 보존했어요.")
    files = assets.snapshot(stage, f"jobs/{owner}/{slug}/EP{ep:02d}", {})
    db.execute(
        "UPDATE dubnote.episodes SET files=%s, stats=%s WHERE owner=%s AND slug=%s AND ep=%s",
        (Jsonb(files), Jsonb(load(stage / "review_stats.json")), owner, slug, ep),
    )


def waiting(slug, db):
    row = db.execute(
        "SELECT ep,files FROM dubnote.episodes WHERE owner=%s AND slug=%s AND state->>'status'='waiting'",
        identity(slug),
    ).fetchone()
    if row:
        return {
            "ep": row[0],
            "files": sorted(p[7:] for p in row[1] if p.startswith("inputs/")),
        }


def lists():
    with database.connect() as db:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        owner = workspace.owner()
        cards = db.execute(
            "SELECT slug, profile, status, files ? 'voices/centroids.npz' FROM dubnote.shows WHERE owner=%s ORDER BY slug",
            (owner,),
        ).fetchall()
        episodes = db.execute(
            """SELECT slug,ep,state->>'status', stats, ARRAY(
            SELECT substr(name,5) FROM jsonb_object_keys(files) name
            WHERE name LIKE 'out/%%.xlsx' ORDER BY name)
            FROM dubnote.episodes WHERE owner=%s AND state->>'status' <> 'waiting' ORDER BY queued_at,slug,ep""",
            (owner,),
        ).fetchall()
    return cards, episodes

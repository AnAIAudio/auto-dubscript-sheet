import json
import shutil
from pathlib import Path

import pytest

from ct.shows import show

HERE = Path(__file__).parent


def _card(shows, slug, **over):
    """고정 테스트 자료로 작품 카드를 만든다. Sample Show 출연자의 원래 코드 SUNNY/MJ/TOTO/SY를 사용한다."""
    (shows / slug).mkdir(parents=True)
    profile = json.loads((HERE / "fixture_profile.json").read_text("utf-8"))
    profile.update(slug=slug, **over)
    (shows / slug / "profile.json").write_text(
        json.dumps(profile, ensure_ascii=False), "utf-8"
    )
    shutil.copy(HERE / "fixture_checks.json", shows / slug / "checks.json")
    (shows / slug / "style.md").write_text("# Reglas\n", "utf-8")


@pytest.fixture(autouse=True)
def frozen_cards(tmp_path_factory, monkeypatch):
    """모든 테스트는 임시 작품 카드를 사용한다. 시간이 지나면서 코드가 바뀌는 실제 shows/에 영향을 주지 않는다."""
    base = tmp_path_factory.mktemp("cards")
    shows, jobs = base / "shows", base / "jobs"
    _card(shows, "sample-show")
    _card(shows, "test-show", title="시험 작품", file_prefix="Test_Show")
    monkeypatch.setattr(show, "SHOWS", shows)
    monkeypatch.setattr(show, "JOBS", jobs)
    show._load.cache_clear()
    monkeypatch.setitem(show._process, "slug", show.DEFAULT)
    token = show.use(show.DEFAULT)
    yield shows
    show._current.reset(token)
    show._load.cache_clear()


@pytest.fixture
def temp_show(frozen_cards):
    """테스트용 임시 작품 test-show를 현재 작품으로 설정한다."""
    token = show.use("test-show")
    yield show.current()
    show._current.reset(token)


@pytest.fixture(scope="session")
def postgres(tmp_path_factory):
    """Docker 테스트 이미지에서 유닉스 소켓으로만 접속할 수 있는 전용 PostgreSQL 클러스터를 띄운다."""
    import subprocess

    pg_bin = next(Path("/usr/lib/postgresql").glob("*/bin/initdb")).parent
    root = tmp_path_factory.mktemp("postgres")
    data = root / "db"
    subprocess.run(
        [
            pg_bin / "initdb",
            "-D",
            data,
            "-U",
            "postgres",
            "-A",
            "trust",
            "--no-locale",
            "-E",
            "UTF8",
        ],
        check=True,
        capture_output=True,
    )
    pg_ctl = [pg_bin / "pg_ctl", "-D", data]
    subprocess.run(
        [
            *pg_ctl,
            "-l",
            root / "server.log",
            "-o",
            f"-k {root} -c listen_addresses=''",
            "-w",
            "start",
        ],
        check=True,
        capture_output=True,
    )
    try:
        yield str(root)
    finally:
        subprocess.run(
            [*pg_ctl, "-m", "fast", "-w", "stop"], check=True, capture_output=True
        )


@pytest.fixture
def storage(postgres, monkeypatch):
    import psycopg
    from moto import mock_aws

    from ct.services import assets, database

    monkeypatch.setattr(
        database,
        "connect",
        lambda: psycopg.connect(host=postgres, user="postgres", dbname="postgres"),
    )
    database.initialize()
    with database.connect() as db:
        db.execute(
            "TRUNCATE dubnote.shows, dubnote.episodes, dubnote.review_history, dubnote.sessions, dubnote.logins, dubnote.claude_usage, dubnote.groq_usage"
        )
    monkeypatch.setenv("DUBSCRIPT_S3_BUCKET", "dubnote-tests")
    monkeypatch.setenv("DUBSCRIPT_S3_REGION", "ap-northeast-1")
    assets.client.cache_clear()
    with mock_aws():
        assets.client().create_bucket(
            Bucket=assets.bucket(),
            CreateBucketConfiguration={"LocationConstraint": "ap-northeast-1"},
        )
        yield
    assets.client.cache_clear()

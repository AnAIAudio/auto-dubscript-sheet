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

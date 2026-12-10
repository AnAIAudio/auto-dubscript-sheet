import json
import shutil
from pathlib import Path

import pytest

from ct.shows import show

HERE = Path(__file__).parent


def _card(shows, slug, **over):
    """A show card from the frozen fixture (Sample Show's cast with its original codes SUNNY/MJ/TOTO/SY)."""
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
    """Every test runs on throw-away show cards, never on the live shows/ (whose codes change over time)."""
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
    """The throw-away "test-show", made current for the test."""
    token = show.use("test-show")
    yield show.current()
    show._current.reset(token)

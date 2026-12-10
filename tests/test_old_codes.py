"""Codes renamed earlier (MJ → M.J) stay valid for checking episodes made before the rename."""

from ct.shows import show


def _show(profile):
    s = show.Show.__new__(show.Show)
    s.slug, s.dir, s.profile = "x", show.SHOWS / "sample-show", profile
    return s


def test_old_codes_are_known_but_not_cast():
    s = _show({"cast": [{"code": "SUNNY"}, {"code": "M.J"}], "old_codes": {"MJ": "M.J"}})
    assert s.cast == ("SUNNY", "M.J")                 # new speaker choices: current codes only
    assert s.known == ("SUNNY", "M.J", "MJ")
    assert "MJ" in s.checks()["cast_codes"]


def test_no_old_codes():
    s = _show({"cast": [{"code": "SUNNY"}]})
    assert s.known == ("SUNNY",)

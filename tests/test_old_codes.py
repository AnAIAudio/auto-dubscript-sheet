"""이름을 바꾸기 전 회차를 검수할 때는 예전 코드(예: MJ → M.J)도 유효하다."""

from ct.shows import show


def _show(profile):
    s = show.Show.__new__(show.Show)
    s.slug, s.dir, s.profile = "x", show.SHOWS / "sample-show", profile
    return s


def test_old_codes_are_known_but_not_cast():
    s = _show(
        {"cast": [{"code": "SUNNY"}, {"code": "M.J"}], "old_codes": {"MJ": "M.J"}}
    )
    assert s.cast == ("SUNNY", "M.J")  # 새 화자를 선택할 때는 현재 코드만 사용한다.
    assert s.known == ("SUNNY", "M.J", "MJ")
    assert "MJ" in s.checks()["cast_codes"]


def test_no_old_codes():
    s = _show({"cast": [{"code": "SUNNY"}]})
    assert s.known == ("SUNNY",)

import json

import pytest

from ct.speakers import crosscheck_gemini as g


def rows_and_levels(levels):
    rows = [
        {
            "n": i,
            "start_ms": i * 5000,
            "end_ms": i * 5000 + 3000,
            "offset_ms": 0,
            "ko": f"대사 {i}",
        }
        for i in range(1, len(levels) + 1)
    ]
    speakers = [
        {"n": i, "level": lvl, "voice_guess": "SUNNY"}
        for i, lvl in enumerate(levels, 1)
    ]
    return rows, speakers


def test_scenes_ask_only_uncertain_rows_and_stay_under_60s():
    rows, speakers = rows_and_levels(
        ["auto", "low", "auto", "mid"] + ["auto"] * 20 + ["low"]
    )
    scenes = g.scenes(rows, speakers)
    asked = [n for s in scenes for n in s["ask"]]
    assert sorted(asked) == [2, 4, 25] and len(asked) == len(set(asked))
    assert all(s["end_ms"] - s["start_ms"] <= g.SCENE_MAX_MS + 1000 for s in scenes)


def test_payload_is_blind_to_our_guesses():
    rows, speakers = rows_and_levels(["auto", "low", "auto"])
    scene = g.scenes(rows, speakers)[0]
    level = {s["n"]: s["level"] for s in speakers}
    payload = g.scene_payload(scene, {1: "SUNNY", 2: "MJ", 3: "SY"}, level)
    assert [a["n"] for a in payload["ask"]] == [2]
    assert (
        "speaker" not in payload["ask"][0]
    )  # 불확실한 행은 기존 화자 추정을 숨기고 질문한다.
    assert {a["n"]: a["speaker"] for a in payload["anchors"]} == {1: "SUNNY", 3: "SY"}
    assert "MJ" not in json.dumps(payload)


class Clock:
    def __init__(self):
        self.now, self.slept = 1000.0, []

    def __call__(self):
        return self.now

    def sleep(self, s):
        self.slept.append(s)
        self.now += s


def test_limiter_waits_per_minute_and_stops_per_day(tmp_path):
    clock = Clock()
    limiter = g.Limiter(tmp_path / "l.json", clock=clock, sleep=clock.sleep)
    for _ in range(g.LIMITS["rpm"] + 1):
        limiter.wait()
        limiter.record()
    assert clock.slept and clock.slept[0] > 50
    for _ in range(g.LIMITS["rpd"]):
        limiter.record()
    with pytest.raises(g.GeminiQuota):
        limiter.wait()

import json

import numpy as np

from ct.media import sound_cues
from ct.translation import emotion, rules
from ct.workbooks import export


def rows():
    song = rules.compiled()["rules"]["song_text"]
    return [
        {
            "n": 1,
            "speaker": "A",
            "ko": "아 슬프다",
            "es": "Ay, qué triste.",
            "flags": [],
        },
        {
            "n": 2,
            "speaker": "A",
            "ko": "내가 메달 땄다!",
            "es": "¡He ganado esta medalla!",
            "flags": [],
        },
        {"n": 3, "speaker": "", "ko": "", "es": song, "flags": []},
        {"n": 4, "speaker": "B", "ko": "네", "es": "Sí.", "flags": []},
    ]


def fake_ask(answers, prompts):
    def ask(prompt, schema, model=None):
        prompts.append(prompt)
        return {"tags": answers}, {}

    return ask


def test_clean_and_prefix():
    assert emotion.clean(
        ["Happy", "[shout]", "happy", "no way!", "a" * 40, "laughs", "x"]
    ) == ["happy", "shout", "laughs"]
    assert emotion.prefix({"emotion": ["happy", "shout"]}) == "[happy][shout]"
    assert emotion.prefix({}) == ""


def test_run_tags_only_voiced_lines_and_caches(tmp_path):
    prompts = []
    answers = [
        {"n": 1, "t": ["playful", "laughs"]},
        {"n": 2, "t": ["happy", "shout"]},
        {"n": 3, "t": ["sad"]},
        {"n": 99, "t": ["sad"]},
    ]
    final, report = emotion.run(
        tmp_path,
        rows(),
        {1: {"laugh": 0.3}},
        ask=fake_ask(answers, prompts),
        log=lambda m: None,
    )
    by = {r["n"]: r for r in final}
    assert by[1]["emotion"] == ["playful", "laughs"] and by[2]["emotion"] == [
        "happy",
        "shout",
    ]
    assert (
        by[3]["emotion"] == [] and by[4]["emotion"] == []
    )  # song line never tagged, neutral line empty
    assert (
        '"n": 3' not in prompts[0] and "웃음기 0.30" in prompts[0]
    )  # song not sent; sound cue passed as a hint
    assert report["tagged"] == 2 and report["called"] == 1
    emotion.run(
        tmp_path,
        rows(),
        {1: {"laugh": 0.3}},
        ask=fake_ask(answers, prompts),
        log=lambda m: None,
    )
    assert len(prompts) == 1  # second run from the cache


def test_conflict_goes_to_check_list(tmp_path):
    final, report = emotion.run(
        tmp_path,
        rows(),
        {1: {"laugh": 0.4}, 4: {"loud": 3.5}},
        ask=fake_ask([{"n": 1, "t": ["sad"]}], []),
        log=lambda m: None,
    )
    by = {r["n"]: r for r in final}
    assert "emotion_check" in by[1]["flags"] and "emotion_check" in by[4]["flags"]
    assert "emotion_check" not in by[2]["flags"] and report["checks"] == 2


def test_export_puts_tags_in_front_of_spanish():
    final = rows()
    final[1]["emotion"] = ["happy", "shout"]
    tpl = [
        {"n": r["n"], "excel_row": r["n"] + 1, "start": "", "end": ""} for r in final
    ]
    changes = export.changes_for(tpl, final)
    assert changes[(export.SHEET, "E3")] == "[happy][shout]¡He ganado esta medalla!"
    assert changes[(export.SHEET, "E2")] == "Ay, qué triste."


def test_rules_length_ignores_tags():
    row = {"n": 1, "speaker": "A", "es": "Sí.", "emotion": ["happy", "shout", "laughs"]}
    assert not [
        i
        for i in rules.check_row(row, {"start_ms": 0, "end_ms": 400})
        if i["code"] == "too_long"
    ]


def test_loudness_and_hint():
    sr = 16000
    audio = np.full(sr * 10, 0.01, dtype="float32")
    audio[sr * 6 : sr * 7] = 0.3  # one loud second
    rs = [
        {"n": i + 1, "start_ms": i * 1000, "end_ms": i * 1000 + 900} for i in range(10)
    ]
    z = sound_cues._loudness(audio, sr, rs)
    assert max(z, key=z.get) == 7 and z[7] > sound_cues.LOUD_Z
    assert (
        sound_cues.hint({"loud": 2.5, "laugh": 0.25, "sigh": 0.05})
        == "큰소리(z2.5), 웃음기 0.25"
    )
    assert sound_cues.hint({"loud": 0.3}) == ""


def test_compute_caches_without_event_model(tmp_path, monkeypatch):
    import soundfile as sf

    sr = 16000
    path = tmp_path / "audio.flac"
    sf.write(
        path, np.random.default_rng(0).normal(0, 0.01, sr * 5).astype("float32"), sr
    )
    monkeypatch.setattr(sound_cues, "CHECKPOINT", tmp_path / "missing.pth")
    rs = [
        {"n": i + 1, "start_ms": i * 1000, "end_ms": i * 1000 + 900} for i in range(5)
    ]
    cues = sound_cues.compute(tmp_path, rs, path, log=lambda m: None)
    assert set(cues) == {1, 2, 3, 4, 5} and all(
        set(c) == {"loud"} for c in cues.values()
    )
    saved = json.loads((tmp_path / "sound_cues.json").read_text())
    assert saved["signature"]["events_model"] is None

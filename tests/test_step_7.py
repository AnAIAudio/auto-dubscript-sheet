from ct.services import claude_cli
from ct.translation import translate


def make_inputs(count=5):
    attached = [
        {
            "n": i,
            "start_ms": i * 3000,
            "end_ms": i * 3000 + 2000,
            "ko": f"대사 {i}",
            "flags": [],
        }
        for i in range(1, count + 1)
    ]
    speakers = [
        {
            "n": i,
            "voice_guess": "SUNNY",
            "level": "auto",
            "votes": {"SUNNY": 0.5},
            "flags": [],
        }
        for i in range(1, count + 1)
    ]
    return attached, speakers


def answer_for(batch, speaker="SUNNY", drop=None):
    return {
        "rows": [
            {
                "n": r["n"],
                "speaker": speaker,
                "es": f"línea {r['n']}",
                "speaker_reason": "",
            }
            for r in batch
            if r["n"] != drop
        ],
        "roles": [],
    }


def test_validate_catches_missing_rows_and_bad_speakers():
    attached, speakers = make_inputs()
    batch = translate.build_rows(attached, speakers)
    _, problems = translate.validate(batch, answer_for(batch, drop=3))
    assert any("빠짐 [3]" in p for p in problems)
    _, problems = translate.validate(batch, answer_for(batch, speaker="Mesero"))
    assert any("화자 값 오류" in p for p in problems)
    rows, problems = translate.validate(batch, answer_for(batch, speaker="MESERO 1"))
    assert problems == [] and rows[1]["speaker"] == "MESERO 1"


def test_song_row_may_have_blank_speaker_only_when_song():
    attached, speakers = make_inputs(2)
    attached[0]["flags"] = ["song"]
    batch = translate.build_rows(attached, speakers)
    answer = {
        "rows": [
            {"n": 1, "speaker": "", "es": "(Canción de fondo)", "speaker_reason": ""},
            {"n": 2, "speaker": "", "es": "hola", "speaker_reason": ""},
        ],
        "roles": [],
    }
    _, problems = translate.validate(batch, answer)
    assert problems == ["2행 화자 값 오류: ''"]


def test_translate_retries_bad_answer_then_caches(tmp_path, monkeypatch):
    attached, speakers = make_inputs(5)
    calls = []

    def fake_ask(prompt, schema, model):
        calls.append(prompt)
        rows = translate.build_rows(attached, speakers)
        if len(calls) == 1:
            return answer_for(rows, drop=2), {"duration_ms": 10}
        return {
            **answer_for(rows),
            "roles": [{"code": "MESERO 1", "who": "식당 직원"}],
        }, {"duration_ms": 10}

    monkeypatch.setattr(claude_cli, "ask", fake_ask)
    final, summary = translate.translate(
        tmp_path, attached, speakers, log=lambda *_: None
    )
    assert (
        len(calls) == 2
        and summary["problems"] == []
        and [f["es"] for f in final][:2] == ["línea 1", "línea 2"]
    )
    assert summary["roles"] == [{"code": "MESERO 1", "who": "식당 직원"}]
    final2, summary2 = translate.translate(
        tmp_path, attached, speakers, log=lambda *_: None
    )
    assert len(calls) == 2 and summary2["called"] == 0 and final2 == final


def test_changed_auto_speaker_is_flagged(tmp_path, monkeypatch):
    attached, speakers = make_inputs(3)
    monkeypatch.setattr(
        claude_cli,
        "ask",
        lambda prompt, schema, model: (
            answer_for(translate.build_rows(attached, speakers), speaker="SY"),
            {"duration_ms": 1},
        ),
    )
    final, summary = translate.translate(
        tmp_path, attached, speakers, log=lambda *_: None
    )
    assert summary["changed_auto"] == 3 and all(
        "speaker_changed_auto" in f["flags"] for f in final
    )


def test_prompt_contains_style_and_known_roles():
    attached, speakers = make_inputs(2)
    rows = translate.build_rows(attached, speakers)
    prompt = translate.prompt_for(
        rows, [], [], [{"code": "CHEF 1", "who": "요리사"}], "ESTILO-X"
    )
    assert "ESTILO-X" in prompt and "CHEF 1" in prompt and '"n":1' in prompt

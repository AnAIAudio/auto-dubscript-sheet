from ct.speakers import speaker_critic


def row(n, speaker, guess, level, flags=(), ko="응"):
    return {
        "n": n,
        "speaker": speaker,
        "voice_guess": guess,
        "voice_level": level,
        "flags": list(flags),
        "ko": ko,
        "en": "",
        "es": "Sí",
    }


def test_only_unsettled_lines_are_questioned(temp_show):
    final = [
        row(1, "SUNNY", "SUNNY", "auto"),
        row(2, "SUNNY", "MJ", "low", ["caption_ok"]),
        row(3, "MJ", "MJ", "low"),
        row(4, "SY", "TOTO", "mid"),
        row(5, "MESERO 1", "", "low"),
    ]
    assert speaker_critic.targets(final) == {3, 4, 5}
    assert 2 in speaker_critic.targets(
        final, hidden={2}
    )  # evaluation: caption evidence withheld


def test_accepted_claims_are_flagged_not_changed_unless_asked(temp_show, tmp_path):
    final = [row(n, "SUNNY", "SUNNY", "auto") for n in range(1, 10)]
    final[4] = row(5, "MJ", "MJ", "low", ko="한별아 가자")
    final[6] = row(7, "TOTO", "TOTO", "low", ko="형 나 무서워")

    def ask(prompt, schema, model):
        if "issues" in schema["properties"]:
            return {
                "issues": [
                    {
                        "n": 5,
                        "current": "MJ",
                        "proposed": "SY",
                        "kind": "호칭",
                        "evidence_ko": "한별아",
                        "confidence": "alta",
                    },
                    {
                        "n": 7,
                        "current": "TOTO",
                        "proposed": "BAD CODE!",
                        "kind": "기타",
                        "evidence_ko": "x",
                        "confidence": "alta",
                    },
                    {
                        "n": 1,
                        "current": "SUNNY",
                        "proposed": "SY",
                        "kind": "기타",
                        "evidence_ko": "x",
                        "confidence": "alta",
                    },
                ]
            }, {}
        return {
            "verdicts": [{"n": 5, "agree": True, "speaker": "SY", "reason_ko": "맞음"}]
        }, {}

    out, report = speaker_critic.run(
        tmp_path, [dict(r) for r in final], ask=ask, log=lambda m: None
    )
    assert report["found"] == 1  # invalid code and settled line 1 are ignored
    assert out[4]["speaker"] == "MJ" and "critic_doubt" in out[4]["flags"]
    out, report = speaker_critic.run(
        tmp_path / "b",
        [dict(r) for r in final],
        ask=ask,
        log=lambda m: None,
        change=True,
    )
    assert out[4]["speaker"] == "SY" and report["changed"][0]["from"] == "MJ"

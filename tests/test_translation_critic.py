from ct.review import review_list
from ct.translation import translation_critic


def row(n, es, ko="여기는 깨끗해요", speaker="SUNNY"):
    return {
        "n": n,
        "speaker": speaker,
        "es": es,
        "ko": ko,
        "en": "",
        "flags": [],
        "voice_guess": speaker,
        "voice_level": "auto",
    }


def tpl(n, seconds):
    return {
        "n": n,
        "start_ms": 0,
        "end_ms": int(seconds * 1000),
        "start": "00:00:00,000",
        "end": "00:00:01,000",
    }


def fake_ask(prompt, schema, model):
    props = schema["properties"]
    if "issues" in props:
        return {
            "issues": [
                {
                    "n": 1,
                    "kind": "sentido",
                    "problem_ko": "뜻이 다름",
                    "confidence": "alta",
                },
                {
                    "n": 2,
                    "kind": "sentido",
                    "problem_ko": "취향",
                    "confidence": "media",
                },
            ]
        }, {}
    if "verdicts" in props:
        return {
            "verdicts": [
                {
                    "n": 1,
                    "agree": True,
                    "es": "Aquí está muy limpio.",
                    "reason_ko": "맞음",
                },
                {"n": 2, "agree": False, "es": "Vamos.", "reason_ko": "오류 아님"},
            ]
        }, {}
    return {
        "rows": [
            {"n": 3, "es": "Ya."},
            {"n": 4, "es": "Esto sigue siendo larguísimo de verdad"},
        ]
    }, {}


def test_only_verified_fixes_change_lines_and_are_listed_first(temp_show, tmp_path):
    final = [
        row(1, "¿Hay un problema?"),
        row(2, "Vamos."),
        row(3, "Bueno, ya, ya, ya, ya llegamos"),
        row(4, "Larguísimo de verdad"),
    ]
    template = [tpl(1, 2), tpl(2, 2), tpl(3, 0.5), tpl(4, 0.5)]
    out, report = translation_critic.run(
        tmp_path, final, template, ask=fake_ask, log=lambda m: None
    )
    assert (
        out[0]["es"] == "Aquí está muy limpio."
        and out[0]["es_before_critic"] == "¿Hay un problema?"
    )
    assert out[1]["es"] == "Vamos." and report["rejected"] == [2]
    assert (
        out[2]["es"] == "Bueno, ya, ya, ya, ya llegamos"
    )  # length fit is off by default
    listed = {i["n"]: i for i in review_list.build(out, template, [])}
    assert listed[1]["priority"] == 1 and "번역 비평" in listed[1]["reasons"]


def test_length_fit_keeps_only_lines_that_really_fit(temp_show, tmp_path):
    final = [
        row(3, "Bueno, ya, ya, ya, ya llegamos"),
        row(4, "Larguísimo de verdad, muchísimo"),
    ]
    template = [tpl(3, 0.5), tpl(4, 0.5)]
    out, report = translation_critic.run(
        tmp_path, final, template, ask=fake_ask, log=lambda m: None, fit=True
    )
    assert out[0]["es"] == "Ya." and "shortened" in out[0]["flags"]
    assert out[1]["es"] == "Larguísimo de verdad, muchísimo" and report[
        "not_fitted"
    ] == [4]

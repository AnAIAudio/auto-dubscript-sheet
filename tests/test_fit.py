import json

from ct.review import review_list
from ct.translation import fit

LONG = "Bueno, entonces vamos a ir todos juntos."  # 40 chars


def row(n, es):
    return {
        "n": n,
        "speaker": "SUNNY",
        "es": es,
        "ko": "다 같이 가자",
        "en": "",
        "flags": [],
        "voice_guess": "SUNNY",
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


def episode():
    final = [
        row(1, LONG),
        row(2, LONG + " "),
        row(3, LONG + "  "),
        row(4, LONG + "   "),
        row(5, LONG),
        row(6, "Sí."),
    ]
    template = [tpl(1, 1), tpl(2, 1), tpl(3, 1), tpl(4, 1), tpl(5, 0.3), tpl(6, 1)]
    return final, template


def fake_ask(calls):
    def ask(prompt, schema, model=None):
        calls.append(prompt)
        if "verdicts" in schema["properties"]:
            sent = [
                json.loads(line)["n"]
                for line in prompt.splitlines()
                if line.startswith('{"n"')
            ]
            assert sent == [1, 2]  # only lines that really fit get the meaning check
            return {
                "verdicts": [
                    {"n": 1, "same": True, "reason_ko": "같음"},
                    {"n": 2, "same": False, "reason_ko": "'다 같이'가 빠짐"},
                ]
            }, {}
        return {
            "rows": [
                {"n": 1, "es": "Vamos todos juntos."},
                {"n": 2, "es": "Vamos."},
                {"n": 3, "es": ""},
                {"n": 4, "es": "Bueno, entonces vamos todos ya."},
            ]
        }, {}

    return ask


def test_candidates_leave_too_short_slots_to_a_person(temp_show):
    final, template = episode()
    fixable, slot = fit.candidates(final, template)
    assert [r["n"] for r, _ in fixable] == [1, 2, 3, 4] and [
        r["n"] for r, _ in slot
    ] == [5]
    assert fixable[0][1] == 25  # shortened to the rule limit, not lower


def test_only_checked_lines_that_fit_are_kept(temp_show, tmp_path):
    final, template = episode()
    calls = []
    out, report = fit.run(
        tmp_path, final, template, ask=fake_ask(calls), log=lambda m: None
    )
    by = {r["n"]: r for r in out}
    assert (
        by[1]["es"] == "Vamos todos juntos."
        and by[1]["es_before_fit"] == LONG
        and "shortened" in by[1]["flags"]
    )
    assert (
        by[2]["es"] == LONG + " " and "shortened" not in by[2]["flags"]
    )  # meaning check said no
    assert (
        by[3]["es"] == LONG + "  "
        and by[4]["es"] == LONG + "   "
        and by[5]["es"] == LONG
    )
    assert [k["n"] for k in report["kept"]] == [1] and [
        k["n"] for k in report["rejected"]
    ] == [2]
    assert (
        report["gave_up"] == [3]
        and report["still_over"] == [4]
        and report["slot_too_short"] == [5]
    )
    assert len(calls) == 2
    fit.run(tmp_path, episode()[0], template, ask=fake_ask(calls), log=lambda m: None)
    assert len(calls) == 2  # second run from the cache
    item = [i for i in review_list.build(out, template, []) if i["n"] == 1][0]
    assert item["priority"] == 3 and LONG in json.dumps(item, ensure_ascii=False)

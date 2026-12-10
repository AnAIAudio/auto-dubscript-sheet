import pytest
from openpyxl import load_workbook

from ct.pipeline import inputs
from ct.review import review_list
from ct.transcription.timecode import format_ms
from ct.translation import rules
from ct.workbooks import export
from tests.test_steps_1_3 import make_template


def codes(text, speaker="SUNNY"):
    return {
        i["code"] for i in rules.check_row({"n": 1, "speaker": speaker, "es": text})
    }


# ---------- step 9 ----------


def test_forbidden_interjection_vs_verb():
    assert "forbidden" in codes("¡Vaya, qué vista!")
    assert "forbidden" in codes("Vaya. Qué alto.")
    assert codes("Que te vaya bien.") == {"forbidden_maybe"}


def test_forbidden_words_names_and_usted():
    assert "forbidden" in codes("¡Guau, hermano!")
    assert "wrong_name" in codes("Oye, Min-joon, ven.")
    assert "forbidden" in codes(
        "Minjoon, ven."
    )  # listed as forbidden, not double-counted
    assert codes("¿Usted quiere más, señor?") == {"usted"}
    assert codes("¡Salud, Min-jun!") == set()
    assert codes("¡Şerefe, Min-jun!") == {
        "untranslated"
    }  # 2026-11-29: toasts in Turkish go in Spanish too


@pytest.mark.parametrize(
    "speaker, text, ok",
    [
        ("SUNNY", "Hola", True),
        ("GUÍA", "Hola", True),
        ("MESERO 2", "Hola", True),
        ("Mesero", "Hola", False),
        ("GUIA", "Hola", False),
        ("", "Hola", False),
        ("", "(Canción de fondo)", True),
    ],
)
def test_speaker_values(speaker, text, ok):
    assert rules.valid_speaker(speaker, text) is ok


def test_reference_sheet_style_errors_are_counted():
    rows = [
        {"n": 1, "speaker": "", "es": "Hola"},
        {"n": 2, "speaker": "SY", "es": "¡Vaya!"},
    ]
    template = [
        {"n": 1, "start_ms": 0, "end_ms": 1000},
        {"n": 2, "start_ms": 1000, "end_ms": 2000},
    ]
    _, summary = rules.check(rows, template)
    assert summary["errors"] == 2 and summary["by_code"] == {
        "bad_speaker": 1,
        "forbidden": 1,
    }


# ---------- step 10 ----------


def test_export_fills_only_speaker_and_text(tmp_path):
    times = [(1000, 2000), (3000, 4500), (5000, 6000)]
    template = make_template(
        tmp_path / "t.xlsx",
        [
            (i, None, format_ms(a), format_ms(b), f"English {i}")
            for i, (a, b) in enumerate(times, 1)
        ],
    )
    lines = inputs.read_template(template)
    final = [
        {"n": 1, "speaker": "SUNNY", "es": "Hola"},
        {"n": 2, "speaker": "MESERO 1", "es": "¿Mesa para cuatro?"},
        {"n": 3, "speaker": "", "es": "(Canción de fondo)"},
    ]
    target, info = export.export(tmp_path, template, lines, final, 7)
    assert target.name == "Sample_Show_EP07_FINAL.xlsx" and info["cells_written"] == 6
    ws = load_workbook(target)["SRT"]
    assert [c.value for c in ws[1]][:5] == list(inputs.HEADER)
    assert [[c.value for c in row][:5] for row in ws.iter_rows(min_row=2)] == [
        [1, "SUNNY", "00:00:01,000", "00:00:02,000", "Hola"],
        [2, "MESERO 1", "00:00:03,000", "00:00:04,500", "¿Mesa para cuatro?"],
        [3, None, "00:00:05,000", "00:00:06,000", "(Canción de fondo)"],
    ]
    # readable layout: wide text column, wrapped, top-aligned, header frozen (values above are unchanged)
    assert (
        ws.column_dimensions["E"].width == 80 and ws.column_dimensions["B"].width == 16
    )
    assert (
        ws["E2"].alignment.wrap_text
        and ws["A2"].alignment.vertical == "top"
        and not ws["A2"].alignment.wrap_text
    )
    assert ws.freeze_panes == "A2"


def test_export_refuses_bad_speaker(tmp_path):
    template = make_template(
        tmp_path / "t.xlsx", [(1, None, "00:00:01,000", "00:00:02,000", "x")]
    )
    lines = inputs.read_template(template)
    with pytest.raises(export.ExportError):
        export.export(
            tmp_path, template, lines, [{"n": 1, "speaker": "Mesero", "es": "Hola"}], 1
        )


# ---------- step 11 ----------


def test_review_priorities():
    template = [
        {"n": i, "start": "x", "end": "y", "start_ms": 0, "end_ms": 2000}
        for i in range(1, 6)
    ]
    base = {"es": "Hola", "ko": "안녕", "en": "", "speaker_reason": "", "flags": []}
    final = [
        {
            **base,
            "n": 1,
            "speaker": "SUNNY",
            "voice_guess": "SUNNY",
            "voice_level": "auto",
        },  # not listed
        {
            **base,
            "n": 2,
            "speaker": "SUNNY",
            "voice_guess": "SUNNY",
            "voice_level": "low",
        },  # 2
        {
            **base,
            "n": 3,
            "speaker": "MESERO 1",
            "voice_guess": "SY",
            "voice_level": "mid",
        },  # 1
        {
            **base,
            "n": 4,
            "speaker": "TOTO",
            "voice_guess": "TOTO",
            "voice_level": "mid",
        },  # 3 -> 1 by Gemini
        {
            **base,
            "n": 5,
            "speaker": "SY",
            "voice_guess": "SY",
            "voice_level": "mid",
        },  # 3
    ]
    items = review_list.build(
        final, template, [], gemini={4: {"speaker": "MJ", "reason": "목소리"}}
    )
    assert [(i["n"], i["priority"]) for i in items] == [(3, 1), (4, 1), (2, 2), (5, 3)]
    assert "Gemini" in items[1]["reasons"]


def test_lowercase_vaya_exclamation_and_ustedes():
    assert "forbidden" in codes("¡vaya, qué susto!")
    assert codes("No vaya a ser que llueva.") == {"forbidden_maybe"}
    assert (
        codes("¿Ustedes ya comieron?") == set()
    )  # plural "you" is normal Mexican Spanish
    assert codes("¿Usted ya comió, señor?") == {"usted"}


def test_codes_in_lines_and_untranslated_lines_are_errors(temp_show, monkeypatch):
    from ct.shows import show
    from ct.translation import rules

    profile = show.current().profile
    profile["cast"][1]["code"] = "M.J"
    monkeypatch.setattr(
        rules, "compiled", lambda: rules._compiled.__wrapped__(show.current().slug, ())
    )

    def codes(row):
        return {
            i["code"] for i in rules.check_row({"speaker": "SUNNY", "en": "", **row})
        }

    assert "code_in_text" in codes({"n": 1, "es": "¡M.J, ven acá!"})
    assert "code_in_text" not in codes({"n": 2, "es": "¡Min-jun, ven acá!"})
    assert "untranslated" in codes(
        {"n": 3, "es": "Thank you so much!", "en": "Thank you so much!"}
    )
    assert "untranslated" not in codes(
        {"n": 4, "es": "OK", "en": "OK"}
    )  # too short to judge
    assert "untranslated" not in codes(
        {"n": 5, "es": "¡Muchas gracias!", "en": "Thank you so much!"}
    )


def test_foreign_words_left_in_a_line_are_errors(temp_show):
    from ct.translation import rules

    found = [
        i["message"]
        for i in rules.check_row(
            {"n": 1, "speaker": "SUNNY", "es": "¡Teşekkür ederim! Ok, thank you."}
        )
    ]
    assert any("Teşekkür ederim" in m for m in found) and any(
        "Thank you" in m for m in found
    )
    assert not any(
        "'Teşekkür'" in m for m in found
    )  # the longer phrase is reported once
    assert not rules.check_row({"n": 2, "speaker": "SUNNY", "es": "Ok, vamos."})


def test_priority_one_is_capped_at_twenty_riskiest_open_lines(temp_show):
    from ct.review import review_list

    rows = [
        {
            "n": n,
            "speaker": "SUNNY",
            "es": "Hola",
            "ko": "안녕",
            "en": "",
            "flags": ["caption_disagrees"],
            "voice_guess": "SUNNY",
            "voice_level": "auto",
            "caption": "자막 색: TOTO",
        }
        for n in range(1, 31)
    ]
    rows.append(
        {
            "n": 31,
            "speaker": "",
            "es": "(Canción de fondo)",
            "ko": "",
            "en": "",
            "flags": [],
            "voice_guess": "",
            "voice_level": "low",
        }
    )
    tpl = [
        {"n": n, "start": "00:00:01,000", "end": "00:00:02,000", "time_flags": []}
        for n in range(1, 32)
    ]
    issues = [
        {"n": 30, "level": "error", "code": "forbidden", "message": "금지어 Guau"}
    ]
    items = review_list.build(rows, tpl, issues, done={1, 2, 3})
    first = [i["n"] for i in items if i["priority"] == 1]
    assert (
        len([n for n in first if n not in {1, 2, 3}]) == 20 and 30 in first
    )  # an error always stays
    assert {1, 2, 3} <= set(first)  # reviewed lines do not take a slot
    assert (
        next(i for i in items if i["n"] == 31)["priority"] == 2
    )  # a song line is not priority 1
    assert (
        "1순위 최대 20줄이라 2순위로"
        in next(i for i in items if i["n"] == 29)["reasons"]
    )


def test_caption_only_lines_have_no_speaker():
    from ct.translation import rules

    assert rules.caption_only("(Día 1)") and rules.caption_only("(Lunes), (Seúl)")
    assert not rules.caption_only(
        "(A la mañana siguiente), ¡Vamos!"
    ) and not rules.caption_only("Hola")
    assert rules.valid_speaker("", "(Día 1)") and not rules.valid_speaker("", "Hola")


def test_on_screen_text_does_not_count_for_length():
    from ct.translation import rules

    assert rules.spoken("(A la mañana siguiente), ¡Vamos!") == "¡Vamos!"
    assert rules.spoken("(Día 1)") == ""
    assert rules.caption_prefix("(A), (B), Hola") == ("(A), (B), ", "Hola")
    assert rules.caption_prefix("Hola (A)") is None

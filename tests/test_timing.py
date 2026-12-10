from openpyxl import load_workbook

from ct.pipeline import inputs
from ct.transcription import timing
from ct.transcription.timecode import format_ms
from ct.workbooks import export
from tests.test_steps_1_3 import make_template


def speech_and_rows(count=400, shift=lambda ms: 0, seed=3):
    """Irregular speech (like real dialogue) and template rows that sit `shift(ms)` away from it."""
    import random

    rng = random.Random(seed)
    words, rows, t = [], [], 1000
    for i in range(count):
        length = rng.randint(600, 3500)
        words.append({"word": "말", "start_ms": t, "end_ms": t + length})
        s = shift(t)
        rows.append(
            {
                "n": i + 1,
                "excel_row": i + 2,
                "start_ms": t + s,
                "end_ms": t + length + s,
                "start": format_ms(t + s),
                "end": format_ms(t + length + s),
            }
        )
        t += length + rng.randint(150, 2500)
    asr = {
        "segments": [
            {
                "start_ms": w["start_ms"],
                "end_ms": w["end_ms"],
                "text": "말",
                "flags": [],
                "words": [w],
            }
            for w in words
        ]
    }
    return rows, asr, words


def test_unshifted_template_is_left_alone():
    rows, asr, _ = speech_and_rows()
    fixed, report = timing.correct(rows, asr)
    assert all(
        f["start"] == r["start"] and f["end"] == r["end"] for f, r in zip(fixed, rows)
    )
    assert not report["big_shift"]


def test_shift_that_changes_midway_is_recovered():
    rows, asr, words = speech_and_rows(shift=lambda ms: 1200 if ms < 400_000 else 2500)
    fixed, report = timing.correct(rows, asr)
    errors = [abs(f["start_ms"] - w["start_ms"]) for f, w in zip(fixed, words)]
    wrong = [f for f, e in zip(fixed, errors) if e > 500]
    assert sorted(errors)[len(errors) // 2] <= 20
    assert len(wrong) <= len(rows) * 0.05 and all(
        f["time_flags"] for f in wrong
    )  # misses are flagged


def test_export_writes_corrected_times_only_where_moved(tmp_path):
    template = make_template(
        tmp_path / "t.xlsx",
        [
            (1, None, "00:00:01,000", "00:00:02,000", "x"),
            (2, None, "00:00:03,000", "00:00:04,000", "y"),
        ],
    )
    lines = inputs.read_template(template)
    lines[1] = {
        **lines[1],
        "template_start": lines[1]["start"],
        "template_end": lines[1]["end"],
        "start": "00:00:02,800",
        "end": "00:00:03,800",
    }
    final = [
        {"n": 1, "speaker": "SUNNY", "es": "Hola"},
        {"n": 2, "speaker": "SY", "es": "Va"},
    ]
    target, info = export.export(tmp_path, template, lines, final, 2)
    rows = [
        [c.value for c in r][:4]
        for r in load_workbook(target)["SRT"].iter_rows(min_row=2)
    ]
    assert rows == [
        [1, "SUNNY", "00:00:01,000", "00:00:02,000"],
        [2, "SY", "00:00:02,800", "00:00:03,800"],
    ]
    assert info["times_changed"] == 2

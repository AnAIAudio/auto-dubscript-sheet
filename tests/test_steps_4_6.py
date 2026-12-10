import numpy as np

from ct.speakers import speaker
from ct.speakers.voice import window
from ct.transcription import attach
from ct.transcription.timecode import format_ms


def make_rows(times, texts=None):
    return [
        {
            "n": i,
            "start": format_ms(a),
            "end": format_ms(b),
            "start_ms": a,
            "end_ms": b,
            "text": (texts or {}).get(i, f"línea {i}"),
        }
        for i, (a, b) in enumerate(times, 1)
    ]


def make_asr(sentences):
    """sentences: list of [(word, start_ms, end_ms), ...] -> asr dict like asr_groq.run output."""
    segments = []
    for words in sentences:
        segments.append(
            {
                "start_ms": words[0][1],
                "end_ms": words[-1][2],
                "text": " ".join(w for w, _, _ in words),
                "flags": [],
                "words": [{"word": w, "start_ms": a, "end_ms": b} for w, a, b in words],
            }
        )
    return {"segments": segments}


def regular_rows(count=60, shift=0):
    times = [(i * 4000 + 1000, i * 4000 + 3000) for i in range(count)]
    words = [
        [("말", a + shift, a + 900 + shift), ("했어", a + 1000 + shift, b + shift)]
        for a, b in times
    ]
    return make_rows(times), make_asr(words)


# ---------- step 4 ----------


def test_offset_measured():
    rows, asr = regular_rows(shift=300)
    words = attach.all_words(asr)
    assert abs(attach.measure_offset(rows, words) - 300) <= attach.RES_MS


def test_every_row_gets_its_words_and_template_is_untouched():
    rows, asr = regular_rows()
    before = [dict(r) for r in rows]
    attached, report = attach.attach(rows, asr)
    assert rows == before
    assert (
        all(a["ko"] == "말 했어" for a in attached) and report["unassigned_words"] == 0
    )
    assert [(a["n"], a["start"], a["end"]) for a in attached] == [
        (r["n"], r["start"], r["end"]) for r in rows
    ]


def test_orphan_word_follows_its_sentence_and_bad_time_is_clamped():
    rows, asr = regular_rows()
    # Whisper put the first word of row 1 at 0 ms (seen on EP02); it must still join row 1.
    asr["segments"][0]["words"].insert(
        0, {"word": "조합이", "start_ms": 0, "end_ms": 0 + 200}
    )
    attached, report = attach.attach(rows, asr)
    assert attached[0]["ko"].startswith("조합이") and report["unassigned_words"] == 0
    assert attached[0]["speech_span_ms"][0] >= rows[0]["start_ms"] - attach.NEAR_MS


def test_flags_for_empty_english_and_song_rows():
    rows, asr = regular_rows()
    rows[5]["text"] = "(Canción de fondo)"
    asr["segments"][3]["words"] = [
        {"word": "Good", "start_ms": 13100, "end_ms": 13500},
        {"word": "morning", "start_ms": 13600, "end_ms": 14500},
    ]
    asr["segments"][7]["words"] = []
    attached, _ = attach.attach(rows, asr)
    assert "english" in attached[3]["flags"]
    assert "song" in attached[5]["flags"]
    assert "no_speech" in attached[7]["flags"] and attached[7]["speech_span_ms"] is None


# ---------- voice windows ----------


def test_window_widens_short_and_trims_long():
    total = 16000 * 100
    a, b = window([5000, 5300], total)
    assert b - a == 16000  # 1 s
    a, b = window([0, 20000], total)
    assert b - a == 16000 * 8  # central 8 s
    assert window([99_900, 100_000], total)[1] <= total


# ---------- step 6 ----------


def test_classify_separates_four_voices_and_ignores_self_votes():
    rng = np.random.default_rng(7)
    centres = speaker._norm(rng.normal(size=(4, 192)))
    labels = rng.integers(0, 4, size=400)
    rows = speaker._norm(
        centres[labels] + rng.normal(scale=0.08, size=(400, 192)) + 0.3
    )  # shared channel offset
    enroll_labels = np.repeat(np.arange(4), 3)
    enroll = speaker._norm(
        centres[enroll_labels] + rng.normal(scale=0.05, size=(12, 192))
    )
    scores, votes = speaker.classify(rows, enroll, enroll_labels)
    assert (votes.argmax(axis=1) == labels).mean() > 0.95
    assert (scores.argmax(axis=1) == labels).mean() > 0.95

from ct.transcription import english_ref


def test_english_words_go_to_the_row_they_fall_in():
    rows = [
        {"n": 1, "start_ms": 0, "end_ms": 1000},
        {"n": 2, "start_ms": 1000, "end_ms": 2500},
    ]
    asr = {
        "segments": [
            {
                "flags": [],
                "words": [
                    {"word": " Hello", "start_ms": 100, "end_ms": 400},
                    {"word": " everyone", "start_ms": 1200, "end_ms": 1600},
                ],
            },
            {
                "flags": ["likely_no_speech"],
                "words": [{"word": " Thanks", "start_ms": 1700, "end_ms": 1900}],
            },
        ]
    }
    assert english_ref._by_row(rows, asr) == {1: "Hello", 2: "everyone"}

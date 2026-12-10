"""Korean script (대본) with speakers, no times → text and speaker per row."""

from ct.transcription import script_ko

CAST = [
    {"code": "S.J", "name_ko": "김성주", "aliases": ["성주 씨"]},
    {"code": "H.C", "name_ko": "김희철", "aliases": []},
    {"code": "G", "name_ko": "김건", "aliases": []},
    {"code": "D.R", "name_ko": "김동록", "aliases": []},
    {"code": "D.Y", "name_ko": "구동열", "aliases": []},
]


def test_parse_speakers_continuations_and_captions():
    lines = [
        "성주\t\t안녕하세요",
        "\t\t반갑습니다",
        "영상자막\t\t<특전사>",
        "“안 되면 되게 하라”\t\t",
        "\t\t바람처럼",
        "\t\t\t대원들\t\t단결!\t",
        "희철\t\t(웃음) 좋아",
    ]
    got = script_ko.parse(lines)
    assert [(u["who"], u["text"]) for u in got] == [
        ("성주", "안녕하세요"),
        ("성주", "반갑습니다"),
        ("대원들", "단결!"),
        ("희철", "좋아"),
    ]


def test_speaker_map():
    m = script_ko.speaker_map(
        {"성주", "김건", "대원들", "주용,성주", "동렿", "희철 ", "대원"}, CAST
    )
    assert (
        m["성주"] == "S.J"
        and m["김건"] == "G"
        and m["대원들"] == "TODOS"
        and m["희철 "] == "H.C"
    )
    assert m["동렿"] == ""  # one letter from both 동록 and 동열: unknown
    assert m["대원"] == ""  # one unnamed member, not a group


def _asr(words):
    return {
        "segments": [
            {"words": [{"word": w, "start_ms": s, "end_ms": e} for w, s, e in words]}
        ]
    }


def test_align_rows_and_fill_gaps():
    utt = [
        {"who": "성주", "text": "안녕하세요 여러분"},
        {"who": "대원들", "text": "단결!"},
        {"who": "희철", "text": "좋아요"},
    ]
    asr = _asr(
        [("안녕하세요", 0, 800), ("여러분", 800, 1400), ("좋아요", 3000, 3500)]
    )  # the shout was not heard
    rows = [
        {"n": 1, "start_ms": 0, "end_ms": 1500, "ko": "", "flags": []},
        {"n": 2, "start_ms": 2000, "end_ms": 2400, "ko": "", "flags": []},
        {"n": 3, "start_ms": 2900, "end_ms": 3600, "ko": "", "flags": []},
    ]
    aligned = script_ko.align(utt, asr)
    assert [u["found"] for u in aligned] == [True, False, True]
    codes = {"성주": "S.J", "대원들": "TODOS", "희철": "H.C"}
    placed, _ = script_ko.to_rows(rows, aligned, codes)
    assert (
        placed[1]["ko"] == "안녕하세요 여러분"
        and placed[1]["speaker"] == "S.J"
        and placed[3]["speaker"] == "H.C"
    )
    guessed = script_ko.fill_gaps(rows, aligned, codes, placed)
    assert (
        guessed[2]["ko"] == "단결!"
        and guessed[2]["speaker"] == "TODOS"
        and guessed[2]["guess"]
    )

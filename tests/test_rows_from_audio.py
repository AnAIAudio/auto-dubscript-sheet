from ct.pipeline import inputs
from ct.transcription import rows_from_audio


def asr(words_by_segment):
    return {
        "segments": [
            {
                "start_ms": w[0][1],
                "end_ms": w[-1][2],
                "text": "",
                "flags": [],
                "words": [{"word": t, "start_ms": a, "end_ms": b} for t, a, b in w],
            }
            for w in words_by_segment
        ]
    }


def test_lines_split_on_pause_sentence_and_length():
    data = asr(
        [
            [
                ("안녕", 1000, 1300),
                ("하세요.", 1300, 1900),
                ("오늘은", 2000, 2400),
                ("여기", 2450, 2700),
            ],  # 문장 끝
            [("와", 4000, 4200)],  # 발화 사이의 쉼
            [
                (f"말{i}", 6000 + i * 400, 6350 + i * 400) for i in range(20)
            ],  # 쉼 없이 이어지는 긴 발화
        ]
    )
    lines = rows_from_audio.build_lines(data)
    assert (
        lines[0] == (1000, 1900)
        and lines[1] == (2000, 2700)
        and lines[2] == (4000, 4400)
    )
    assert all(b - a <= rows_from_audio.MAX_MS + 400 for a, b in lines)
    assert all(
        b2 >= a2 >= b1 for (_, b1), (a2, b2) in zip(lines, lines[1:])
    )  # 시간순으로 정렬되고 구간이 겹치지 않는다.


def test_generated_template_passes_the_format_check(tmp_path):
    data = asr([[("하나", 1000, 1500)], [("둘", 3000, 3500)]])
    path = rows_from_audio.write_template(tmp_path / "t.xlsx", data)
    rows = inputs.read_template(path)
    assert [(r["n"], r["start"], r["end"]) for r in rows] == [
        (1, "00:00:01,000", "00:00:01,500"),
        (2, "00:00:03,000", "00:00:03,500"),
    ]


def test_rows_from_srt_leave_out_cues_after_the_video(tmp_path):
    from openpyxl import load_workbook

    srt = tmp_path / "en.srt"
    srt.write_text(
        "1\n00:00:01,000 --> 00:00:02,000\nHi\n\n2\n00:00:09,000 --> 00:00:12,000\n(ad)\n",
        encoding="utf-8",
    )
    path = rows_from_audio.template_from_srt(tmp_path / "t.xlsx", srt, until_ms=8000)
    rows = list(load_workbook(path).active.iter_rows(min_row=2, values_only=True))
    assert [r[0] for r in rows] == [1] and rows[0][2] == "00:00:01,000"

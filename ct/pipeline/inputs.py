"""Step 1 · input checks. Stops early when the template, subtitles and video do not belong together."""

from openpyxl import load_workbook

from ct.core.util import media_duration_ms
from ct.transcription.srt import read_srt
from ct.transcription.timecode import is_comma_text, parse

SHEET = "SRT"
HEADER = ("번호", "화자", "시작시간", "종료시간", "텍스트1")
MIN_TIMECODE_MATCH = 0.95  # template rows whose start+end exist in the EN SRT
DURATION_SLACK_MS = 2000  # last line may end slightly after the container duration
MIN_COVERAGE = 0.80  # last line must reach at least 80% of the video


class InputError(ValueError):
    """Raised for anything that must stop the pipeline before audio is touched."""


def read_template(path):
    book = load_workbook(path, read_only=True, data_only=False)
    try:
        if SHEET not in book.sheetnames:
            raise InputError(
                f"템플릿에 '{SHEET}' 시트가 없어요 (있는 시트: {book.sheetnames})."
            )
        rows = list(book[SHEET].iter_rows(values_only=True))
    finally:
        book.close()
    if not rows or tuple((rows[0] + (None,) * 5)[:5]) != HEADER:
        raise InputError(
            f"1행 헤더가 {' | '.join(HEADER)} 이 아니에요: {rows[0][:5] if rows else '빈 시트'}"
        )
    problems, lines = [], []
    for excel_row, values in enumerate(rows[1:], start=2):
        values = tuple((values + (None,) * 5)[:5])
        if all(v is None or str(v).strip() == "" for v in values):
            continue  # trailing empty rows
        number, speaker, start, end, text = values
        expected = len(lines) + 1
        if number != expected:
            problems.append(f"{excel_row}행: 번호 {number!r} (기대값 {expected})")
        for label, value in (("시작시간", start), ("종료시간", end)):
            if not is_comma_text(value):
                problems.append(
                    f"{excel_row}행: {label} {value!r}는 텍스트 '00:00:17,260' 형식이 아님"
                )
        try:
            start_ms, end_ms = parse(start), parse(end)
        except ValueError:
            start_ms = end_ms = None
        if start_ms is not None and end_ms < start_ms:
            problems.append(f"{excel_row}행: 종료시간이 시작시간보다 빠름")
        lines.append(
            {
                "n": expected,
                "excel_row": excel_row,
                "start": start,
                "end": end,
                "start_ms": start_ms,
                "end_ms": end_ms,
                "speaker": speaker,
                "text": text,
            }
        )
    if not lines:
        raise InputError("템플릿에 대사 행이 없어요.")
    if problems:
        shown = "\n  ".join(problems[:15])
        raise InputError(
            f"템플릿 양식 오류 {len(problems)}건:\n  {shown}"
            + ("\n  ..." if len(problems) > 15 else "")
        )
    return lines


def timecode_match(lines, cues):
    cue_times = {(c["start_ms"], c["end_ms"]) for c in cues}
    matched = sum((line["start_ms"], line["end_ms"]) in cue_times for line in lines)
    return matched / len(lines), matched


def check(template, video, en_srt=None):
    """Return a report dict, or raise InputError when the inputs do not match."""
    lines = read_template(template)
    report = {
        "template": str(template),
        "rows": len(lines),
        "first_start": lines[0]["start"],
        "last_end": lines[-1]["end"],
        "warnings": [],
    }

    duration = media_duration_ms(video)
    report["video_duration_ms"] = duration
    last_end = max(line["end_ms"] for line in lines)
    if last_end > duration + DURATION_SLACK_MS:
        raise InputError(
            f"회차 불일치 의심: 템플릿 마지막 대사({lines[-1]['end']})가 영상 길이"
            f"({duration / 60000:.1f}분)보다 길어요."
        )
    if last_end < duration * MIN_COVERAGE:
        raise InputError(
            f"회차 불일치 의심: 템플릿이 영상의 {last_end / duration:.0%}까지만 덮어요 "
            f"(마지막 대사 {lines[-1]['end']}, 영상 {duration / 60000:.1f}분)."
        )

    if en_srt:
        cues = read_srt(en_srt)
        ratio, matched = timecode_match(lines, cues)
        report.update(
            srt=str(en_srt),
            srt_cues=len(cues),
            timecode_matched=matched,
            timecode_match_ratio=round(ratio, 4),
        )
        if ratio < MIN_TIMECODE_MATCH:
            raise InputError(
                f"회차 불일치: 템플릿 {len(lines)}행 중 {matched}행({ratio:.1%})만 영어 SRT와 "
                f"시간이 같아요. 기준 {MIN_TIMECODE_MATCH:.0%}. 템플릿과 SRT가 같은 회차인지 확인하세요."
            )
        if len(cues) != len(lines):
            report["warnings"].append(
                f"SRT 자막 수({len(cues)})와 템플릿 행 수({len(lines)})가 달라요."
            )
    else:
        report["warnings"].append(
            "영어 SRT가 없어 시간 일치 검사를 건너뛰었어요 (영상 길이 검사만 함)."
        )
    return lines, report

"""고객사 템플릿이 없을 때 전사 단어로 번호·시작 시간·종료 시간 행을 만든다.

자동으로 산출한 시간은 검토·시연에만 사용한다. 납품할 때는 실제 템플릿으로 다시 실행한다.
시험 회차 템플릿의 대사 길이(중앙값 1.4초, 90%가 약 4초 이하, 분당 약 20행)를 참고한다.
"""

from openpyxl import Workbook

from ct.pipeline.inputs import HEADER, SHEET
from ct.transcription.attach import all_words
from ct.transcription.timecode import format_ms

GAP_MS = 500  # 무음이 이만큼 이어지면 새 행을 시작한다.
MAX_MS = 4500  # 행이 이 길이를 넘으면 다음 단어에서 자른다.
MIN_MS = 400  # 너무 짧은 행은 이 길이까지 늘린다.
SENTENCE_END = (".", "?", "!", "…", "。", "？", "！")


def build_lines(asr):
    lines, current = [], []
    for word in all_words(asr):
        if not any(c.isalnum() for c in word["word"]):
            continue  # Whisper가 마침표 하나를 단어로 내놓기도 한다(시험 회차 322행).
        if current:
            gap = word["start_ms"] - current[-1]["end_ms"]
            length = current[-1]["end_ms"] - current[0]["start_ms"]
            ends = current[-1]["word"].rstrip().endswith(SENTENCE_END)
            if (
                gap >= GAP_MS
                or length >= MAX_MS
                or (ends and length >= 800)
                or word["segment"] != current[-1]["segment"]
                and gap >= 200
            ):
                lines.append(current)
                current = []
        current.append(word)
    if current:
        lines.append(current)
    rows, previous_end = [], 0
    for words in lines:
        start = max(words[0]["start_ms"], previous_end)
        end = max(words[-1]["end_ms"], start + MIN_MS)
        if (
            end - start > 8000
        ):  # 단어 하나의 Whisper 시간이 잘못된 경우(예: 0밀리초)
            start = end - 8000
        rows.append((start, end))
        previous_end = end
    return rows


def template_from_srt(path, srt_path, until_ms=None):
    """스페인어 초안이나 영어 SRT가 해당 영상용이면 무음으로 자르는 대신 자막 항목을 행으로 사용한다.
    until_ms 이후 시작하는 자막(영상 파일에 없는 끝 광고 등)은 제외한다.
    """
    from ct.transcription.srt import read_srt

    book = Workbook()
    ws = book.active
    ws.title = SHEET
    ws.append(list(HEADER))
    cues = [
        c for c in read_srt(srt_path) if until_ms is None or c["start_ms"] < until_ms
    ]
    for n, cue in enumerate(cues, 1):
        ws.append([n, None, format_ms(cue["start_ms"]), format_ms(cue["end_ms"]), None])
        for cell in ws[ws.max_row][2:4]:
            cell.data_type = "s"
    book.save(path)
    return path


def write_template(path, asr):
    book = Workbook()
    ws = book.active
    ws.title = SHEET
    ws.append(list(HEADER))
    for n, (start, end) in enumerate(build_lines(asr), 1):
        ws.append([n, None, format_ms(start), format_ms(end), None])
        for cell in ws[ws.max_row][2:4]:
            cell.data_type = "s"
    book.save(path)
    return path

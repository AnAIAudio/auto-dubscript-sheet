"""No-template mode: build 번호/시작시간/종료시간 rows from the transcribed words.

Used only when no client template exists. The result is NOT the client's timing, so the delivery
file made from it is for review/demo; rerun with the real template for delivery.
Line shape mimics the test episode client template: median 1.4 s, 90 % under ~4 s, ~20 lines per minute.
"""

from openpyxl import Workbook

from ct.pipeline.inputs import HEADER, SHEET
from ct.transcription.attach import all_words
from ct.transcription.timecode import format_ms

GAP_MS = 500  # a pause this long starts a new line
MAX_MS = 4500  # lines longer than this are cut at the next word
MIN_MS = 400  # very short lines are padded to this length
SENTENCE_END = (".", "?", "!", "…", "。", "？", "！")


def build_lines(asr):
    lines, current = [], []
    for word in all_words(asr):
        if not any(c.isalnum() for c in word["word"]):
            continue  # Whisper sometimes emits a lone "." as a word (test episode row 322)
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
        ):  # a single Whisper word with a broken time (e.g. at 0 ms)
            start = end - 8000
        rows.append((start, end))
        previous_end = end
    return rows


def template_from_srt(path, srt_path, until_ms=None):
    """Rows = the cues of an SRT made for this video (Spanish draft or English); better than cutting by pauses.
    Cues that start after until_ms (an ad tail the video file does not have) are left out.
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

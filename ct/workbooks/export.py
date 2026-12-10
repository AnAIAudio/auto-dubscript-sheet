"""Step 10 · delivery workbook: a copy of the template with B (화자) and E (텍스트1) filled, and C/D
(시작/종료시간) replaced only where the timecode correction moved a line to the real speech.

Writing goes through xlsx_guard.write_checked (proves nothing else in the package changed), then the
written file is re-read and compared with the template row by row (번호, 시작시간, 종료시간 identical).
Last, xlsx_layout.tidy makes it readable (column widths, wrapped text, frozen header) and the re-read runs again.
"""

from pathlib import Path

from openpyxl import load_workbook

from ct.pipeline.inputs import HEADER, SHEET
from ct.shows import show
from ct.translation import emotion, rules
from ct.workbooks import xlsx_layout
from ct.workbooks.xlsx_guard import write_checked


class ExportError(RuntimeError):
    pass


def changes_for(template_rows, final):
    by_n = {r["n"]: r for r in final}
    changes = {}
    for t in template_rows:
        row = by_n[t["n"]]
        changes[(SHEET, f"B{t['excel_row']}")] = row["speaker"]
        changes[(SHEET, f"E{t['excel_row']}")] = (
            emotion.prefix(row) + row["es"]
        )  # "[happy][shout]¡...!"
        if t.get("template_start") and t["start"] != t["template_start"]:
            changes[(SHEET, f"C{t['excel_row']}")] = t["start"]
        if t.get("template_end") and t["end"] != t["template_end"]:
            changes[(SHEET, f"D{t['excel_row']}")] = t["end"]
    return changes


def reread_check(template_path, output_path, expected_times=None):
    """Independent check of the delivered file against the template and the format rules.
    expected_times: {excel_row: (start, end)} after timecode correction; None = template times.
    """
    problems = []
    a = load_workbook(template_path, read_only=True)
    b = load_workbook(output_path, read_only=True)
    try:
        if b.sheetnames != a.sheetnames or SHEET not in b.sheetnames:
            problems.append(f"시트 구성 다름: {b.sheetnames}")
            return problems
        ra = list(a[SHEET].iter_rows(values_only=True))
        rb = list(b[SHEET].iter_rows(values_only=True))
        if tuple(rb[0][:5]) != HEADER:
            problems.append(f"헤더 다름: {rb[0][:5]}")
        if len(ra) != len(rb):
            problems.append(f"행 수 다름: 템플릿 {len(ra)} / 출력 {len(rb)}")
        for i, (x, y) in enumerate(zip(ra[1:], rb[1:]), start=2):
            want = (expected_times or {}).get(i, (x[2], x[3]))
            if x[0] != y[0] or (y[2], y[3]) != tuple(want):
                problems.append(
                    f"{i}행 번호·시간 불일치: 기대 {(x[0], *want)} → {y[:4]}"
                )
            if not isinstance(y[2], str) or not isinstance(y[3], str):
                problems.append(f"{i}행 시간이 텍스트가 아님")
            speaker, text = y[1] or "", y[4] or ""
            if not str(text).strip():
                problems.append(f"{i}행 텍스트1 빈칸")
            if not rules.valid_speaker(speaker, str(text)):
                problems.append(f"{i}행 화자 값 {speaker!r}")
    finally:
        a.close()
        b.close()
    return problems


def export(job, template, template_rows, final, episode):
    out = Path(job) / "out"
    out.mkdir(exist_ok=True)
    target = out / f"{show.current().file_prefix}_EP{episode:02d}_FINAL.xlsx"
    report = write_checked(
        Path(template),
        target,
        out / "preservation_report.json",
        changes_for(template_rows, final),
    )
    if not report["ok"]:
        raise ExportError(
            f"보존 검사 실패: {[a['errors'][:3] for a in report['attempts']]}"
        )
    times = {t["excel_row"]: (t["start"], t["end"]) for t in template_rows}
    problems = reread_check(template, target, times)
    if problems:
        raise ExportError(f"출력 재검사 실패 {len(problems)}건: {problems[:5]}")
    xlsx_layout.tidy(
        target
    )  # wider columns, wrapped text, frozen header: presentation only
    problems = reread_check(template, target, times)
    if problems:
        raise ExportError(
            f"보기 좋게 정리한 뒤 재검사 실패 {len(problems)}건: {problems[:5]}"
        )
    method = next(a["method"] for a in report["attempts"] if a["ok"])
    changes = changes_for(template_rows, final)
    return target, {
        "file": str(target),
        "writer": method,
        "cells_written": len(changes),
        "times_changed": sum(c[1][0] in "CD" for c in changes),
    }

"""10단계. 템플릿을 복사해 B열(화자)과 E열(텍스트1)을 채운다. C·D열(시작·종료 시간)은 실제 발화에 맞춰 타임코드를 보정한 행만 바꾼다.

xlsx_guard.write_checked로 지정된 셀 이외의 변경이 없는지 검증한 뒤, 파일을 다시 읽어 템플릿과 번호·시작·종료 시간을 행별로
대조한다. 마지막으로 xlsx_layout.tidy로 열 너비·자동 줄바꿈·머리글 고정을 적용하고 다시 읽어 확인한다.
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
        )  # 감정 태그가 붙은 대사 예: "[happy][shout]¡...!"
        if t.get("template_start") and t["start"] != t["template_start"]:
            changes[(SHEET, f"C{t['excel_row']}")] = t["start"]
        if t.get("template_end") and t["end"] != t["template_end"]:
            changes[(SHEET, f"D{t['excel_row']}")] = t["end"]
    return changes


def reread_check(template_path, output_path, expected_times=None):
    """납품 파일을 템플릿 및 서식 규칙과 독립적으로 대조한다.
    expected_times는 보정 후의 {엑셀 행: (시작, 종료)}이며 None이면 템플릿 시간을 사용한다.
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
    )  # 열 너비, 자동 줄바꿈, 머리글 고정 등 표시 서식만 바꾼다.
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

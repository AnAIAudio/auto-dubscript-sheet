"""Cell-level XLSX writing with a preservation check.

Ported unchanged (logic) from the old app's app/workbook.py, which had passing tests:
write only the target cells, then prove that nothing else in the package changed. Two writers are
tried in order (openpyxl, then direct XML); the first that passes verify() wins.
"""

import io
import posixpath
from collections import defaultdict
from datetime import time, timedelta
from zipfile import ZipFile

from lxml import etree
from openpyxl import load_workbook
from openpyxl.cell.cell import MergedCell
from openpyxl.utils.cell import (
    column_index_from_string,
    coordinate_from_string,
    get_column_letter,
)

from ct.core.util import dump

NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
XML = "{http://www.w3.org/XML/1998/namespace}"


def open_book(path):
    return load_workbook(path, rich_text=True)


def sheet_parts(zip_file):
    root = etree.fromstring(zip_file.read("xl/workbook.xml"))
    rels = etree.fromstring(zip_file.read("xl/_rels/workbook.xml.rels"))
    targets = {r.get("Id"): r.get("Target") for r in rels}
    return {
        s.get("name"): posixpath.normpath(
            targets[s.get(REL + "id")].lstrip("/")
            if targets[s.get(REL + "id")].startswith("/")
            else "xl/" + targets[s.get(REL + "id")]
        )
        for s in root.iter(NS + "sheet")
    }


def xml_cell_value(cell, value):
    if cell.find(NS + "f") is not None:
        raise ValueError(f"수식 셀 변경 차단 {cell.get('r')}")
    for key in ("v", "is"):
        old = cell.find(NS + key)
        if old is not None:
            cell.remove(old)
    if isinstance(value, str):
        cell.set("t", "inlineStr")
        inline = etree.Element(NS + "is")
        node = etree.SubElement(inline, NS + "t")
        node.set(XML + "space", "preserve")
        node.text = value
    else:
        node = etree.Element(NS + "v")
        if isinstance(value, (time, timedelta)):
            if cell.get("t") == "d":
                if not isinstance(value, time):
                    raise ValueError("ISO 시간 셀에 지속 시간을 쓸 수 없습니다.")
                node.text = value.isoformat(timespec="milliseconds")
            else:
                cell.set("t", "n")
                seconds = (
                    value.total_seconds()
                    if isinstance(value, timedelta)
                    else (
                        value.hour * 3600
                        + value.minute * 60
                        + value.second
                        + value.microsecond / 1e6
                    )
                )
                node.text = str(seconds / 86400)
        else:
            cell.set("t", "n")
            node.text = str(value)
        inline = node
    cell.insert(0, inline)


def xml_patch(source, output, changes):
    with ZipFile(source) as incoming, ZipFile(output, "w") as outgoing:
        parts = sheet_parts(incoming)
        edits = defaultdict(dict)
        for (sheet, cell), value in changes.items():
            edits[parts[sheet]][cell] = value
        for item in incoming.infolist():
            data = incoming.read(item)
            if desired := edits.get(item.filename):
                root = etree.fromstring(data)
                existing = {cell.get("r"): cell for cell in root.iter(NS + "c")}
                rows = {row.get("r"): row for row in root.iter(NS + "row")}
                for coordinate, value in desired.items():
                    cell = existing.get(coordinate)
                    if cell is None:
                        letters, idx = coordinate_from_string(coordinate)
                        row = rows[str(idx)]
                        cell = etree.Element(NS + "c", r=coordinate)
                        after = next(
                            (
                                other
                                for other in row
                                if other.tag == NS + "c"
                                and column_index_from_string(
                                    coordinate_from_string(other.get("r"))[0]
                                )
                                > column_index_from_string(letters)
                            ),
                            None,
                        )
                        row.insert(
                            row.index(after) if after is not None else len(row), cell
                        )
                    xml_cell_value(cell, value)
                data = etree.tostring(
                    root, encoding="UTF-8", xml_declaration=data.startswith(b"<?xml")
                )
            outgoing.writestr(item, data)


def openpyxl_patch(source, output, changes):
    wb = open_book(source)
    try:
        for (sheet, coord), value in changes.items():
            cell = wb[sheet][coord]
            if cell.data_type == "f" or isinstance(cell, MergedCell):
                raise ValueError(f"수식 또는 병합 셀 변경 차단 {sheet}!{coord}")
            cell.value = value
            if isinstance(value, str):
                cell.data_type = "s"
        temporary = io.BytesIO()
        wb.save(temporary)
    finally:
        wb.close()
    # openpyxl always updates the package's modified timestamp on save.
    with (
        ZipFile(source) as original,
        ZipFile(temporary) as generated,
        ZipFile(output, "w") as final,
    ):
        core = "docProps/core.xml"
        original_metadata = original.read(core) if core in original.namelist() else None
        for member in generated.infolist():
            final.writestr(
                member,
                (
                    original_metadata
                    if member.filename == core and original_metadata is not None
                    else generated.read(member)
                ),
            )


def blank_xml_values(data, coordinates, remove_new=()):
    root = etree.fromstring(data)
    for cell in root.iter(NS + "c"):
        key = cell.get("r")
        if key in remove_new:
            cell.getparent().remove(cell)
        elif key in coordinates:
            if "t" in cell.attrib:
                del cell.attrib["t"]
            for node in list(cell):
                if node.tag in {NS + "v", NS + "is"}:
                    cell.remove(node)
    return etree.tostring(root, method="c14n", with_comments=True)


def verify(source, output, changes):
    errors, changed_parts = [], []
    if not output.exists():
        return {
            "ok": False,
            "errors": ["출력 파일 없음"],
            "changed_parts": [],
            "target_cells": len(changes),
        }
    with ZipFile(source) as a, ZipFile(output) as b:
        a_names, b_names = set(a.namelist()), set(b.namelist())
        if a_names != b_names:
            errors.append(f"ZIP 파트 목록 다름 {sorted(a_names ^ b_names)}")
        if b.testzip():
            errors.append("ZIP CRC 오류")
        a_sheets, b_sheets = sheet_parts(a), sheet_parts(b)
        if a_sheets != b_sheets:
            errors.append("시트 파트 매핑 다름")
        part_targets = defaultdict(set)
        for sheet, coord in changes:
            part_targets[a_sheets[sheet]].add(coord)
        for part in sorted(a_names & b_names):
            aa, bb = a.read(part), b.read(part)
            if aa == bb:
                continue
            changed_parts.append(part)
            targets = part_targets[part]
            if not targets:
                errors.append(f"비대상 ZIP 파트 변경 {part}")
                continue
            original_cells = {c.get("r") for c in etree.fromstring(aa).iter(NS + "c")}
            if blank_xml_values(aa, targets) != blank_xml_values(
                bb, targets, targets - original_cells
            ):
                errors.append(f"대상 값 밖 시트 XML 변경 {part}")
    wa, wb = open_book(source), open_book(output)
    try:
        if wa.sheetnames != wb.sheetnames:
            errors.append("시트 이름 또는 순서 변경")
        for name in wa.sheetnames:
            if name not in wb:
                continue
            a, b = wa[name], wb[name]
            if a.max_row != b.max_row or a.merged_cells != b.merged_cells:
                errors.append(f"행 수 또는 병합 변경 {name}")
            for rc in a._cells.keys() | b._cells.keys():
                ac, bc = a.cell(*rc), b.cell(*rc)
                coord = f"{get_column_letter(rc[1])}{rc[0]}"
                key = name, coord
                if ac.number_format != bc.number_format or ac._style != bc._style:
                    errors.append(f"셀 서식 변경 {name}!{coord}")
                if key not in changes:
                    if ac.value != bc.value or ac.data_type != bc.data_type:
                        errors.append(f"비대상 셀 변경 {name}!{coord}")
                    continue
                expected = changes[key]
                if isinstance(expected, float) and isinstance(bc.value, (float, int)):
                    equal = abs(expected - bc.value) < 1e-12
                else:
                    equal = bc.value == expected or (
                        expected == "" and bc.value is None
                    )
                if not equal or (
                    not isinstance(expected, str) and ac.data_type != bc.data_type
                ):
                    errors.append(f"대상 값 또는 타입 불일치 {name}!{coord}")
    finally:
        wa.close()
        wb.close()
    return {
        "ok": not errors,
        "errors": errors,
        "changed_parts": changed_parts,
        "target_cells": len(changes),
    }


def write_checked(source, output, report, changes, methods=(openpyxl_patch, xml_patch)):
    attempts = []
    candidate = output.with_suffix(".candidate.xlsx")
    for method in methods:
        try:
            method(source, candidate, changes)
            result = verify(source, candidate, changes)
        except Exception as exc:
            result = {"ok": False, "errors": [str(exc)]}
        attempts.append({"method": method.__name__, **result})
        if result["ok"]:
            candidate.replace(output)
            break
        candidate.unlink(missing_ok=True)
    summary = {"ok": bool(attempts and attempts[-1]["ok"]), "attempts": attempts}
    dump(report, summary)
    return summary

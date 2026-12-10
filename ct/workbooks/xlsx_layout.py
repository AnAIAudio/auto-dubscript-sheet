"""Readable layout for the delivery workbook, applied AFTER the preservation check passed.

Only presentation changes, never a value: column widths, long lines wrapped in the text column, every cell aligned to
the top, the header row frozen. Done on the sheet XML and styles.xml directly (re-saving with openpyxl could change
other parts of a customer's template). export.py re-reads the file afterwards and compares numbers, times, speakers
and text with the template again.
"""

import copy
import shutil
import tempfile
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from lxml import etree

from ct.pipeline.inputs import SHEET

NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
Q = "{%s}" % NS
WIDTHS = {
    "A": 7,
    "B": 16,
    "C": 14,
    "D": 14,
    "E": 80,
}  # 번호 · 화자 · 시작 · 종료 · 텍스트1
WRAP = {"E"}
# order of a worksheet's first children (ECMA-376); <cols> must sit after sheetFormatPr, before sheetData
BEFORE_COLS = ["sheetPr", "dimension", "sheetViews", "sheetFormatPr"]


def _sheet_part(z):
    book = etree.fromstring(z.read("xl/workbook.xml"))
    rels = etree.fromstring(z.read("xl/_rels/workbook.xml.rels"))
    rid = next(
        s.get(f"{{{R_NS}}}id") for s in book.iter(Q + "sheet") if s.get("name") == SHEET
    )
    target = next(r.get("Target") for r in rels if r.get("Id") == rid)
    target = target.lstrip("/")
    return target if target.startswith("xl/") else "xl/" + target


def _styles(data, used):
    """Clone every style the sheet uses into a top-aligned copy and a wrapped copy; return the new XML + maps."""
    root = etree.fromstring(data)
    xfs = root.find(Q + "cellXfs")
    base = list(xfs)
    top, wrap = {}, {}
    for kind, target in (("top", top), ("wrap", wrap)):
        for s in sorted(used):
            xf = copy.deepcopy(base[s])
            for old in xf.findall(Q + "alignment"):
                xf.remove(old)
            align = etree.Element(Q + "alignment", vertical="top")
            if kind == "wrap":
                align.set("wrapText", "1")
            xf.insert(0, align)
            xf.set("applyAlignment", "1")
            xfs.append(xf)
            target[s] = len(xfs) - 1
    xfs.set("count", str(len(xfs)))
    return (
        etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True),
        top,
        wrap,
    )


def _sheet(data, top, wrap):
    root = etree.fromstring(data)
    for cell in root.iter(Q + "c"):
        col = "".join(ch for ch in cell.get("r") if ch.isalpha())
        s = int(cell.get("s", "0"))
        cell.set("s", str((wrap if col in WRAP else top)[s]))
    # frozen header row
    views = root.find(Q + "sheetViews")
    if views is None:
        views = etree.Element(Q + "sheetViews")
        root.insert(1, views)
    view = views.find(Q + "sheetView")
    if view is None:
        view = etree.SubElement(views, Q + "sheetView", workbookViewId="0")
    for old in view.findall(Q + "pane"):
        view.remove(old)
    view.insert(
        0,
        etree.Element(
            Q + "pane",
            ySplit="1",
            topLeftCell="A2",
            activePane="bottomLeft",
            state="frozen",
        ),
    )
    # column widths
    old = root.find(Q + "cols")
    if old is not None:
        root.remove(old)
    cols = etree.Element(Q + "cols")
    for i, letter in enumerate("ABCDE", 1):
        etree.SubElement(
            cols,
            Q + "col",
            min=str(i),
            max=str(i),
            width=str(WIDTHS[letter]),
            customWidth="1",
        )
    after = [child for child in root if etree.QName(child).localname in BEFORE_COLS]
    root.insert(root.index(after[-1]) + 1 if after else 0, cols)
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def tidy(path):
    """Rewrite `path` in place with the readable layout. Returns what was changed."""
    path = Path(path)
    with ZipFile(path) as z:
        part = _sheet_part(z)
        sheet = z.read(part)
        used = {
            int(c.get("s", "0")) for c in etree.fromstring(sheet).iter(Q + "c")
        } or {0}
        styles, top, wrap = _styles(z.read("xl/styles.xml"), used)
        sheet = _sheet(sheet, top, wrap)
        with tempfile.NamedTemporaryFile(
            suffix=".xlsx", delete=False, dir=path.parent
        ) as tmp:
            out_path = Path(tmp.name)
        with ZipFile(out_path, "w", ZIP_DEFLATED) as out:
            for info in z.infolist():
                data = (
                    sheet
                    if info.filename == part
                    else styles if info.filename == "xl/styles.xml" else z.read(info)
                )
                out.writestr(info, data)
    shutil.move(out_path, path)
    return {"widths": WIDTHS, "wrapped": sorted(WRAP), "frozen_header": True}

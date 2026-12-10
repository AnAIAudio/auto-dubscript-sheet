"""Final review by a second AI (Codex): the tool hands over a package, Codex returns only a list of proposed fixes.

Codex never edits the delivery sheet (numbers, times and the template format must stay exactly as they are).
1. export     ../codex_review/<show>_EPxx/ (outside this tool's folder, which Codex does not touch):
              검수용_EPxx.xlsx (every line: number, time, speaker, Spanish, Korean, English, what the speaker rests on,
              whether the speaker is locked), 작품정보.md (cast, codes, relations, style rules),
              CODEX_검수지침.md (what to look for, what never to touch, the answer format), 검수결과.xlsx (empty form).
2. import     the filled 검수결과.xlsx (or .csv) → checked row by row: the line exists, the kind is translation or
              foreign words (test episode 2026-11-29: Codex found 0 speakers, its name/tone proposals were mostly wrong, while it
              caught 13 meaning errors Claude missed and 44 untranslated words → only those two kinds are asked for).
              Accepted proposals are stored in jobs/<show>/EPxx/codex.json; nothing in the sheet changes.
3. review     every accepted proposal is a priority-1 line on the review screen with the proposal next to it;
              key C takes it, any other key keeps the person's own decision. Applying rebuilds the sheet with
              the usual rule and format checks. Lines the translation critic also fixed are marked (two AIs agree).
"""

import csv
import time
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from ct.core.util import dump, load
from ct.review import review_apply
from ct.shows import show
from ct.translation import lang, rules

OUT_ROOT = Path("/data/codex_review")
KINDS = [
    "번역",
    "외국어",
]  # measured on a test episode: speakers 0 found, names/tone mostly wrong → text only
RESULT_HEADER = ["번호", "종류", "지금", "제안", "이유", "확신"]
CONFIDENCE = ["높음", "보통"]
LOCKED_FLAGS = {"caption_ok", "caption_set_tag", "caption_set_color"}

GUIDE = """# Codex 최종 검수 지침 · {title} EP{ep:02d}

너는 한국 예능·드라마를 **멕시코 스페인어**로 더빙하는 팀의 최종 검수자야. 이 시트의 대사는 일레븐랩스로
한 줄씩 음성을 만들어 원본 영상에 넣어. 다른 AI(Claude)가 만든 시트를 두 번째 눈으로 보는 거야.
**두 가지만 봐: 번역의 뜻, 그리고 번역되지 않고 남은 외국어.** 화자·이름 철자·말투는 툴과 사람이 따로 확인하니까 보지 마.
오류만 찾아. 취향이나 문체는 고치지 마.

## 파일
- `검수용_EP{ep:02d}.xlsx`: 시트의 모든 줄. **읽기만 해. 이 파일은 고치지 마.**
- `작품정보.md`: 출연자, 관계, 말투 지침 (장면과 말뜻을 이해하는 데 써).
- `검수결과.xlsx`: **여기에만 답을 적어.** 시트 `검수결과`, 1행은 머리글 그대로. 고칠 줄이 없으면 머리글만 남겨.

## 찾을 것 (종류 칸에 이 둘 중 하나)
| 종류 | 무엇 |
|---|---|
| 번역 | 스페인어가 한국어와 뜻이 다름: 반대 뜻, 빠진 내용(무엇을·몇 개를), 없는 말을 더함, 숫자·부정·주어가 틀림, 장면과 안 맞는 말(생선 머리 → 머리카락) |
| 외국어 | 영어·현지어가 스페인어로 번역되지 않고 남음 (인사·감사·건배, 한국어로 말한 영어 단어 럭키·예스·레디 셋 고 포함) |

**외국어지만 그대로 두는 것**: Ok, Wow, 사람·장소 이름, 음식·메뉴·상품 이름(caramel macchiato, bibimbap), 멕시코에서 그대로
쓰는 말(bungee, goggles, smoothie), 프로그램 제목, 영화·노래 제목과 제목 맞히기 게임의 힌트.

## 알아 둘 것
- "한국어 원문"은 음성 인식 결과라 틀리거나 비어 있을 수 있어. 스페인어가 문맥에 맞게 바로잡았다면 오류가 아니야.
  한국어가 비어 있으면 그 줄은 판단하지 마.
- "영어"는 참고용이야. 기준은 한국어와 앞뒤 장면이야.
- 한국식 외래어: 서비스(사비스) = 가게가 공짜로 더 주는 것 → "¡Cortesía de la casa!" (servicio 아님),
  구라파 = 유럽, 파이팅 = ¡Ánimo! / ¡Vamos!

## 답 쓰는 법 (`검수결과.xlsx`)
| 칸 | 내용 |
|---|---|
| 번호 | `검수용` 파일의 번호 그대로 |
| 종류 | 번역 또는 외국어 |
| 지금 | 지금 스페인어 대사 |
| 제안 | **고친 스페인어 대사 한 줄 전체** (이름 길이는 지금 대사 그대로 둬) |
| 이유 | 한 문장, 한국어로 |
| 확신 | 높음 또는 보통 |

## 절대 하지 말 것
- 번호·시간·줄 수를 바꾸거나, 줄을 합치거나 나누기
- `검수용_EP{ep:02d}.xlsx`나 이 폴더 밖의 파일 고치기
- 길이를 맞추려고 뜻을 줄이기 (길이는 팀원이 일레븐랩스에서 맞춤)
- 화자·이름 철자·말투(tú/usted) 제안
- 확실하지 않은 제안. 오류가 없으면 빈 결과가 정답이야.
"""


def export_folder(slug, episode):
    return OUT_ROOT / f"{slug}_EP{episode:02d}"


def _basis(row):
    flags = set(row["flags"])
    if "caption_set_tag" in flags:
        return "자막 이름표"
    if "caption_set_color" in flags:
        return "자막 색"
    if "caption_ok" in flags:
        return "자막과 목소리 일치"
    if row["speaker"] == "NARRADOR":
        return "내레이션"
    if row["speaker"] and row["speaker"] not in show.known():
        return "역할(출연자 아님)"
    if row["voice_guess"] and row["voice_guess"] != row["speaker"]:
        return "내용으로 판단"
    return {"auto": "목소리 확실", "mid": "목소리 보통", "low": "목소리 약함"}.get(
        row["voice_level"], "목소리 약함"
    )


def _style_sheet(ws, widths):
    for cell in ws[1]:
        cell.font = Font(bold=True)
        cell.fill = PatternFill("solid", fgColor="DDE7F5")
    for i, width in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = width
    ws.freeze_panes = "A2"


def _show_info(current):
    p = current.profile
    lines = [
        f"# 작품정보 · {current.title} ({p.get('title_es', '')})",
        "",
        f"- 종류: {'드라마' if p.get('kind') == 'drama' else '예능'} · {p.get('program', '')}",
        "",
        "## 화자 코드 (시트의 화자 칸)",
        "대사에서는 한국어로 부른 길이 그대로 씀 (토토야 → Toto, 토토킹 → Toto King). 아래 표기는 철자 기준이야.",
        "",
        "| 코드 | 한국어 이름 | 대사 속 이름 철자 | 부르는 말 |",
        "|---|---|---|---|",
    ]
    for c in p["cast"]:
        lines.append(
            f"| {c['code']} | {c.get('name_ko', '')} | {c.get('es', '')} | {', '.join(c.get('aliases', []))} |"
        )
    lines += [
        "",
        f"- 안내자(가이드): `{current.guide_code}`",
        lang.swap(
            "- 출연자가 아닌 사람: 역할명(스페인어 대문자) + 번호, 예: `MESERO 1`, `PILOTO 1`"
        ),
        lang.swap(
            "- 내레이션: `NARRADOR` · 배경 노래 줄: 화자 빈칸 + `(Canción de fondo)`"
        ),
        f"- 출연자 아닌 사람 이름 붙이는 법: {p.get('non_cast', '')}",
        "",
        "## 관계 (말투를 정함)",
        p.get("relations", "") or "(없음)",
        "",
        "## 말투 지침 (번역에 쓴 그대로)",
        current.style(),
    ]
    return "\n".join(lines) + "\n"


def export(job, episode):
    """Write the review package; returns its folder."""
    job = Path(job)
    st = review_apply.state(job)
    if not st:
        raise ValueError("아직 최종 시트가 없어요.")
    current = show.current()
    rows = review_apply.current_rows(st)
    tpl = {t["n"]: t for t in st["template_rows"]}
    folder = export_folder(current.slug, episode)
    folder.mkdir(parents=True, exist_ok=True)

    book = Workbook()
    ws = book.active
    ws.title = "검수"
    ws.append(
        [
            "번호",
            "시작시간",
            "종료시간",
            "화자",
            lang.ko(),
            "한국어 원문",
            "영어",
            "화자 근거",
            "잠금",
            "툴 메모",
        ]
    )
    for row in rows:
        notes = []
        if row.get("context_fix"):
            notes.append(f"문맥으로 보정: {row['context_fix']}")
        if row.get("tcritic"):
            notes.append(f"번역 비평이 고침 (원래: {row.get('es_before_critic', '')})")
        if st["corrections"].get(row["n"]):
            notes.append("사람이 검토함")
        locked = bool(set(row["flags"]) & LOCKED_FLAGS) or bool(
            (st["corrections"].get(row["n"]) or {}).get("speaker")
        )
        t = tpl[row["n"]]
        ws.append(
            [
                row["n"],
                t["start"],
                t["end"],
                row["speaker"],
                row["es"],
                row["ko"],
                row.get("en", ""),
                _basis(row),
                "Y" if locked else "",
                " / ".join(notes),
            ]
        )
    for r in ws.iter_rows(min_row=2):
        for cell in r:
            cell.alignment = Alignment(wrap_text=True, vertical="top")
            if isinstance(cell.value, str):
                cell.data_type = "s"
    _style_sheet(ws, [7, 13, 13, 12, 48, 40, 36, 16, 6, 40])
    ws.auto_filter.ref = ws.dimensions
    book.save(folder / f"검수용_EP{episode:02d}.xlsx")

    result_path = folder / "검수결과.xlsx"
    if (
        not result_path.is_file()
    ):  # never overwrite answers Codex may already have written
        form = Workbook()
        ws = form.active
        ws.title = "검수결과"
        ws.append(RESULT_HEADER)
        _style_sheet(ws, [7, 9, 48, 48, 40, 7])
        kinds = DataValidation(
            type="list", formula1='"' + ",".join(KINDS) + '"', allow_blank=True
        )
        sure = DataValidation(
            type="list", formula1='"' + ",".join(CONFIDENCE) + '"', allow_blank=True
        )
        ws.add_data_validation(kinds)
        ws.add_data_validation(sure)
        kinds.add("B2:B2000")
        sure.add("F2:F2000")
        form.save(result_path)
    (folder / "작품정보.md").write_text(_show_info(current), "utf-8")
    (folder / "CODEX_검수지침.md").write_text(
        lang.adapt(GUIDE).format(title=current.title, ep=episode), "utf-8"
    )
    dump(
        job / "codex_export.json",
        {
            "folder": str(folder),
            "at": time.strftime("%Y-%m-%d %H:%M"),
            "rows_signature": load(job / "rows_signature.json"),
            "lines": len(rows),
        },
    )
    return folder


def read_results(path):
    path = Path(path)
    if path.suffix.lower() == ".csv":
        with open(path, encoding="utf-8-sig", newline="") as f:
            table = list(csv.reader(f))
    else:
        book = load_workbook(path, read_only=True, data_only=True)
        ws = book["검수결과"] if "검수결과" in book.sheetnames else book.worksheets[0]
        table = [
            ["" if c is None else str(c).strip() for c in row]
            for row in ws.iter_rows(values_only=True)
        ]
        book.close()
    if not table:
        return []
    header = [h.strip() for h in table[0]]
    missing = [h for h in RESULT_HEADER if h not in header]
    if missing:
        raise ValueError(
            f"검수결과 머리글이 달라요. 없는 칸: {', '.join(missing)} (필요: {' | '.join(RESULT_HEADER)})"
        )
    at = {h: header.index(h) for h in RESULT_HEADER}
    out = []
    for line, row in enumerate(table[1:], 2):
        cells = {
            h: (row[i].strip() if i < len(row) and row[i] else "")
            for h, i in at.items()
        }
        if any(cells.values()):
            out.append({**cells, "line": line})
    return out


def import_results(job, path):
    """Check Codex's proposals and store the usable ones (codex.json). The sheet itself does not change."""
    job = Path(job)
    st = review_apply.state(job)
    rows = {r["n"]: r for r in review_apply.current_rows(st)}
    raw_rows = {r["n"]: r for r in st["final"]["rows"]}
    accepted, rejected = [], []
    for item in read_results(path):

        def reject(why):
            rejected.append({"line": item["line"], "n": item["번호"], "why": why})

        try:
            n = int(float(item["번호"]))
        except ValueError:
            reject("번호가 숫자가 아님")
            continue
        kind, proposal = item["종류"], item["제안"]
        if n not in rows:
            reject("시트에 없는 번호")
            continue
        if kind not in KINDS:
            reject(f"받지 않는 종류 '{kind}' (번역·외국어만 받음)")
            continue
        if not proposal:
            reject("제안이 비어 있음")
            continue
        row = rows[n]
        entry = {
            "n": n,
            "kind": kind,
            "reason": item["이유"],
            "confidence": item["확신"] or "보통",
            "now": item["지금"],
            "notes": [],
        }
        text = proposal.strip()
        if text == row["es"]:
            reject("지금 대사와 같음")
            continue
        errors = [
            i["message"]
            for i in rules.check_row({"n": n, "speaker": row["speaker"], "es": text})
            if i["level"] == "error"
        ]
        if errors:
            entry["notes"].append("제안에도 규칙 오류: " + "; ".join(errors))
        entry["es"] = text
        if "tcritic_fixed" in raw_rows[n]["flags"]:
            entry["notes"].append("Claude 번역 비평도 이 줄을 고쳤음")
        if item["지금"] and item["지금"].strip() != row["es"].strip():
            entry["notes"].append(
                "Codex가 본 대사가 지금과 다름 (그 뒤 고쳐졌을 수 있음)"
            )
        accepted.append(entry)
    by_n = {}
    for entry in accepted:  # one line can get two text proposals: keep both
        slot = by_n.setdefault(entry["n"], {"n": entry["n"], "items": []})
        slot["items"].append(entry)
    result = {
        "file": Path(path).name,
        "at": time.strftime("%Y-%m-%d %H:%M"),
        "rows_signature": load(job / "rows_signature.json"),
        "lines": len(by_n),
        "accepted": len(accepted),
        "rejected": rejected,
        "suggestions": {str(n): v for n, v in sorted(by_n.items())},
        "by_kind": {
            k: sum(e["kind"] == k for e in accepted)
            for k in KINDS
            if any(e["kind"] == k for e in accepted)
        },
    }
    dump(job / "codex.json", result)
    return result


def suggestions(job):
    """{n: {"items": [...]}} for the current rows, or {} (none, or the rows changed since the import)."""
    job = Path(job)
    data = load(job / "codex.json")
    if not data or data.get("rows_signature") != load(job / "rows_signature.json"):
        return {}
    return {int(n): v for n, v in data["suggestions"].items()}


__all__ = ["export", "import_results", "read_results", "suggestions"]

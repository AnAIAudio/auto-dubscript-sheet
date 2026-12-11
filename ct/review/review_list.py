"""11단계. 검토자가 확인할 목록을 별도 파일로 만든다. 납품 시트는 지정된 서식을 유지한다.

우선순위 1: 반드시 확인할 행을 위험도(RISK)순으로 최대 20개(P1_MAX) 선정한다. 남은 규칙 오류, 자막·음성 불일치, 자동 음성 판정과 다른
화자로 변경한 행, Claude·Codex가 번역을 고친 행, 시간 급변, 역할별 첫 대사, ‘usted’·‘vaya’가 대상이다. 초과분은 우선순위 2로
보낸다.
우선순위 2: 음성 판정 신뢰도가 낮거나 한국어 전사가 없거나 문맥으로 오인식 단어를 고친 행이다.
우선순위 3: 음성 판정 신뢰도가 중간이거나 주어진 시간에 비해 대사가 긴 행이다.
다른 표시가 없는 자동 판정 행은 제외한다(시험 회차 정답 11/11). 자막 이름표·색이 같은 화자를 지목하면 음성을 다시 확인할 필요가 없다. 이름표로
정한 화자는 우선순위 3(시험 회차 정답 26/26), 색으로 정한 화자는 2, 확실한 음성 판정과 충돌하면 1로 표시한다.
"""

from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from ct.shows import show
from ct.translation import emotion, rules


def EXTRA():
    """여럿이 동시에 말하는 TODOS 같은 코드는 이름 없는 역할과 구분해 독립된 화자로 취급한다."""
    return set(show.current().checks().get("extra_codes", [])) - {"NARRADOR"}


REASON = {
    "error": "규칙 오류 (납품 전 수정 필요)",
    "gemini_disagrees": "Gemini가 다른 화자를 들음",
    "speaker_changed_auto": "목소리 확실한데 내용으로 화자 변경",
    "non_cast": "출연자 아님 (역할명·안내자)",
    "script_guess": "대본 줄을 순서로 넣음 (음성에서 못 찾음 · 원음 확인)",
    "script_missing": "대본에 없는 말 (애드리브·편집)",
    "script_changed": "대본 화자와 다르게 바꿈",
    "draft_used": "번역 없이 스페인어 초벌 그대로 (원음 확인)",
    "speaker_from_context": "화자를 앞 줄에서 이어받음 (원음 확인)",
    "song": "노래 행 (화자 빈칸)",
    "usted": "usted 사용",
    "forbidden_maybe": "'vaya' 포함 (동사면 OK)",
    "low": "목소리 판별 약함",
    "no_transcript": "한국어 받아쓰기 없음",
    "mid": "목소리 판별 보통",
    "too_long": "시간에 비해 대사 김",
    "auto_fixed": "규칙 오류를 Claude가 자동 수정함",
    "gemini_nobody": "Gemini: 말소리 없음",
    "time_near_jump": "타임코드 밀림이 바뀌는 지점 근처 · 시간 확인",
    "context_fixed": "문맥으로 대사 보정 (원음 확인)",
    "caption_set_tag": "자막 이름표로 화자 정함",
    "caption_set_color": "자막 색으로 화자 정함",
    "caption_disagrees": "자막 색과 목소리가 다름",
    "critic_doubt": "화자 비평: 대화 흐름상 다른 사람일 수 있음",
    "critic_changed": "화자 비평으로 화자 바꿈",
    "tcritic_fixed": "번역 비평으로 고침 (원음 듣고 확인)",
    "emotion_check": "감정 태그와 소리가 엇갈림 (원음 듣고 태그 확인)",
    "shortened": "길이 맞춤으로 줄임 (뜻 검증 통과 · 원래 문장과 비교)",
    "narration": "내레이션 (NARRADOR) · 정말 내레이션인지 확인",
    "caption_role": "자막에는 출연자가 아닌 사람",
    "codex": "Codex 최종 검수 제안 (C 키로 받기)",
    "codex_foreign": "Codex 최종 검수 제안 (C 키로 받기)",
}
FILL = {1: "FDE2E1", 2: "FFF2CC", 3: "EEF3FB"}
P1_MAX = 20
# 우선순위 1 사유별 실제 오류 가능성. 시험 회차에서는 이름표와 자막 색이 정확했고,
# 규칙 위반은 수정이 필요했다. Codex의 의미 수정은 약 15건 중 13건이 맞았지만 외국어 지적에는 불필요한 항목이 많았다.
# 예를 들어 bungee, goggles, 제목 단서가 있었다. 흔한 단어는 규칙으로 이미 고치며 역할의 첫 대사도 대부분 맞았다.
RISK = {
    "error": 100,
    "caption_disagrees": 60,
    "gemini_disagrees": 50,
    "caption_role": 45,
    "speaker_changed_auto": 45,
    "tcritic_fixed": 35,
    "codex": 40,
    "codex_foreign": 15,
    "time_near_jump": 30,
    "critic_doubt": 25,
    "gemini_nobody": 25,
    "usted": 20,
    "forbidden_maybe": 15,
    "non_cast": 15,
}
ROLE_CHECK_LINES = 3


def build(final, template_rows, issues, gemini=None, codex=None, done=()):
    tpl = {t["n"]: t for t in template_rows}
    by_issue = {}
    for issue in issues:
        by_issue.setdefault(issue["n"], []).append(issue)
    items, seen_roles = [], {}
    for row in final:
        n, reasons, priority, keys = row["n"], [], 4, []
        found = by_issue.get(n, [])

        def mark(key, level, detail=""):
            nonlocal priority
            reasons.append(REASON[key] + (f": {detail}" if detail else ""))
            priority = min(priority, level)
            if level == 1:
                keys.append(key)

        for issue in found:
            if issue["level"] == "error":
                mark("error", 1, issue["message"])
            elif issue["code"] in ("usted", "forbidden_maybe"):
                mark(issue["code"], 1)
            elif issue["code"] == "too_long":
                mark("too_long", 3, issue["message"])
        g = (gemini or {}).get(n)
        if g:
            heard = g["speaker"]
            if heard == "NADIE":
                mark("gemini_nobody", 1, g.get("reason", ""))
            elif (
                heard in show.known()
                and row["speaker"] in show.known()
                and heard != row["speaker"]
            ):
                mark("gemini_disagrees", 1, f"{heard} ({g.get('reason', '')})")
            elif heard == "OTRO" and row["speaker"] in show.known():
                mark("gemini_disagrees", 1, f"출연자 아님 ({g.get('reason', '')})")
        flags = set(row["flags"])
        if "time_near_jump" in tpl[n].get("time_flags", []):
            mark(
                "time_near_jump",
                1,
                f"템플릿 {tpl[n].get('template_start')} → {tpl[n]['start']}",
            )
        if "context_fixed" in flags:
            mark(
                "context_fixed", 2, row.get("context_fix", "")
            )  # 대부분 단어 하나의 오인식이므로 시간이 있을 때 들어 본다.
        confirmed = flags & {
            "caption_ok",
            "caption_set_tag",
            "caption_set_color",
        }  # 편집자가 붙인 자막으로 화자를 확정한다.
        if "speaker_changed_auto" in flags and not confirmed:
            mark(
                "script_changed" if "script" in flags else "speaker_changed_auto",
                1,
                row.get("speaker_reason", ""),
            )
        if "draft_used" in flags:
            mark("draft_used", 1)
        if "speaker_from_context" in flags:
            mark("speaker_from_context", 1)
        if "script_guess" in flags:
            mark("script_guess", 2)
        if "script_missing" in flags and row.get("ko", "").strip():
            mark("script_missing", 2)
        if row["speaker"] == "NARRADOR":
            seen_roles["NARRADOR"] = seen_roles.get("NARRADOR", 0) + 1
            if (
                seen_roles["NARRADOR"] <= ROLE_CHECK_LINES
            ):  # 내레이션이 맞는지 몇 개 행만 확인한다.
                mark("narration", 2)
        elif (
            row["speaker"] not in show.known()
            and row["speaker"] not in EXTRA()
            and row["speaker"]
        ):
            seen_roles[row["speaker"]] = seen_roles.get(row["speaker"], 0) + 1
            # 첫 대사로 역할을 확인하고 나머지는 음성만 들어 본다.
            if (
                seen_roles[row["speaker"]] <= ROLE_CHECK_LINES
            ):  # 첫 대사로 역할을 확인한 뒤 다음 대사들은 들어 본다.
                mark(
                    "non_cast",
                    1 if seen_roles[row["speaker"]] == 1 else 2,
                    row.get("speaker_reason", ""),
                )
            else:
                mark("non_cast", 2, row.get("speaker_reason", ""))
        if row["speaker"] == "" and not rules.caption_only(row["es"]):
            mark("song", 2)
        if "auto_fixed" in flags:
            mark("auto_fixed", 2, f"원래: {row.get('es_before_fix', '')}")
        if "emotion_check" in flags:
            mark(
                "emotion_check",
                2,
                f"{emotion.prefix(row) or '(태그 없음)'} · {row.get('emotion_check', '')}",
            )
        if "tcritic_fixed" in flags:
            mark(
                "tcritic_fixed",
                1,
                f"{row.get('tcritic', '')} · 원래: {row.get('es_before_critic', '')}",
            )
        if "shortened" in flags:
            mark(
                "shortened",
                3,
                f"원래: {row.get('es_before_fit') or row.get('es_before_critic', '')}",
            )
        if "critic_doubt" in flags:
            mark("critic_doubt", 1, row.get("critic", ""))
        if "critic_changed" in flags:
            mark("critic_changed", 2, row.get("critic", ""))
        if "caption_set_tag" in flags:
            mark("caption_set_tag", 3, row.get("speaker_reason", ""))
        if "caption_set_color" in flags:
            mark("caption_set_color", 2, row.get("speaker_reason", ""))
        if "caption_disagrees" in flags:
            mark("caption_disagrees", 1, row.get("caption", ""))
        if "caption_role" in flags:
            mark("caption_role", 1, row.get("caption", ""))
        cx = (codex or {}).get(n)
        open_codex = [
            c
            for c in (cx or {}).get("items", [])
            if c.get("es", "").strip() != row["es"].strip()
            and not (c["kind"] == "외국어" and "auto_fixed" in row["flags"])
        ]  # 이미 스페인어로 옮긴 대사
        for c in open_codex:
            proposal = f"화자 → {c['speaker']}" if "speaker" in c else f"→ {c['es']}"
            extra = f" ({'; '.join(c['notes'])})" if c.get("notes") else ""
            mark(
                "codex_foreign" if c["kind"] == "외국어" else "codex",
                1,
                f"[{c['kind']}·{c['confidence']}] {proposal} · {c['reason']}{extra}",
            )
        if row["voice_level"] == "low" and not confirmed:
            mark("low", 2)
        elif row["voice_level"] == "mid" and not confirmed:
            mark("mid", 3)
        if "no_transcript" in flags or not row["ko"]:
            mark("no_transcript", 2)
        if priority <= 3:
            t = tpl[n]
            items.append(
                {
                    "priority": priority,
                    "n": n,
                    "start": t["start"],
                    "end": t["end"],
                    "speaker": row["speaker"],
                    "es": row["es"],
                    "ko": row["ko"],
                    "en": row["en"],
                    "reasons": " / ".join(reasons),
                    "voice": f"{row['voice_guess']} ({row['voice_level']})",
                    "gemini": (g or {}).get("speaker", ""),
                    "claude_reason": row.get("speaker_reason", ""),
                    "codex": open_codex,
                    "risk": sum(RISK.get(k, 10) for k in set(keys))
                    + (5 if any(c["confidence"] == "높음" for c in open_codex) else 0),
                }
            )
    # 우선순위 1에는 오류 가능성이 가장 큰 소수만 남기고 나머지는 2로 보낸다(2026-11-29 검토자 요청).
    first = sorted(
        (i for i in items if i["priority"] == 1 and i["n"] not in done),
        key=lambda i: (-i["risk"], i["n"]),
    )
    for rank, item in enumerate(first):
        if rank >= P1_MAX and item["risk"] < RISK["error"]:
            item["priority"] = 2
            item["reasons"] += " / 1순위 최대 20줄이라 2순위로"
    items.sort(key=lambda x: (x["priority"], x["n"]))
    return items


def write(path, items, summary_lines):
    book = Workbook()
    ws = book.active
    ws.title = "확인목록"
    columns = [
        ("우선순위", 9),
        ("번호", 7),
        ("시작시간", 13),
        ("종료시간", 13),
        ("화자", 14),
        ("텍스트1", 48),
        ("한국어 원문", 40),
        ("영어 자막", 36),
        ("확인 이유", 48),
        ("목소리 추정", 14),
        ("Gemini", 9),
        ("Claude 화자 근거", 40),
        ("수정 화자", 12),
        ("수정 텍스트", 40),
        ("메모", 24),
    ]
    ws.append([c for c, _ in columns])
    for cell in ws[1]:
        cell.font = Font(bold=True)
    for item in items:
        ws.append(
            [
                item["priority"],
                item["n"],
                item["start"],
                item["end"],
                item["speaker"],
                item["es"],
                item["ko"],
                item["en"],
                item["reasons"],
                item["voice"],
                item["gemini"],
                item["claude_reason"],
                None,
                None,
                None,
            ]
        )
        fill = PatternFill("solid", fgColor=FILL[item["priority"]])
        for cell in ws[ws.max_row]:
            cell.fill = fill
            cell.alignment = Alignment(wrap_text=True, vertical="top")
            if isinstance(cell.value, str):
                cell.data_type = "s"
    for i, (_, width) in enumerate(columns, 1):
        ws.column_dimensions[get_column_letter(i)].width = width
    ws.freeze_panes = "C2"
    ws.auto_filter.ref = ws.dimensions
    info = book.create_sheet("요약")
    for line in summary_lines:
        info.append([line])
    info.column_dimensions["A"].width = 110
    book.save(Path(path))

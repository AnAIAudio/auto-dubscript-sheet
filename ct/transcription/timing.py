"""각 대사의 시작·종료 시간을 실제 발화에 맞춘다.

2026-11-26 결정에 따라 템플릿의 번호와 행 수를 유지하고 시간만 두 단계로 보정한다.
1. 구간 보정: 5분마다 ±8초 안에서 템플릿과 발화의 차이를 구한다. 시험 회차에서 인위적으로 준 +1.2초·+2.5초 차이를 0.03초 이내로
복원했다. 광고나 재편집 때문에 구간 중간에 시간이 바뀌면 각 행에 가장 잘 맞는 이웃 구간 보정값을 택한다.
2. 행 경계 보정(기본 꺼짐): ±0.4초 안의 첫·끝 Whisper 단어에 행 경계를 맞춘다. Whisper 단어 시각은 0.1~0.3초 흔들리고 틀릴
때도 있다(시험 회차 첫 행의 실제 17.38초가 17.66초로 이동). 사람이 만든 템플릿의 행 경계는 정밀하므로 보통은 1단계에서 파일 전체나 일부
구간의 밀림만 고친다.
"""

import numpy as np

from ct.transcription.attach import all_words
from ct.transcription.timecode import format_ms

SECTION_MS = 300_000
SEARCH_MS = 8_000
RES_MS = 10
SNAP_MS = 400
MIN_LINE_MS = 200
BOUNDARY_MS = (
    90_000  # 구간 경계에서 이 거리 이내인 행만 이웃 구간의 보정값을 사용할 수 있다.
)
APPLY_SHIFT_MS = 100  # 이보다 작은 차이는 잡음으로 보고 템플릿 시간을 유지한다.


def _mask(intervals, start, length):
    mask = np.zeros(length, dtype=np.float32)
    for a, b in intervals:
        lo, hi = (a - start) // RES_MS, (b - start) // RES_MS
        if hi > 0 and lo < length:
            mask[max(0, lo) : min(length, hi)] = 1
    return mask


def section_offset(rows, words, start, end, around=None, radius=1500):
    """발화 시각 ≈ 템플릿 시각 + 보정값이 되도록 ±SEARCH_MS 또는 주어진 값 주변의 ±radius에서 탐색한다.
    구간의 발화가 부족하면 None을 반환한다.
    """
    inside = [
        (r["start_ms"], r["end_ms"]) for r in rows if start <= r["start_ms"] < end
    ]
    spoken = [
        (w["start_ms"], w["end_ms"])
        for w in words
        if start - SEARCH_MS <= w["start_ms"] < end + SEARCH_MS
    ]
    if len(inside) < 15 or len(spoken) < 30:
        return None
    pad = SEARCH_MS // RES_MS
    length = (end - start) // RES_MS + 2 * pad
    template = _mask(inside, start - SEARCH_MS, length)
    speech = _mask(spoken, start - SEARCH_MS, length)
    core = template[pad : length - pad]
    allowed = range(-pad, pad + 1)
    if around:
        near = {
            k
            for value in around
            for k in range((value - radius) // RES_MS, (value + radius) // RES_MS + 1)
        }
        allowed = [k for k in allowed if k in near]
    best = max(allowed, key=lambda k: float(core @ speech[pad + k : length - pad + k]))
    return int(best * RES_MS)


def _overlap(row, shift, words_by_start, starts):
    a, b = row["start_ms"] + shift, row["end_ms"] + shift
    i = np.searchsorted(starts, a - 5000)
    total = 0
    while i < len(words_by_start) and words_by_start[i]["start_ms"] < b:
        w = words_by_start[i]
        total += max(0, min(b, w["end_ms"]) - max(a, w["start_ms"]))
        i += 1
    return total


def correct(rows, asr, snap=False):
    """템플릿 행에서 (시작·종료 시간을 보정한 행, 보고서)를 반환한다."""
    words = all_words(asr)
    starts = np.array([w["start_ms"] for w in words])
    duration = max([r["end_ms"] for r in rows] + [w["end_ms"] for w in words])
    sections = []
    for start in range(0, duration, SECTION_MS):
        sections.append(
            {
                "start_ms": start,
                "offset_ms": section_offset(rows, words, start, start + SECTION_MS),
            }
        )
    # 양쪽 이웃과 모두 크게 다른 보정값은 우연한 일치로 본다(시험 예: -1.2초인 두 구간 사이의 +7.5초).
    # 실제 시간 이동은 다음 구간에도 이어지므로 이 검사에서 유지된다.
    coarse = [s["offset_ms"] for s in sections]
    for i, s in enumerate(sections):
        if s["offset_ms"] is None:
            continue
        neighbours = [
            coarse[j]
            for j in (i - 1, i + 1)
            if 0 <= j < len(coarse) and coarse[j] is not None
        ]
        if neighbours and all(abs(s["offset_ms"] - n) > 1500 for n in neighbours):
            s["offset_ms"] = section_offset(
                rows,
                words,
                s["start_ms"],
                s["start_ms"] + SECTION_MS,
                around=neighbours,
            )
            s["repaired"] = True
    known = [s["offset_ms"] for s in sections if s["offset_ms"] is not None]
    fallback = int(np.median(known)) if known else 0
    for s in sections:
        s["measured"] = s["offset_ms"] is not None
        if s["offset_ms"] is None:
            s["offset_ms"] = fallback

    corrected = []
    counts = {"snapped_start": 0, "snapped_end": 0, "shift_only": 0, "unchanged": 0}
    for row in rows:
        k = min(len(sections) - 1, row["start_ms"] // SECTION_MS)
        own = sections[k]["offset_ms"]
        best, best_fit = own, _overlap(row, own, words, starts)
        position = row["start_ms"] - k * SECTION_MS
        for j, near_edge in (
            (k - 1, position < BOUNDARY_MS),
            (k + 1, SECTION_MS - position < BOUNDARY_MS),
        ):
            if near_edge and 0 <= j < len(sections) and sections[j]["offset_ms"] != own:
                fit = _overlap(row, sections[j]["offset_ms"], words, starts)
                if (
                    fit > 1.5 * best_fit + 100
                ):  # 구간 안에서 시간이 바뀌면 일치도가 뚜렷하게 더 높은 보정값만 쓴다.
                    best, best_fit = sections[j]["offset_ms"], fit
        shift = best if abs(best) >= APPLY_SHIFT_MS else 0
        a, b = row["start_ms"] + shift, row["end_ms"] + shift
        inside = [
            w
            for w in words[
                np.searchsorted(starts, a - SNAP_MS) : np.searchsorted(
                    starts, b + SNAP_MS
                )
            ]
            if w["end_ms"] > a - SNAP_MS and w["start_ms"] < b + SNAP_MS
        ]
        method = []
        if snap and inside:
            first, last = inside[0]["start_ms"], max(w["end_ms"] for w in inside)
            if abs(first - a) <= SNAP_MS:
                a = first
                method.append("snap_start")
            if abs(last - b) <= SNAP_MS:
                b = last
                method.append("snap_end")
        a = max(a, 0)
        if (
            corrected and a < corrected[-1]["end_ms"]
        ):  # 현재 행을 밀지 않고 앞 행의 끝을 자른다.
            prev = corrected[-1]
            prev["end_ms"] = max(prev["start_ms"] + MIN_LINE_MS, a)
            prev["end"] = format_ms(prev["end_ms"])
            a = max(a, prev["end_ms"])
        b = max(b, a + MIN_LINE_MS)
        if "snap_start" in method:
            counts["snapped_start"] += 1
        if "snap_end" in method:
            counts["snapped_end"] += 1
        if not method:
            counts["shift_only" if shift else "unchanged"] += 1
        corrected.append(
            {
                **row,
                "template_start_ms": row["start_ms"],
                "start_ms": a,
                "end_ms": b,
                "start": format_ms(a),
                "end": format_ms(b),
                "template_start": row["start"],
                "template_end": row["end"],
                "time_shift_ms": shift,
                "time_method": method or (["shift"] if shift else []),
                "time_moved_ms": a - row["start_ms"],
            }
        )
    for (
        c
    ) in (
        corrected
    ):  # 시험에서 오류가 남은 곳은 보정값이 바뀌는 경계 부근의 행이었다.
        k = min(len(sections) - 1, c["template_start_ms"] // SECTION_MS)
        near = [
            sections[j]["offset_ms"] for j in (k - 1, k + 1) if 0 <= j < len(sections)
        ]
        c["time_flags"] = (
            ["time_near_jump"]
            if any(abs(n - sections[k]["offset_ms"]) > 500 for n in near)
            else []
        )
    moved = sorted(abs(c["time_moved_ms"]) for c in corrected)
    report = {
        "sections": sections,
        "rows": len(corrected),
        **counts,
        "moved_median_ms": moved[len(moved) // 2] if moved else 0,
        "moved_p90_ms": moved[int(len(moved) * 0.9)] if moved else 0,
        "big_shift": any(abs(s["offset_ms"]) >= 500 for s in sections),
        "near_jump_rows": sum(bool(c["time_flags"]) for c in corrected),
    }
    return corrected, report

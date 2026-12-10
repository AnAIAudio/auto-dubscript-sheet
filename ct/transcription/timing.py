"""Timecode correction: put every line where the person actually starts and stops speaking.

Decision 2026-11-26: the delivery sheet keeps the template's 번호 and row count, but its times must
match the real speech. Two layers:
1. Section shift: every 5 minutes, find how far the template sits from the speech (±8 s search).
   Recovered a simulated +1.2 s / +2.5 s shift on a test episode to within 0.03 s.
   Each line then picks the neighbouring section shift that fits its own speech best, so a jump
   in the middle of a section (ad break, re-edit) lands on the right line.
2. Line snap (off by default): move start/end to the first/last Whisper word within ±0.4 s.
   Off because Whisper word times wobble by 0.1–0.3 s and are sometimes wrong (test episode line 1 moved
   from the true 17.38 s to 17.66 s), while a human-made template is precise line by line; what goes
   wrong in practice is the whole file or a stretch of it being shifted, which layer 1 fixes.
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
    90_000  # only lines this close to a section edge may take the neighbour's shift
)
APPLY_SHIFT_MS = 100  # shifts smaller than this are noise: keep template times


def _mask(intervals, start, length):
    mask = np.zeros(length, dtype=np.float32)
    for a, b in intervals:
        lo, hi = (a - start) // RES_MS, (b - start) // RES_MS
        if hi > 0 and lo < length:
            mask[max(0, lo) : min(length, hi)] = 1
    return mask


def section_offset(rows, words, start, end, around=None, radius=1500):
    """speech ≈ template + offset, searched in ±SEARCH_MS (or ±radius around the given values).
    None when the section has too little speech."""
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
    """rows: template rows. Returns (rows with corrected start/end, report)."""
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
    # A section far from both neighbours is a chance match (test: +7.5 s between two -1.2 s sections);
    # a real jump is shared by the following sections, so it survives this check.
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
                ):  # a jump inside the section: only a clearly better fit wins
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
        ):  # trim the previous line, never push this one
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
    ):  # lines around a change of shift are the ones the test still got wrong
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

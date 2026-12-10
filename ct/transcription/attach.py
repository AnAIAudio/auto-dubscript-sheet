"""Step 4 · attach transcribed words to template rows. Template 번호/시간 are never changed.

1. Measure how far speech sits from the template times (global and per 10-minute section).
2. Give every word to exactly one row: the row whose (shifted) window holds the word's midpoint,
   nearest centre first.
3. Record per row: Korean text, the audio span actually spoken, and flags for later steps.
"""

import re
from bisect import bisect_left

import numpy as np

RES_MS = 10  # resolution of the offset search
SEARCH_MS = 3000  # look for offsets in [-3 s, +3 s]
SECTION_MS = 600_000
WARN_OFFSET_MS = 500
EDGE_MS = 200  # a word may start/end this much outside its row
NEAR_MS = 1000  # second pass: orphan words join the nearest row within this gap
SONG = re.compile(r"♪|canci[oó]n de fondo|\(music|\(song|\bmúsica\b", re.IGNORECASE)


def all_words(asr):
    words = []
    for index, seg in enumerate(asr["segments"]):
        for w in seg["words"]:
            if w["end_ms"] > w["start_ms"] and w["word"].strip():
                words.append({**w, "segment": index})
    words.sort(key=lambda w: (w["start_ms"], w["end_ms"]))
    return words


def _mask(intervals, length):
    mask = np.zeros(length, dtype=np.float32)
    for start, end in intervals:
        mask[max(0, start // RES_MS) : max(0, end // RES_MS)] = 1
    return mask


def measure_offset(rows, words, start_ms=0, end_ms=None):
    """Shift (ms) that best lines speech up with template rows: speech ≈ template + offset."""
    end_ms = end_ms or max(r["end_ms"] for r in rows) + SEARCH_MS
    rows = [r for r in rows if start_ms <= r["start_ms"] < end_ms]
    words = [
        w for w in words if start_ms - SEARCH_MS <= w["start_ms"] < end_ms + SEARCH_MS
    ]
    if len(rows) < 20 or len(words) < 40:
        return None
    length = (end_ms + 2 * SEARCH_MS) // RES_MS
    template = _mask(
        [
            (r["start_ms"] - start_ms + SEARCH_MS, r["end_ms"] - start_ms + SEARCH_MS)
            for r in rows
        ],
        length,
    )
    speech = _mask(
        [
            (w["start_ms"] - start_ms + SEARCH_MS, w["end_ms"] - start_ms + SEARCH_MS)
            for w in words
        ],
        length,
    )
    steps = SEARCH_MS // RES_MS
    scores = [
        float(
            np.dot(template[steps:-steps], speech[steps + k : len(speech) - steps + k])
        )
        for k in range(-steps, steps + 1)
    ]
    best = int(np.argmax(scores))
    return (best - steps) * RES_MS


def hangul_ratio(text):
    letters = [c for c in text if c.isalpha()]
    return sum("가" <= c <= "힣" for c in letters) / max(1, len(letters))


def attach(rows, asr):
    words = all_words(asr)
    duration = max([r["end_ms"] for r in rows] + [w["end_ms"] for w in words])
    global_offset = measure_offset(rows, words) or 0
    sections = []
    for start in range(0, duration, SECTION_MS):
        value = measure_offset(rows, words, start, start + SECTION_MS)
        sections.append(
            {
                "start_ms": start,
                "offset_ms": value if value is not None else global_offset,
                "measured": value is not None,
            }
        )

    def offset_at(ms):
        return sections[min(len(sections) - 1, ms // SECTION_MS)]["offset_ms"]

    # Assign each word to one row.
    starts = [r["start_ms"] for r in rows]
    starts_list = list(starts)
    owner = [[] for _ in rows]
    unassigned = 0
    first = 0
    leftovers, row_of = [], {}
    word_index = {id(w): i for i, w in enumerate(words)}
    for word in words:
        middle = (word["start_ms"] + word["end_ms"]) // 2
        while (
            first < len(rows)
            and rows[first]["end_ms"] + offset_at(rows[first]["end_ms"]) + EDGE_MS
            < middle - 60_000
        ):
            first += 1
        best, best_distance = None, None
        for i in range(first, len(rows)):
            row = rows[i]
            shift = offset_at(row["start_ms"])
            lo, hi = row["start_ms"] + shift - EDGE_MS, row["end_ms"] + shift + EDGE_MS
            if lo > middle:
                break
            if lo <= middle <= hi:
                distance = abs(middle - (lo + hi) / 2)
                if best is None or distance < best_distance:
                    best, best_distance = i, distance
        if best is None:
            leftovers.append(word)
        else:
            owner[best].append(word)
            row_of[id(word)] = best
    del starts

    # Second pass for words just outside every row (Whisper word times drift, short interjections).
    for word in leftovers:
        index = word_index[id(word)]
        neighbours = [
            words[j]
            for j in (index - 1, index + 1, index - 2, index + 2)
            if 0 <= j < len(words)
            and words[j]["segment"] == word["segment"]
            and id(words[j]) in row_of
        ]
        if neighbours:  # follow the rest of its sentence
            target = row_of[id(neighbours[0])]
        else:  # nearest row within NEAR_MS
            middle = (word["start_ms"] + word["end_ms"]) // 2

            def gap(i):
                shift = offset_at(rows[i]["start_ms"])
                return max(
                    rows[i]["start_ms"] + shift - middle,
                    middle - rows[i]["end_ms"] - shift,
                    0,
                )

            at = bisect_left(starts_list, middle)
            nearby = [i for i in range(max(0, at - 3), min(len(rows), at + 3))]
            target = min(nearby, key=gap, default=None)
            if target is None or gap(target) > NEAR_MS:
                unassigned += 1
                continue
        owner[target].append(word)
        row_of[id(word)] = target
    for own in owner:
        own.sort(key=lambda w: (w["start_ms"], w["end_ms"]))

    segments = asr["segments"]
    attached = []
    for row, own in zip(rows, owner):
        text = " ".join(w["word"].strip() for w in own)
        seg_flags = sorted({f for w in own for f in segments[w["segment"]]["flags"]})
        flags = []
        template_text = str(row.get("text") or "")
        if SONG.search(template_text):
            flags.append("song")
        if not own:
            flags.append("no_speech")
        elif re.search(r"[A-Za-z]{2}", text) and hangul_ratio(text) < 0.3:
            flags.append("english")
        if any(
            f in seg_flags
            for f in (
                "low_logprob",
                "repetitive",
                "hallucination_phrase",
                "likely_no_speech",
            )
        ):
            flags.append("asr_low_conf")
        shift = offset_at(row["start_ms"])
        if (
            own
        ):  # clamp to the row window: single Whisper word times can be far off (e.g. 0 ms)
            span = [
                max(own[0]["start_ms"], row["start_ms"] + shift - NEAR_MS),
                min(max(w["end_ms"] for w in own), row["end_ms"] + shift + NEAR_MS),
            ]
            span = (
                span
                if span[1] > span[0]
                else [row["start_ms"] + shift, row["end_ms"] + shift]
            )
        else:
            span = None
        attached.append(
            {
                "n": row["n"],
                "start": row["start"],
                "end": row["end"],
                "start_ms": row["start_ms"],
                "end_ms": row["end_ms"],
                "offset_ms": offset_at(row["start_ms"]),
                "ko": text,
                "word_count": len(own),
                "speech_span_ms": span,
                "flags": flags,
                "words": [
                    {k: w[k] for k in ("word", "start_ms", "end_ms")} for w in own
                ],
            }
        )
    report = {
        "global_offset_ms": global_offset,
        "sections": sections,
        "offset_warning": abs(global_offset) > WARN_OFFSET_MS
        or any(abs(s["offset_ms"] - global_offset) > WARN_OFFSET_MS for s in sections),
        "rows": len(rows),
        "rows_with_korean": sum(
            bool(a["ko"]) and "english" not in a["flags"] for a in attached
        ),
        "words": len(words),
        "unassigned_words": unassigned,
        "flag_counts": {
            f: sum(f in a["flags"] for a in attached)
            for f in ("no_speech", "english", "song", "asr_low_conf")
        },
    }
    return attached, report

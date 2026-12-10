"""4단계. 전사 단어를 템플릿 행에 연결한다. 템플릿의 번호와 시간은 보존한다.

1. 발화 시간과 템플릿의 차이를 전체 및 10분 구간별로 측정한다.
2. 시간을 보정한 행 중 단어의 중간 시점을 포함하는 행에 한 번만 배정한다. 여러 행이 겹치면 중심이 가장 가까운 행을 고른다.
3. 각 행에 한국어 대사, 실제 발화 구간, 후속 단계에서 확인할 표시를 기록한다.
"""

import re
from bisect import bisect_left

import numpy as np

RES_MS = 10  # 시간 보정값을 탐색하는 간격
SEARCH_MS = 3000  # -3초에서 +3초까지 탐색한다.
SECTION_MS = 600_000
WARN_OFFSET_MS = 500
EDGE_MS = 200  # 단어가 행 경계 밖에서 시작하거나 끝날 수 있는 허용 범위
NEAR_MS = 1000  # 두 번째 배정에서 이 간격 안의 미배정 단어를 가장 가까운 행에 붙인다.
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
    """발화와 템플릿 행을 가장 잘 맞추는 보정값(밀리초)을 구한다. 발화 시각 ≈ 템플릿 시각 + 보정값이다."""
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

    # 단어마다 행을 하나씩 배정한다.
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

    # Whisper 시간 오차나 짧은 추임새로 모든 행의 경계에서 조금 벗어난 단어를 다시 배정한다.
    for word in leftovers:
        index = word_index[id(word)]
        neighbours = [
            words[j]
            for j in (index - 1, index + 1, index - 2, index + 2)
            if 0 <= j < len(words)
            and words[j]["segment"] == word["segment"]
            and id(words[j]) in row_of
        ]
        if neighbours:  # 같은 문장의 나머지 단어를 따라간다.
            target = row_of[id(neighbours[0])]
        else:  # NEAR_MS 이내에서 가장 가까운 행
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
        ):  # Whisper의 단어 시간이 크게 어긋날 수 있어(예: 0밀리초) 행의 시간 범위로 제한한다.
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

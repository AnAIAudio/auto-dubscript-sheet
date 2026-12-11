"""타임코드 없이 화자가 적힌 한국어 방송 대본을 시트 행별 한국어 대사와 화자로 변환한다. Claude는 사용하지 않는다.

대본은 발화 순서와 화자를, Groq 전사는 시간을 제공한다. 양쪽에서 한글·문자·숫자를 추려 difflib로 순서대로 글자를 맞춘다. 대본 단어에 일치한
전사 글자의 시간을 부여하고 해당 시간의 시트 행(스페인어 SRT 항목)에 배정한다.
- 행의 ko에는 대본 단어를, 화자에는 해당 행의 가장 많은 부분을 말한 사람을 넣는다.
- 대본 단어가 없는 행은 기존 전사를 유지하고 script_missing으로 표시한다(애드리브·편집·대본 누락).
- 음성과 일치하지 않은 대본 행은 별도로 보고한다(방송에서 잘렸거나 순서가 바뀐 경우).
대본의 ‘영상자막’ 블록은 발화가 아니므로 제외한다.
"""

import bisect
import difflib
import re
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from ct.shows import show
from ct.transcription.attach import all_words

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
CAPTION = {"영상자막", "자막", "CG", "cg"}
GROUP = {
    "대원들",
    "MC들",
    "모두",
    "다같이",
    "다 같이",
    "일동",
    "전원",
}  # ‘대원’만 적혀 있으면 이름을 알 수 없는 대원 한 명을 뜻한다.
GROUP_CODE = "TODOS"
MIN_COVERAGE = 0.3  # 대본 행을 찾았다고 판정하는 최소 글자 일치 비율
NEAR_MS = 1500  # 단어가 두 행 사이에 있고 이 거리 이내면 더 가까운 행에 붙인다.
_KEEP = re.compile(r"[가-힣A-Za-z0-9]")


def _paragraph_text(p):
    out = []
    for el in p.iter():
        if el.tag == W + "t":
            out.append(el.text or "")
        elif el.tag in (W + "tab", W + "br"):
            out.append("\t")
    return "".join(out)


def read_lines(path):
    """.docx 또는 .txt 대본의 문단을 읽는다. 화자와 대사를 구분하는 탭은 보존한다."""
    path = Path(path)
    if path.suffix.lower() == ".docx":
        root = ET.fromstring(zipfile.ZipFile(path).read("word/document.xml"))
        return [_paragraph_text(p) for p in root.find(W + "body").iter(W + "p")]
    return path.read_text("utf-8", errors="replace").splitlines()


def parse(lines):
    """대본 순서대로 [{"who": 표기된 이름, "text": 대사}]를 반환한다. ‘이름<TAB>대사’에서 화자가 바뀌며, 이름이 없으면 이전 화자의
    대사다. ‘영상자막’ 블록과 그 안의 줄은 건너뛴다.
    """
    out, who = [], None
    for raw in lines:
        s = raw.strip("\t ")
        if not s:
            continue
        parts = [x.strip() for x in re.split(r"\t+", s) if x.strip()]
        if len(parts) >= 2 and len(parts[0]) <= 12 and parts[0][0] not in "“\"'(<[":
            who, text = parts[0], " ".join(parts[1:])
        else:
            text = " ".join(parts)
        if who is None or who in CAPTION:
            continue
        text = re.sub(
            r"\([^)]*\)", " ", text
        ).strip()  # 괄호 안의 지문은 발화에서 제외한다.
        if _KEEP.search(text):
            out.append({"who": who, "text": text})
    return out


def _edits(a, b):
    return difflib.SequenceMatcher(None, a, b).ratio()


def speaker_map(names, cast):
    """대본의 본명·성 없는 이름(성주 → 김성주)·호칭을 화자 코드로 바꾼다. 단체는 TODOS, ‘주용,정원’은 첫 사람을 쓴다. 한 글자 오타는
    후보가 한 명일 때만 허용한다. 식별할 수 없으면 빈 문자열이다.
    """
    keys = {}
    for c in cast:
        full = c.get("name_ko", "")
        for k in {full, full[1:] if len(full) == 3 else full, *c.get("aliases", [])}:
            k = re.sub(r"\s*(씨|대원|마스터)$", "", k.strip())
            if k:
                keys.setdefault(k, set()).add(c["code"])
    out = {}
    for name in names:
        n = name.strip()
        first = re.split(r"[,/·&]| 그리고 ", n)[0].strip()
        if n in GROUP or first in GROUP:
            out[name] = GROUP_CODE
            continue
        codes = keys.get(first, set())
        if len(codes) != 1:
            close = {
                code
                for k, cs in keys.items()
                if len(k) == len(first) >= 2
                and _edits(k, first) >= 0.5
                and sum(a != b for a, b in zip(k, first)) == 1
                for code in cs
            }
            codes = close if len(close) == 1 else set()
        out[name] = next(iter(codes)) if len(codes) == 1 else ""
    return out


def _chars(text):
    return [(i, ch) for i, ch in enumerate(text) if _KEEP.match(ch)]


def align(utterances, asr):
    """전사에서 대본 행의 단어별 시간(밀리초)을 구한다. 행을 찾지 못했으면 None이다."""
    words = [w for w in all_words(asr) if _KEEP.search(w["word"])]
    a_chars, a_time = [], []
    for w in words:
        cs = [ch for ch in w["word"] if _KEEP.match(ch)]
        for k, ch in enumerate(cs):
            a_chars.append(ch)
            a_time.append(
                w["start_ms"] + (w["end_ms"] - w["start_ms"]) * (k + 0.5) / len(cs)
            )
    s_chars, s_owner = [], []
    for u, utt in enumerate(utterances):
        for i, ch in _chars(utt["text"]):
            s_chars.append(ch)
            s_owner.append((u, i))
    matcher = difflib.SequenceMatcher(
        None, "".join(s_chars), "".join(a_chars), autojunk=False
    )
    time_of = [None] * len(s_chars)
    for block in matcher.get_matching_blocks():
        for k in range(block.size):
            time_of[block.a + k] = a_time[block.b + k]
    result = []
    pos = 0
    for u, utt in enumerate(utterances):
        n = len(_chars(utt["text"]))
        times = time_of[pos : pos + n]
        owners = s_owner[pos : pos + n]
        pos += n
        found = sum(t is not None for t in times)
        coverage = found / n if n else 0
        tokens = []
        for m in re.finditer(r"\S+", utt["text"]):
            ts = [
                t
                for (_, i), t in zip(owners, times)
                if m.start() <= i < m.end() and t is not None
            ]
            tokens.append(
                {"text": m.group(), "ms": sorted(ts)[len(ts) // 2] if ts else None}
            )
        # 일치한 글자가 없는 단어에는 같은 행의 이웃 단어 시간을 쓴다.
        known = [k for k, t in enumerate(tokens) if t["ms"] is not None]
        for k, t in enumerate(tokens):
            if t["ms"] is None and known:
                before = [j for j in known if j < k]
                after = [j for j in known if j > k]
                if before and after:
                    t["ms"] = (tokens[before[-1]]["ms"] + tokens[after[0]]["ms"]) / 2
                else:
                    t["ms"] = tokens[(before or after)[-1 if before else 0]]["ms"]
        result.append(
            {
                **utt,
                "coverage": round(coverage, 2),
                "found": coverage >= MIN_COVERAGE,
                "tokens": tokens,
            }
        )
    return result


def to_rows(rows, aligned, codes):
    """대본 단어가 배정된 행에 {n: {"ko": 대본 대사, "speaker": 코드, "who": 이름들, "multi": bool}}를 반환한다."""
    starts = [r["start_ms"] for r in rows]
    got = {}
    unplaced = 0
    for u, utt in enumerate(aligned):
        if not utt["found"]:
            continue
        for t in utt["tokens"]:
            ms = t["ms"]
            k = bisect.bisect_right(starts, ms) - 1
            options = [j for j in (k, k + 1) if 0 <= j < len(rows)]
            best = None
            for j in options:
                r = rows[j]
                gap = (
                    0
                    if r["start_ms"] <= ms <= r["end_ms"]
                    else min(abs(ms - r["start_ms"]), abs(ms - r["end_ms"]))
                )
                if best is None or gap < best[0]:
                    best = (gap, j)
            if best is None or best[0] > NEAR_MS:
                unplaced += 1
                continue
            n = rows[best[1]]["n"]
            got.setdefault(n, []).append((u, t["text"]))
    out = {}
    for n, parts in got.items():
        weight = {}
        for u, text in parts:
            weight[u] = weight.get(u, 0) + len(text)
        lines = sorted(weight)  # 대본 순서
        main = max(lines, key=lambda u: weight[u])
        who = aligned[main]["who"]
        out[n] = {
            "ko": " ".join(text for _, text in parts),
            "speaker": codes.get(who, ""),
            "who": who,
            "multi": len({aligned[u]["who"] for u in lines}) > 1,
        }
    return out, unplaced


def fill_gaps(rows, aligned, codes, placed):
    """짧은 외침이나 겹치는 말처럼 전사에 없는 대본 행은 앞뒤에서 일치한 대사 사이의 빈 행에 순서대로 넣는다.
    음성으로 확인한 위치가 아니므로 추정값으로 표시한다.
    """
    times = [
        [t["ms"] for t in u["tokens"] if t["ms"] is not None] if u["found"] else []
        for u in aligned
    ]
    guessed = {}
    u = 0
    while u < len(aligned):
        if aligned[u]["found"]:
            u += 1
            continue
        run = []
        while u < len(aligned) and not aligned[u]["found"]:
            run.append(u)
            u += 1
        before = next((max(times[k]) for k in range(run[0] - 1, -1, -1) if times[k]), 0)
        after = next(
            (min(times[k]) for k in range(u, len(aligned)) if times[k]), float("inf")
        )
        empty = [
            r
            for r in rows
            if before <= (r["start_ms"] + r["end_ms"]) / 2 <= after
            and r["n"] not in placed
            and r["n"] not in guessed
        ]
        if not empty:
            continue
        # 빈 행에 대사를 순서대로 나눈다. 빈 행이 적으면 여러 대사가 한 행을 공유한다.
        for i, k in enumerate(run):
            row = empty[min(len(empty) - 1, i * len(empty) // len(run))]
            got = guessed.setdefault(row["n"], {"ko": [], "who": []})
            got["ko"].append(aligned[k]["text"])
            got["who"].append(aligned[k]["who"])
    return {
        n: {
            "ko": " ".join(g["ko"]),
            "speaker": codes.get(g["who"][0], ""),
            "who": g["who"][0],
            "multi": len(set(g["who"])) > 1,
            "guess": True,
        }
        for n, g in guessed.items()
    }


def apply(job, attached, asr, script_path, log=print):
    """연결한 행에 대본의 한국어 대사와 화자를 반영하고 {n: 화자 코드}와 보고서를 반환한다."""
    utterances = parse(read_lines(script_path))
    codes = speaker_map({u["who"] for u in utterances}, show.current().profile["cast"])
    aligned = align(utterances, asr)
    placed, unplaced = to_rows(attached, aligned, codes)
    guessed = fill_gaps(attached, aligned, codes, placed)
    placed = {**placed, **guessed}
    speakers, guesses = {}, {}
    for row in attached:
        got = placed.get(row["n"])
        if not got:
            row["flags"] = sorted(set(row["flags"]) | {"script_missing"})
            continue
        row["ko_asr"] = row.get("ko", "")
        row["ko"] = got["ko"]
        flags = ({"script_guess"} if got.get("guess") else {"script"}) | (
            {"script_multi"} if got["multi"] else set()
        )
        row["flags"] = sorted((set(row["flags"]) - {"no_speech"}) | flags)
        if got["speaker"]:
            (guesses if got.get("guess") else speakers)[row["n"]] = got["speaker"]
    lost = [u for u in aligned if not u["found"]]
    report = {
        "script_lines": len(utterances),
        "found": len(utterances) - len(lost),
        "rows": len(attached),
        "rows_with_script": len(placed),
        "rows_guessed": len(guessed),
        "rows_with_speaker": len(speakers),
        "words_unplaced": unplaced,
        "names": codes,
        "unknown_names": sorted(n for n, c in codes.items() if not c),
        "lost_lines": [
            {"who": u["who"], "text": u["text"][:80], "coverage": u["coverage"]}
            for u in lost
        ][:200],
    }
    log(
        f"  대본 {report['script_lines']}줄 중 음성에서 찾음 {report['found']} · 대본이 붙은 행 {report['rows_with_script']}/"
        f"{report['rows']} (그중 위치 추정 {report['rows_guessed']}) · 대본 화자 확정 {report['rows_with_speaker']}"
        + (
            f" · 모르는 이름 {report['unknown_names']}"
            if report["unknown_names"]
            else ""
        )
    )
    return speakers, guesses, report

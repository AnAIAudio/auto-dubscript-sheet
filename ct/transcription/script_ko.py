"""Korean broadcast script (대본) with speakers but no timecodes → Korean text and speaker per sheet row. No Claude.

The script says who says what, in order. The audio transcript (Groq) says when. Both are reduced to their Hangul/
letters/digits and lined up character by character (difflib, in order); every script word then gets the time of the
transcript characters it matched, and lands on the sheet row (Spanish SRT cue) whose time it falls in.
  - a row's "ko" becomes the script words in it; its speaker is the script speaker who says most of it
  - a row with no script words keeps the transcript ("script_missing": ad-lib, cut, or the script skipped it)
  - script lines that never matched the audio are reported (edited out of the broadcast or reordered)
On-screen captions in the script ("영상자막" blocks) are not speech and are left out.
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
}  # "대원" alone = one unnamed member
GROUP_CODE = "TODOS"
MIN_COVERAGE = 0.3  # a script line counts as found when this share of its characters matched the audio
NEAR_MS = 1500  # a word between two rows goes to the nearer one if it is this close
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
    """Paragraph texts of a .docx or .txt script (tabs kept: they separate speaker and line)."""
    path = Path(path)
    if path.suffix.lower() == ".docx":
        root = ET.fromstring(zipfile.ZipFile(path).read("word/document.xml"))
        return [_paragraph_text(p) for p in root.find(W + "body").iter(W + "p")]
    return path.read_text("utf-8", errors="replace").splitlines()


def parse(lines):
    """[{"who": name as written, "text": line}] in script order. "name<TAB>line" starts a speaker; a line with no name
    continues the last one; caption blocks (영상자막) and their following lines are skipped.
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
        ).strip()  # stage directions in brackets are not spoken
        if _KEEP.search(text):
            out.append({"who": who, "text": text})
    return out


def _edits(a, b):
    return difflib.SequenceMatcher(None, a, b).ratio()


def speaker_map(names, cast):
    """Script names → speaker codes. Given names (성주 → 김성주), full names, call names; a group → TODOS;
    "주용,정원" → the first; a one-letter typo only when it fits exactly one person. Unknown → "".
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
    """Time (ms) for each word of each script line, from the transcript; None when the line was not found."""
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
        # words that matched nothing take the time of their neighbours in the same line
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
    """{n: {"ko": script text, "speaker": code, "who": names, "multi": bool}} for rows that got script words."""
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
        lines = sorted(weight)  # script order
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
    """Script lines the transcript never heard (short shouts, overlaps) go, in order, into the empty rows between the
    heard lines around them. Marked as guessed: the position is inferred, not heard."""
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
        # spread the lines over the empty rows in order (several lines share a row when rows are fewer)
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
    """Puts the script's Korean and speaker on the attached rows. Returns {n: speaker code} and a report."""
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

"""Step 5-1 · read the burned-in captions: Korean variety shows often write the speaker's name before a
line ("토토킹 ⟋ 이거 일단 먼저 할까요?", "직원 ⟋ 1에서 10까지…"). When that name is there it is the
editor's own label, so it is the most reliable speaker signal the tool has.

For every line: two frames (just after the line starts, and its middle), the caption band cropped at full
resolution, read with Tesseract (Korean and English, inside the container). A name tag counts only when the caption
text after it looks like this line's own words (so a tag left on screen from the previous line is ignored).

Many shows also give each cast member their own caption colour. The colour → person map is learned per
episode from the name-tagged lines (no setup per show), then used on lines that only have a coloured caption.

Output captions.json {n: {"code": cast code or role, "how": "tag"|"color", "name"/"color_score": …, "text": caption}}.
"""

import colorsys
import difflib
import hashlib
import json
import os
import re
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from ct.core.util import dump, ffmpeg, ffmpeg_exe, load
from ct.shows import show

VERSION = 3
HUE_BINS = 12
MIN_TAGGED_PER_PERSON = (
    5  # colour learning needs this many name-tagged lines per person
)
COLOR_SIM, COLOR_MARGIN = 0.85, 0.2
MIN_CONSISTENCY = (
    0.8  # a person's tagged captions must share one colour (test episode: 0.86–0.97)
)
BAND = 0.34  # bottom part of the frame holding captions
MIN_MATCH = 0.34  # caption words vs. this line's transcript
WORKERS = max(1, int(os.environ.get("OMP_NUM_THREADS", "2")))

# cast names as they appear in captions come from the show profile (aliases); matching is fuzzy for OCR slips
SEPARATOR = re.compile(r"^\s*([가-힣A-Za-z]{1,6})\s*[/⟋⁄∕~ㅈ↗·•×✕\\|>:]\s*(.*)$")


MARGIN = 0.15  # a misread tag must be clearly closer to one person than to any other


def identify(name):
    """Caption name → cast code / role, or None."""
    name = name.strip()
    aliases = show.current().aliases
    exact = {code for code, names in aliases.items() if name in names}
    if len(exact) == 1:
        return exact.pop()
    if exact:  # the same word is an alias of two people
        return None
    scores = sorted(
        (
            (
                max(
                    difflib.SequenceMatcher(None, name, a).ratio()
                    for a in names
                    if len(a) >= 2
                ),
                code,
            )
            for code, names in aliases.items()
            if len(name) >= 2 and any(len(a) >= 2 for a in names)
        ),
        reverse=True,
    )
    if (
        scores
        and scores[0][0] >= 0.75
        and (len(scores) == 1 or scores[1][0] <= scores[0][0] - MARGIN)
    ):
        return scores[0][
            1
        ]  # clearly closest to one person (한벌이 vs 한별이 0.67 / 별이 0.8: too close → none)
    if scores and scores[0][0] >= 0.75:
        return None
    for word, role in show.current().roles.items():
        if word in name:
            return role
    return None


def _hangul(text):
    return re.sub(r"[^가-힣a-zA-Z0-9]", "", text)


def similarity(a, b):
    a, b = _hangul(a), _hangul(b)
    if not a or not b:
        return 0.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def parse(lines, ko):
    """lines: OCR lines of one frame (bottom band). Returns the best name-tag reading for this line, or None."""
    best = None
    ordered = sorted(lines, key=lambda line: -line["box"][1])  # top to bottom
    for i, line in enumerate(ordered):
        m = SEPARATOR.match(line["text"])
        if not m:
            # OCR sometimes glues the tag to the text without a separator: "김민준ㅈ…" / "토토킹" alone on a line
            for code, names in show.current().aliases.items():
                for alias in names[:1]:
                    if line["text"].startswith(alias[:-1]) and len(alias) >= 3:
                        m = (
                            None,
                            line["text"][: len(alias)],
                            line["text"][len(alias) :],
                        )
                        break
                if m:
                    break
        if not m:
            continue
        name, rest = m[1], m[2]
        code = identify(name)
        if not code:
            continue
        text = " ".join(
            [rest] + [following_line["text"] for following_line in ordered[i + 1 :]]
        ).strip()
        match = similarity(text, ko) if text else 0.0
        if not text and i + 1 == len(ordered):
            match = 0.0
        candidate = {
            "name": name,
            "code": code,
            "text": text,
            "match": round(match, 2),
            "conf": round(line["conf"], 2),
        }
        if best is None or candidate["match"] > best["match"]:
            best = candidate
    return best


def _frames(video, rows, folder):
    jobs = []
    for r in rows:
        for k, ms in enumerate(r["times"]):
            path = folder / f"{r['n']:04d}_{k}.jpg"
            if not path.is_file():
                jobs.append((ms, path))

    def grab(item):
        ms, path = item
        ffmpeg(
            "-ss",
            f"{ms / 1000:.2f}",
            "-i",
            video,
            "-frames:v",
            1,
            "-vf",
            f"crop=iw:ih*{BAND}:0:ih*{1 - BAND}",
            "-q:v",
            3,
            path,
        )

    with ThreadPoolExecutor(WORKERS) as pool:
        list(pool.map(grab, jobs))


def _ocr_image(path):
    """Convert Tesseract word boxes to text lines with bottom-left, normalized coordinates."""
    data = subprocess.run(
        ["tesseract", str(path), "stdout", "-l", "kor+eng", "--psm", "6", "tsv"],
        capture_output=True,
        encoding="utf-8",
        check=True,
    ).stdout
    lines = {}
    for raw in data.splitlines()[1:]:
        fields = raw.split("\t", 11)
        level, _, block, paragraph, line, _, x, y, w, h, confidence, text = fields
        if level == "1":
            width, height = int(w), int(h)
        if level == "5" and text.strip() and float(confidence) >= 0:
            group = lines.setdefault((block, paragraph, line), [])
            group.append(
                (
                    int(x),
                    int(y),
                    int(x) + int(w),
                    int(y) + int(h),
                    float(confidence),
                    text.strip(),
                )
            )
    result = []
    for words in lines.values():
        left, top = min(w[0] for w in words), min(w[1] for w in words)
        right, bottom = max(w[2] for w in words), max(w[3] for w in words)
        result.append(
            {
                "text": " ".join(w[5] for w in words),
                "conf": sum(w[4] for w in words) / (100 * len(words)),
                "box": [
                    left / width,
                    1 - bottom / height,
                    (right - left) / width,
                    (bottom - top) / height,
                ],
            }
        )
    return result


def _ocr(paths):
    with ThreadPoolExecutor(min(4, WORKERS)) as pool:
        return {
            path.name: lines for path, lines in zip(paths, pool.map(_ocr_image, paths))
        }


def _pixels(path):
    out = subprocess.run(
        [
            ffmpeg_exe(),
            "-v",
            "quiet",
            "-i",
            str(path),
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-",
        ],
        capture_output=True,
    ).stdout
    info = subprocess.run(
        [ffmpeg_exe(), "-hide_banner", "-i", str(path)], capture_output=True, text=True
    ).stderr
    w, h = map(int, re.search(r", (\d+)x(\d+)", info).groups())
    return np.frombuffer(out, dtype=np.uint8).reshape(h, w, 3).astype(np.float32) / 255


def hue_histogram(image, box):
    """Hue histogram of the coloured (saturated, bright) pixels of one caption line; None if it is white/plain."""
    h, w, _ = image.shape
    x, y, bw, bh = box
    part = image[
        max(0, int((1 - y - bh) * h)) : int((1 - y) * h),
        max(0, int(x * w)) : int((x + bw) * w),
    ].reshape(-1, 3)
    if not len(part):
        return None
    top, low = part.max(axis=1), part.min(axis=1)
    keep = part[((top - low) / np.maximum(top, 1e-6) > 0.45) & (top > 0.55)]
    if len(keep) < 30:
        return None
    keep = keep[:: max(1, len(keep) // 400)]
    hues = np.array([colorsys.rgb_to_hsv(*px)[0] for px in keep])
    hist = np.histogram(hues, bins=HUE_BINS, range=(0, 1))[0].astype(float)
    return hist / (np.linalg.norm(hist) or 1)


def speech_caption(lines, ko):
    """The OCR line that carries this line's own words (not a title or a comment), or None."""
    best = None
    for line in lines:
        text = SEPARATOR.sub(r"\2", line["text"])
        if len(_hangul(text)) < 2:
            continue
        score = similarity(text, ko)
        if score >= 0.5 and (best is None or score > best[0]):
            best = (score, line)
    return best[1] if best else None


def learn_colors(hists, tagged):
    """Mean caption colour per cast member from name-tagged lines. Returns {code: vector} (only well-supported ones)."""
    means = {}
    for code in show.cast():
        vs = [hists[n] for n, c in tagged.items() if c == code and n in hists]
        if len(vs) >= MIN_TAGGED_PER_PERSON:
            m = np.mean(vs, axis=0)
            m = m / (np.linalg.norm(m) or 1)
            if float(np.mean([v @ m for v in vs])) >= MIN_CONSISTENCY:
                means[code] = m
    # a colour shared by two people tells nothing: keep only distinct ones
    distinct = {
        c: v
        for c, v in means.items()
        if all(float(v @ w) < 0.8 for d, w in means.items() if d != c)
    }
    return distinct


def color_label(hist, means):
    if hist is None or len(means) < 2:
        return None
    scores = sorted(((float(hist @ v), c) for c, v in means.items()), reverse=True)
    if scores[0][0] >= COLOR_SIM and scores[0][0] - scores[1][0] >= COLOR_MARGIN:
        return scores[0][1], round(scores[0][0], 2)
    return None


def read(job, attached, video, log=print):
    job = Path(job)
    cache = job / "captions.json"
    cached = load(cache)
    spans = [a["speech_span_ms"] or [a["start_ms"], a["end_ms"]] for a in attached]
    names = [show.current().aliases, show.current().roles]  # other names → other tags
    key = [
        VERSION,
        load(job / "audio.json", {}).get("video_sha256"),
        len(attached),
        hashlib.sha256(
            json.dumps([spans, names], ensure_ascii=False).encode()
        ).hexdigest()[:12],
    ]
    if cached and cached.get("key") == key:
        return cached["rows"]
    folder = job / "captions"
    frames_key = [
        VERSION,
        key[1],
        len(attached),
        hashlib.sha256(json.dumps(spans).encode()).hexdigest()[:12],
    ]
    if folder.is_dir() and (cached or {}).get("frames_key") != frames_key:
        shutil.rmtree(
            folder
        )  # other video or other line times: old frames are meaningless
    folder.mkdir(exist_ok=True)
    rows = []
    for a in attached:
        s = a["speech_span_ms"] or [
            a["start_ms"] + a["offset_ms"],
            a["end_ms"] + a["offset_ms"],
        ]
        rows.append(
            {
                "n": a["n"],
                "ko": a["ko"],
                "times": [s[0] + min(400, (s[1] - s[0]) // 3), (s[0] + s[1]) // 2],
            }
        )
    log(f"  자막 장면 {len(rows) * 2}장 자르는 중")
    _frames(video, rows, folder)
    log("  자막 읽는 중 (Tesseract)")
    raw = load(job / "captions_ocr.json")
    if raw and (cached or {}).get("frames_key") == frames_key:
        ocr = raw  # same frames: only the names changed, reuse the reading
    else:
        ocr = _ocr(sorted(str(p) for p in folder.glob("*.jpg")))
        dump(
            job / "captions_ocr.json", ocr
        )  # raw reading, kept for the caption-colour step and for checks
    result, hists = {}, {}
    for r in rows:
        found = [parse(ocr.get(f"{r['n']:04d}_{k}.jpg", []), r["ko"]) for k in range(2)]
        found = [f for f in found if f]
        if found:
            best = max(found, key=lambda f: f["match"])
            if best["match"] >= MIN_MATCH or not r["ko"]:
                result[str(r["n"])] = {**best, "how": "tag"}
        for k in range(2):
            name = f"{r['n']:04d}_{k}.jpg"
            line = speech_caption(ocr.get(name, []), r["ko"])
            if line:
                hist = hue_histogram(_pixels(folder / name), line["box"])
                if hist is not None:
                    hists[r["n"]] = hist
                    break
    tagged = {int(n): f["code"] for n, f in result.items() if f["code"] in show.cast()}
    means = learn_colors(hists, tagged)
    for n, hist in hists.items():
        if str(n) in result:
            continue
        label = color_label(hist, means)
        if label:
            result[str(n)] = {"code": label[0], "how": "color", "color_score": label[1]}
    log(
        f"  자막 이름표 {len(tagged)}줄 · 색으로 구분되는 사람 {len(means)}명 · 색 자막 {sum(f['how'] == 'color' for f in result.values())}줄"
    )
    dump(
        cache,
        {
            "key": key,
            "frames_key": frames_key,
            "rows": result,
            "colors": {c: v.round(3).tolist() for c, v in means.items()},
        },
    )
    return result


def apply(final, found):
    """Use caption labels on the final rows. A name tag is the editor's own label → it decides the speaker.
    A caption colour decides too, unless a sure voice match agrees with the current speaker (then: check).
    """
    changed = 0
    for row in final:
        f = found.get(str(row["n"]))
        if not f or not row["speaker"]:
            continue
        code, how = f["code"], f["how"]
        label = f"자막 이름표 '{f.get('name', '')}'" if how == "tag" else "자막 색"
        if code not in show.cast():
            if row["speaker"] in show.cast():
                row["flags"] = sorted(set(row["flags"]) | {"caption_role"})
                row["caption"] = f"{label} → {code}"
            continue
        if row["speaker"] == code:
            row["flags"] = sorted(set(row["flags"]) | {"caption_ok"})
            row["caption"] = label
        elif (
            how == "color"
            and row["voice_level"] == "auto"
            and row["voice_guess"] == row["speaker"]
        ):
            row["flags"] = sorted(set(row["flags"]) | {"caption_disagrees"})
            row["caption"] = f"{label}: {code}"
        else:
            row.update(
                speaker_before_caption=row["speaker"],
                speaker=code,
                speaker_reason=f"{label} → {code} (원래 {row['speaker']})",
            )
            row["flags"] = sorted(set(row["flags"]) | {"caption_set_" + how})
            row["caption"] = label
            changed += 1
    return changed


def summary(found):
    counts = {}
    for f in found.values():
        counts[f["code"]] = counts.get(f["code"], 0) + 1
    return counts


__all__ = ["apply", "identify", "parse", "read", "summary"]

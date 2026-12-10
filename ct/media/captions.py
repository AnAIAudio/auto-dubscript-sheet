"""5-1단계. 영상에 입혀진 자막에서 화자를 식별한다. 예능 자막의 “토토킹 ⟋ 이거 일단 먼저 할까요?”처럼 편집자가 대사 앞에 붙인 이름표는 가장 신뢰도
높은 화자 단서다.

각 대사의 시작 직후와 중간에서 프레임을 하나씩 뽑아 원본 해상도로 자막 영역을 자르고, 컨테이너의 Tesseract로 한글과 영어를 읽는다. 이름 뒤의
문구가 현재 대사와 비슷할 때만 이름표를 인정해 이전 대사의 잔상을 거른다.

회차별로 이름표가 있는 자막에서 출연자별 색을 학습한 뒤 이름 없이 색만 있는 자막에 적용한다.
출력 형식은 captions.json의 {n: {"code": 출연자 코드 또는 역할, "how": "tag" 또는 "color", "name" 또는
"color_score": …, "text": 자막}}이다.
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
    5  # 출연자별 자막 색을 학습하는 데 필요한 최소 이름표 수
)
COLOR_SIM, COLOR_MARGIN = 0.85, 0.2
MIN_CONSISTENCY = (
    0.8  # 같은 사람의 이름표 자막은 색이 일관되어야 한다. 시험 회차에서는 유사도가 0.86~0.97이었다.
)
BAND = 0.34  # 자막이 있는 프레임 하단의 비율
MIN_MATCH = 0.34  # 자막 문구와 현재 대사 전사문의 일치도 기준
WORKERS = max(1, int(os.environ.get("OMP_NUM_THREADS", "2")))

# 작품 프로필의 별칭을 자막 이름과 비교한다. OCR 오독을 고려해 근사 일치를 허용한다.
SEPARATOR = re.compile(r"^\s*([가-힣A-Za-z]{1,6})\s*[/⟋⁄∕~ㅈ↗·•×✕\\|>:]\s*(.*)$")


MARGIN = 0.15  # 오독된 이름표는 다른 후보보다 한 사람에게 뚜렷하게 가까워야 한다.


def identify(name):
    """자막 이름에 해당하는 출연자 코드나 역할을 반환한다. 식별할 수 없으면 None이다."""
    name = name.strip()
    aliases = show.current().aliases
    exact = {code for code, names in aliases.items() if name in names}
    if len(exact) == 1:
        return exact.pop()
    if exact:  # 같은 별칭을 두 사람이 사용한다.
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
        ]  # 한 사람과 뚜렷하게 가까워야 한다. ‘한벌이’가 ‘한별이’와 0.67, ‘별이’와 0.8이면 구별하기 어렵다.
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
    """한 프레임의 하단 OCR 행에서 현재 대사에 가장 잘 맞는 이름표를 찾는다. 없으면 None을 반환한다."""
    best = None
    ordered = sorted(lines, key=lambda line: -line["box"][1])  # 위에서 아래 순서
    for i, line in enumerate(ordered):
        m = SEPARATOR.match(line["text"])
        if not m:
            # OCR이 구분자 없이 이름과 대사를 붙여 읽거나(“김민준ㅈ…”) 이름만 한 줄에 놓기도 한다(“토토킹”).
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
    """Tesseract의 단어 상자를 줄로 묶고 좌하단이 원점인 정규화 좌표로 바꾼다."""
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
    """자막 한 줄에서 채도가 높고 밝은 픽셀의 색상 히스토그램을 구한다. 흰색 등 무채색 자막이면 None이다."""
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
    """제목이나 설명 자막을 제외하고 현재 대사가 적힌 OCR 행을 찾는다. 없으면 None이다."""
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
    """이름표가 있는 자막으로 출연자별 평균 색을 구한다. 근거가 충분한 항목만 {코드: 벡터}로 반환한다."""
    means = {}
    for code in show.cast():
        vs = [hists[n] for n, c in tagged.items() if c == code and n in hists]
        if len(vs) >= MIN_TAGGED_PER_PERSON:
            m = np.mean(vs, axis=0)
            m = m / (np.linalg.norm(m) or 1)
            if float(np.mean([v @ m for v in vs])) >= MIN_CONSISTENCY:
                means[code] = m
    # 두 사람이 같은 색을 쓰면 화자를 구별할 수 없어 고유한 색만 남긴다.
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
    names = [show.current().aliases, show.current().roles]  # 이름이 바뀌면 이름표 판정도 달라진다.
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
        )  # 영상이나 대사 시간이 달라지면 기존 프레임을 사용할 수 없다.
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
        ocr = raw  # 프레임이 같고 이름만 바뀌었으면 기존 OCR 결과를 재사용한다.
    else:
        ocr = _ocr(sorted(str(p) for p in folder.glob("*.jpg")))
        dump(
            job / "captions_ocr.json", ocr
        )  # 색 학습과 검증에 사용할 OCR 원본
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
    """최종 대사 행에 자막 화자를 반영한다. 편집자가 붙인 이름표로 화자를 확정한다.
    자막 색도 화자 판정에 쓰되, 신뢰도 높은 음성 판정이 기존 화자를 지지하면 검토 대상으로 남긴다.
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

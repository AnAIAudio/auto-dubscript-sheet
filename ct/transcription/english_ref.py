"""English references for shows hosted (partly) in English — on when profile.json has "english_reference": true.

Korean Whisper turns English speech into a Korean paraphrase, so for such shows "ko" is a weak source. Two more
references per line, both free:
  en_audio  Groq Whisper forced to English on the same audio chunks (the original words when the line was spoken in
            English; an English paraphrase when it was spoken in Korean).
  en_sub    the English subtitle burned into the video, read with Tesseract at the end of the line (official, but
            it scrolls: the newest part after the last "//" belongs to the line, the rest is context).
The translation prompt receives both; the show's style guide says how to weigh them.
"""

import subprocess
from pathlib import Path

from ct.core.util import dump, ffmpeg_exe, load
from ct.media import captions
from ct.transcription import asr_groq

PAD_MS = 150
SUB_CROP = "crop=iw:ih*0.32:0:ih*0.68"  # the subtitle box sits in the bottom third
VERSION = 2


def audio_english(job, chunks, prompt=None, log=print):
    result = asr_groq.run(chunks, job, prompt=prompt, language="en", log=log)
    return result


def _by_row(rows, asr):
    words = [
        w
        for seg in asr["segments"]
        for w in seg.get("words") or []
        if "likely_no_speech" not in seg["flags"]
        and "hallucination_phrase" not in seg["flags"]
    ]
    out = {}
    for row in rows:
        start, end = row["start_ms"] - PAD_MS, row["end_ms"] + PAD_MS
        own = [
            w["word"].strip()
            for w in words
            if start <= (w["start_ms"] + w["end_ms"]) / 2 < end
        ]
        out[row["n"]] = " ".join(x for x in own if x)
    return out


def _subtitles(job, video, rows, log=print):
    folder = Path(job) / "subs_en"
    folder.mkdir(exist_ok=True)
    paths = {}
    for row in rows:
        path = folder / f"{row['n']:04d}.jpg"
        if not path.is_file():
            at = max(row["start_ms"], row["end_ms"] - 250) / 1000
            subprocess.run(
                [
                    ffmpeg_exe(),
                    "-v",
                    "quiet",
                    "-y",
                    "-ss",
                    f"{at:.2f}",
                    "-i",
                    str(video),
                    "-frames:v",
                    "1",
                    "-vf",
                    SUB_CROP,
                    str(path),
                ],
                check=False,
            )
        if path.is_file():
            paths[row["n"]] = path
    log(f"  영어 자막 프레임 {len(paths)}장 읽는 중 (Tesseract)")
    read = captions._ocr(list(paths.values()))
    out = {}
    for n, path in paths.items():
        lines = [
            line
            for line in read.get(path.name, [])
            if line["conf"] >= 0.5
            and sum(c.isascii() and c.isalpha() for c in line["text"]) >= 4
        ]
        lines.sort(
            key=lambda line: -line["box"][1]
        )  # Vision boxes start at the bottom: top line first
        out[n] = " ".join(line["text"] for line in lines)
    return out


def build(job, video, rows, chunks, prompt=None, log=print):
    """{n: {"en_audio": str, "en_sub": str}} for every row, cached in english_ref.json."""
    job = Path(job)
    cached = load(job / "english_ref.json")
    key = [VERSION, [(r["n"], r["start_ms"], r["end_ms"]) for r in rows]]
    if cached and cached.get("key") == key:
        return {int(k): v for k, v in cached["rows"].items()}
    log("  영어 받아쓰기 (Groq, 같은 오디오 조각)")
    audio = _by_row(rows, audio_english(job, chunks, prompt=prompt, log=log))
    subs = _subtitles(job, video, rows, log=log)
    result = {
        r["n"]: {"en_audio": audio.get(r["n"], ""), "en_sub": subs.get(r["n"], "")}
        for r in rows
    }
    dump(
        job / "english_ref.json",
        {
            "key": key,
            "rows": {str(k): v for k, v in result.items()},
            "summary": {
                "rows": len(rows),
                "with_audio": sum(bool(v["en_audio"]) for v in result.values()),
                "with_sub": sum(bool(v["en_sub"]) for v in result.values()),
            },
        },
    )
    return result

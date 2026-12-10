"""영어로 일부 또는 전부 진행하는 작품의 영어 참고 자료. profile.json의 english_reference가 true이면 사용한다.

Whisper가 영어 대사를 한국어로 풀어 쓰면 ko만으로는 원문을 확인하기 어렵다. 두 가지 무료 자료를 행별로 추가한다.
en_audio는 같은 오디오 조각을 Groq Whisper에서 영어로 전사한다. 영어 발화는 원문, 한국어 발화는 영어로 풀어 쓴 문장이 된다.
en_sub는 대사 끝 시점에 영상에 입혀진 공식 영어 자막을 Tesseract로 읽는다. 누적 표시되므로 마지막 “//” 이후가 현재 대사이고 앞부분은
문맥이다.
번역 프롬프트에 두 자료를 모두 제공하며 작품별 스타일 지침에 따라 반영한다.
"""

import subprocess
from pathlib import Path

from ct.core.util import dump, ffmpeg_exe, load
from ct.media import captions
from ct.transcription import asr_groq

PAD_MS = 150
SUB_CROP = "crop=iw:ih*0.32:0:ih*0.68"  # 자막 상자는 화면 아래쪽 3분의 1에 있다.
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
        )  # 자막 상자 좌표는 아래가 원점이므로 위쪽 행부터 정렬한다.
        out[n] = " ".join(line["text"] for line in lines)
    return out


def build(job, video, rows, chunks, prompt=None, log=print):
    """행별 영어 참조 {n: {"en_audio": str, "en_sub": str}}를 english_ref.json에 캐시한다."""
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

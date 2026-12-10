"""Step 3 · Korean transcription with Groq whisper-large-v3 (free tier aware).

Free-tier limits for whisper-large-v3: 20 requests/min, 2,000 requests/day,
7,200 audio-seconds/hour, 28,800 audio-seconds/day, 25 MB/file. Groq bills at least
10 s per request. Usage is logged in ~/.jwtool/groq_usage.json so every episode
in the same deployment shares one budget.
"""

import re
import time
from difflib import SequenceMatcher
from pathlib import Path

import requests

from ct.core.util import dump, load
from ct.services import keys

URL = "https://api.groq.com/openai/v1/audio/transcriptions"
MODEL = "whisper-large-v3"
LANGUAGE = "ko"
LIMITS = {
    "rpm": 18,
    "rpd": 1900,
    "ash": 7000,
    "asd": 28000,
}  # a little under the published limits
MIN_BILLED_S = 10
LEDGER = Path.home() / ".jwtool" / "groq_usage.json"
HALLUCINATIONS = (
    "시청해 주셔서 감사합니다",
    "자막 제공",
    "구독과 좋아요",
    "다음 영상에서 만나요",
)


class QuotaExhausted(RuntimeError):
    """The daily budget is used up; rerun later and cached chunks are skipped."""


class Limiter:
    def __init__(self, ledger=LEDGER, clock=time.time, sleep=time.sleep, log=print):
        self.ledger, self.clock, self.sleep, self.log = Path(ledger), clock, sleep, log

    def _entries(self):
        now = self.clock()
        return [e for e in load(self.ledger, []) if now - e["t"] < 86400]

    def wait_for(self, audio_s):
        billed = max(MIN_BILLED_S, audio_s)
        while True:
            now, entries = self.clock(), self._entries()
            minute = [e for e in entries if now - e["t"] < 60]
            hour = [e for e in entries if now - e["t"] < 3600]
            day_s = sum(e["s"] for e in entries)
            if len(entries) + 1 > LIMITS["rpd"] or day_s + billed > LIMITS["asd"]:
                oldest = min(e["t"] for e in entries)
                raise QuotaExhausted(
                    f"Groq 하루 한도 도달 (오늘 {day_s / 3600:.1f}시간 사용). "
                    f"약 {(oldest + 86400 - now) / 3600:.1f}시간 뒤 다시 실행하면 이어서 해요."
                )
            if len(minute) + 1 > LIMITS["rpm"]:
                pause = 60 - (now - min(e["t"] for e in minute)) + 1
            elif sum(e["s"] for e in hour) + billed > LIMITS["ash"]:
                pause = 3600 - (now - min(e["t"] for e in hour)) + 1
            else:
                return billed
            self.log(f"  Groq 한도 대기 {pause:.0f}초")
            self.sleep(pause)

    def record(self, billed):
        entries = self._entries()
        entries.append({"t": self.clock(), "s": billed})
        dump(self.ledger, entries)


def request(
    path,
    key,
    session=requests,
    sleep=time.sleep,
    log=print,
    prompt=None,
    language=LANGUAGE,
):
    """POST one chunk; retry on 429 (honouring retry-after) and on 5xx / network errors."""
    data = [
        ("model", MODEL),
        ("language", language),
        ("response_format", "verbose_json"),
        ("temperature", "0"),
        ("timestamp_granularities[]", "segment"),
        ("timestamp_granularities[]", "word"),
        ("prompt", prompt),
    ]
    for attempt in range(1, 8):
        try:
            with open(path, "rb") as handle:
                response = session.post(
                    URL,
                    headers={"Authorization": f"Bearer {key}"},
                    files={"file": (Path(path).name, handle, "audio/flac")},
                    data=data,
                    timeout=600,
                )
        except requests.RequestException as error:
            wait = min(120, 5 * 2**attempt)
            log(
                f"  네트워크 오류({type(error).__name__}), {wait}초 뒤 재시도 {attempt}/7"
            )
            sleep(wait)
            continue
        if response.status_code == 200:
            return response.json()
        if response.status_code == 429:
            wait = float(response.headers.get("retry-after") or 30) + 1
            log(f"  Groq 429(한도 초과), {wait:.0f}초 기다렸다 재시도 {attempt}/7")
            sleep(wait)
            continue
        if response.status_code >= 500:
            wait = min(120, 5 * 2**attempt)
            log(f"  Groq {response.status_code}, {wait}초 뒤 재시도 {attempt}/7")
            sleep(wait)
            continue
        raise RuntimeError(
            f"Groq 요청 실패 HTTP {response.status_code}: {response.text[:300]}"
        )
    raise RuntimeError(
        "Groq 요청이 7번 연속 실패했어요. 잠시 뒤 다시 실행하면 이어서 해요."
    )


def hangul_ratio(text):
    letters = [c for c in text if c.isalpha()]
    return sum("가" <= c <= "힣" for c in letters) / max(1, len(letters))


def flags_for(segment, text):
    flags = []
    if any(phrase in text for phrase in HALLUCINATIONS):
        flags.append("hallucination_phrase")
    if (segment.get("no_speech_prob") or 0) >= 0.6 and (
        segment.get("avg_logprob") or 0
    ) <= -1.0:
        flags.append("likely_no_speech")
    if (segment.get("compression_ratio") or 0) > 2.4:
        flags.append("repetitive")
    if (segment.get("avg_logprob") or 0) < -1.0:
        flags.append("low_logprob")
    if re.search(r"[A-Za-z]", text) and hangul_ratio(text) < 0.3:
        flags.append(
            "maybe_english"
        )  # forced ko decoding of English speech: re-check later
    return flags


def merge(chunks, raws):
    """Map chunk-relative times to the episode timeline and keep each segment once (by its own chunk)."""
    segments = []
    for chunk, raw in zip(chunks, raws):
        offset = chunk["start_ms"]
        words = [
            {
                "word": w["word"],
                "start_ms": offset + round(w["start"] * 1000),
                "end_ms": offset + round(w["end"] * 1000),
            }
            for w in raw.get("words") or []
        ]
        for seg in raw.get("segments") or []:
            start, end = offset + round(seg["start"] * 1000), offset + round(
                seg["end"] * 1000
            )
            middle = (start + end) // 2
            if not chunk["core_start_ms"] <= middle < chunk["core_end_ms"]:
                continue  # belongs to the neighbouring chunk's padding
            text = seg["text"].strip()
            if not text or end <= start:
                continue
            own = [
                w for w in words if start <= (w["start_ms"] + w["end_ms"]) // 2 < end
            ]
            segments.append(
                {
                    "start_ms": start,
                    "end_ms": end,
                    "text": text,
                    "chunk": chunk["index"],
                    "avg_logprob": seg.get("avg_logprob"),
                    "no_speech_prob": seg.get("no_speech_prob"),
                    "compression_ratio": seg.get("compression_ratio"),
                    "flags": flags_for(seg, text),
                    "words": own,
                }
            )
    segments.sort(key=lambda s: (s["start_ms"], s["end_ms"]))
    return drop_boundary_duplicates(segments)


def _same_text(a, b):
    a, b = (re.sub(r"\W+", "", t) for t in (a, b))
    return bool(a and b) and (
        a in b or b in a or SequenceMatcher(None, a, b).ratio() >= 0.6
    )


def drop_boundary_duplicates(segments):
    """Two chunks can cut the same words differently at their shared edge; keep the earlier chunk's copy."""
    kept = []
    for seg in segments:
        twin = next(
            (
                k
                for k in reversed(kept[-4:])
                if k["chunk"] != seg["chunk"]
                and min(k["end_ms"], seg["end_ms"])
                - max(k["start_ms"], seg["start_ms"])
                > 0.5
                * min(k["end_ms"] - k["start_ms"], seg["end_ms"] - seg["start_ms"])
                and _same_text(k["text"], seg["text"])
            ),
            None,
        )
        if twin is None:
            kept.append(seg)
    return kept


def run(
    chunks,
    folder,
    *,
    key=None,
    limiter=None,
    session=requests,
    log=print,
    prompt=None,
    language=LANGUAGE,
):
    """language "ko" (default) → asr/ + asr.json; another language → asr_<lang>/ + asr_<lang>.json (second pass)."""
    suffix = "" if language == LANGUAGE else f"_{language}"
    folder = Path(folder) / f"asr{suffix}"
    folder.mkdir(parents=True, exist_ok=True)
    key = key or keys.get("groq")
    if not key:
        raise RuntimeError("Groq 키가 없어요. AWS 시크릿의 GROQ_API_KEY를 확인하세요.")
    limiter = limiter or Limiter(log=log)
    raws, api_calls, started = [], 0, time.monotonic()
    for chunk in chunks:
        cache = folder / f"chunk_{chunk['index']:03d}.json"
        identity = {
            "chunk_sha256": chunk["sha256"],
            "model": MODEL,
            "language": language,
            "prompt": prompt,
        }
        cached = load(cache)
        if cached and cached.get("identity") == identity:
            raws.append(cached["response"])
            log(f"  조각 {chunk['index'] + 1}/{len(chunks)}: 캐시 사용")
            continue
        audio_s = (chunk["end_ms"] - chunk["start_ms"]) / 1000
        billed = limiter.wait_for(audio_s)
        began = time.monotonic()
        response = request(
            chunk["file"],
            key,
            session=session,
            log=log,
            prompt=prompt,
            language=language,
        )
        limiter.record(billed)
        api_calls += 1
        dump(
            cache,
            {
                "identity": identity,
                "seconds": round(time.monotonic() - began, 2),
                "response": response,
            },
        )
        raws.append(response)
        log(
            f"  조각 {chunk['index'] + 1}/{len(chunks)}: {len(response.get('segments') or [])}개 구간, "
            f"{time.monotonic() - began:.1f}초"
        )
    segments = merge(chunks, raws)
    result = {
        "schema": "jwtool.asr.v1",
        "model": MODEL,
        "language": language,
        "prompt": prompt,
        "chunks": [
            {
                k: c[k]
                for k in (
                    "index",
                    "start_ms",
                    "end_ms",
                    "core_start_ms",
                    "core_end_ms",
                    "sha256",
                )
            }
            for c in chunks
        ],
        "api_calls": api_calls,
        "seconds": round(time.monotonic() - started, 2),
        "segment_count": len(segments),
        "flag_counts": {
            f: sum(f in s["flags"] for s in segments)
            for f in sorted({f for s in segments for f in s["flags"]})
        },
        "segments": segments,
    }
    dump(Path(folder).parent / f"asr{suffix}.json", result)
    return result

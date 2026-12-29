"""3단계. Groq whisper-large-v3로 무료 요금제 한도를 고려해 한국어를 전사한다.

whisper-large-v3 무료 한도는 분당 20회, 일일 2,000회, 시간당 오디오 7,200초, 일일 28,800초, 파일당 25 MB다. 요청당
최소 10초를 사용량에 반영한다. 한도는 API 키 하나를 쓰는 모든 사용자와 서버가 나눠 쓰므로 사용량을 DB(dubnote.groq_usage)에 기록한다.
"""

import re
import time
from difflib import SequenceMatcher
from pathlib import Path

import requests

from ct.core.util import dump, load
from ct.services import database, keys

URL = "https://api.groq.com/openai/v1/audio/transcriptions"
MODEL = "whisper-large-v3"
LANGUAGE = "ko"
LIMITS = {
    "rpm": 18,
    "rpd": 1900,
    "ash": 7000,
    "asd": 28000,
}  # 공시된 한도보다 약간 낮게 설정한다.
MIN_BILLED_S = 10
WINDOW_S = 86400
HALLUCINATIONS = (
    "시청해 주셔서 감사합니다",
    "자막 제공",
    "구독과 좋아요",
    "다음 영상에서 만나요",
)


class QuotaExhausted(RuntimeError):
    """일일 한도를 소진했다. 나중에 다시 실행하면 캐시된 조각을 건너뛴다."""


class DatabaseLedger:
    """사용자와 무관하게 Groq 호출을 DB 한 곳에 쌓는다. 조회 기준 시각보다 오래된 줄은 새 줄을 넣을 때 지운다."""

    def entries(self, after):
        with database.connect() as db:
            rows = db.execute(
                database.read_sql("queries/groq_usage_since.sql"), (after,)
            ).fetchall()
        return [{"t": used_at, "s": seconds} for used_at, seconds in rows]

    def add(self, entry, keep_after):
        with database.connect() as db:
            db.execute(
                database.read_sql("queries/groq_usage_add.sql"),
                (keep_after, entry["t"], entry["s"]),
            )


class Limiter:
    def __init__(self, ledger=None, clock=time.time, sleep=time.sleep, log=print):
        self.ledger = ledger or DatabaseLedger()
        self.clock, self.sleep, self.log = clock, sleep, log

    def _entries(self):
        return self.ledger.entries(self.clock() - WINDOW_S)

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
        now = self.clock()
        self.ledger.add({"t": now, "s": billed}, keep_after=now - WINDOW_S)


def request(
    path,
    key,
    session=requests,
    sleep=time.sleep,
    log=print,
    prompt=None,
    language=LANGUAGE,
):
    """조각 하나를 POST로 전송한다. 429 응답은 retry-after를 따르고, 5xx와 네트워크 오류도 재시도한다."""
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
        )  # 영어 음성을 한국어로 강제 인식한 구간은 나중에 재확인한다.
    return flags


def merge(chunks, raws):
    """조각 기준 시간을 회차 시간축으로 바꾸고 각 구간은 담당 조각에서 한 번만 남긴다."""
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
                continue  # 이웃 조각의 여유 구간에 속한다.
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
    """경계에서 같은 단어가 다르게 나뉠 수 있어 먼저 나온 조각의 전사를 유지한다."""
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
    """기본 언어 ko는 asr/와 asr.json, 다른 언어의 2차 전사는 asr_<lang>/와 asr_<lang>.json에 저장한다."""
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

"""Step 8 · independent cross-check of uncertain speakers by ear (Gemini, free tier).

For every uncertain row (voice level mid/low) we send Gemini one scene of real audio (≤ 60 s),
reference audio of the four cast voices, and the rows of that scene. Rows the voice step is sure
about are given as anchors ("this line is SUNNY"); the uncertain rows are asked blind — Gemini does
not see our guesses, so its answer is independent evidence.
Company approval for sending episode audio to the free Gemini API: confirmed by 부장님 2026-11-26.
"""

import base64
import hashlib
import json
import os
import time
from pathlib import Path

import requests

from ct.core.util import dump, ffmpeg, load
from ct.services import keys
from ct.shows import show

MODEL = os.environ.get("AUTO_DUBSCRIPT_SHEET_GEMINI_MODEL") or os.environ.get(
    "JWTOOL_GEMINI_MODEL", "gemini-3-flash-preview"
)
# 2026-11-26 free tier: 2.5 Flash closed to new accounts; 3.5–3.8 Flash overloaded (503); 3.1 Flash Lite answers
# fast but scored 8/19 on the truth rows (no gain).
SCENE_MAX_MS = 60_000
LEAD_MS = 3_000
REF_CLIPS = 2
LIMITS = {
    "rpm": 8,
    "rpd": 20,
}  # free tier for gemini-3-flash: 20 requests/day/model (measured 2026-11-27)
LEDGER = Path.home() / ".jwtool" / "gemini_usage.json"
PROMPT_VERSION = 1
THINKING = "low"  # default thinking took ~5 min and 10k thought tokens per scene


def schema():
    answers = [*show.cast(), "OTRO", "NADIE"]
    return {
        "type": "OBJECT",
        "required": ["rows"],
        "properties": {
            "rows": {
                "type": "ARRAY",
                "items": {
                    "type": "OBJECT",
                    "required": ["n", "speaker", "confidence", "reason"],
                    "properties": {
                        "n": {"type": "INTEGER"},
                        "speaker": {"type": "STRING", "enum": answers},
                        "confidence": {
                            "type": "STRING",
                            "enum": ["alta", "media", "baja"],
                        },
                        "reason": {"type": "STRING"},
                    },
                },
            }
        },
    }


INSTRUCTIONS = """Eres experto en identificar voces en {program}.
Primero escucharás voces de referencia de los integrantes del elenco: {cast}.
Después escucharás una escena de {dur} segundos. Las filas tienen tiempos en segundos desde el inicio de la escena.
- "anchors": filas cuyo hablante ya está confirmado; úsalas para orientarte en la escena.
- "ask": filas que debes resolver. Para cada una di quién habla ESCUCHANDO la voz en ese intervalo:
  uno de {codes}; "OTRO" si es una persona que no es del elenco (guía, staff, local);
  "NADIE" si en ese intervalo no habla nadie (solo música o ruido).
- El texto coreano es una transcripción automática y puede tener errores o estar vacío. Decide por la voz;
  usa el contenido solo como apoyo (p. ej. quién responde a quién).
- confidence: alta / media / baja. reason: frase muy corta en coreano.
Devuelve una entrada por cada fila de "ask", con su n.
"""


class GeminiQuota(RuntimeError):
    pass


def references(job_of_enrolment, log=print):
    """One reference file per cast member: the longest confirmed enrolment clips joined together."""
    folder = show.voices() / "refs"
    folder.mkdir(exist_ok=True)
    clips = {c["id"]: c for c in load(show.voices() / "candidates.json")["clips"]}
    accepted = load(show.voices() / "enrolled.json")["accepted"]
    out = {}
    for code in show.cast():
        path = folder / f"{code}.flac"
        if not path.is_file():
            chosen = sorted(
                accepted[code],
                key=lambda i: clips[i]["span_ms"][0] - clips[i]["span_ms"][1],
            )[:REF_CLIPS]
            parts = [show.voices() / clips[i]["file"] for i in chosen]
            inputs = [arg for p in parts for arg in ("-i", p)]
            ffmpeg(
                *inputs,
                "-filter_complex",
                "".join(f"[{i}:a]" for i in range(len(parts)))
                + f"concat=n={len(parts)}:v=0:a=1[a]",
                "-map",
                "[a]",
                "-ar",
                16000,
                "-ac",
                1,
                "-c:a",
                "flac",
                path,
            )
        out[code] = path
    return out


def scenes(rows, speakers):
    """Group uncertain rows into ≤60 s scenes; every row inside a scene is either an anchor or a question."""
    level = {s["n"]: s["level"] for s in speakers}
    ordered = sorted(rows, key=lambda r: r["start_ms"])
    result, i = [], 0
    while i < len(ordered):
        if level[ordered[i]["n"]] == "auto":
            i += 1
            continue
        start = max(0, ordered[i]["start_ms"] + ordered[i]["offset_ms"] - LEAD_MS)
        members, j = [], i
        while (
            j < len(ordered)
            and ordered[j]["end_ms"] + ordered[j]["offset_ms"] - start <= SCENE_MAX_MS
        ):
            members.append(ordered[j])
            j += 1
        if not members:  # a single row longer than a scene
            members, j = [ordered[i]], i + 1
        end = max(r["end_ms"] + r["offset_ms"] for r in members) + 1000
        # anchors just before the first question help orientation
        before = [
            r
            for r in ordered[max(0, i - 3) : i]
            if r["end_ms"] + r["offset_ms"] > start
        ]
        result.append(
            {
                "start_ms": start,
                "end_ms": end,
                "rows": before + members,
                "ask": [r["n"] for r in members if level[r["n"]] != "auto"],
            }
        )
        i = j
    return result


def scene_payload(scene, final_speaker, level):
    def rel(r):
        return [
            round((r["start_ms"] + r["offset_ms"] - scene["start_ms"]) / 1000, 1),
            round((r["end_ms"] + r["offset_ms"] - scene["start_ms"]) / 1000, 1),
        ]

    anchors, ask = [], []
    for r in scene["rows"]:
        item = {"n": r["n"], "t": rel(r), "ko": r["ko"]}
        if r["n"] in scene["ask"]:
            ask.append(item)
        elif level[r["n"]] == "auto" and final_speaker[r["n"]] in show.cast():
            anchors.append({**item, "speaker": final_speaker[r["n"]]})
    return {"anchors": anchors, "ask": ask}


class Limiter:
    def __init__(self, ledger=LEDGER, clock=time.time, sleep=time.sleep, log=print):
        self.ledger, self.clock, self.sleep, self.log = Path(ledger), clock, sleep, log

    def wait(self):
        while True:
            now = self.clock()
            entries = [t for t in load(self.ledger, []) if now - t < 86400]
            if len(entries) >= LIMITS["rpd"]:
                raise GeminiQuota(
                    f"Gemini 하루 한도({LIMITS['rpd']}회) 도달. 내일 다시 실행하면 이어서 해요."
                )
            minute = [t for t in entries if now - t < 60]
            if len(minute) < LIMITS["rpm"]:
                return
            self.sleep(60 - (now - min(minute)) + 1)

    def record(self):
        now = self.clock()
        dump(self.ledger, [t for t in load(self.ledger, []) if now - t < 86400] + [now])


def _b64(path):
    return base64.b64encode(Path(path).read_bytes()).decode()


def ask_scene(
    scene_audio, refs, payload, key, session=requests, sleep=time.sleep, log=print
):
    parts = [
        {
            "text": INSTRUCTIONS.format(
                program=show.current().text("program", "un programa coreano"),
                codes=", ".join(show.cast()),
                cast=", ".join(f"{c} ({show.names()[c]})" for c in show.cast()),
                dur=round(payload["duration_s"]),
            )
        }
    ]
    for code, path in refs.items():
        parts += [
            {"text": f"Voz de referencia {code}:"},
            {"inline_data": {"mime_type": "audio/flac", "data": _b64(path)}},
        ]
    parts += [
        {"text": "Escena:"},
        {"inline_data": {"mime_type": "audio/flac", "data": _b64(scene_audio)}},
        {
            "text": json.dumps(
                {k: payload[k] for k in ("anchors", "ask")}, ensure_ascii=False
            )
        },
    ]
    return generate(parts, schema(), key, session=session, sleep=sleep, log=log)


def generate(
    parts, schema, key, session=requests, sleep=time.sleep, log=print, thinking=THINKING
):
    """One Gemini call with JSON output; retries 429/5xx/network errors, raises GeminiQuota on the daily limit."""
    body = {
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {
            "temperature": 0,
            "responseMimeType": "application/json",
            "responseSchema": schema,
            "thinkingConfig": {"thinkingLevel": thinking},
        },
    }
    for attempt in range(1, 7):
        try:
            response = session.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent",
                headers={"x-goog-api-key": key},
                json=body,
                timeout=180,
            )
        except requests.RequestException as error:
            log(f"  네트워크 오류({type(error).__name__}), 재시도 {attempt}/6")
            sleep(10 * attempt)
            continue
        if response.status_code == 200:
            data = response.json()
            text = data["candidates"][0]["content"]["parts"][0]["text"]
            return json.loads(text), data.get("usageMetadata", {})
        if response.status_code == 429:
            detail = response.text
            if "PerDay" in detail or "per day" in detail.lower():
                raise GeminiQuota(
                    "Gemini 하루 한도에 걸렸어요. 내일 다시 실행하면 이어서 해요."
                )
            delay = 30
            try:
                for d in response.json()["error"].get("details", []):
                    if d.get("@type", "").endswith("RetryInfo"):
                        delay = float(d["retryDelay"].rstrip("s")) + 1
            except (ValueError, KeyError):
                pass
            log(f"  Gemini 429, {delay:.0f}초 대기 ({attempt}/6)")
            sleep(delay)
            continue
        if response.status_code >= 500:
            sleep(10 * attempt)
            continue
        raise RuntimeError(
            f"Gemini 요청 실패 HTTP {response.status_code}: {response.text[:300]}"
        )
    raise RuntimeError("Gemini 요청이 6번 연속 실패했어요. 다시 실행하면 이어서 해요.")


def run(
    job,
    attached,
    speakers,
    translated,
    only_rows=None,
    log=print,
    key=None,
    limiter=None,
):
    job = Path(job)
    key = key or keys.get("gemini")
    if not key:
        raise RuntimeError(
            "Gemini 키가 없어요. AWS 시크릿의 GEMINI_API_KEY를 확인하세요."
        )
    limiter = limiter or Limiter(log=log)
    refs = references(job, log)
    level = {s["n"]: s["level"] for s in speakers}
    final = {t["n"]: t["speaker"] for t in translated}
    all_scenes = scenes(attached, speakers)
    if only_rows:
        all_scenes = [s for s in all_scenes if set(s["ask"]) & set(only_rows)]
    folder = job / "gemini"
    folder.mkdir(exist_ok=True)
    answers, calls = {}, 0
    for index, scene in enumerate(all_scenes, 1):
        payload = scene_payload(scene, final, level)
        payload["duration_s"] = (scene["end_ms"] - scene["start_ms"]) / 1000
        ident = hashlib.sha256(
            json.dumps(
                [
                    PROMPT_VERSION,
                    MODEL,
                    THINKING,
                    scene["start_ms"],
                    scene["end_ms"],
                    payload,
                    sorted(str(p) for p in refs.values()),
                ],
                ensure_ascii=False,
            ).encode()
        ).hexdigest()[:20]
        cache = folder / f"scene_{scene['start_ms']:08d}.json"
        cached = load(cache)
        if cached and cached.get("id") == ident:
            result = cached["result"]
        else:
            clip = folder / f".scene_{scene['start_ms']:08d}.flac"
            ffmpeg(
                "-i",
                job / "audio.flac",
                "-af",
                f"atrim=start={scene['start_ms'] / 1000:.3f}:end={scene['end_ms'] / 1000:.3f},asetpts=PTS-STARTPTS",
                "-c:a",
                "flac",
                clip,
            )
            limiter.wait()
            began = time.monotonic()
            result, usage = ask_scene(clip, refs, payload, key, log=log)
            limiter.record()
            calls += 1
            clip.unlink(missing_ok=True)
            dump(
                cache,
                {
                    "id": ident,
                    "result": result,
                    "usage": usage,
                    "seconds": round(time.monotonic() - began, 1),
                },
            )
            log(
                f"  장면 {index}/{len(all_scenes)} · 질문 {len(payload['ask'])}행 · {time.monotonic() - began:.0f}초"
            )
        for item in result.get("rows", []):
            if item["n"] in scene["ask"]:
                answers[item["n"]] = item
    out = {
        "model": MODEL,
        "scenes": len(all_scenes),
        "calls": calls,
        "answers": answers,
    }
    dump(job / ("gemini_partial.json" if only_rows else "gemini.json"), out)
    return out

"""Step 7 · Mexican-Spanish dubbing lines + final speaker, by Claude (Claude Code CLI, subscription).

Claude sees, per row: Korean transcript, English subtitle (reference only, may be wrong),
the voice step's guess and confidence, and flags. It returns Spanish text and the final speaker:
a cast code / the guide code / a numbered Spanish role (MESERO 1) / "" for songs.
Batches run a few at a time; each batch result is cached, so reruns only redo what changed.
"""

import hashlib
import json
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ct.core.util import dump, load
from ct.services import claude_cli
from ct.shows import show
from ct.transcription.srt import read_srt
from ct.transcription.timecode import format_ms
from ct.translation import lang, rules

PROMPT_VERSION = 6
BATCH = 80  # fewer batches = the style guide and notes are sent fewer times (was 40)
CONTEXT_BEFORE, CONTEXT_AFTER = 4, 3
PARALLEL = 3
MODEL = "sonnet"
# MESERO 1 · P.D 1 · P.D (M) · P.D (H) 2 (a tag in brackets may stand for the number)
ROLE = re.compile(
    rf"[{lang.UPPER}]+(?:[. ][{lang.UPPER}]+)*(?: \d+| \([{lang.UPPER}]+\)(?: \d+)?)"
)
SONG_TEXT = "(Canción de fondo)"  # Spanish; song_text() gives the show's own


def song_text():
    return lang.info()["song"]


SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["rows", "roles"],
    "properties": {
        "rows": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "n",
                    "speaker",
                    "es",
                ],  # reason and fix only when they say something (saves tokens)
                "properties": {
                    "n": {"type": "integer"},
                    "speaker": {"type": "string"},
                    "es": {"type": "string"},
                    "speaker_reason": {"type": "string"},
                    "context_fix": {"type": "string"},
                },
            },
        },
        "roles": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["code", "who"],
                "properties": {"code": {"type": "string"}, "who": {"type": "string"}},
            },
        },
    },
}

INSTRUCTIONS = """Eres el adaptador de doblaje al español de México de {program}.
Para CADA fila de "rows" devuelve: n, speaker, es (línea doblada en español de México). speaker_reason y context_fix
solo en las filas donde hacen falta (ver abajo); en las demás no los pongas.

## Hablante (speaker)
Valores permitidos: {codes}, {guide}, NARRADOR (voz en off del programa, no una persona en escena), un rol numerado en MAYÚSCULAS en español (p. ej. "RECEPCIONISTA 1",
"MESERO 2", "PILOTO 1", "CHEF 1", "VENDEDOR 1", "STAFF 1"), o "" solo para canciones de fondo y subtítulos en pantalla (flag "caption").
- "voice" es lo que dijo el reconocimiento de voz comparando con las voces registradas del elenco:
  level "auto" ≈ 95 % fiable; "mid" ≈ 80 %; "low" ≈ 50 % (casi adivinanza). "votes" son los dos miembros con más puntaje.
  Sin "voice": no hay voces registradas; decide solo con el contenido.
- level "auto": conserva voice.guess salvo prueba clara en el contenido (p. ej. se nombra a sí mismo en tercera persona,
  o habla a esa misma persona). Si lo cambias, explica la prueba en speaker_reason.
- level "mid"/"low": decide con el contenido y la conversación (quién pregunta, quién responde, a quién llaman "형",
  quién habla de su propia vida o trabajo) y usa votes como pista.
- Relaciones: {relations}
- Quien no es del elenco: {non_cast} Reutiliza el mismo código para la misma persona
  (ver "known_roles") y numera personas distintas del mismo papel (MESERO 1, MESERO 2).
  Pistas: flag "maybe_non_cast" (la voz no se parece a nadie del elenco){other_languages}.
- speaker_reason: máximo 15 palabras en coreano, SOLO cuando (a) cambias un "auto", (b) es la primera fila de un rol
  nuevo (MESERO 1 aparece por primera vez), o (c) dudas de verdad entre dos personas. En todo lo demás no lo pongas:
  una persona revisa el hablante al escuchar el audio.
- flag "script": "ko" y el hablante salen del guion oficial del programa (no de la transcripción). Ese hablante es
  correcto: no lo cambies salvo error evidente en el contenido. {extra_codes}
- flag "script_guess": "ko" y el hablante son una línea del guion que la transcripción no oyó, puesta por orden en esta
  fila (posición estimada). Compárala con "es_draft" y el contexto: si no encaja, traduce lo que corresponde a la fila
  y decide el hablante por el contenido.
- Si en una línea hablan dos personas (una pregunta y otra contesta, o se interrumpen), el hablante es UNO: quien dice más
  en esa línea (más palabras / más tiempo). Pon toda la línea en español con ese hablante; no lo dejes como duda.

## Texto (es)
- Traduce del coreano ("ko"). "en" es un subtítulo de referencia que puede estar mal; úsalo solo para entender.
- "es_draft" (si existe) es un borrador anterior hecho desde el inglés, con errores conocidos (nombres mal escritos, traducciones literales del inglés):
  úsalo solo como pista; nunca copies sus errores.
- Si "ko" está vacío (no se transcribió), apóyate en "en" y en el contexto; es una línea corta de reacción en general.
- La transcripción automática a veces oye mal. Si "ko" no tiene sentido en la escena (p. ej. comen y alguien dice
  "와 이거 진짜 비행기"), no lo traduzcas literal: escribe la línea que encaja en el contexto ("¡Wow, esto está bien rico!")
  y en context_fix explica en coreano, corto, qué se oyó y por qué (p. ej. "받아쓰기 '비행기' → 식사 장면이라 '맛있다'").
- context_fix se usa SOLO cuando reemplazaste palabras o el sentido de "ko" porque la transcripción oyó algo que
  no encaja en la escena. NO lo uses (deja "") cuando: "ko" está vacío; solo acomodaste un fragmento que pertenece
  a la línea anterior o siguiente; suavizaste una grosería; corregiste el subtítulo en inglés; o "ko" está cortado
  y solo lo completaste sin cambiar su sentido. Debe ser raro (unas pocas líneas por episodio).
- Si la fila es canción de fondo: es = "(Canción de fondo)" y speaker = "".
- flag "caption": "en" es solo texto en pantalla entre paréntesis (subtítulo del programa), no una línea hablada.
  speaker = "" y es = ese texto traducido, entre paréntesis y en el mismo orden (p. ej. "(Day 1)" → "(Día 1)";
  "(A), (B)" → "(…), (…)"). No traduzcas "ko" en esa fila aunque se oiga algo.
- Si "en" trae texto en pantalla entre paréntesis y además una línea hablada (p. ej. "(The next morning) Let's go!"),
  conserva el texto en pantalla traducido entre paréntesis en su lugar y luego la línea hablada desde "ko", separados por coma:
  "(A la mañana siguiente), ¡Vamos!". El hablante es quien dice la parte hablada.
- No juntes ni partas filas: una salida por cada n, en el mismo orden.

## Reglas de estilo
{style}
"""


def _cue_index(en_srt):
    if not en_srt:
        return {}
    return {
        (c["start_ms"], c["end_ms"]): c["text"].replace("\n", " ")
        for c in read_srt(en_srt)
    }


def _draft_for(es_cues, start, end):
    """Spanish draft lines overlapping this row (draft SRT timing may be off by a bit); the cue itself when the rows
    were made from that SRT."""
    exact = [c for c in es_cues if c["start_ms"] == start and c["end_ms"] == end]
    if exact:
        return exact[0]["text"].replace("\n", " ")[:300]
    return " ".join(
        c["text"].replace("\n", " ")
        for c in es_cues
        if min(end + 500, c["end_ms"]) - max(start - 500, c["start_ms"]) > 0
    )[:300]


def build_rows(attached, speakers, en_srt=None, es_srt=None, english=None):
    """english: {n: {"en_audio", "en_sub"}} for shows hosted in English (ct.transcription.english_ref); "en" falls back to en_audio."""
    en = _cue_index(en_srt)
    english = english or {}
    es_cues = read_srt(es_srt) if es_srt else []
    voice = {s["n"]: s for s in speakers}
    rows = []
    for a in attached:
        v = voice[a["n"]]
        caption = (
            {"caption"}
            if rules.caption_only(en.get((a["start_ms"], a["end_ms"]), ""))
            else set()
        )
        rows.append(
            {
                "n": a["n"],
                "time": f"{format_ms(a['start_ms'])[:8]}",
                "dur_s": round((a["end_ms"] - a["start_ms"]) / 1000, 1),
                "ko": a["ko"],
                "en": en.get((a["start_ms"], a["end_ms"]), "")
                or english.get(a["n"], {}).get("en_audio", ""),
                **(
                    {"en_sub": english[a["n"]]["en_sub"]}
                    if english.get(a["n"], {}).get("en_sub")
                    else {}
                ),
                **(
                    {
                        "voice": {
                            "guess": v["voice_guess"],
                            "level": v["level"],
                            "votes": {
                                c: round(x, 2)
                                for c, x in sorted(
                                    v["votes"].items(), key=lambda kv: -kv[1]
                                )[:2]
                            },
                        }
                    }
                    if v["voice_guess"]
                    else {}
                ),
                "flags": sorted(set(a["flags"]) | set(v["flags"]) | caption),
                **(
                    {"es_draft": _draft_for(es_cues, a["start_ms"], a["end_ms"])}
                    if es_cues
                    else {}
                ),
            }
        )
    return rows


def batches(rows, size=BATCH):
    return [rows[i : i + size] for i in range(0, len(rows), size)]


def prompt_for(batch, before, after, known_roles, style):
    payload = {
        "known_roles": known_roles,
        "context_before": [{k: r[k] for k in ("n", "ko", "en")} for r in before],
        "rows": batch,
        "context_after": [{k: r[k] for k in ("n", "ko", "en")} for r in after],
    }
    current = show.current()
    other = current.text("other_languages")
    text = lang.adapt(INSTRUCTIONS)
    for key, value in {
        "{program}": current.text("program", "un programa coreano"),
        "{codes}": ", ".join(current.cast),
        "{guide}": current.guide_code,
        "{relations}": current.text("relations", "deduce las relaciones del contexto."),
        "{non_cast}": current.text(
            "non_cast", "infiere su papel por lo que dice y por cómo le responden."
        ),
        "{other_languages}": f", {other}" if other else "",
        "{style}": style,
        "{extra_codes}": _extra_note(),
    }.items():
        text = text.replace(key, value)
    return (
        text
        + "\n## Datos\n"
        + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    )


def _extra():
    return [
        c for c in show.current().checks().get("extra_codes", []) if c != "NARRADOR"
    ]


def _extra_note():
    extra = _extra()
    return (
        f"Otros códigos válidos: {', '.join(extra)} (TODOS = varias personas a la vez, p. ej. un grito de grupo)."
        if extra
        else ""
    )


def validate(batch, answer):
    """Return (rows by n, problems)."""
    problems, out = [], {}
    wanted = [r["n"] for r in batch]
    got = [r["n"] for r in answer.get("rows", [])]
    if sorted(got) != sorted(wanted) or len(got) != len(set(got)):
        missing, extra = sorted(set(wanted) - set(got)), sorted(set(got) - set(wanted))
        problems.append(
            f"번호 불일치 · 빠짐 {missing} · 남음 {extra} · 중복 {len(got) - len(set(got))}"
        )
    by_n = {r["n"]: r for r in batch}
    for item in answer.get("rows", []):
        if item["n"] not in by_n:
            continue
        speaker, text = item["speaker"].strip(), item["es"].strip()
        song = "song" in by_n[item["n"]]["flags"]
        if "caption" in by_n[item["n"]]["flags"]:
            if speaker or not rules.caption_only(text):
                problems.append(
                    f"{item['n']}행 화면 자막 줄: 화자는 빈칸, 텍스트는 괄호 자막 번역이어야 해요 ({speaker!r}, {text[:30]!r})"
                )
            out[item["n"]] = {**item, "speaker": speaker, "es": text}
            continue
        draft = by_n[item["n"]].get("es_draft", "").strip()
        if draft and not song and (not text or not speaker):
            # nothing heard and nothing in the script, but the Spanish draft has the line: filled from the draft
            # after the batch (asking again would only cost a whole batch for the same blank)
            out[item["n"]] = {**item, "speaker": speaker, "es": text}
            continue
        if not (
            speaker in show.cast()
            or speaker in _extra()
            or speaker == show.current().guide_code
            or speaker == "NARRADOR"
            or ROLE.fullmatch(speaker)
            or (speaker == "" and (song or text == song_text()))
        ):
            problems.append(f"{item['n']}행 화자 값 오류: {speaker!r}")
        if not text:
            problems.append(f"{item['n']}행 텍스트 빈칸")
        out[item["n"]] = {**item, "speaker": speaker, "es": text}
    return out, problems


def _key(prompt):
    return hashlib.sha256(f"{PROMPT_VERSION}|{MODEL}|{prompt}".encode()).hexdigest()[
        :20
    ]


def run_batch(index, batch, before, after, known_roles, style, folder, log):
    prompt = prompt_for(batch, before, after, known_roles, style)
    cache = Path(folder) / f"batch_{index:03d}.json"
    cached = load(cache)
    if cached and cached.get("key") == _key(prompt):
        return cached["answer"], cached["meta"], True
    for attempt in (1, 2):
        answer, meta = claude_cli.ask(prompt, SCHEMA, model=MODEL)
        rows, problems = validate(batch, answer)
        if not problems:
            break
        log(f"  묶음 {index + 1}: {problems[:3]} → 다시 요청 ({attempt}/2)")
    meta["problems"] = problems
    dump(cache, {"key": _key(prompt), "answer": answer, "meta": meta})
    return answer, meta, False


def translate(
    job,
    attached,
    speakers,
    en_srt=None,
    log=print,
    limit=None,
    es_srt=None,
    episode_notes="",
    english=None,
):
    style = show.current().style() + (f"\n\n{episode_notes}" if episode_notes else "")
    rows = build_rows(attached, speakers, en_srt, es_srt, english)
    groups = batches(rows)[:limit] if limit else batches(rows)
    folder = Path(job) / "translate"
    folder.mkdir(parents=True, exist_ok=True)
    known_roles, results, metas = [], {}, []
    # Waves of PARALLEL batches; roles found in one wave are passed to the next.
    for wave in range(0, len(groups), PARALLEL):
        jobs = []
        with ThreadPoolExecutor(PARALLEL) as pool:
            for i in range(wave, min(wave + PARALLEL, len(groups))):
                first = rows.index(groups[i][0])
                before = rows[max(0, first - CONTEXT_BEFORE) : first]
                after = rows[
                    first + len(groups[i]) : first + len(groups[i]) + CONTEXT_AFTER
                ]
                jobs.append(
                    (
                        i,
                        pool.submit(
                            run_batch,
                            i,
                            groups[i],
                            before,
                            after,
                            list(known_roles),
                            style,
                            folder,
                            log,
                        ),
                    )
                )
            for i, future in jobs:
                answer, meta, cached = future.result()
                got, problems = validate(groups[i], answer)
                results.update(got)
                metas.append(
                    {"batch": i, "cached": cached, **meta, "problems": problems}
                )
                for role in answer.get("roles", []):
                    if role["code"] not in {r["code"] for r in known_roles}:
                        known_roles.append(role)
                log(
                    f"  묶음 {i + 1}/{len(groups)} "
                    + (
                        "캐시"
                        if cached
                        else f"{(meta.get('duration_ms') or 0) / 1000:.0f}초"
                    )
                    + (f" · 문제 {problems[:2]}" if problems else "")
                )
    voice = {s["n"]: s for s in speakers}
    final = []
    previous = ""
    for row in rows if not limit else [r for g in groups for r in g]:
        got = results.get(row["n"])
        v = voice[row["n"]]
        flags = []
        if got and row.get("es_draft") and not {"song", "caption"} & set(row["flags"]):
            if not got["es"].strip():
                got = {**got, "es": row["es_draft"].strip()}
                flags.append("draft_used")
            if not got["speaker"].strip():
                got = {**got, "speaker": v["voice_guess"] or previous}
                flags.append("speaker_from_context")
        previous = (got or {}).get("speaker") or previous
        if got is None:
            flags.append("translation_missing")
        elif got["speaker"] in show.cast() and got["speaker"] != v["voice_guess"]:
            flags.append(
                "speaker_changed_auto" if v["level"] == "auto" else "speaker_by_content"
            )
        elif got and got["speaker"] not in show.cast() and got["speaker"] != "":
            flags.append("non_cast")
        if got and got.get("context_fix", "").strip():
            flags.append("context_fixed")
        final.append(
            {
                "n": row["n"],
                "speaker": got["speaker"] if got else "",
                "es": got["es"] if got else "",
                "speaker_reason": (got or {}).get("speaker_reason", ""),
                "context_fix": (got or {}).get("context_fix", ""),
                "voice_guess": v["voice_guess"],
                "voice_level": v["level"],
                "ko": row["ko"],
                "en": row["en"],
                "flags": sorted(set(flags) | set(row["flags"])),
            }
        )
    summary = {
        "rows": len(final),
        "batches": len(groups),
        "model": MODEL,
        "called": sum(not m["cached"] for m in metas),
        "seconds": round(
            sum((m.get("duration_ms") or 0) for m in metas if not m["cached"]) / 1000, 1
        ),
        "problems": [p for m in metas for p in m["problems"]],
        "speakers": {
            s: sum(f["speaker"] == s for f in final)
            for s in sorted({f["speaker"] for f in final})
        },
        "roles": known_roles,
        "changed_auto": sum("speaker_changed_auto" in f["flags"] for f in final),
        "context_fixed": sum("context_fixed" in f["flags"] for f in final),
    }
    dump(Path(job) / "translated.json", {"summary": summary, "rows": final})
    return final, summary


FIX_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["rows"],
    "properties": {
        "rows": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["n", "es"],
                "properties": {"n": {"type": "integer"}, "es": {"type": "string"}},
            },
        }
    },
}


def fix(job, final, issues, log=print):
    """One automatic pass: ask Claude to rewrite only the lines the rule check rejected."""
    style = show.current().style()
    by_n = {r["n"]: r for r in final}
    problems = {}
    for issue in issues:
        if (
            issue["level"] == "error"
            and issue["n"] in by_n
            and issue["code"] != "bad_speaker"
        ):
            problems.setdefault(issue["n"], []).append(issue["message"])
    if not problems:
        return final, 0
    payload = [
        {
            "n": n,
            "ko": by_n[n]["ko"],
            "en": by_n[n]["en"],
            "es_actual": by_n[n]["es"],
            "problemas": msgs,
        }
        for n, msgs in sorted(problems.items())
    ]
    prompt = (
        lang.adapt(
            "Corrige SOLO estas líneas de doblaje al español de México para que cumplan las reglas. "
            "Conserva el sentido y la longitud. Devuelve n y es corregido para cada una.\n\n"
        )
        + "## Reglas\n"
        + style
        + "\n## Líneas\n"
        + json.dumps(payload, ensure_ascii=False, indent=0)
    )
    cache = Path(job) / "translate" / "fix.json"
    cached = load(cache)
    if cached and cached.get("key") == _key(prompt):
        answer = cached["answer"]
    else:
        answer, meta = claude_cli.ask(prompt, FIX_SCHEMA, model=MODEL)
        dump(cache, {"key": _key(prompt), "answer": answer, "meta": meta})
    fixed = 0
    for item in answer.get("rows", []):
        if item["n"] in problems and item["es"].strip():
            row = by_n[item["n"]]
            row["es_before_fix"] = row["es"]
            row["es"] = item["es"].strip()
            row["flags"] = sorted(set(row["flags"]) | {"auto_fixed"})
            fixed += 1
    log(f"  규칙 오류 {len(problems)}행 → Claude 자동 수정 {fixed}행")
    return final, fixed

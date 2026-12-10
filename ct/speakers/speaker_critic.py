"""Step 8-2 · speaker critic: re-read uncertain lines scene by scene and look ONLY for speaker contradictions.

Two narrow calls, as in critic/verifier translation systems (one class of error per critic, then a check):
1. Find      per scene (~50 lines): which uncertain lines contradict the dialogue — someone calls the listener
             by the speaker's own name, says 형 to a younger member, answers their own question, refers to
             themself in the third person, a reply that only makes sense from another person.
2. Verify    a second call looks at each claim with its few surrounding lines and accepts or rejects it.
Use          accepted claims become priority-1 "check" lines; the speaker is NOT changed (change=True would).
Measured (2026-11-29, caption labels hidden as the answer key): test episode 0 changes, 2 of 4 flagged caption lines
really wrong; test episode 1 change (wrong), 1 of 2 flagged really wrong. Text alone rarely shows who spoke, so this
step is OFF by default (ct.pipeline.run --critic) and never changes speakers by default. Its best signal: one sentence
split over two lines with different speakers.
Never touched: lines settled by a burned-in caption, and lines where a sure voice match agrees.

jobs/<show>/EPxx/critic/ (cached per scene), critic_report.json.
"""

import hashlib
import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ct.core.util import dump, load
from ct.services import claude_cli
from ct.shows import show
from ct.translation import rules

PROMPT_VERSION = 1
MODEL = "sonnet"
WINDOW, CONTEXT = 50, 6
PARALLEL = 3
VERIFY_BATCH = 25
CAPTION_FLAGS = {"caption_ok", "caption_set_tag", "caption_set_color"}

FIND_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["issues"],
    "properties": {
        "issues": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "n",
                    "current",
                    "proposed",
                    "kind",
                    "evidence_ko",
                    "confidence",
                ],
                "properties": {
                    "n": {"type": "integer"},
                    "current": {"type": "string"},
                    "proposed": {"type": "string"},
                    "kind": {
                        "type": "string",
                        "enum": [
                            "호칭",
                            "자기지칭",
                            "질문대답",
                            "대화흐름",
                            "관계",
                            "기타",
                        ],
                    },
                    "evidence_ko": {"type": "string"},
                    "confidence": {"type": "string", "enum": ["alta", "media"]},
                },
            },
        }
    },
}

VERIFY_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["verdicts"],
    "properties": {
        "verdicts": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["n", "agree", "speaker", "reason_ko"],
                "properties": {
                    "n": {"type": "integer"},
                    "agree": {"type": "boolean"},
                    "speaker": {"type": "string"},
                    "reason_ko": {"type": "string"},
                },
            },
        }
    },
}

FIND = """Revisas la hoja de hablantes de {program} (doblaje; cada línea se generará con la voz de su hablante).
Tu ÚNICA tarea: encontrar líneas "target" cuyo hablante CONTRADICE el diálogo. No revises la traducción.

Elenco (código: nombre coreano, cómo lo llaman):
{cast}
Relaciones: {relations}
{episode}
Cada línea trae "ev" (en qué se basa su hablante): "subtítulo" (rótulo en pantalla, casi seguro), "voz segura",
"voz débil", "contenido" (decidido por el contexto), "papel" (no es del elenco). Solo puedes objetar líneas con target=true.

Objeta SOLO con prueba concreta en el texto coreano ("ko") o su secuencia, por ejemplo:
- el hablante llama a su interlocutor por el nombre o apodo del propio hablante ("한별아" dicho por SUNNY);
- usa 형/형님/선배 hacia alguien menor, o un menor recibe 형 del mayor según las relaciones;
- se refiere a sí mismo en tercera persona, o habla de la vida/trabajo de otro como propia;
- responde su propia pregunta, o la respuesta solo tiene sentido viniendo de otra persona de la escena;
- un rótulo "subtítulo" cercano muestra quién está hablando en ese intercambio.
No objetes por estilo o por intuición. Si no hay prueba, no hay objeción (lo normal es que haya pocas o ninguna).
proposed: un código del elenco, un papel numerado (MESERO 1) o NARRADOR. evidence_ko: la prueba, citando el coreano.
confidence: alta solo si la prueba es directa.

## Escena
{scene}
"""

VERIFY = """Eres el segundo revisor. Otro revisor propone cambiar el hablante de algunas líneas de {program}.
Para cada propuesta mira las líneas vecinas y decide si la prueba es real y suficiente.
agree=true solo si el cambio es claramente correcto; speaker = quién habla según tú (código del elenco, papel numerado,
NARRADOR, o el actual si no se debe cambiar). reason_ko: una frase en coreano.

Elenco: {cast}
Relaciones: {relations}

## Propuestas con contexto
{claims}
"""


def _evidence(row):
    flags = set(row["flags"])
    if flags & CAPTION_FLAGS:
        return "subtítulo"
    if row["speaker"] not in show.cast():
        return "papel"
    if row["voice_level"] == "auto" and row["voice_guess"] == row["speaker"]:
        return "voz segura"
    if row["voice_guess"] and row["voice_guess"] != row["speaker"]:
        return "contenido"
    return "voz débil"


def targets(final, hidden=()):
    """Lines the critic may question. hidden: lines whose caption evidence is withheld (evaluation only)."""
    out = []
    for row in final:
        if not row["speaker"]:
            continue
        ev = "voz débil" if row["n"] in hidden else _evidence(row)
        if ev in ("voz débil", "contenido") or (
            ev == "papel" and row["voice_level"] != "auto"
        ):
            out.append(row["n"])
    return set(out)


def _cast_text():
    current = show.current()
    return "\n".join(
        f"- {c['code']}: {c.get('name_ko', '')} ({', '.join(c.get('aliases', [])[:6])})"
        for c in current.profile["cast"]
    )


def _line(row, target, ev):
    return {
        "n": row["n"],
        "speaker": row["speaker"],
        "ev": ev,
        "target": target,
        "ko": row["ko"],
        "en": row.get("en", ""),
        "es": row["es"],
    }


def scenes(final, chosen, hidden=()):
    out = []
    for start in range(0, len(final), WINDOW):
        core = final[start : start + WINDOW]
        if not any(r["n"] in chosen for r in core):
            continue
        lines = []
        for row in final[max(0, start - CONTEXT) : start + WINDOW + CONTEXT]:
            ev = "voz débil" if row["n"] in hidden else _evidence(row)
            lines.append(_line(row, row["n"] in chosen and row in core, ev))
        out.append(lines)
    return out


def _ask_cached(folder, prompt, schema, ask):
    key = hashlib.sha256(f"{PROMPT_VERSION}|{MODEL}|{prompt}".encode()).hexdigest()[:20]
    path = Path(folder) / f"{key}.json"
    cached = load(path)
    if cached:
        return cached["answer"], True
    answer, _ = ask(prompt, schema, model=MODEL)
    dump(path, {"answer": answer})
    return answer, False


def run(
    job,
    final,
    briefing_text="",
    ask=claude_cli.ask,
    log=print,
    hidden=(),
    apply=True,
    change=False,
):
    """Returns (final with changes applied, report)."""
    job = Path(job)
    folder = job / "critic"
    folder.mkdir(parents=True, exist_ok=True)
    current = show.current()
    by_n = {r["n"]: r for r in final}
    order = [r["n"] for r in final]
    chosen = targets(final, hidden)
    common = {
        "{program}": current.text("program", "un programa coreano"),
        "{cast}": _cast_text(),
        "{relations}": current.text("relations", "(sin datos)"),
        "{episode}": briefing_text[:2500] if briefing_text else "",
    }

    def fill(template, extra):
        text = template
        for k, v in {**common, **extra}.items():
            text = text.replace(k, v)
        return text

    began = time.monotonic()
    found = []
    windows = scenes(final, chosen, hidden)
    with ThreadPoolExecutor(PARALLEL) as pool:
        futures = [
            pool.submit(
                _ask_cached,
                folder,
                fill(FIND, {"{scene}": json.dumps(w, ensure_ascii=False, indent=0)}),
                FIND_SCHEMA,
                ask,
            )
            for w in windows
        ]
        for future in futures:
            answer, _ = future.result()
            for issue in answer.get("issues", []):
                n = issue["n"]
                if (
                    n in chosen
                    and n in by_n
                    and issue["proposed"] != by_n[n]["speaker"]
                    and rules.valid_speaker(issue["proposed"], "x")
                ):
                    found.append(issue)
    log(f"  장면 {len(windows)}개 · 의심 {len(found)}줄")
    verdicts = {}
    for i in range(0, len(found), VERIFY_BATCH):
        claims = []
        for issue in found[i : i + VERIFY_BATCH]:
            k = order.index(issue["n"])
            around = [
                {
                    "n": r["n"],
                    "speaker": r["speaker"],
                    "ko": r["ko"],
                    "en": r.get("en", ""),
                }
                for r in (by_n[m] for m in order[max(0, k - 4) : k + 5])
            ]
            claims.append(
                {
                    "n": issue["n"],
                    "actual": issue["current"],
                    "propuesta": issue["proposed"],
                    "prueba": issue["evidence_ko"],
                    "contexto": around,
                }
            )
        answer, _ = _ask_cached(
            folder,
            fill(
                VERIFY, {"{claims}": json.dumps(claims, ensure_ascii=False, indent=0)}
            ),
            VERIFY_SCHEMA,
            ask,
        )
        for v in answer.get("verdicts", []):
            verdicts[v["n"]] = v
    changed, doubts, rejected = [], [], []
    for issue in found:
        n, v = issue["n"], verdicts.get(issue["n"])
        if not v or not v["agree"]:
            rejected.append(n)
            continue
        row = by_n[n]
        detail = f"{issue['current']} → {issue['proposed']}: {issue['evidence_ko']} / 검증: {v['reason_ko']}"
        if (
            change
            and issue["confidence"] == "alta"
            and v["speaker"] == issue["proposed"]
        ):
            changed.append(
                {"n": n, "from": row["speaker"], "to": issue["proposed"], "why": detail}
            )
            if apply:
                row.update(
                    speaker_before_critic=row["speaker"],
                    speaker=issue["proposed"],
                    critic=detail,
                )
                row["flags"] = sorted(set(row["flags"]) | {"critic_changed"})
        else:
            doubts.append(
                {
                    "n": n,
                    "speaker": row["speaker"],
                    "maybe": v["speaker"] or issue["proposed"],
                    "why": detail,
                }
            )
            if apply:
                row["critic"] = detail
                row["flags"] = sorted(set(row["flags"]) | {"critic_doubt"})
    report = {
        "targets": len(chosen),
        "scenes": len(windows),
        "found": len(found),
        "changed": changed,
        "doubts": doubts,
        "rejected": rejected,
        "seconds": round(time.monotonic() - began),
        "at": time.strftime("%Y-%m-%d %H:%M"),
    }
    if apply:
        dump(job / "critic_report.json", report)
    return final, report

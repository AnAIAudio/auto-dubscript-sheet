"""Turn a reviewer's Spanish text corrections into proposed style rules (Claude CLI, subscription).

Claude only proposes; a person presses "적용" on the screen and the rule is appended to
shows/<slug>/style.md under "Aprendido de revisiones". The next episode's translation prompt includes it.
"""

import hashlib
import json
import time
from pathlib import Path

from ct.core.util import dump, load
from ct.services import claude_cli
from ct.shows import show
from ct.translation import lang

MIN_EDITS = 3
SECTION = "## Aprendido de revisiones"

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["suggestions"],
    "properties": {
        "suggestions": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["id", "rule", "why", "examples"],
                "properties": {
                    "id": {"type": "string"},
                    "rule": {"type": "string"},
                    "why": {"type": "string"},
                    "examples": {"type": "array", "items": {"type": "integer"}},
                },
            },
        }
    },
}

PROMPT = """Un revisor nativo corrigió estas líneas de doblaje al español de México (antes → después).
Propón reglas de estilo CORTAS que expliquen correcciones que se repiten o que reflejan una preferencia clara
(vocabulario, tono, nombres, longitud, groserías, muletillas). No propongas reglas para correcciones aisladas
de sentido (errores puntuales). No repitas reglas que ya están en las reglas actuales.
- rule: una línea en español, en imperativo, lista para añadir a la guía.
- why: una frase en coreano para el revisor.
- examples: números n de las líneas que la justifican.
- id: identificador corto en minúsculas (p. ej. "orale-no-wow").
Si no hay patrón claro, devuelve suggestions vacía.

## Reglas actuales
{style}

## Correcciones
{edits}
"""


def edits(job):
    job = Path(job)
    final = {r["n"]: r for r in load(job / "final.json")["rows"]}
    out = []
    for key, c in load(job / "corrections.json", {}).items():
        n = int(key)
        if c.get("es") is not None and c["es"].strip() != final[n]["es"].strip():
            out.append(
                {
                    "n": n,
                    "ko": final[n]["ko"],
                    "antes": final[n]["es"],
                    "despues": c["es"],
                }
            )
    return out


def suggest(job, ask=claude_cli.ask):
    job = Path(job)
    found = edits(job)
    path = job / "style_suggestions.json"
    if len(found) < MIN_EDITS:
        result = {"status": "few_edits", "edits": len(found), "suggestions": []}
        dump(path, result)
        return result
    prompt = (
        lang.adapt(PROMPT)
        .replace("{style}", show.current().style())
        .replace("{edits}", json.dumps(found, ensure_ascii=False, indent=0))
    )
    key = hashlib.sha256(prompt.encode()).hexdigest()[:16]
    cached = load(path)
    if cached and cached.get("key") == key:
        return cached
    answer, _ = ask(prompt, SCHEMA)
    result = {
        "status": "ok",
        "key": key,
        "edits": len(found),
        "suggestions": [{**s, "applied": False} for s in answer.get("suggestions", [])],
    }
    dump(path, result)
    return result


def apply_suggestion(job, suggestion_id):
    job = Path(job)
    path = job / "style_suggestions.json"
    data = load(path, {"suggestions": []})
    for s in data["suggestions"]:
        if s["id"] == suggestion_id and not s["applied"]:
            style = show.current().style_path
            text = style.read_text("utf-8") if style.is_file() else ""
            if SECTION not in text:
                text = text.rstrip() + f"\n\n{SECTION}\n"
            text = (
                text.rstrip()
                + f"\n- {s['rule']} ({job.name}, {time.strftime('%Y-%m-%d')})\n"
            )
            style.write_text(text, "utf-8")
            s["applied"] = True
            dump(path, data)
            return s
    raise ValueError("이미 적용했거나 없는 제안이에요.")

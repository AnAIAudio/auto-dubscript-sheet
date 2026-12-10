"""Step 8-3 · translation critics (narrow, then verified), before the rule check.

1. Meaning   per batch of lines: does the Spanish say something the Korean does not? One class of error only:
             wrong meaning, missing/added content, numbers, negation, wrong subject/person, a cast name spelled
             against the show card, tú/usted against the relations. Style preferences are not errors.
             A second call verifies each claim and writes the corrected line; only verified fixes are applied.
2. Length    lines over the speaking-rate limit (too long for their time slot, bad for synthetic voices) are
             rewritten shorter with the same meaning; kept only if they really fit (counted, not judged).
Changed lines keep the old text (es_before_critic) and go to the check list (priority 1) with the reason.
Measured on a test episode (2026-11-29): meaning critic 11 fixes, ~9 clear improvements (a line that said the opposite,
a missing currency, film titles), 1 risky guess → on by default, every fix listened to by a person.
Length fit squeezed all 173 long lines into 0.3–0.5 s template slots but changed some meanings → off; replaced by
ct/translation/fit.py (step 8-5: fair cuts only, meaning check).

jobs/<show>/EPxx/tcritic/ (cached), tcritic_report.json.
"""

import hashlib
import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ct.core.util import dump, load
from ct.services import claude_cli
from ct.shows import show
from ct.translation import lang, rules

PROMPT_VERSION = 2
MODEL = "sonnet"
BATCH = 60
PARALLEL = 3
VERIFY_BATCH = 30
FIT_CPS = 17  # target when shortening (the rule flags above max_chars_per_second)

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
                "required": ["n", "kind", "problem_ko", "confidence"],
                "properties": {
                    "n": {"type": "integer"},
                    "kind": {
                        "type": "string",
                        "enum": [
                            "sentido",
                            "omisión",
                            "añadido",
                            "número",
                            "negación",
                            "persona",
                            "nombre",
                            "trato",
                            "idioma",
                        ],
                    },
                    "problem_ko": {"type": "string"},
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
                "required": ["n", "agree", "es", "reason_ko"],
                "properties": {
                    "n": {"type": "integer"},
                    "agree": {"type": "boolean"},
                    "es": {"type": "string"},
                    "reason_ko": {"type": "string"},
                },
            },
        }
    },
}

FIT_SCHEMA = {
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

FIND = """Eres revisor de exactitud de un doblaje al español de México de {program}.
Tu ÚNICA tarea: errores de EXACTITUD del español ("es") frente al coreano ("ko"). No corrijas estilo, ritmo ni gustos.
Cuenta como error solo esto:
- sentido: dice otra cosa que el coreano (o al revés de lo que se dice); omisión / añadido de información que importa;
- número o negación cambiados; persona o sujeto equivocado (quién hace qué, yo/tú/él);
- nombre: un nombre del elenco escrito distinto de la ficha (ver abajo);
- trato: usted/tú contrario a las relaciones (entre el elenco siempre tú).
- idioma: la línea quedó en otro idioma (inglés, turco…) o con un código de hablante (M.J) en vez del nombre: todo va
  en español y los nombres escritos como en la ficha.
"ko" es reconocimiento automático y puede venir mal o vacío: si el español corrigió con sentido un ko absurdo, NO es error;
si ko está vacío no lo juzgues. "en" es solo referencia. Usa las líneas vecinas para entender.
Pocas o ninguna objeción es lo normal; confidence alta solo si el error es claro.

Ficha (código: nombre coreano → cómo se escribe en español):
{cast}
Relaciones: {relations}
{episode}
## Líneas
{lines}
"""

VERIFY = """Eres el segundo revisor de un doblaje al español de México de {program}. Otro revisor marcó estas líneas
como errores de exactitud. Para cada una: agree=true solo si el error es real; entonces "es" = la línea corregida
(español de México natural para doblaje, igual de corta o más, sin cambiar lo que estaba bien). Si no es error,
agree=false y "es" = la línea actual sin cambios. reason_ko: una frase en coreano.
Ficha: {cast}
Relaciones: {relations}
## Marcas con contexto
{claims}
"""

FIT = """Acorta estas líneas de doblaje al español de México de {program} para que quepan en su tiempo.
Cada una trae "max": máximo de caracteres. Conserva el sentido, el tono y los nombres; quita relleno, no información.
Devuelve n y es (la línea acortada) para cada una.
{lines}
"""


def _cast_text():
    return "; ".join(
        f"{c['code']}: {c.get('name_ko', '')} → {c.get('es', '')}"
        for c in show.current().profile["cast"]
    )


def _ask_cached(folder, prompt, schema, ask):
    key = hashlib.sha256(f"{PROMPT_VERSION}|{MODEL}|{prompt}".encode()).hexdigest()[:20]
    path = Path(folder) / f"{key}.json"
    cached = load(path)
    if cached:
        return cached["answer"]
    answer, _ = ask(prompt, schema, model=MODEL)
    dump(path, {"answer": answer})
    return answer


def _seconds(template_row):
    return max(0.3, (template_row["end_ms"] - template_row["start_ms"]) / 1000)


def run(
    job,
    final,
    template_rows,
    briefing_text="",
    ask=claude_cli.ask,
    log=print,
    apply=True,
    fit=False,
):
    job = Path(job)
    folder = job / "tcritic"
    folder.mkdir(parents=True, exist_ok=True)
    current = show.current()
    common = {
        "{program}": current.text("program", "un programa coreano"),
        "{cast}": _cast_text(),
        "{relations}": current.text("relations", "(sin datos)"),
        "{episode}": briefing_text[:2000] if briefing_text else "",
    }

    def fill(template, extra):
        text = lang.adapt(template)
        for k, v in {**common, **extra}.items():
            text = text.replace(k, v)
        return text

    began = time.monotonic()
    by_n = {r["n"]: r for r in final}
    order = [r["n"] for r in final]
    tpl = {t["n"]: t for t in template_rows}
    spoken = [
        r
        for r in final
        if r["es"]
        and r["speaker"] != ""
        and r["es"] != rules.compiled()["rules"]["song_text"]
    ]

    # 1. meaning
    batches = [spoken[i : i + BATCH] for i in range(0, len(spoken), BATCH)]
    issues = []
    with ThreadPoolExecutor(PARALLEL) as pool:
        futures = [
            pool.submit(
                _ask_cached,
                folder,
                fill(
                    FIND,
                    {
                        "{lines}": json.dumps(
                            [
                                {
                                    "n": r["n"],
                                    "speaker": r["speaker"],
                                    "ko": r["ko"],
                                    "en": r.get("en", ""),
                                    "es": r["es"],
                                }
                                for r in b
                            ],
                            ensure_ascii=False,
                            indent=0,
                        )
                    },
                ),
                FIND_SCHEMA,
                ask,
            )
            for b in batches
        ]
        for future in futures:
            issues += [i for i in future.result().get("issues", []) if i["n"] in by_n]
    verdicts = {}
    for i in range(0, len(issues), VERIFY_BATCH):
        claims = []
        for issue in issues[i : i + VERIFY_BATCH]:
            k = order.index(issue["n"])
            claims.append(
                {
                    "n": issue["n"],
                    "tipo": issue["kind"],
                    "problema": issue["problem_ko"],
                    "linea": {
                        f: by_n[issue["n"]].get(f, "")
                        for f in ("speaker", "ko", "en", "es")
                    },
                    "contexto": [
                        {
                            "n": m,
                            "speaker": by_n[m]["speaker"],
                            "ko": by_n[m]["ko"],
                            "es": by_n[m]["es"],
                        }
                        for m in order[max(0, k - 3) : k + 4]
                        if m != issue["n"]
                    ],
                }
            )
        for v in _ask_cached(
            folder,
            fill(
                VERIFY, {"{claims}": json.dumps(claims, ensure_ascii=False, indent=0)}
            ),
            VERIFY_SCHEMA,
            ask,
        ).get("verdicts", []):
            verdicts[v["n"]] = v
    fixed, rejected = [], []
    for issue in issues:
        v = verdicts.get(issue["n"])
        row = by_n[issue["n"]]
        if (
            not v
            or not v["agree"]
            or not v["es"].strip()
            or v["es"].strip() == row["es"]
        ):
            rejected.append(issue["n"])
            continue
        fixed.append(
            {
                "n": issue["n"],
                "kind": issue["kind"],
                "before": row["es"],
                "after": v["es"].strip(),
                "why": f"{issue['kind']}: {issue['problem_ko']} / 검증: {v['reason_ko']}",
            }
        )
    if apply:
        for f in fixed:
            row = by_n[f["n"]]
            row.update(
                es_before_critic=row.get("es_before_critic", row["es"]),
                es=f["after"],
                tcritic=f["why"],
            )
            row["flags"] = sorted(set(row["flags"]) | {"tcritic_fixed"})
    log(f"  번역 비평: 의심 {len(issues)}줄 → 검증 통과 {len(fixed)}줄 고침")

    # 2. length fit
    limit = rules.compiled()["rules"]["max_chars_per_second"]
    long_rows = [
        r
        for r in spoken
        if r["n"] in tpl and len(r["es"]) / _seconds(tpl[r["n"]]) > limit
    ]
    shortened, still = [], []
    if fit and long_rows:
        items = [
            {
                "n": r["n"],
                "ko": r["ko"],
                "es": r["es"],
                "max": max(4, int(_seconds(tpl[r["n"]]) * FIT_CPS)),
            }
            for r in long_rows
        ]
        answers = {}
        for i in range(0, len(items), BATCH):
            for got in _ask_cached(
                folder,
                fill(
                    FIT,
                    {
                        "{lines}": json.dumps(
                            items[i : i + BATCH], ensure_ascii=False, indent=0
                        )
                    },
                ),
                FIT_SCHEMA,
                ask,
            ).get("rows", []):
                answers[got["n"]] = got["es"].strip()
        for item in items:
            new = answers.get(item["n"], "")
            fits = (
                new
                and len(new) / _seconds(tpl[item["n"]]) <= limit
                and len(new) < len(item["es"])
            )
            (shortened if fits else still).append(
                {"n": item["n"], "before": item["es"], "after": new}
            )
        if apply:
            for s in shortened:
                row = by_n[s["n"]]
                row.update(
                    es_before_critic=row.get("es_before_critic", row["es"]),
                    es=s["after"],
                )
                row["flags"] = sorted(set(row["flags"]) | {"shortened"})
        log(f"  길이 맞춤: 긴 줄 {len(long_rows)}줄 → 줄임 {len(shortened)}줄")
    report = {
        "checked": len(spoken),
        "issues": len(issues),
        "fixed": fixed,
        "rejected": rejected,
        "long": len(long_rows),
        "shortened": shortened,
        "not_fitted": [s["n"] for s in still],
        "seconds": round(time.monotonic() - began),
        "at": time.strftime("%Y-%m-%d %H:%M"),
    }
    if apply:
        dump(job / "tcritic_report.json", report)
    return final, report

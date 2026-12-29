"""8-3단계. 규칙 검사 전 번역 오류를 좁혀 찾고 별도 호출로 검증한다.

1. 의미: 한국어와 스페인어를 묶음별로 비교해 오역, 누락·추가, 수치·부정·주어·인물 오류, 작품 카드와 다른 이름이나 관계에 맞지 않는
tú/usted를 찾는다. 취향에 따른 표현 차이는 오류에서 제외한다. 두 번째 호출에서 지적을 검증하고 수정 대사를 작성하며 검증된 수정만 반영한다.
2. 길이: 발화 속도 한도를 넘는 행은 의미를 유지하며 줄이고, 글자 수를 직접 세어 시간 안에 들어오는 행만 채택한다.
수정한 행에는 원문을 es_before_critic에 보존하고 사유와 함께 검토 우선순위 1로 표시한다. 2026-11-29 시험 회차의 의미 수정 11건
중 약 9건은 명확한 개선(반대 의미, 빠진 통화 단위, 영화 제목 등)이었고 1건은 불확실한 추정이었다. 의미 검수는 기본으로 켜며 사람이 수정 대사를
들어 본다.
기존 길이 조정은 긴 173행을 0.3~0.5초 템플릿 구간에 맞추다가 일부 의미가 달라졌다. 이 기능은 끄고
ct/translation/fit.py(8-5단계)의 제한적 축약과 의미 검증으로 대체했다.
캐시는 jobs/<show>/EPxx/tcritic/, 보고서는 tcritic_report.json이다.
"""

import hashlib
import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ct.core.util import dump, load
from ct.services import claude_cli, models
from ct.shows import show
from ct.translation import lang, rules

PROMPT_VERSION = 2
MODEL = models.TRANSLATION_CRITIC
BATCH = 60
PARALLEL = 3
VERIFY_BATCH = 30
FIT_CPS = 17  # 축약 목표 속도. 규칙 검사에서는 max_chars_per_second를 넘으면 표시한다.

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

    # 1. 의미 검수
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

    # 2. 길이 조정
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

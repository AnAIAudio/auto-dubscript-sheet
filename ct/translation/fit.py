"""8-5단계. 할당된 시간에 비해 긴 스페인어 대사를 줄이고 의미가 보존됐는지 확인한다.

Dyna 등 음성 합성기가 시간 안에 말하려면 발화 속도 제한을 지켜야 한다. 초기에 translation_critic --fit(2026-11)은
0.3초짜리 행까지 초당 17자로 줄이면서 의미가 달라졌다. 이를 막기 위해 세 조건을 적용한다.
1. MAX_CUT보다 많이 줄여야 하면 타임코드 자체가 짧을 수 있어 사람에게 맡긴다.
2. 규칙 한도에 맞을 만큼만 줄인다. 뜻을 보존할 수 없으면 Claude가 빈 문자열을 반환할 수 있다.
3. 별도 호출에서 한국어·수정 전후 문장을 비교해 이름, 수치, 부정, 주어, 농담의 요점이나 어조가 달라지면 제외한다. 실제 글자 수도 세어 더 짧고
한도 안에 드는지 확인한다.
채택한 행은 원문을 es_before_fit에 남기고 shortened 표시와 함께 우선순위 3으로 검토한다. 캐시는
jobs/<show>/EPxx/fit/, 보고서는 fit_report.json이다.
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

PROMPT_VERSION = 1
MODEL = "sonnet"
BATCH = 50
PARALLEL = 3
MAX_CUT = (
    0.45  # 45% 넘게 줄여야 하는 대사는 내용 손실 우려가 있어 사람에게 맡긴다.
)

SHORT_SCHEMA = {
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

CHECK_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["verdicts"],
    "properties": {
        "verdicts": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["n", "same", "reason_ko"],
                "properties": {
                    "n": {"type": "integer"},
                    "same": {"type": "boolean"},
                    "reason_ko": {"type": "string"},
                },
            },
        }
    },
}

SHORT = """Acorta líneas de doblaje al español de México de {program} para que quepan en su tiempo de voz.
Cada línea trae "max" (máximo de caracteres, contando espacios y signos), "ko" (coreano original) y "es" (actual).
- Conserva TODO lo que importa: nombres, números, negaciones, quién hace qué, la pregunta o la orden, el remate del
  chiste y el tono (tú/usted, groserías suaves, energía). Quita solo relleno: repeticiones, muletillas, palabras
  que el contexto ya da, formas largas por cortas ("¿Qué es lo que vas a hacer?" → "¿Qué harás?").
- Español natural para doblaje, como lo diría la misma persona.
- Si no se puede acortar hasta "max" sin perder algo de lo anterior, devuelve es="" para esa línea.
Elenco: {cast}
{lines}
"""

CHECK = """Eres revisor de un doblaje al español de México de {program}. Otra persona acortó estas líneas para que
quepan en su tiempo. Para cada una compara "ko" (coreano), "antes" y "despues".
same=true solo si "despues" dice lo mismo que "antes": mismos nombres, números, negaciones, sujeto (quién hace qué),
misma pregunta/orden, mismo remate del chiste, mismo tono y trato. Quitar relleno o repeticiones está bien.
same=false si falta o cambia algo de eso, o si suena raro o poco natural. reason_ko: una frase corta en coreano.
{lines}
"""


def _ask_cached(folder, prompt, schema, ask):
    key = hashlib.sha256(f"{PROMPT_VERSION}|{MODEL}|{prompt}".encode()).hexdigest()[:20]
    path = Path(folder) / f"{key}.json"
    cached = load(path)
    if cached:
        return cached["answer"], False
    answer, _ = ask(prompt, schema, model=MODEL)
    dump(path, {"answer": answer})
    return answer, True


def _seconds(t):
    return max(0.3, (t["end_ms"] - t["start_ms"]) / 1000)


def _cast_text():
    return "; ".join(
        f"{c['code']}: {c.get('es', '')}" for c in show.current().profile["cast"]
    )


def candidates(final, template_rows):
    """(줄일 수 있는 행, 배정 시간이 너무 짧은 행)으로 나눈다."""
    limit = rules.compiled()["rules"]["max_chars_per_second"]
    song = rules.compiled()["rules"]["song_text"]
    tpl = {t["n"]: t for t in template_rows}
    fixable, slot = [], []
    for r in final:
        t = tpl.get(r["n"])
        es = r["es"] or ""
        if not t or not es.strip() or es == song or r["speaker"] == "":
            continue
        allowed = int(_seconds(t) * limit)
        parts = rules.caption_prefix(es)
        if (
            not parts
        ):  # 화면 문구가 대사 중간이나 끝에 있으면 사람이 줄인다.
            continue
        said = parts[1].strip()
        if len(said) <= allowed:
            continue
        (fixable if allowed >= len(said) * (1 - MAX_CUT) else slot).append((r, allowed))
    return fixable, slot


def run(job, final, template_rows, ask=claude_cli.ask, log=print, apply=True):
    job = Path(job)
    folder = job / "fit"
    folder.mkdir(parents=True, exist_ok=True)
    began = time.monotonic()
    program = show.current().text("program", "un programa coreano")
    fixable, slot = candidates(final, template_rows)

    def prompt(template, items):
        return (
            lang.adapt(template)
            .replace("{program}", program)
            .replace("{cast}", _cast_text())
            .replace(
                "{lines}", "\n".join(json.dumps(i, ensure_ascii=False) for i in items)
            )
        )

    called = 0
    # 1. 대사 줄이기
    head = {
        r["n"]: rules.caption_prefix(r["es"])[0] for r, _ in fixable
    }  # 앞에 붙은 화면 문구는 보존한다.
    items = [
        {"n": r["n"], "max": allowed, "ko": r["ko"], "es": r["es"][len(head[r["n"]]) :]}
        for r, allowed in fixable
    ]
    batches = [items[i : i + BATCH] for i in range(0, len(items), BATCH)]
    short = {}
    with ThreadPoolExecutor(PARALLEL) as pool:
        for answer, new in pool.map(
            lambda b: _ask_cached(folder, prompt(SHORT, b), SHORT_SCHEMA, ask), batches
        ):
            called += new
            for got in answer.get("rows", []):
                if got["n"] in head and got["es"].strip():
                    short[got["n"]] = head[got["n"]] + got["es"].strip()
    # 어차피 제외할 대사에 API를 호출하지 않도록 의미 검증 전에 길이부터 확인한다.
    allowed_by_n = {r["n"]: a for r, a in fixable}
    by_n = {r["n"]: r for r in final}
    tried = [
        n
        for n in allowed_by_n
        if short.get(n)
        and len(rules.spoken(short[n])) <= allowed_by_n[n]
        and len(short[n]) < len(by_n[n]["es"])
    ]
    gave_up = [n for n in allowed_by_n if not short.get(n)]
    over = [n for n in allowed_by_n if short.get(n) and n not in tried]
    # 2. 의미 보존 검증
    pairs = [
        {"n": n, "ko": by_n[n]["ko"], "antes": by_n[n]["es"], "despues": short[n]}
        for n in tried
    ]
    batches = [pairs[i : i + BATCH] for i in range(0, len(pairs), BATCH)]
    verdicts = {}
    with ThreadPoolExecutor(PARALLEL) as pool:
        for answer, new in pool.map(
            lambda b: _ask_cached(folder, prompt(CHECK, b), CHECK_SCHEMA, ask), batches
        ):
            called += new
            for v in answer.get("verdicts", []):
                verdicts[v["n"]] = v
    kept, rejected = [], []
    for n in tried:
        v = verdicts.get(n)
        entry = {
            "n": n,
            "before": by_n[n]["es"],
            "after": short[n],
            "why": (v or {}).get("reason_ko", "검증 답 없음"),
        }
        (kept if v and v["same"] else rejected).append(entry)
    if apply:
        for k in kept:
            row = by_n[k["n"]]
            row.update(es_before_fit=row.get("es_before_fit", row["es"]), es=k["after"])
            row["flags"] = sorted(set(row["flags"]) | {"shortened"})
    report = {
        "long": len(fixable) + len(slot),
        "tried": len(fixable),
        "slot_too_short": [r["n"] for r, _ in slot],
        "kept": kept,
        "rejected": rejected,
        "gave_up": gave_up,
        "still_over": over,
        "called": called,
        "seconds": round(time.monotonic() - began),
        "at": time.strftime("%Y-%m-%d %H:%M"),
    }
    if apply:
        dump(job / "fit_report.json", report)
    log(
        f"  긴 줄 {report['long']}줄 · 줄여볼 만한 줄 {len(fixable)} (시간 칸이 너무 짧은 줄 {len(slot)}은 사람 몫) → "
        f"줄임 {len(kept)} · 뜻 검증 탈락 {len(rejected)} · 못 줄임 {len(gave_up) + len(over)} (새로 호출 {called})"
    )
    return final, report

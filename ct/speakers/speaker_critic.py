"""8-2단계. 불확실한 대사를 장면별로 다시 읽어 화자 모순을 검토한다.

1. 탐지: 약 50행씩 살피며 상대방을 화자 자신의 이름으로 부르거나, 어린 사람에게 ‘형’이라 하거나, 자신의 질문에 대답하거나, 자신을 3인칭으로
지칭하는 등 다른 사람이 말해야 자연스러운 행을 찾는다.
2. 검증: 별도 호출로 주변 대사와 함께 각 지적의 타당성을 판단한다. 채택한 지적은 우선순위 1로 표시한다. change=True일 때만 화자를
바꾼다.
2026-11-29 자막 정답을 숨긴 평가에서 한 회차는 화자 변경 0건, 지적한 자막 행 4개 중 실제 오류 2개였다. 다른 회차는 변경 1건이 오답이고
지적한 2개 중 1개가 실제 오류였다. 문장 하나가 서로 다른 화자의 두 행으로 나뉜 경우가 가장 유용한 단서였다. 텍스트만으로 화자를 식별하기 어려워
기본값은 꺼짐이며 ct.pipeline.run --critic으로 켠다.
이름표 자막으로 확정됐거나 신뢰도 높은 음성 판정과 일치하는 행은 그대로 둔다. 장면별 결과는 jobs/<show>/EPxx/critic/에 캐시하고
critic_report.json에 보고한다.
"""

import hashlib
import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ct.core.util import dump, load
from ct.services import claude_cli, models
from ct.shows import show
from ct.translation import rules

PROMPT_VERSION = 1
MODEL = models.SPEAKER_CRITIC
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
    """화자 검토 대상이 될 수 있는 행을 구한다. hidden은 평가 목적으로 자막 근거를 숨긴 행이다."""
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
    """(채택한 변경을 반영한 최종 행, 보고서)를 반환한다."""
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

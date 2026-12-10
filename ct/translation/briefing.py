"""Step 6-2 · episode briefing: before translating, find out what happens in THIS episode (Claude + web search).

The show card says who the cast are; the briefing says where they go, what they do, and who else talks in this
episode (guide, pilot, instructor, guests). That is what the translator needs to name non-cast speakers and to
understand scenes. Kept short on purpose: long guidelines make translation worse, so only facts that change
lines or speakers go into the prompt. Every fact carries its URL; nothing found → no briefing (never guessed).

jobs/<show>/EPxx/briefing.json · runs beside transcription; if it fails (limit, no network) the episode goes on.
"""

import hashlib
import time
from pathlib import Path

from ct.core.util import dump, load
from ct.services import claude_cli
from ct.shows import show
from ct.translation import lang

PROMPT_VERSION = 1
MODEL = "sonnet"
MAX_NOTES = 12  # lines of translator notes that go into the prompt

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "found",
        "summary_ko",
        "places",
        "missions",
        "people",
        "terms",
        "notes_es",
        "sources",
    ],
    "properties": {
        "found": {"type": "boolean"},
        "summary_ko": {"type": "string"},
        "places": {"type": "array", "items": {"type": "string"}},
        "missions": {"type": "array", "items": {"type": "string"}},
        "people": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["who_ko", "code_hint", "note_ko"],
                "properties": {
                    "who_ko": {"type": "string"},
                    "code_hint": {"type": "string"},
                    "note_ko": {"type": "string"},
                },
            },
        },
        "terms": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["ko", "es"],
                "properties": {"ko": {"type": "string"}, "es": {"type": "string"}},
            },
        },
        "notes_es": {"type": "array", "items": {"type": "string"}},
        "sources": {"type": "array", "items": {"type": "string"}},
    },
}

PROMPT = """너는 한국 프로그램을 멕시코 스페인어로 더빙하는 팀의 자료 조사원이야.
작품 "{title}"의 {ep}회를 번역하기 직전이야. 이 회차에서 무슨 일이 있는지 인터넷에서 찾아 짧게 정리해.

이미 아는 것 (다시 찾지 마): 고정 출연자 {cast}. 작품 설명: {program}.
찾을 것 (이 회차만):
- 장소, 미션·게임·벌칙, 내기 결과처럼 대사에 나올 사건.
- 출연자 말고 말하는 사람: 가이드, 강사, 파일럿, 직원, 현지인, 게스트. 이름이 알려졌으면 이름도.
  code_hint: 시트에 쓸 역할명 (스페인어 대문자 + 번호, 예: "PILOTO 1", "GUÍA", "INSTRUCTOR 1").
- 이 회차에 새로 나오는 고유명사·용어와 스페인어 표기.
- notes_es: 번역가에게 줄 짧은 메모 (스페인어, 한 줄씩, 최대 {max_notes}줄). 대사나 화자 판단을 바꾸는 사실만.
  예: "El guía habla en inglés con Min-jun en el mercado." 일반적인 감상·홍보 문구는 빼.
규칙: 실제로 열어 본 기사·공식 소개 URL을 sources에 넣어. 이 회차 정보를 못 찾았으면 found=false 로 하고 나머지는 비워.
다른 회차 내용과 섞지 마 (방송일·회차 번호를 확인해).
"""


def _prompt(episode):
    current = show.current()
    cast = ", ".join(f"{c['display']}({c['code']})" for c in current.profile["cast"])
    return lang.adapt(
        PROMPT.replace("{title}", current.title)
        .replace("{ep}", str(episode))
        .replace("{cast}", cast)
        .replace("{program}", current.text("program", ""))
        .replace("{max_notes}", str(MAX_NOTES))
    )


def brief(job, episode, ask=claude_cli.ask, log=print):
    """Returns the briefing (cached per show/episode/prompt) or None if nothing reliable was found."""
    job = Path(job)
    prompt = _prompt(episode)
    key = hashlib.sha256(f"{PROMPT_VERSION}|{MODEL}|{prompt}".encode()).hexdigest()[:20]
    cached = load(job / "briefing.json")
    if cached and cached.get("key") == key:
        return cached if cached["briefing"].get("found") else None
    began = time.monotonic()
    answer, meta = ask(prompt, SCHEMA, model=MODEL, tools=("WebSearch", "WebFetch"))
    answer["sources"] = [u for u in answer.get("sources", []) if u.startswith("http")]
    if not answer["sources"]:  # no evidence, no briefing
        answer["found"] = False
    answer["notes_es"] = answer.get("notes_es", [])[:MAX_NOTES]
    result = {
        "key": key,
        "briefing": answer,
        "seconds": round(time.monotonic() - began),
        "at": time.strftime("%Y-%m-%d %H:%M"),
        "meta": meta,
    }
    dump(job / "briefing.json", result)
    return result if answer.get("found") else None


def prompt_block(result):
    """The short part the translation prompt gets ("" when there is no briefing)."""
    if not result:
        return ""
    b = result["briefing"]
    lines = [f"- {n}" for n in b["notes_es"]]
    people = [
        f"- {p['who_ko']} → {p['code_hint']}"
        + (f" ({p['note_ko']})" if p["note_ko"] else "")
        for p in b["people"]
        if p["code_hint"]
    ]
    terms = [f"- {t['ko']} → {t['es']}" for t in b["terms"]]
    parts = [
        "## Este episodio (investigado en internet; úsalo como contexto, la transcripción manda)"
    ]
    if b["missions"] or b["places"]:
        parts.append("Lugares y misiones: " + "; ".join(b["places"] + b["missions"]))
    if people:
        parts.append("Quién más habla y su código:\n" + "\n".join(people))
    if terms:
        parts.append("Términos:\n" + "\n".join(terms))
    if lines:
        parts.append("Notas:\n" + "\n".join(lines))
    return "\n".join(parts)


__all__ = ["brief", "prompt_block"]

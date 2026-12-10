"""Brazilian Portuguese shows (2026-11-30): same pipeline, only the target language differs."""

import json

from ct.shows import agent, show
from ct.translation import lang, rules, translate, translation_critic


def _pt(frozen_cards):
    path = frozen_cards / "test-show" / "profile.json"
    profile = json.loads(path.read_text("utf-8"))
    profile.pop("guide_code", None)
    path.write_text(
        json.dumps({**profile, "lang": "pt-BR"}, ensure_ascii=False), "utf-8"
    )
    show._load.cache_clear()
    return show.use("test-show")


def test_spanish_prompts_stay_byte_identical():
    assert show.current().lang == "es-MX"
    assert lang.adapt(translate.INSTRUCTIONS) == translate.INSTRUCTIONS
    assert lang.adapt(agent.PROMPT, "es-MX") == agent.PROMPT


def test_portuguese_show_uses_its_own_rules_and_prompts(frozen_cards):
    token = _pt(frozen_cards)
    try:
        current = show.current()
        assert current.lang == "pt-BR" and current.guide_code == "GUIA"
        assert (
            "português do Brasil" in current.style()
            and "(Música de fundo)" == current.checks()["song_text"]
        )
        text = translate.prompt_for([], [], [], [], current.style())
        assert (
            "portugués de Brasil" in text
            and "español de México" not in text
            and "GARÇOM 2" in text
        )
        assert "Idioma de salida" in text and "(Música de fundo)" in text
        assert translate.song_text() == "(Música de fundo)"
        assert "portugués" in lang.adapt(translation_critic.FIND)
    finally:
        show._current.reset(token)


def test_portuguese_rule_check(frozen_cards):
    token = _pt(frozen_cards)
    try:

        def codes(text, speaker="SUNNY"):
            return {
                i["code"]
                for i in rules.check_row({"n": 1, "speaker": speaker, "es": text})
            }

        assert codes("Vamos pegar o ônibus, cara!") == set()
        assert codes("Vamos apanhar o autocarro!") == {
            "forbidden"
        }  # Portugal, not Brazil
        assert codes("Thank you, gente!") == {"untranslated"}
        assert codes("¡Gracias!") == {"untranslated"}  # Spanish slipped through
        assert codes("O senhor quer mais?") == {"usted"}  # formal → human check
        assert (
            codes("Oi", speaker="GARÇOM 1") == set()
            and codes("Oi", speaker="GUIA") == set()
        )
        assert codes("Oi", speaker="ATENDENTE") == {
            "bad_speaker"
        }  # a role needs its number
        assert rules.valid_speaker("", "(Música de fundo)")
        assert not rules.valid_speaker("", "(Canción de fondo)")
        assert (
            "포르투갈어로"
            in next(
                iter(rules.check_row({"n": 1, "speaker": "SUNNY", "es": "Thank you!"}))
            )["message"]
        )
    finally:
        show._current.reset(token)


def test_agent_drafts_and_approves_in_the_chosen_language(frozen_cards, monkeypatch):
    monkeypatch.setattr(agent, "SHOWS", frozen_cards)
    base = frozen_cards / "talk"
    (base / "agent").mkdir(parents=True)
    (base / "materials").mkdir()
    (base / "materials" / "notes.txt").write_text("Sample Talk · MC 2명", "utf-8")
    (base / "agent" / "status.json").write_text(
        json.dumps({"title": "Sample Talk", "lang": "pt-BR"}), "utf-8"
    )
    asked = []

    def ask(prompt, schema, model=None, tools=(), **kw):
        asked.append(prompt)
        return {
            "kind": "variety",
            "identity_ko": "채널",
            "title_ko": "샘플 토크",
            "title_es": "Sample Talk",
            "summary_ko": "",
            "program_es": "um programa de variedades coreano",
            "relations_es": "",
            "relations_ko": "",
            "non_cast_es": "GUIA; outros: papel numerado (ATENDENTE 1)",
            "guide_code": "",
            "tone_ko": "",
            "style_md": "## Programa e elenco\n",
            "spellings": [],
            "asr_terms": [],
            "caption_roles": [],
            "questions_ko": [],
            "cast": [
                {
                    "code": "KEVIN",
                    "name_ko": "케빈",
                    "aliases": [],
                    "es": "Kevin",
                    "description_ko": "MC",
                    "main": True,
                    "sources": ["S1"],
                    "confidence": "alta",
                }
            ],
        }, {}

    result = agent.draft(
        "talk", "Sample Talk", "", ask=ask, log=lambda m: None, web=False
    )
    assert "portugués de Brasil" in asked[0] and "español de México" not in asked[0]
    assert not agent.check_draft(result["draft"])
    profile = agent.approve("talk", result["draft"])
    assert profile["lang"] == "pt-BR" and profile["guide_code"] == "GUIA"

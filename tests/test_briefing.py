from ct.translation import briefing


def fake_answer(**over):
    a = {
        "found": True,
        "summary_ko": "시장 먹방 미션",
        "places": ["Mercado central"],
        "missions": ["comer en el mercado"],
        "people": [
            {"who_ko": "시장 상인", "code_hint": "VENDEDOR 1", "note_ko": "영어"}
        ],
        "terms": [{"ko": "떡볶이", "es": "tteokbokki"}],
        "notes_es": ["El vendedor habla en inglés."] * 20,
        "sources": ["https://example.test/ep10"],
    }
    a.update(over)
    return a


def test_briefing_is_cached_short_and_goes_into_the_prompt(temp_show, tmp_path):
    calls = []

    def ask(prompt, schema, model, tools=()):
        calls.append(prompt)
        assert "10회" in prompt and "WebSearch" in tools and "SUNNY" in prompt
        return fake_answer(), {}

    first = briefing.brief(tmp_path, 10, ask=ask)
    again = briefing.brief(tmp_path, 10, ask=ask)
    assert len(calls) == 1 and first == again
    assert (
        len(first["briefing"]["notes_es"]) == briefing.MAX_NOTES
    )  # long notes are cut
    block = briefing.prompt_block(first)
    assert (
        "VENDEDOR 1" in block and "tteokbokki" in block and "Mercado central" in block
    )


def test_no_sources_means_no_briefing(temp_show, tmp_path):
    result = briefing.brief(
        tmp_path, 3, ask=lambda *a, **k: (fake_answer(sources=["not a url"]), {})
    )
    assert result is None and briefing.prompt_block(result) == ""

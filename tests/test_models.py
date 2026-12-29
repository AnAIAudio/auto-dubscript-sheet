import re

from ct.services import claude_cli, models
from ct.shows import agent
from ct.speakers import speaker_critic
from ct.translation import briefing, emotion, fit, translate, translation_critic

PINNED_ID = re.compile(r"claude-[a-z]+-\d+-\d+")


def test_every_model_is_a_pinned_id_not_an_alias():
    configured = {name: value for name, value in vars(models).items() if name.isupper()}
    assert configured
    assert all(PINNED_ID.fullmatch(value) for value in configured.values())


def test_each_step_reads_its_model_from_one_place():
    assert translate.MODEL == models.TRANSLATE
    assert translation_critic.MODEL == models.TRANSLATION_CRITIC
    assert speaker_critic.MODEL == models.SPEAKER_CRITIC
    assert fit.MODEL == models.FIT
    assert emotion.MODEL == models.EMOTION
    assert briefing.MODEL == models.BRIEFING
    assert agent.MODEL == models.SHOW_DRAFT
    assert agent.RESEARCH_MODEL == models.SHOW_RESEARCH
    assert claude_cli.ask.__defaults__[0] == models.SONNET

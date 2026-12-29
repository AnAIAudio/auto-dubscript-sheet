from uuid import uuid4

import psycopg
import pytest

from ct.core import workspace
from ct.services import claude_usage, database

PARSED = {
    "usage": {
        "input_tokens": 120,
        "cache_creation_input_tokens": 3000,
        "cache_read_input_tokens": 900,
        "output_tokens": 450,
    },
    "total_cost_usd": 0.0421,
    "num_turns": 1,
    "duration_ms": 8123,
}


@pytest.fixture
def owner(storage, monkeypatch):
    user = str(uuid4())
    monkeypatch.setitem(claude_usage._process, "slug", None)
    monkeypatch.setitem(claude_usage._process, "ep", None)
    monkeypatch.setitem(claude_usage._process, "step", None)
    with workspace.for_owner(user):
        yield user


def rows():
    with database.connect() as db:
        return db.execute(
            "SELECT owner::text, slug, ep, step, model, input_tokens, cache_write_tokens,"
            " cache_read_tokens, output_tokens, cost_usd::float, succeeded"
            " FROM dubnote.claude_usage ORDER BY id"
        ).fetchall()


def test_pipeline_calls_are_saved_with_episode_and_stage(owner):
    claude_usage.begin_episode("test-show", 3)
    claude_usage.set_stage("translate")
    claude_usage.record(model="claude-sonnet-5-5", parsed=PARSED, succeeded=True)
    claude_usage.set_stage("fit")
    claude_usage.record(model="claude-sonnet-5-5", parsed=PARSED, succeeded=False)
    assert rows() == [
        (
            owner,
            "test-show",
            3,
            "translate",
            "claude-sonnet-5-5",
            120,
            3000,
            900,
            450,
            0.0421,
            True,
        ),
        (
            owner,
            "test-show",
            3,
            "fit",
            "claude-sonnet-5-5",
            120,
            3000,
            900,
            450,
            0.0421,
            False,
        ),
    ]


def test_server_calls_use_the_request_scope_over_process_values(owner):
    claude_usage.set_stage("translate")
    with claude_usage.stage("show_agent", "new-show"):
        claude_usage.record(model="claude-opus-5-5", parsed=PARSED, succeeded=True)
    claude_usage.record(model="claude-opus-5-5", parsed=PARSED, succeeded=True)
    assert [row[1:4] for row in rows()] == [
        ("new-show", None, "show_agent"),
        (None, None, "translate"),
    ]


def test_unlabeled_calls_are_still_counted(owner):
    claude_usage.record(model="claude-sonnet-5-5", parsed=PARSED, succeeded=True)
    assert rows()[0][3] == claude_usage.UNLABELED_STEP


@pytest.mark.parametrize(
    "parsed",
    [{}, {"usage": {}}, {"usage": {"output_tokens": 0}, "total_cost_usd": 0}],
)
def test_calls_without_usage_are_not_saved(owner, parsed):
    claude_usage.record(model="claude-sonnet-5-5", parsed=parsed, succeeded=False)
    assert rows() == []


def test_calls_without_an_owner_are_not_saved(storage):
    assert workspace.owner() is None
    claude_usage.record(model="claude-sonnet-5-5", parsed=PARSED, succeeded=True)
    assert rows() == []


def test_a_failed_save_does_not_stop_the_episode(owner, monkeypatch, caplog):
    def unreachable():
        raise psycopg.OperationalError("down")

    monkeypatch.setattr(database, "connect", unreachable)
    claude_usage.record(model="claude-sonnet-5-5", parsed=PARSED, succeeded=True)
    assert "OperationalError" in caplog.text


def test_summary_groups_by_episode_and_step_for_one_owner(owner):
    other = str(uuid4())
    claude_usage.begin_episode("test-show", 1)
    claude_usage.set_stage("translate")
    for _ in range(2):
        claude_usage.record(model="claude-sonnet-5-5", parsed=PARSED, succeeded=True)
    claude_usage.set_stage("fit")
    claude_usage.record(model="claude-sonnet-5-5", parsed=PARSED, succeeded=False)
    claude_usage.begin_episode("test-show", 2)
    claude_usage.record(model="claude-sonnet-5-5", parsed=PARSED, succeeded=True)
    with workspace.for_owner(other):
        claude_usage.record(model="claude-sonnet-5-5", parsed=PARSED, succeeded=True)

    everything = claude_usage.summary(owner)
    assert [
        (i["ep"], i["step"], i["calls"], i["failed"]) for i in everything["items"]
    ] == [
        (1, "translate", 2, 0),
        (1, "fit", 1, 1),
        (2, "fit", 1, 0),
    ]
    assert everything["total"]["calls"] == 4
    assert everything["total"]["output_tokens"] == 4 * 450
    assert everything["total"]["cost_usd"] == pytest.approx(4 * 0.0421)
    assert claude_usage.summary(owner, "test-show", 2)["total"]["calls"] == 1
    assert claude_usage.summary(owner, "other-show")["items"] == []

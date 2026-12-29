from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

from ct.services import database

NOW = 1_800_000_000.0


@pytest.fixture
def users(storage):
    return {name: str(uuid4()) for name in ("busy", "light", "fresh")}


def enqueue(owner, slug, ep, queued_minute, status="queued", started=None):
    state = {"status": status, **({"started": started} if started else {})}
    with database.connect() as db:
        db.execute(
            "INSERT INTO dubnote.shows (owner, slug) VALUES (%s, %s)"
            " ON CONFLICT DO NOTHING",
            (owner, slug),
        )
        db.execute(
            "INSERT INTO dubnote.episodes (owner, slug, ep, state, queued_at)"
            " VALUES (%s, %s, %s, %s, TIMESTAMPTZ '2026-12-17 09:00+09'"
            " + %s::double precision * INTERVAL '1 minute')",
            (owner, slug, ep, Jsonb(state), queued_minute),
        )


def next_episode():
    with database.connect() as db:
        return db.execute(database.read_sql("queries/next_episode.sql")).fetchone()


def test_one_users_episodes_keep_first_come_order(users):
    enqueue(users["busy"], "drama", 2, queued_minute=5)
    enqueue(users["busy"], "drama", 1, queued_minute=1)
    assert next_episode() == (users["busy"], "drama", 1)


def test_a_user_who_just_ran_waits_behind_users_who_have_waited(users):
    for ep, minute in ((3, 1), (4, 2), (5, 3)):
        enqueue(users["busy"], "drama", ep, minute)
    enqueue(users["busy"], "drama", 2, 0, status="done", started=NOW)
    enqueue(users["light"], "talk", 1, queued_minute=10)
    assert next_episode() == (users["light"], "talk", 1)


def test_users_are_served_in_turn_by_oldest_last_start(users):
    enqueue(users["busy"], "drama", 1, 0, status="done", started=NOW - 600)
    enqueue(users["busy"], "drama", 2, 1)
    enqueue(users["light"], "talk", 1, 0, status="done", started=NOW - 60)
    enqueue(users["light"], "talk", 2, 2)
    assert next_episode() == (users["busy"], "drama", 2)


def test_a_user_who_never_ran_goes_first(users):
    enqueue(users["busy"], "drama", 1, 0, status="done", started=NOW - 600)
    enqueue(users["busy"], "drama", 2, 1)
    enqueue(users["fresh"], "show", 1, queued_minute=30)
    assert next_episode() == (users["fresh"], "show", 1)


def test_an_interrupted_running_episode_is_resumed_first(users):
    enqueue(users["fresh"], "show", 1, queued_minute=0)
    enqueue(users["busy"], "drama", 1, 5, status="running", started=NOW)
    assert next_episode() == (users["busy"], "drama", 1)


def test_nothing_is_returned_when_no_episode_is_waiting(users):
    enqueue(users["busy"], "drama", 1, 0, status="done", started=NOW)
    assert next_episode() is None

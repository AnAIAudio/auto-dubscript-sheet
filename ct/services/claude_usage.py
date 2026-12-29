"""Claude 호출마다 토큰과 금액을 DB에 남긴다. 프롬프트와 대사 내용은 저장하지 않는다.

회차 파이프라인은 별도 프로세스에서 실행되고 단계가 순서대로 진행되므로 프로세스 전체 값(`begin_episode`, `set_stage`)으로 어느 회차의 어느
단계인지 표시한다. 웹 서버의 호출(작품 조사, 말투 제안)은 요청별 `stage()` 문맥으로 표시한다.
"""

import logging
from contextlib import contextmanager
from contextvars import ContextVar

import psycopg

from ct.core import workspace
from ct.services import database, keys

UNLABELED_STEP = "other"
_scoped = ContextVar("claude_usage_scope", default=None)
_process = {"slug": None, "ep": None, "step": None}
_log = logging.getLogger(__name__)


def begin_episode(slug, ep):
    _process.update(slug=slug, ep=ep)


def set_stage(step):
    _process["step"] = step


@contextmanager
def stage(step, slug=None):
    token = _scoped.set((step, slug, None))
    try:
        yield
    finally:
        _scoped.reset(token)


def _scope():
    return _scoped.get() or (_process["step"], _process["slug"], _process["ep"])


def _tokens(usage, key):
    return int(usage.get(key) or 0)


def record(*, model, parsed, succeeded):
    """CLI가 돌려준 usage를 한 줄로 저장한다. 사용량 저장이 실패해도 Claude 결과는 버리지 않는다."""
    usage = parsed.get("usage") or {}
    cost = parsed.get("total_cost_usd")
    owner = workspace.owner()
    row = (
        _tokens(usage, "input_tokens"),
        _tokens(usage, "cache_creation_input_tokens"),
        _tokens(usage, "cache_read_input_tokens"),
        _tokens(usage, "output_tokens"),
    )
    if owner is None or not (any(row) or cost):
        return
    step, slug, ep = _scope()
    try:
        with database.connect() as db:
            db.execute(
                database.read_sql("queries/record_usage.sql"),
                (
                    owner,
                    slug,
                    ep,
                    step or UNLABELED_STEP,
                    model,
                    *row,
                    cost,
                    parsed.get("num_turns"),
                    parsed.get("duration_ms"),
                    succeeded,
                ),
            )
    except (psycopg.Error, keys.SecretError) as error:
        _log.warning("Claude 사용량을 저장하지 못했어요: %s", type(error).__name__)


def summary(owner, slug=None, ep=None):
    with database.connect() as db:
        rows = db.execute(
            database.read_sql("queries/usage_summary.sql"),
            (owner, slug, slug, ep, ep),
        ).fetchall()
    items = [
        {
            "show": row[0],
            "ep": row[1],
            "step": row[2],
            "model": row[3],
            "calls": row[4],
            "failed": row[5],
            "input_tokens": row[6],
            "cache_write_tokens": row[7],
            "cache_read_tokens": row[8],
            "output_tokens": row[9],
            "cost_usd": float(row[10] or 0),
        }
        for row in rows
    ]
    return {
        "items": items,
        "total": {
            key: sum(item[key] for item in items)
            for key in (
                "calls",
                "failed",
                "input_tokens",
                "cache_write_tokens",
                "cache_read_tokens",
                "output_tokens",
                "cost_usd",
            )
        },
    }

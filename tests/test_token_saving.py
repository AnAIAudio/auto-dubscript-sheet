"""토큰 절약 검증(2026-12-01). 필요한 사유만 출력하고 입력을 압축하며 웹 조사 왕복 횟수를 제한한다."""

import json

import pytest

from ct.services import claude_cli
from ct.shows import agent
from ct.translation import translate


def test_reason_and_fix_are_optional():
    assert translate.SCHEMA["properties"]["rows"]["items"]["required"] == [
        "n",
        "speaker",
        "es",
    ]


def test_compact_rows_without_voices():
    attached = [{"n": 1, "start_ms": 0, "end_ms": 2000, "ko": "안녕", "flags": []}]
    no_voice = [{"n": 1, "voice_guess": "", "level": "low", "votes": {}, "flags": []}]
    voiced = [
        {
            "n": 1,
            "voice_guess": "SUNNY",
            "level": "mid",
            "votes": {"SUNNY": 0.512, "TOTO": 0.3, "M.J": 0.1, "S.Y": 0.0},
            "flags": [],
        }
    ]
    assert "voice" not in translate.build_rows(attached, no_voice)[0]
    assert translate.build_rows(attached, voiced)[0]["voice"]["votes"] == {
        "SUNNY": 0.51,
        "TOTO": 0.3,
    }


def test_final_row_without_reason(monkeypatch, tmp_path):
    attached = [{"n": 1, "start_ms": 0, "end_ms": 2000, "ko": "안녕", "flags": []}]
    speakers = [
        {
            "n": 1,
            "voice_guess": "SUNNY",
            "level": "auto",
            "votes": {"SUNNY": 0.9},
            "flags": [],
        }
    ]
    monkeypatch.setattr(
        claude_cli,
        "ask",
        lambda prompt, schema, model: (
            {"rows": [{"n": 1, "speaker": "SUNNY", "es": "Hola."}], "roles": []},
            {"duration_ms": 1},
        ),
    )
    final, _ = translate.translate(tmp_path, attached, speakers)
    assert final[0]["speaker_reason"] == "" and final[0]["context_fix"] == ""


def test_research_turns_capped(monkeypatch, tmp_path):
    seen = {}

    def ask(prompt, schema, model, tools=(), max_turns=None):
        seen["max_turns"], seen["prompt"] = max_turns, prompt
        return {"findings": [], "searched": []}, {}

    (tmp_path / "research").mkdir()
    agent._cached_ask(
        tmp_path,
        "people",
        "검색 예산 최대 28번",
        agent.RESEARCH_SCHEMA,
        ask,
        ("WebSearch",),
    )
    assert seen["max_turns"] == agent.RESEARCH_MAX_TURNS == 40
    assert "{budget}" not in agent.RESEARCH_RULES.replace("{budget}", "28")


def test_cli_passes_max_turns(monkeypatch):
    calls = {}

    class Done:
        returncode, stderr = 0, b""
        stdout = json.dumps(
            {"structured_output": {"ok": True}, "num_turns": 3}
        ).encode()

    monkeypatch.setattr(claude_cli.keys, "get", lambda name: "test-oauth")
    monkeypatch.setattr(claude_cli, "executable", lambda: "claude")
    monkeypatch.setattr(
        claude_cli.subprocess,
        "run",
        lambda args, **kw: calls.setdefault("args", args) and Done(),
    )
    claude_cli.ask("x", {}, tools=("WebSearch",), max_turns=40)
    assert calls["args"][calls["args"].index("--max-turns") + 1] == "40"


def run_cli_failure(monkeypatch, payload):
    class Failed:
        returncode, stderr = 0, b""
        stdout = json.dumps({"is_error": True, **payload}).encode()

    monkeypatch.setattr(claude_cli.keys, "get", lambda name: "test-credential")
    monkeypatch.setattr(claude_cli, "executable", lambda: "claude")
    monkeypatch.setattr(claude_cli.subprocess, "run", lambda args, **kw: Failed())
    claude_cli.ask("x", {})


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        (
            {"api_error_status": 401, "api_error_type": "authentication_error"},
            claude_cli.ClaudeAuthError,
        ),
        ({"api_error_status": 403}, claude_cli.ClaudeAuthError),
        (
            {"api_error_status": 429, "api_error_type": "rate_limit_error"},
            claude_cli.ClaudeLimitError,
        ),
        (
            {"result": "You've hit your usage limit · resets 3pm (Asia/Seoul)"},
            claude_cli.ClaudeLimitError,
        ),
        (
            {"result": "Your credit balance is too low to access the API."},
            claude_cli.ClaudeLimitError,
        ),
        ({"api_error_status": 529, "result": "Overloaded"}, RuntimeError),
        ({"result": "unexpected"}, RuntimeError),
    ],
)
def test_ask_separates_limit_and_auth_failures(monkeypatch, payload, expected):
    with pytest.raises(RuntimeError) as error:
        run_cli_failure(monkeypatch, payload)
    assert type(error.value) is expected


def test_stopping_failures_describe_the_next_step():
    limit = claude_cli.ClaudeLimitError(
        "Claude 호출 실패 (exit 1): You've hit your usage limit · resets 3pm (Asia/Seoul)"
    )
    assert claude_cli.limit_resets(str(limit)) == "3pm (Asia/Seoul)"
    assert "3pm (Asia/Seoul)에 풀려요" in claude_cli.describe_stop(limit)
    assert "다시 돌리기" in claude_cli.describe_stop(claude_cli.ClaudeLimitError("x"))
    assert "인증이 거부" in claude_cli.describe_stop(claude_cli.ClaudeAuthError("x"))

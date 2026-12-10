"""Call Claude through the Claude Code CLI on the user's subscription, isolated: no tools (web search/read
only when asked for research), no MCP, no settings, no session files. Adapted from the old app's review.invoke / claude_options.
"""

import json
import os
import shutil
import subprocess
import tempfile

from ct.services import keys

TIMEOUT_S = 900


def executable():
    found = shutil.which("claude")
    if not found:
        raise RuntimeError("컨테이너에 Claude Code CLI가 없습니다.")
    return found


def auth_environment():
    token = keys.get("claude")
    if not token:
        raise keys.SecretError("AWS 시크릿에 CLAUDE_CODE_OAUTH_TOKEN이 없습니다.")
    # Only the Claude CLI receives the subscription token.
    env = {
        k: os.environ[k]
        for k in (
            "PATH",
            "HOME",
            "LANG",
            "LC_ALL",
            "HTTPS_PROXY",
            "HTTP_PROXY",
            "NO_PROXY",
            "SSL_CERT_FILE",
            "NODE_EXTRA_CA_CERTS",
        )
        if k in os.environ
    }
    env["CLAUDE_CODE_OAUTH_TOKEN"] = token
    return env


def auth_status():
    result = subprocess.run(
        [executable(), "auth", "status", "--json"],
        env=auth_environment(),
        capture_output=True,
        text=True,
        timeout=15,
    )
    try:
        ok = (
            result.returncode == 0 and json.loads(result.stdout).get("loggedIn") is True
        )
    except (ValueError, AttributeError):
        ok = False
    return ok, "Claude CLI 인증 설정됨" if ok else "Claude CLI 인증을 확인하세요."


def ask(prompt, schema, model="sonnet", tools=(), max_turns=None):
    """Send one prompt, return the JSON object that matches `schema` plus run metadata.
    tools: built-in tools Claude may use without asking (only WebSearch/WebFetch are accepted: research).
    """
    if set(tools) - {"WebSearch", "WebFetch"}:
        raise ValueError("웹 검색·읽기 도구만 허용해요.")
    listed = ",".join(tools)
    args = [
        executable(),
        "-p",
        "--output-format",
        "json",
        "--json-schema",
        json.dumps(schema),
        "--tools",
        listed,
        *(["--allowedTools", listed] if listed else []),
        "--strict-mcp-config",
        "--mcp-config",
        '{"mcpServers":{}}',
        "--setting-sources",
        "",
        "--disable-slash-commands",
        "--no-session-persistence",
    ]
    if model:
        args += ["--model", model]
    if (
        max_turns
    ):  # hard cap on back-and-forth (web research); the prompt sets a lower budget
        args += ["--max-turns", str(max_turns)]
    env = auth_environment()
    with (
        tempfile.TemporaryDirectory() as empty
    ):  # nothing to read in the working directory
        result = subprocess.run(
            args,
            cwd=empty,
            input=prompt.encode("utf-8"),
            capture_output=True,
            env=env,
            timeout=TIMEOUT_S,
        )
    stdout = result.stdout.decode("utf-8", errors="replace")
    try:
        parsed = json.loads(stdout)
    except ValueError:
        parsed = {}
    if (
        result.returncode
        or parsed.get("is_error")
        or not isinstance(parsed.get("structured_output"), dict)
    ):
        if parsed.get("subtype") == "error_max_turns":
            raise RuntimeError(
                f"Claude 호출 실패: 오가는 횟수 상한({max_turns}번)에 걸렸어요."
            )
        detail = str(
            parsed.get("result")
            or result.stderr.decode("utf-8", errors="replace")
            or stdout
        )
        detail = detail.replace(env["CLAUDE_CODE_OAUTH_TOKEN"], "[redacted]")
        raise RuntimeError(
            f"Claude 호출 실패 (exit {result.returncode}): {str(detail)[-500:]}"
        )
    meta = {
        "duration_ms": parsed.get("duration_ms"),
        "model": model,
        "turns": parsed.get("num_turns"),
        "output_tokens": (parsed.get("usage") or {}).get("output_tokens"),
    }
    return parsed["structured_output"], meta

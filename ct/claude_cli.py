"""Call Claude through the Claude Code CLI on the user's subscription, isolated: no tools (web search/read
only when asked for research), no MCP, no settings, no session files. Adapted from the old app's review.invoke / claude_options."""

import glob
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

TIMEOUT_S = 900
APP_CLI_GLOB = str(Path.home() / "Library/Application Support/Claude/claude-code/*/*/claude.app/Contents/MacOS/claude")


def executable():
    override = os.environ.get("AUTO_DUBSCRIPT_SHEET_CLAUDE") or os.environ.get("JWTOOL_CLAUDE")
    if override:
        return override
    found = shutil.which("claude")
    if found:
        return found
    bundled = sorted(glob.glob(APP_CLI_GLOB), key=lambda p: [int(x) if x.isdigit() else x
                                                              for x in Path(p).parts[-6].split(".")])
    if not bundled:
        raise RuntimeError("Claude Code CLI를 찾지 못했어요. AUTO_DUBSCRIPT_SHEET_CLAUDE에 경로를 지정하세요.")
    return bundled[-1]


def ask(prompt, schema, model="sonnet", tools=(), max_turns=None):
    """Send one prompt, return the JSON object that matches `schema` plus run metadata.
    tools: built-in tools Claude may use without asking (only WebSearch/WebFetch are accepted: research)."""
    if set(tools) - {"WebSearch", "WebFetch"}:
        raise ValueError("웹 검색·읽기 도구만 허용해요.")
    listed = ",".join(tools)
    args = [executable(), "-p", "--output-format", "json", "--json-schema", json.dumps(schema),
            "--tools", listed, *(["--allowedTools", listed] if listed else []),
            "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
            "--setting-sources", "", "--disable-slash-commands", "--no-session-persistence"]
    if model:
        args += ["--model", model]
    if max_turns:                   # hard cap on back-and-forth (web research); the prompt sets a lower budget
        args += ["--max-turns", str(max_turns)]
    env = os.environ.copy()
    for key in ("ANTHROPIC_API_KEY", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY"):
        env.pop(key, None)          # always the subscription login, never a paid API key
    with tempfile.TemporaryDirectory() as empty:   # nothing to read in the working directory
        result = subprocess.run(args, cwd=empty, input=prompt.encode("utf-8"), capture_output=True,
                                env=env, timeout=TIMEOUT_S)
    stdout = result.stdout.decode("utf-8", errors="replace")
    try:
        parsed = json.loads(stdout)
    except ValueError:
        parsed = {}
    if result.returncode or parsed.get("is_error") or not isinstance(parsed.get("structured_output"), dict):
        if parsed.get("subtype") == "error_max_turns":
            raise RuntimeError(f"Claude 호출 실패: 오가는 횟수 상한({max_turns}번)에 걸렸어요.")
        detail = parsed.get("result") or result.stderr.decode("utf-8", errors="replace") or stdout
        raise RuntimeError(f"Claude 호출 실패 (exit {result.returncode}): {str(detail)[-500:]}")
    meta = {"duration_ms": parsed.get("duration_ms"), "model": model, "turns": parsed.get("num_turns"),
            "output_tokens": (parsed.get("usage") or {}).get("output_tokens")}
    return parsed["structured_output"], meta

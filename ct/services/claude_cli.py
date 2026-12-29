"""회사 API 키(없으면 구독 토큰)로 Claude Code CLI를 격리 실행한다. 조사할 때만 웹 검색·읽기를 허용하고 MCP, 설정 파일, 세션 파일은 사용하지
않는다. 기존 앱의 review.invoke와 claude_options를 바탕으로 했다.
"""

import json
import os
import re
import shutil
import subprocess
import tempfile

from ct.services import claude_usage, keys, models

TIMEOUT_S = 900
CREDENTIAL_ENV = ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN")
LIMIT_TEXT = re.compile(r"hit your .*?limit|credit balance is too low", re.IGNORECASE)
LIMIT_RESETS = re.compile(r"hit your .*?limit.*?resets ([^)\n]*\))")


class ClaudeLimitError(RuntimeError):
    """사용 한도, 요금 한도, 크레딧 소진. 같은 요청을 바로 다시 보내도 실패하므로 처리를 멈춰야 한다."""


class ClaudeAuthError(RuntimeError):
    """API 키나 토큰이 거부됐다. 키를 고치기 전에는 어떤 요청도 성공하지 않는다."""


STOPPING_ERRORS = (ClaudeLimitError, ClaudeAuthError)


def limit_resets(message):
    found = LIMIT_RESETS.search(message)
    return found[1] if found else None


def describe_stop(error):
    if isinstance(error, ClaudeLimitError):
        resets = limit_resets(str(error))
        return (
            "✗ Claude 사용량 한도에 걸렸어요. "
            + (f"{resets}에 풀려요. " if resets else "")
            + "끝난 단계는 저장돼 있으니, 한도가 풀린 뒤 '다시 돌리기'를 누르면 이어서 해요."
        )
    return (
        "✗ Claude 인증이 거부됐어요. 관리자가 AWS 시크릿의 API 키를 확인한 뒤 "
        "'다시 돌리기'를 누르면 끝난 단계는 건너뛰고 이어서 해요."
    )


def failure_class(parsed, detail):
    """CLI가 돌려준 오류 정보로 중단해야 하는 실패(한도, 인증)와 일반 실패를 구분한다."""
    if parsed.get("api_error_status") in (401, 403) or parsed.get("api_error_type") in (
        "authentication_error",
        "permission_error",
    ):
        return ClaudeAuthError
    if (
        parsed.get("api_error_status") == 429
        or parsed.get("api_error_type") == "rate_limit_error"
        or LIMIT_TEXT.search(detail)
    ):
        return ClaudeLimitError
    return RuntimeError


def executable():
    found = shutil.which("claude")
    if not found:
        raise RuntimeError("컨테이너에 Claude Code CLI가 없습니다.")
    return found


def auth_environment():
    # 회사 API 키가 있으면 그것으로 호출하고, 없을 때만 기존 구독 토큰으로 이어서 쓴다.
    api_key = keys.get("anthropic")
    credential = (
        ("ANTHROPIC_API_KEY", api_key)
        if api_key
        else ("CLAUDE_CODE_OAUTH_TOKEN", keys.get("claude"))
    )
    if not credential[1]:
        raise keys.SecretError(
            f"AWS 시크릿에 {keys.FIELDS['anthropic']} 또는 {keys.FIELDS['claude']}이 없습니다."
        )
    # 인증 값은 Claude CLI 프로세스에만 전달한다.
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
    env[credential[0]] = credential[1]
    return env


def redact_credentials(text, env):
    for name in CREDENTIAL_ENV:
        if env.get(name):
            text = text.replace(env[name], "[redacted]")
    return text


def auth_status():
    result = subprocess.run(
        [executable(), "auth", "status", "--json"],
        env=auth_environment(),
        capture_output=True,
        text=True,
        timeout=15,
    )
    try:
        status = json.loads(result.stdout)
        ok = result.returncode == 0 and status.get("loggedIn") is True
    except (ValueError, AttributeError):
        status, ok = {}, False
    if not ok:
        return False, "Claude CLI 인증을 확인하세요."
    return True, f"Claude CLI 인증 설정됨 ({status.get('authMethod')})"


def ask(prompt, schema, model=models.SONNET, tools=(), max_turns=None):
    """프롬프트 하나를 보내 schema에 맞는 JSON 객체와 실행 메타데이터를 반환한다.
    tools에는 조사용 WebSearch와 WebFetch만 허용하며, Claude가 별도 확인 없이 사용할 수 있다.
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
    ):  # 웹 조사 왕복 횟수의 상한. 프롬프트에서는 이보다 적은 호출을 요청한다.
        args += ["--max-turns", str(max_turns)]
    env = auth_environment()
    with (
        tempfile.TemporaryDirectory() as empty
    ):  # 작업 디렉토리에 읽을 파일을 두지 않는다.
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
    failed = bool(
        result.returncode
        or parsed.get("is_error")
        or not isinstance(parsed.get("structured_output"), dict)
    )
    claude_usage.record(model=model, parsed=parsed, succeeded=not failed)
    if failed:
        if parsed.get("subtype") == "error_max_turns":
            raise RuntimeError(
                f"Claude 호출 실패: 오가는 횟수 상한({max_turns}번)에 걸렸어요."
            )
        detail = str(
            parsed.get("result")
            or result.stderr.decode("utf-8", errors="replace")
            or stdout
        )
        detail = redact_credentials(detail, env)
        raise failure_class(parsed, detail)(
            f"Claude 호출 실패 (exit {result.returncode}): {str(detail)[-500:]}"
        )
    meta = {
        "duration_ms": parsed.get("duration_ms"),
        "model": model,
        "turns": parsed.get("num_turns"),
        "output_tokens": (parsed.get("usage") or {}).get("output_tokens"),
    }
    return parsed["structured_output"], meta

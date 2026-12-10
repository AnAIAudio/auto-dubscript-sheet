import json
import subprocess
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from ct.services import claude_cli, keys

USER_AGENT = "auto-dubscript-sheet-setup/0.1"


def fetch(url, headers):
    request = Request(url, headers={"User-Agent": USER_AGENT, **headers})
    try:
        with urlopen(request, timeout=20) as response:
            return response.status, json.load(response)
    except HTTPError as error:
        return error.code, None
    except URLError as error:
        return None, str(error.reason)


def check_groq(key):
    status, body = fetch(
        "https://api.groq.com/openai/v1/models", {"Authorization": f"Bearer {key}"}
    )
    if status != 200:
        return False, f"HTTP {status}" if status else f"네트워크 오류: {body}"
    models = {item["id"] for item in body.get("data", [])}
    whisper = sorted(m for m in models if "whisper" in m)
    if "whisper-large-v3" not in models:
        return (
            False,
            f"키는 유효하지만 whisper-large-v3가 목록에 없음 (whisper 모델: {whisper})",
        )
    return True, f"whisper-large-v3 사용 가능 (whisper 모델: {', '.join(whisper)})"


def check_gemini(key):
    status, body = fetch(
        "https://generativelanguage.googleapis.com/v1beta/models?pageSize=200",
        {"x-goog-api-key": key},
    )
    if status != 200:
        return False, f"HTTP {status}" if status else f"네트워크 오류: {body}"
    flash = sorted(
        m["name"].removeprefix("models/")
        for m in body.get("models", [])
        if "flash" in m["name"]
        and "generateContent" in m.get("supportedGenerationMethods", [])
    )
    if not flash:
        return False, "키는 유효하지만 Flash 모델이 목록에 없음"
    return True, f"Flash 모델 {len(flash)}개 사용 가능 (예: {', '.join(flash[:3])})"


def service_status():
    services = {}
    for name, check in (
        ("groq", check_groq),
        ("gemini", check_gemini),
        ("claude", None),
    ):
        try:
            if name == "claude":
                ok, detail = claude_cli.auth_status()
            else:
                key = keys.get(name)
                ok, detail = (
                    check(key) if key else (False, f"{keys.FIELDS[name]} 미설정")
                )
        except (RuntimeError, OSError, subprocess.TimeoutExpired) as error:
            ok, detail = False, str(error)
        services[name] = {"ok": ok, "detail": detail}
    return services


if __name__ == "__main__":
    states = service_status()
    for name, state in states.items():
        print(f"{name}: {state['detail']}")
    raise SystemExit(0 if states["groq"]["ok"] and states["claude"]["ok"] else 1)

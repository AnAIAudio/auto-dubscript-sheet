"""API 연결 마법사.

    uv run --locked python -m ct.setup            # 없는 키만 등록하고 두 API 연결 시험
    uv run --locked python -m ct.setup --check    # 등록 없이 연결 시험만
    uv run --locked python -m ct.setup --reset    # 저장된 키를 지우고 다시 등록
    uv run --locked python -m ct.setup --only gemini   # 한 서비스만
"""

import argparse
import json
import sys
import webbrowser
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from . import keys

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
    status, body = fetch("https://api.groq.com/openai/v1/models", {"Authorization": f"Bearer {key}"})
    if status != 200:
        return False, f"HTTP {status}" if status else f"네트워크 오류: {body}"
    models = {item["id"] for item in body.get("data", [])}
    whisper = sorted(m for m in models if "whisper" in m)
    if "whisper-large-v3" not in models:
        return False, f"키는 유효하지만 whisper-large-v3가 목록에 없음 (whisper 모델: {whisper})"
    return True, f"whisper-large-v3 사용 가능 (whisper 모델: {', '.join(whisper)})"


def check_gemini(key):
    status, body = fetch("https://generativelanguage.googleapis.com/v1beta/models?pageSize=200",
                         {"x-goog-api-key": key})
    if status != 200:
        return False, f"HTTP {status}" if status else f"네트워크 오류: {body}"
    flash = sorted(m["name"].removeprefix("models/") for m in body.get("models", [])
                   if "flash" in m["name"] and "generateContent" in m.get("supportedGenerationMethods", []))
    if not flash:
        return False, "키는 유효하지만 Flash 모델이 목록에 없음"
    return True, f"Flash 모델 {len(flash)}개 사용 가능 (예: {', '.join(flash[:3])})"


CHECKS = {"groq": check_groq, "gemini": check_gemini}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true", help="등록 없이 연결 시험만")
    parser.add_argument("--reset", action="store_true", help="저장된 키를 지우고 다시 등록")
    parser.add_argument("--no-browser", action="store_true", help="키 발급 페이지를 열지 않음")
    parser.add_argument("--only", choices=sorted(keys.SERVICES), help="한 서비스만 처리")
    args = parser.parse_args()

    ok_all = True
    for name, info in keys.SERVICES.items():
        if args.only and name != args.only:
            continue
        if args.reset:
            keys.remove(name)
        key = keys.get(name)
        if key is None and not args.check:
            if not args.no_browser:
                webbrowser.open(info["page"])
                print(f"\n{info['label']} 키 발급 페이지를 열었어요: {info['page']}")
            if not keys.store_interactively(name):
                print(f"[실패] {info['label']} 키 저장 취소 또는 실패")
                ok_all = False
                continue
            key = keys.get(name)
        if key is None:
            print(f"[미등록] {info['label']}")
            ok_all = False
            continue
        ok, detail = CHECKS[name](key)
        print(f"[{'연결됨' if ok else '실패'}] {info['label']} · {detail}")
        ok_all &= ok
    sys.exit(0 if ok_all else 1)


if __name__ == "__main__":
    main()

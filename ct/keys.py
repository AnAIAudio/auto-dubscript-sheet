"""API keys live only in the macOS Keychain. They never touch files, logs or argv."""

import re
import subprocess

ACCOUNT = "jwtool"
SERVICES = {
    "groq": {
        "keychain": "jwtool.groq",
        "label": "Groq",
        "page": "https://console.groq.com/keys",
    },
    "gemini": {
        "keychain": "jwtool.gemini",
        "label": "Gemini (Google AI Studio)",
        "page": "https://aistudio.google.com/apikey",
    },
}


def get(name):
    """Return the stored key, or None when it has not been registered."""
    result = subprocess.run(
        ["/usr/bin/security", "find-generic-password", "-a", ACCOUNT, "-s", SERVICES[name]["keychain"], "-w"],
        capture_output=True, text=True,
    )
    value = result.stdout.strip()
    return value or None


KEY_PATTERN = re.compile(r"[A-Za-z0-9_.\-]{20,300}")


def ask_dialog(label):
    """Native macOS input box (Cmd+V works, input hidden). Returns None if cancelled."""
    script = (
        f'display dialog "{label} API 키를 붙여 넣으세요 (⌘V)" default answer "" with hidden answer '
        f'with title "auto-dubscript-sheet 연결" buttons {{"취소", "저장"}} default button "저장"'
        '\nreturn text returned of result'
    )
    result = subprocess.run(["/usr/bin/osascript", "-e", script], capture_output=True, text=True)
    return result.stdout.strip() if result.returncode == 0 else None


def store_interactively(name):
    """Ask in a native dialog and hand the key to Keychain via stdin (never argv, files or logs)."""
    label = SERVICES[name]["label"]
    value = ask_dialog(label)
    if not value:
        return False
    value = "".join(value.split())  # drop stray spaces/newlines from copy-paste
    if not KEY_PATTERN.fullmatch(value):
        odd = sorted({c for c in value if not (c.isascii() and (c.isalnum() or c in "_-."))})
        print(f"{label}: 키 형식이 아니에요. 길이 {len(value)}자, 시작 '{value[:4]}', "
              f"허용되지 않는 글자 {odd or '없음'}. 다른 값(예: 이름·프로젝트명)이 복사됐는지 확인하세요.")
        return False
    command = (f'add-generic-password -U -a {ACCOUNT} -s {SERVICES[name]["keychain"]} '
               f'-l "auto-dubscript-sheet {name}" -w "{value}"\n')
    result = subprocess.run(["/usr/bin/security", "-i"], input=command, capture_output=True, text=True)
    return result.returncode == 0 and get(name) == value


def remove(name):
    subprocess.run(
        ["/usr/bin/security", "delete-generic-password", "-a", ACCOUNT, "-s", SERVICES[name]["keychain"]],
        capture_output=True,
    )

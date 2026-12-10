#!/bin/bash
# JW TOOL 처음 설치 (Mac 한 대에 한 번 · 몇 번 다시 돌려도 안전해요)
# 터미널에서:  ./처음설치.command
# 순서: 파이썬 3.11 → 패키지 → 소리 모델 → Claude 로그인 확인 → API 키(Groq 필수, Gemini 선택) → 시험 → 결과 요약
cd "$(dirname "$0")" || exit 1
pause() { read -n 1 -s -r -p "아무 키나 누르면 닫혀요."; echo; }
stop() { echo; echo "!! $1"; echo "   고친 뒤 ./처음설치.command 를 다시 실행하면 이어서 해요."; pause; exit 1; }
CLAUDE_OK="✗"; GROQ_OK="✗"; GEMINI_OK="– (선택, 건너뜀)"; TEST_OK="✗"

[ "$(uname)" = "Darwin" ] || stop "이 툴은 macOS 전용이에요."
xattr -dr com.apple.quarantine . 2>/dev/null || true      # ZIP으로 받은 경우 맥 보안 표시 지우기

# ── 1. 파이썬 3.11 ─────────────────────────────────────────────
PY=""
for p in python3.11 /opt/homebrew/bin/python3.11 /usr/local/bin/python3.11 /Library/Frameworks/Python.framework/Versions/3.11/bin/python3.11; do
  if command -v "$p" >/dev/null 2>&1; then PY="$(command -v "$p")"; break; fi
done
[ -n "$PY" ] || stop "파이썬 3.11이 없어요. https://www.python.org/downloads/macos/ 에서 3.11.x 설치 파일(macOS 64-bit universal2)을 받아 설치하거나, Homebrew가 있으면: brew install python@3.11"
echo "[1/6] 파이썬 OK: $("$PY" --version)"

# ── 2. 패키지 ───────────────────────────────────────────────────
[ -x .venv/bin/python ] || "$PY" -m venv .venv || stop ".venv를 만들지 못했어요."
echo "[2/6] 패키지 설치 중 (처음엔 10분 정도, 약 1.5GB)…"
.venv/bin/python -m pip install -q --upgrade pip && .venv/bin/python -m pip install -q -r requirements.txt \
  || stop "패키지 설치 실패. 인터넷(회사 방화벽·VPN)을 확인해 주세요."
echo "      패키지 OK"

# ── 3. 소리 모델 (PANNs, 327MB) ────────────────────────────────
echo "[3/6] 소리 모델 확인 (~/panns_data)"
mkdir -p "$HOME/panns_data"
get_model() {  # 파일이름 주소 sha256
  local target="$HOME/panns_data/$1"
  if [ -f "$target" ] && [ "$(shasum -a 256 "$target" | cut -d' ' -f1)" = "$3" ]; then echo "      $1 OK"; return; fi
  if [ -f "models/panns/$1" ]; then cp "models/panns/$1" "$target"; else echo "      $1 내려받는 중…"; curl -fL --progress-bar -o "$target.part" "$2" && mv "$target.part" "$target"; fi
  if [ "$(shasum -a 256 "$target" 2>/dev/null | cut -d' ' -f1)" = "$3" ]; then echo "      $1 OK"
  else rm -f "$target"; echo "      ! $1 받기 실패 (없어도 툴은 돌아가요. 나중에 다시 실행하면 받아요)"; fi
}
get_model "Cnn14_DecisionLevelMax_mAP=0.385.pth" \
  "https://zenodo.org/record/3987831/files/Cnn14_DecisionLevelMax_mAP%3D0.385.pth?download=1" \
  dd3b4043a87d4ec13df8082c0fcfee3fb5084151808e47e060987a95eabdd142
get_model "class_labels_indices.csv" \
  "http://storage.googleapis.com/us_audioset/youtube_corpus/v1/csv/class_labels_indices.csv" \
  cdd1049833c4b86127c2773ac0d14a2754b6a6d0d1798002ed5c66e699708429
chmod +x tools/ocr "JW TOOL 실행.command" 2>/dev/null || true

# ── 4. Claude 로그인 확인 (설치·로그인 여부만 보고, 사용량은 안 써요) ──
echo "[4/6] Claude 확인"
CLAUDE_STATE=$(.venv/bin/python - <<'PYEOF' 2>/dev/null
import json, subprocess
from ct import claude_cli
try:
    exe = claude_cli.executable()
except RuntimeError:
    print("none"); raise SystemExit
out = subprocess.run([exe, "auth", "status"], capture_output=True, text=True, timeout=30).stdout
try:
    s = json.loads(out)
except ValueError:
    s = {}
print("ok" if s.get("loggedIn") and s.get("authMethod") == "claude.ai" else "login")
PYEOF
)
case "$CLAUDE_STATE" in
  ok)    CLAUDE_OK="✓"; echo "      Claude 구독 로그인 OK" ;;
  login) echo "      ! Claude Code는 있는데 구독 로그인이 안 돼 있어요."
         echo "        새 터미널에서  claude auth login  → 브라우저에서 회사 Claude 계정(Pro/Max)으로 로그인" ;;
  *)     echo "      ! Claude Code가 없어요. 새 터미널에서 아래 한 줄로 설치한 뒤 로그인하세요:"
         echo "        curl -fsSL https://claude.ai/install.sh | bash"
         echo "        claude auth login" ;;
esac

# ── 5. API 키 → macOS 키체인 ───────────────────────────────────
echo "[5/6] API 키"
echo "      Groq(필수): 브라우저에 키 페이지가 열려요 → Create API Key → 복사(gsk_로 시작) → 뜨는 창에 붙여넣기(⌘V) → 저장"
if .venv/bin/python -m ct.setup --only groq; then GROQ_OK="✓"; else
  echo "      ! Groq 키가 없거나 연결 실패. 나중에:  .venv/bin/python -m ct.setup --reset --only groq"; fi
if .venv/bin/python -m ct.setup --only gemini --check >/dev/null 2>&1; then GEMINI_OK="✓"; echo "      Gemini 키 OK"
else
  read -r -p "      Gemini 키(선택, 애매한 줄 교차 확인용)도 등록할까요? [y/N] " yn
  if [ "$yn" = "y" ] || [ "$yn" = "Y" ]; then
    echo "      키 페이지에서 Create API key → 복사(AIza로 시작) → 뜨는 창에 붙여넣기(⌘V) → 저장"
    .venv/bin/python -m ct.setup --only gemini && GEMINI_OK="✓"
  fi
fi

# ── 6. 시험 ─────────────────────────────────────────────────────
echo "[6/6] 시험 125개 (1분 정도, API는 안 써요)"
if .venv/bin/python -m pytest -q -p no:cacheprovider; then TEST_OK="✓"; fi

echo
echo "──────── 설치 결과 ────────"
echo "  파이썬·패키지   ✓"
echo "  Claude 로그인   $CLAUDE_OK"
echo "  Groq 키         $GROQ_OK"
echo "  Gemini 키       $GEMINI_OK"
echo "  시험            $TEST_OK"
echo "───────────────────────────"
if [ "$CLAUDE_OK$GROQ_OK$TEST_OK" = "✓✓✓" ]; then
  echo "준비 끝. 'JW TOOL 실행.command'를 더블클릭(또는 ./\"JW TOOL 실행.command\")하면 툴이 열려요."
else
  echo "✗ 항목을 위 안내대로 고친 뒤 이 파일을 다시 실행하세요. 끝난 단계는 금방 지나가요."
fi
pause

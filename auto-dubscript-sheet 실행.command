#!/bin/bash
# 더블클릭하면 auto-dubscript-sheet 더빙 시트 툴이 Chrome(기본 브라우저)에서 열려요. 창을 닫으면 툴도 꺼져요.
cd "$(dirname "$0")" || exit 1
export PATH="$PATH:$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/opt/homebrew/opt/coreutils/libexec/gnubin:/usr/local/opt/coreutils/libexec/gnubin"
if ! command -v uv >/dev/null 2>&1 || [ ! -x .venv/bin/python ]; then
  echo "처음 한 번 설치가 필요해요. 터미널에서 bash 처음설치.command 를 실행해 주세요."
  read -n 1 -s -r -p "아무 키나 누르면 닫혀요."
  exit 1
fi
echo "auto-dubscript-sheet를 시작해요… (이 창을 닫으면 툴이 꺼져요)"
exec uv run --locked python -m ct.web

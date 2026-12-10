#!/bin/bash
# 더블클릭하면 JW TOOL 더빙 시트 툴이 Chrome(기본 브라우저)에서 열려요. 창을 닫으면 툴도 꺼져요.
cd "$(dirname "$0")" || exit 1
if [ ! -x .venv/bin/python ]; then
  echo "처음 한 번 설치가 필요해요. 먼저 처음설치.command를 실행해 주세요."
  read -n 1 -s -r -p "아무 키나 누르면 닫혀요."
  exit 1
fi
echo "JW TOOL을 시작해요… (이 창을 닫으면 툴이 꺼져요)"
exec .venv/bin/python -m ct.web

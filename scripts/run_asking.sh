#!/bin/bash
# 맥에서 하루 한 번 네이버 매물(호가) 기록 → GitHub에 올림.
# launchd가 맥이 켜져 있는 동안 1시간마다 부르고, 오늘 이미 했으면 asking.py가 바로 끝냄.
cd "$(dirname "$0")/.." || exit 1
export PATH="/usr/bin:/bin:/usr/sbin:/sbin:$HOME/Library/Python/3.9/bin"
LOCK=/tmp/realestate-asking.lock
mkdir "$LOCK" 2>/dev/null || exit 0          # 이미 도는 중이면 건너뜀
trap 'rmdir "$LOCK"' EXIT
mkdir -p logs
{
  echo "=== $(date '+%F %T') ==="
  git pull -q --rebase --autostash
  python3 scripts/asking.py && python3 scripts/build.py
  git add data/asking config/naver_complex.csv docs
  if ! git diff --cached --quiet; then
    git commit -q -m "호가 기록 $(date +%F)"
    git pull -q --rebase && git push -q && echo "GitHub 올림"
  fi
} >> logs/asking.log 2>&1

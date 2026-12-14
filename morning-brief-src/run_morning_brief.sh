#!/bin/bash
# 晨报一键生成 —— 定时任务调用这个
# 用法：bash run_morning_brief.sh
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$HERE"

LOG="$HERE/out/run.log"
mkdir -p "$HERE/out" "$HERE/site"

{
  echo "===== 晨报生成 $(date '+%Y-%m-%d %H:%M:%S') ====="

  # 0) 刷新补库工作台快照（库存/动销每天变，必须用最新）
  #    写取件单 + 下载（若会话侧已把 export url 写进 .cache/url.txt）
  python3 refresh_replenish.py || true

  # 1) 取数：云端 state.json 作环比基准 → 本地重跑 scrape.py 拿当日行情 + 次日价
  if ! python3 fetch_data.py; then
    echo "!! fetch_data.py 失败，退回云端数据模式"
    python3 fetch_data.py --fallback || { echo "!! 数据获取彻底失败"; exit 2; }
  fi

  # 2) 渲染（build.py 会同时写 out/morning_brief.html 与 site/index.html）
  if ! python3 build.py; then
    echo "!! build.py 失败"
    exit 3
  fi

  echo "===== 完成 $(date '+%H:%M:%S') ====="
} >> "$LOG" 2>&1

# 把结论打到 stdout，方便自动化直接读取
if [ -f "$HERE/out/morning_brief.txt" ]; then
  echo "OK"
  head -3 "$HERE/out/morning_brief.txt"
else
  echo "FAIL"
  tail -20 "$LOG"
  exit 4
fi


# AUTO_WRITEBACK — 生成成功后把新页面写回仓库（2026-12-14）
# 根因：此前页面只在 workflow 临时工作区发布，没 commit 回仓库；
# daily.yml 反复用仓库里的旧 morning-brief/index.html 覆盖 Pages，
# 导致手机端一直停在旧日期。这里在生成成功后把页面同步回仓库，
# 让仓库成为唯一真相源，谁再发布都是最新。
{
  REPO_ROOT="$(cd "$HERE/.." && pwd)"
  cd "$REPO_ROOT" || exit 0
  git config user.name "morning-brief-bot"
  git config user.email "bot@users.noreply.github.com"
  cp "$HERE/site/index.html" "$REPO_ROOT/morning-brief/index.html" 2>/dev/null
  for f in manifest.json icon-180.png icon-192.png icon-512.png; do
    [ -f "$HERE/site/$f" ] && cp "$HERE/site/$f" "$REPO_ROOT/morning-brief/$f"
  done
  git add morning-brief/index.html morning-brief/manifest.json \
          morning-brief/icon-180.png morning-brief/icon-192.png \
          morning-brief/icon-512.png 2>/dev/null
  if git diff --cached --quiet 2>/dev/null; then
    echo "页面无变化，无需写回"
  else
    git commit -m "chore: 云端生成后自动写回晨报页面" >> "$LOG" 2>&1
    git push origin HEAD:main >> "$LOG" 2>&1 && echo "✓ 页面已写回仓库" || echo "!! 写回失败"
  fi
} 

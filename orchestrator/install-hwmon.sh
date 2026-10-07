#!/bin/bash
# 安裝 hwmon：launchd 常駐＋dispatch capacity 的硬體閘門 patch。設計見 HWMON-DESIGN.md §7。
#
#   install-hwmon.sh             安裝（可重複執行：每步先看現況，已是目標狀態就跳過）
#   install-hwmon.sh --dry-run   只印會做什麼，不動任何東西
#   install-hwmon.sh --rollback  卸載：bootout、移除 plist、反向套 patch、放掉 hwmon 自己的 caffeinate
#
# chill-work：硬體閘門已內建在 dispatch/capacity.py（`_hw_gate`），patch 步驟偵測到就跳過；
# patches/ 只給「dispatch 還是舊版」的安裝用（patch 檔不隨 repo 附，見 docs/PHASE1-SYNC.md）。
# 路徑可用環境變數覆寫（測試用）：ORCH_HOME、DISPATCH_DIR、LAUNCH_AGENTS_DIR、HWMON_SKIP_LAUNCHCTL=1。
set -euo pipefail

MODE="install"
case "${1:-}" in
  "") ;;
  --dry-run) MODE="dry-run" ;;
  --rollback) MODE="rollback" ;;
  --rollback-dry-run) MODE="rollback-dry-run" ;;
  *) echo "用法: $0 [--dry-run|--rollback|--rollback-dry-run]" >&2; exit 2 ;;
esac

ORCH_HOME="${ORCH_HOME:-$HOME/orchestrator}"
DISPATCH_DIR="${DISPATCH_DIR:-$HOME/.claude/skills/dispatch}"
AGENTS_DIR="${LAUNCH_AGENTS_DIR:-$HOME/Library/LaunchAgents}"
LABEL="com.leon.hwmon"
PLIST="$AGENTS_DIR/$LABEL.plist"
TEMPLATE="$ORCH_HOME/launchd/$LABEL.plist.template"
PATCH="$ORCH_HOME/patches/dispatch-hwgate.patch"
HWMON="$ORCH_HOME/hwmon.py"
STATE_DIR="$ORCH_HOME/state/hwmon"
STAMP="$(date +%Y%m%d-%H%M%S)"
DOMAIN="gui/$(id -u)"

say() { echo "[$MODE] $*"; }
dry() { [ "$MODE" = "dry-run" ] || [ "$MODE" = "rollback-dry-run" ]; }
run() { if dry; then say "會執行：$*"; else "$@"; fi; }

launchctl_ok() { [ "${HWMON_SKIP_LAUNCHCTL:-0}" != "1" ]; }
loaded() { launchctl_ok && launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1; }

require_files() {
  local missing=0
  for f in "$HWMON" "$ORCH_HOME/hwmon_parse.py" "$ORCH_HOME/hwmon_rules.py" "$ORCH_HOME/hwmon_notify.py" \
           "$ORCH_HOME/hwmon-config.json" "$TEMPLATE" "$DISPATCH_DIR/capacity.py"; do
    [ -f "$f" ] || { echo "缺檔：$f" >&2; missing=1; }
  done
  [ "$missing" = 0 ] || { echo "前提不成立（分支合進 main 了嗎？），停止，什麼都沒動。" >&2; exit 1; }
}

render_plist() {
  local python path_dirs claude_dir
  python="$(command -v python3)"
  claude_dir="$(dirname "$(command -v claude 2>/dev/null || echo /usr/local/bin/claude)")"
  path_dirs="$claude_dir:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
  python3 - "$TEMPLATE" "$python" "$HWMON" "$STATE_DIR" "$path_dirs" <<'PY'
import sys
template, python, hwmon, state, path = sys.argv[1:6]
text = open(template, encoding="utf-8").read()
for key, value in (("__PYTHON__", python), ("__HWMON__", hwmon), ("__STATE__", state), ("__PATH__", path)):
    text = text.replace(key, value)
sys.stdout.write(text)
PY
}

install_plist() {
  local rendered
  rendered="$(mktemp "${TMPDIR:-/tmp}/hwmon-plist.XXXXXX")"
  render_plist >"$rendered"
  plutil -lint "$rendered" >/dev/null || { echo "產生的 plist 不合法：$rendered" >&2; exit 1; }
  run mkdir -p "$STATE_DIR" "$AGENTS_DIR"
  if [ -f "$PLIST" ] && cmp -s "$rendered" "$PLIST"; then
    say "plist 已是目標內容，跳過：$PLIST"
  else
    [ -f "$PLIST" ] && run cp "$PLIST" "$PLIST.bak-$STAMP"
    run cp "$rendered" "$PLIST"
    say "plist 寫入：${PLIST}"
  fi
  rm -f "$rendered"
  if launchctl_ok; then
    if loaded; then
      run launchctl bootout "$DOMAIN/$LABEL"
      # bootout 是非同步的；馬上 bootstrap 會撞 "Bootstrap failed: 5"
      for _ in 1 2 3 4 5 6 7 8 9 10; do dry || ! loaded && break; sleep 1; done
    fi
    run launchctl bootstrap "$DOMAIN" "$PLIST"
    say "launchd 已載入 $LABEL"
  else
    say "HWMON_SKIP_LAUNCHCTL=1：略過 launchctl"
  fi
}

patch_state() {
  # integrated（閘門已內建）／applied／clean／conflict
  if grep -q '^def _hw_gate' "$DISPATCH_DIR/capacity.py"; then
    [ -f "$PATCH" ] && patch -R --dry-run -s -f -p1 -d "$DISPATCH_DIR" -i "$PATCH" >/dev/null 2>&1 \
      && { echo applied; return; }
    echo integrated; return
  fi
  [ -f "$PATCH" ] || { echo conflict; return; }
  if patch -R --dry-run -s -f -p1 -d "$DISPATCH_DIR" -i "$PATCH" >/dev/null 2>&1; then echo applied
  elif patch --dry-run -s -f -p1 -d "$DISPATCH_DIR" -i "$PATCH" >/dev/null 2>&1; then echo clean
  else echo conflict; fi
}

apply_patch() {
  case "$(patch_state)" in
    applied) say "dispatch patch 已套用，跳過" ;;
    integrated) say "硬體閘門已內建在 capacity.py，跳過 patch" ;;
    clean)
      run cp "$DISPATCH_DIR/capacity.py" "$DISPATCH_DIR/capacity.py.bak-hwgate-$STAMP"
      run patch -s -p1 -d "$DISPATCH_DIR" -i "$PATCH"
      say "dispatch patch 已套用（備份 capacity.py.bak-hwgate-${STAMP}）" ;;
    conflict)
      echo "capacity.py 與 patch 對不上（上游改過），停止。要重做 patch。plist 已處理的部分照舊保留。" >&2
      exit 1 ;;
  esac
}

revert_patch() {
  case "$(patch_state)" in
    applied) run patch -R -s -p1 -d "$DISPATCH_DIR" -i "$PATCH"; say "dispatch patch 已反向移除" ;;
    clean) say "dispatch patch 未套用，跳過" ;;
    integrated) say "硬體閘門是內建的，無 patch 可反向。⚠️ 不要刪 hwmon.py：capacity 載不到會 fail-closed 拒派全部；要放寬請調 hwmon-config.json 門檻" ;;
    conflict)
      local latest
      latest="$(ls -t "$DISPATCH_DIR"/capacity.py.bak-hwgate-* 2>/dev/null | head -1 || true)"
      if [ -n "$latest" ]; then
        run cp "$DISPATCH_DIR/capacity.py" "$DISPATCH_DIR/capacity.py.pre-rollback-$STAMP"
        run cp "$latest" "$DISPATCH_DIR/capacity.py"
        say "反向套不上，已從 ${latest} 還原（現況另存 capacity.py.pre-rollback-${STAMP}）"
      else
        echo "反向套不上且沒有 hwgate 備份，capacity.py 不動，要人看。" >&2
      fi ;;
  esac
}

release_own_caffeinate() {
  # 只放 state.json 記的那支，且命令列必須是 `caffeinate -i -w <pid>`。別人的 caffeinate 不碰。
  local pid args
  pid="$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1])).get("caffeinate_pid") or "")' \
        "$STATE_DIR/state.json" 2>/dev/null || true)"
  [ -n "$pid" ] || { say "沒有 hwmon 持有的 caffeinate"; return 0; }
  args="$(ps -o args= -p "$pid" 2>/dev/null || true)"
  case "$args" in
    "caffeinate -i -w "*|"/usr/bin/caffeinate -i -w "*) run kill "$pid"; say "放掉 caffeinate $pid" ;;
    *) say "記錄的 pid ${pid} 已不是 hwmon 的 caffeinate（${args}），不動" ;;
  esac
}

case "$MODE" in
  install|dry-run)
    require_files
    install_plist
    apply_patch
    say "完成。驗證：launchctl print ${DOMAIN}/${LABEL}；python3 ${HWMON} gate；tail ${STATE_DIR}/samples.jsonl" ;;
  rollback|rollback-dry-run)
    if launchctl_ok && loaded; then run launchctl bootout "$DOMAIN/$LABEL"; else say "launchd 未載入，跳過"; fi
    if [ -f "$PLIST" ]; then run mv "$PLIST" "$PLIST.removed-$STAMP"; say "plist 移到 $PLIST.removed-$STAMP"; fi
    [ -f "$PATCH" ] && revert_patch
    release_own_caffeinate
    say "卸載完成。記錄保留在 ${STATE_DIR}（要清自己刪）。" ;;
esac

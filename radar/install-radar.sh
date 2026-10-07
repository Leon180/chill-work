#!/bin/bash
# 安裝／回滾技術雷達的每週 launchd 排程。可重複執行：內容相同就什麼都不做。
#
#   install-radar.sh --dry-run     只印會做什麼（不寫檔、不呼叫 launchctl）
#   install-radar.sh               渲染範本 → 與現有比對 → 不同才備份舊檔、寫入、重新 bootstrap
#   install-radar.sh --rollback    bootout 現行；有備份就還原最近一份並 bootstrap，沒有就移除
#
# 備份放 <radar>/state/install-backups/<UTC>/（gitignored）。
set -euo pipefail

LABEL="com.leon.tech-radar"
RADAR_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TEMPLATE="$RADAR_DIR/$LABEL.plist.template"
AGENTS_DIR="${RADAR_LAUNCH_AGENTS_DIR:-$HOME/Library/LaunchAgents}"
TARGET="$AGENTS_DIR/$LABEL.plist"
BACKUP_ROOT="$RADAR_DIR/state/install-backups"
DOMAIN="gui/$(id -u)"

MODE="install"
case "${1:-}" in
  --dry-run) MODE="dry-run" ;;
  --rollback) MODE="rollback" ;;
  "") ;;
  *) echo "用法：$0 [--dry-run|--rollback]" >&2; exit 2 ;;
esac
DRY_ROLLBACK="${2:-}"

say() { echo "[$MODE] $*"; }

render() {
  local content
  content="$(<"$TEMPLATE")"
  content="${content//@RADAR_DIR@/$RADAR_DIR}"
  content="${content//@HOME@/$HOME}"
  content="${content//@PATH@//usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin}"
  if [[ "$content" =~ @[A-Z_]+@ ]]; then
    echo "範本還有未渲染的佔位：${BASH_REMATCH[0]}" >&2
    exit 3
  fi
  printf '%s\n' "$content"
}

is_loaded() { launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1; }

latest_backup() {
  [[ -d "$BACKUP_ROOT" ]] || return 0
  find "$BACKUP_ROOT" -name "$LABEL.plist" -type f | sort | tail -n 1
}

do_install() {
  local rendered tmp
  [[ -f "$TEMPLATE" ]] || { echo "找不到範本：$TEMPLATE" >&2; exit 3; }
  rendered="$(render)"
  plutil -lint - <<<"$rendered" >/dev/null || { echo "渲染結果不是合法 plist" >&2; exit 3; }
  if [[ -f "$TARGET" ]] && [[ "$(<"$TARGET")" == "$rendered" ]]; then
    say "已安裝且內容相同，不動作：$TARGET"
    return 0
  fi
  if [[ "$MODE" == "dry-run" ]]; then
    if [[ -f "$TARGET" ]]; then
      say "會備份現有 $TARGET 到 $BACKUP_ROOT/<UTC>/，差異："
      diff <(cat "$TARGET") <(printf '%s\n' "$rendered") || true
    else
      say "會新建 ${TARGET}，內容："
      printf '%s\n' "$rendered"
    fi
    say "會執行：launchctl bootout ${DOMAIN}/${LABEL}（若已載入）；launchctl bootstrap ${DOMAIN} ${TARGET}"
    return 0
  fi
  mkdir -p "$AGENTS_DIR" "$RADAR_DIR/out"
  if [[ -f "$TARGET" ]]; then
    local stamp; stamp="$(date -u +%Y%m%dT%H%M%SZ)"
    mkdir -p "$BACKUP_ROOT/$stamp"
    cp -p "$TARGET" "$BACKUP_ROOT/$stamp/$LABEL.plist"
    say "已備份舊檔：$BACKUP_ROOT/$stamp/$LABEL.plist"
  fi
  tmp="$(mktemp "$AGENTS_DIR/.$LABEL.XXXXXX")"
  printf '%s\n' "$rendered" >"$tmp"
  mv "$tmp" "$TARGET"
  if is_loaded; then launchctl bootout "$DOMAIN/$LABEL"; fi
  launchctl bootstrap "$DOMAIN" "$TARGET"
  is_loaded && say "已安裝並載入：$TARGET" || { echo "bootstrap 後查不到 $LABEL" >&2; exit 4; }
}

do_rollback() {
  local backup; backup="$(latest_backup)"
  if [[ "$DRY_ROLLBACK" == "--dry-run" ]]; then
    if [[ -n "$backup" ]]; then
      say "（dry-run）會 bootout ${DOMAIN}/${LABEL}；會還原 ${backup}"
    else
      say "（dry-run）會 bootout ${DOMAIN}/${LABEL}；沒有備份，會把 ${TARGET} 移到備份目錄"
    fi
    return 0
  fi
  if is_loaded; then launchctl bootout "$DOMAIN/$LABEL"; say "已 bootout"; fi
  if [[ -n "$backup" ]]; then
    cp -p "$backup" "$TARGET"
    launchctl bootstrap "$DOMAIN" "$TARGET"
    mv "$backup" "$backup.restored-$(date -u +%Y%m%dT%H%M%SZ)"
    say "已還原 $backup 並重新載入"
  elif [[ -f "$TARGET" ]]; then
    mkdir -p "$BACKUP_ROOT"
    mv "$TARGET" "$BACKUP_ROOT/removed-$(date -u +%Y%m%dT%H%M%SZ).plist"
    say "沒有備份，已移除 ${TARGET}（移到備份目錄，未刪除）"
  else
    say "沒有安裝，也沒有備份；不動作"
  fi
}

case "$MODE" in
  install|dry-run) do_install ;;
  rollback) do_rollback ;;
esac

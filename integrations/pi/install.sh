#!/bin/sh
set -eu

case "${1-}" in
  "") dry_run=0 ;;
  --dry-run) dry_run=1 ;;
  *) printf 'Usage: %s [--dry-run]\n' "$0" >&2; exit 2 ;;
esac
[ "$#" -le 1 ] || { printf 'Usage: %s [--dry-run]\n' "$0" >&2; exit 2; }
source_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
target_dir=${HOME}/.pi/agent/extensions
if [ "$dry_run" -eq 1 ]; then
  for name in ds-gate-lease.ts quota-guard.ts; do
    target=$target_dir/$name
    printf 'コピー先: %s\n' "$target"
    if [ -e "$target" ]; then printf '既存ファイルはバックアップしてから配置します\n'; fi
  done
  exit 0
fi
mkdir -p "$target_dir"
stage=$(mktemp -d "$target_dir/.quota-install.XXXXXX")
committed=""
rollback() {
  for name in $committed; do
    target=$target_dir/$name
    rm -f -- "$target"
    if [ -f "$stage/$name.backup-path" ]; then
      backup=$(cat "$stage/$name.backup-path")
      if ! mv -- "$backup" "$target"; then
        printf '復元に失敗しました。退避先: %s\n' "$backup" >&2
      fi
    fi
  done
}
cleanup() { rm -rf -- "$stage"; }
trap cleanup EXIT HUP INT TERM
for name in ds-gate-lease.ts quota-guard.ts; do
  cp -- "$source_dir/$name" "$stage/$name"
  cmp -s "$source_dir/$name" "$stage/$name" || { echo 'コピーの検査に失敗しました。' >&2; exit 1; }
done
for name in ds-gate-lease.ts quota-guard.ts; do
  target=$target_dir/$name
  if [ -e "$target" ]; then
    backup=$target.bak
    n=0
    while ! (set -C; : > "$backup") 2>/dev/null; do
      if [ ! -e "$backup" ]; then echo '退避先を作成できません。' >&2; rollback; exit 1; fi
      n=$((n + 1)); backup=$target.bak.$n
    done
    printf '%s' "$backup" > "$stage/$name.backup-path"
    if ! mv -- "$target" "$backup"; then rm -f -- "$backup"; rollback; exit 1; fi
  fi
  committed="$name $committed"
  if ! mv -- "$stage/$name" "$target"; then rollback; exit 1; fi
  printf 'インストールしました: %s\n' "$target"
done

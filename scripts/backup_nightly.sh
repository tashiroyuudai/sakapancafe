#!/bin/sh
# 毎晩のバックアップ（サーバーの crontab から実行）
# - DB の中身（pg_dump）、media（アップロード画像）、.env と secrets（設定・鍵）を1つにまとめ、公開鍵で暗号化して ~/backups/nightly に置く
# - 復号に必要な秘密鍵は開発者の PC にだけある（サーバーが盗まれてもバックアップは読めない）
# - 7日より古いものは消す。失敗したら開発者の Discord に知らせる
set -eu
umask 077
cd "$(dirname "$0")/.."
OUT="$HOME/backups/nightly"
export GNUPGHOME="$HOME/.backup-gnupg"
KEY="backup@sakapancafe.com"
STAMP="$(date +%Y%m%d)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
mkdir -p "$OUT"
COMPOSE="docker compose -f docker-compose.pro.yml"

fail() {
  $COMPOSE exec -T web python manage.py notify_dev "毎晩のバックアップに失敗しました（要確認）" "$1" >/dev/null 2>&1 || true
  exit 1
}

$COMPOSE exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --no-owner' > "$WORK/db.sql" 2>/dev/null \
  || fail "DB の書き出し（pg_dump）に失敗しました"
[ -s "$WORK/db.sql" ] || fail "DB の書き出しが空でした"
tar -czf "$WORK/backup.tar.gz" -C "$WORK" db.sql -C "$PWD" media .env secrets 2>/dev/null || fail "ファイルのまとめに失敗しました"
gpg --batch --yes --trust-model always -r "$KEY" -o "$OUT/sakapancafe-$STAMP.tar.gz.gpg" -e "$WORK/backup.tar.gz" 2>/dev/null \
  || fail "暗号化に失敗しました"
find "$OUT" -name 'sakapancafe-*.tar.gz.gpg' -mtime +6 -delete
date '+%Y-%m-%d %H:%M' > "$OUT/last_success.txt"
date --iso-8601=seconds > log/status_backup.txt

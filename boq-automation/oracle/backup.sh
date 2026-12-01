#!/usr/bin/env bash
# Backs up the database and stored files to /srv/boq/backups, keeping 30 days.
# Runs nightly from /etc/cron.d/boq-backup; run it by hand with:  sudo ./backup.sh
set -euo pipefail
DATA=/srv/boq/data
OUT=/srv/boq/backups
STAMP="$(date +%F-%H%M)"
mkdir -p "$OUT"

# SQLite's online backup: consistent even while the website is running.
sqlite3 "$DATA/boq.db" ".backup '$OUT/boq-$STAMP.db'"
gzip -f "$OUT/boq-$STAMP.db"
tar -czf "$OUT/storage-$STAMP.tgz" -C "$DATA" storage

find "$OUT" -maxdepth 1 \( -name 'boq-*.db.gz' -o -name 'storage-*.tgz' \) -mtime +30 -delete
echo "$(date '+%F %T') backup ok: boq-$STAMP.db.gz, storage-$STAMP.tgz"

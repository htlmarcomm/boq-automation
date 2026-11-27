#!/usr/bin/env bash
# Puts the data exported from the PC (Export-BoqData.ps1) in place on the server.
#   bash restore-data.sh ~/boq-transfer.tgz
# Anything already in /srv/boq/data is moved aside first, never deleted.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
ARCHIVE="${1:-$HOME/boq-transfer.tgz}"
DATA=/srv/boq/data

[ -f "$ARCHIVE" ] || { echo "Not found: $ARCHIVE"; exit 1; }
if [ -n "$(docker ps -q --filter label=com.docker.compose.project=boq --filter label=com.docker.compose.service=app)" ]; then
  echo "The website is running. Stop it first:  cd $HERE && docker compose stop app"; exit 1
fi

TMP="$(mktemp -d)"
trap 'sudo rm -rf "$TMP"' EXIT
tar -xzf "$ARCHIVE" -C "$TMP"
[ -f "$TMP/data/boq.db" ] || { echo "The archive has no data/boq.db"; exit 1; }

echo "== Checking the database"
check="$(sqlite3 "$TMP/data/boq.db" 'PRAGMA integrity_check;')"
[ "$check" = "ok" ] || { echo "Integrity check failed: $check"; exit 1; }
for t in users boq_projects boq_uploads item_master_components historical_boqs; do
  printf '  %-24s %8s rows\n' "$t" "$(sqlite3 "$TMP/data/boq.db" "SELECT COUNT(*) FROM $t;")"
done

if [ -n "$(sudo ls -A "$DATA" 2>/dev/null)" ]; then
  aside="$DATA.before-restore-$(date +%Y%m%d-%H%M%S)"
  echo "== Moving the current data aside to $aside"
  sudo mv "$DATA" "$aside"
fi
sudo mkdir -p "$(dirname "$DATA")"
sudo mv "$TMP/data" "$DATA"
sudo chown -R 1000:1000 "$DATA"

if [ -f "$HERE/.env" ]; then
  echo "== oracle/.env already exists; kept it (the PC's settings are in $HERE/.env.from-pc)"
  cp "$TMP/boq.env" "$HERE/.env.from-pc" && chmod 600 "$HERE/.env.from-pc"
else
  cp "$TMP/boq.env" "$HERE/.env" && chmod 600 "$HERE/.env"
  printf '\n# Web address of this server (Caddy gets the HTTPS certificate for it)\nDOMAIN=\n' >> "$HERE/.env"
  echo "== Settings copied to oracle/.env. Now set DOMAIN= at the bottom:  nano $HERE/.env"
fi
echo
echo "Data restored. Delete the archive when the site works:  rm $ARCHIVE"

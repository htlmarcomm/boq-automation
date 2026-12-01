#!/usr/bin/env bash
# Deploys the latest code from GitHub. The database and files in /srv/boq/data are not touched.
#   ~/boq_automation/boq-automation/oracle/update.sh
set -euo pipefail
cd "$(dirname "$0")"

echo "== Backing up before the update"
sudo ./backup.sh

echo "== Getting the latest code"
git pull --ff-only

echo "== Rebuilding and restarting"
docker compose up -d --build
docker image prune -f >/dev/null

docker compose ps
echo "Updated. Logs: docker compose logs --tail 100 app"

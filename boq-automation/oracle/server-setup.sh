#!/usr/bin/env bash
# One-time preparation of a fresh Oracle Cloud Ubuntu server. Safe to run again.
#   bash ~/boq_automation/boq-automation/oracle/server-setup.sh
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"

echo "== Installing Docker, SQLite and git"
sudo apt-get update
sudo DEBIAN_FRONTEND=noninteractive apt-get -y upgrade
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y docker.io docker-compose-v2 sqlite3 git iptables-persistent
sudo systemctl enable --now docker
sudo usermod -aG docker "$USER"

echo "== Opening ports 80 and 443 in the server's own firewall"
# Oracle's Ubuntu image rejects everything except SSH in iptables; insert before that REJECT rule.
for port in 80 443; do
  sudo iptables -C INPUT -p tcp -m state --state NEW --dport "$port" -j ACCEPT 2>/dev/null \
    || sudo iptables -I INPUT 5 -p tcp -m state --state NEW --dport "$port" -j ACCEPT
done
sudo netfilter-persistent save

echo "== Folders: /srv/boq/data (database + files), /srv/boq/backups"
sudo mkdir -p /srv/boq/data /srv/boq/backups
sudo chown 1000:1000 /srv/boq/data          # the app container runs as uid 1000
chmod +x "$HERE"/*.sh

echo "== Nightly backup at 02:30 (keeps 14 days)"
echo "30 2 * * * root $HERE/backup.sh >> /srv/boq/backups/backup.log 2>&1" | sudo tee /etc/cron.d/boq-backup >/dev/null

echo
echo "Done. Log out and connect again so Docker works without sudo."

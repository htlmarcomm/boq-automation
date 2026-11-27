#!/usr/bin/env bash
# Start command for the Render web service (see render.yaml at the repository root).
# Runs from boq-automation/backend; the persistent disk is mounted at ./data, so the database
# (data/boq.db) and stored files (data/storage) live exactly where they do on the PC.
set -euo pipefail

# One-time data migration: if a restore.tgz (made by deploy/Export-BoqData.ps1) was uploaded to
# the disk, replace the database and stored files with its contents before the app opens them.
if [ -f data/restore.tgz ]; then
  echo "restore.tgz found: replacing data/boq.db and data/storage"
  rm -f data/boq.db data/boq.db-wal data/boq.db-shm
  rm -rf data/storage
  tar -xzf data/restore.tgz
  rm -f data/restore.tgz
  echo "Restore complete"
fi

# A single process: the job queue and the sign-in rate limiter live in memory.
# --proxy-headers: the visitor's real address (used by the sign-in rate limiter) comes from
# Render's / Vercel's X-Forwarded-For header.
exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-10000}" \
  --proxy-headers --forwarded-allow-ips "*" --timeout-graceful-shutdown 20

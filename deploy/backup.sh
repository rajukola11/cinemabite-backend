#!/usr/bin/env bash
# Nightly database backup. Keeps the last 14 days.
#
#   crontab -e
#   30 4 * * * /home/<you>/cinemabite/cinemabite-backend/deploy/backup.sh >> /home/<you>/cinemabite/backup.log 2>&1
#
# Restore (stops the API first):
#   docker compose --env-file .env.prod -f docker-compose.prod.yml stop api
#   docker compose --env-file .env.prod -f docker-compose.prod.yml exec -T db \
#     pg_restore -U cinemabite -d cinemabite --clean --if-exists < backups/<file>.dump
#   docker compose --env-file .env.prod -f docker-compose.prod.yml start api
#
# A backup that only lives on the same server is lost with the server: copy backups/
# somewhere else too (another machine, object storage).
set -euo pipefail

cd "$(dirname "$0")"
mkdir -p backups
file="backups/cinemabite-$(date +%Y%m%d-%H%M).dump"

docker compose --env-file .env.prod -f docker-compose.prod.yml exec -T db \
  pg_dump -U cinemabite -d cinemabite --format=custom > "$file.tmp"
mv "$file.tmp" "$file"

find backups -name 'cinemabite-*.dump' -mtime +14 -delete
echo "$(date -Is) backup ok: $file ($(du -h "$file" | cut -f1))"

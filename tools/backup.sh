#!/usr/bin/env bash
# Saves everything needed to rebuild this installation into one archive: recorded
# history, Grafana's settings, the socket list, the Tuya login, TLS files and .env.
# The stack is stopped for a few seconds, so that the copy is consistent.
# Usage: tools/backup.sh [folder]        (default: backups/)
set -euo pipefail
cd "$(dirname "$0")/.."
dest=${1:-backups}
project=$(docker compose config | awk '/^name:/ {print $2; exit}')
image=$(docker compose config --format json | python3 -c 'import json,sys; print(json.load(sys.stdin)["services"]["collector"]["image"])')
mkdir -p tls "$dest" && chmod 700 "$dest"
file="$dest/$project-$(date +%Y%m%d-%H%M%S).tar.gz"
umask 077   # the archive holds passwords and keys

was_running=$(docker compose ps -q)
docker compose stop
trap '[ -z "$was_running" ] || docker compose start' EXIT

docker run --rm --network none --user 0 --entrypoint tar \
  -v "${project}_vm-data:/backup/vm-data:ro" \
  -v "${project}_grafana-data:/backup/grafana-data:ro" \
  -v "$PWD/data:/backup/data:ro" \
  -v "$PWD/.env:/backup/env:ro" \
  -v "$PWD/tls:/backup/tls:ro" \
  "$image" czf - --numeric-owner -C /backup vm-data grafana-data data tls env > "$file"

echo "Backup written to $file ($(du -h "$file" | cut -f1))"

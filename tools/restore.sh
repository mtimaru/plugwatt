#!/usr/bin/env bash
# Restores an archive made by tools/backup.sh, replacing the current history,
# Grafana settings, socket list, Tuya login and .env. Also works on a new machine.
# Usage: tools/restore.sh <archive>
set -euo pipefail
archive=$(realpath "${1:?usage: tools/restore.sh <archive>}")
cd "$(dirname "$0")/.."
tar tzf "$archive" env >/dev/null 2>&1 || { echo "Not a backup made by tools/backup.sh: $archive"; exit 1; }
read -r -p "This replaces the current data with $(basename "$archive"). Continue? [y/N] " answer
[[ $answer == [yY]* ]] || exit 1

umask 077
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
tar xzf "$archive" -C "$tmp" data env

# Put .env in place first: Compose needs it to create the containers.
[ -f .env ] && cp -p .env "$tmp/env.before-restore"
cp "$tmp/env" .env
project=$(docker compose config | awk '/^name:/ {print $2; exit}')
docker compose down
docker compose up --no-start --build   # creates the volumes on a new machine

docker run --rm -i --network none --user 0 \
  -v "${project}_vm-data:/backup/vm-data" \
  -v "${project}_grafana-data:/backup/grafana-data" \
  --entrypoint sh "${project}-collector" -c '
    find /backup/vm-data /backup/grafana-data -mindepth 1 -delete &&
    tar xzf - --numeric-owner -C /backup vm-data grafana-data' < "$archive"

rm -rf data.before-restore && mv data data.before-restore 2>/dev/null || true
mv "$tmp/data" data
docker compose up -d
echo "Restored. The previous data/ folder is in data.before-restore/; delete it when all is well."

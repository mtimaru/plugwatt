#!/usr/bin/env bash
# Restores an archive made by tools/backup.sh, replacing the current history,
# Grafana settings, socket list, Tuya login, TLS files and .env. Also works on a new machine.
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
tar xzpf "$archive" -C "$tmp" data env
tar xzpf "$archive" -C "$tmp" tls 2>/dev/null || mkdir -p "$tmp/tls"   # older backups have none

# Put .env in place first: Compose needs it to create the containers.
[ -f .env ] && cp -p .env "$tmp/env.before-restore"
cp "$tmp/env" .env
project=$(docker compose config | awk '/^name:/ {print $2; exit}')
image=$(docker compose config --format json | python3 -c 'import json,sys; print(json.load(sys.stdin)["services"]["collector"]["image"])')
docker compose down
docker compose up --no-start --build   # creates the volumes on a new machine

docker run --rm -i --network none --user 0 \
  -v "${project}_vm-data:/backup/vm-data" \
  -v "${project}_grafana-data:/backup/grafana-data" \
  --entrypoint sh "$image" -c '
    find /backup/vm-data /backup/grafana-data -mindepth 1 -delete &&
    tar xzf - --numeric-owner -C /backup vm-data grafana-data' < "$archive"

rm -rf data.before-restore tls.before-restore
mv data data.before-restore 2>/dev/null || true
mv tls tls.before-restore 2>/dev/null || true
mv "$tmp/data" data
mv "$tmp/tls" tls
# Grafana reads the TLS files through the PGID group (see compose.yml).
group=$(grep -oP '^PGID=\K[0-9]+' .env || id -g)
chgrp -R "$group" tls && chmod 750 tls
chmod 640 tls/server.* tls/ca.crt 2>/dev/null || true
docker compose up -d
echo "Restored. The previous data/ and tls/ are in data.before-restore/ and tls.before-restore/;"
echo "delete them when all is well."

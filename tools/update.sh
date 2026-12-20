#!/usr/bin/env bash
# Usage:
#   tools/update.sh           show which versions are newer than the ones in use
#   tools/update.sh apply     back up, then rebuild and restart with the latest patches
#
# `apply` picks up security fixes in the collector's base image (Debian + Python)
# and in any version you changed by hand. To move to a newer VictoriaMetrics or
# Grafana, change its version in compose.yml first; for the collector's Python
# packages, change collector/requirements.in and run tools/lock.sh.
set -euo pipefail
cd "$(dirname "$0")/.."

latest_github() {
  curl -fsS -m 15 "https://api.github.com/repos/$1/releases/latest" |
    python3 -c 'import json,sys; print(json.load(sys.stdin)["tag_name"].lstrip("v"))' 2>/dev/null || echo "?"
}
latest_pypi() {
  curl -fsS -m 15 "https://pypi.org/pypi/$1/json" |
    python3 -c 'import json,sys; print(json.load(sys.stdin)["info"]["version"])' 2>/dev/null || echo "?"
}
row() {
  local note=""
  if [ "$3" = "?" ]; then note="could not check"; elif [ "$2" != "$3" ]; then note="newer available"; fi
  printf '%-26s %-14s %-14s %s\n' "$1" "$2" "$3" "$note"
}

check() {
  printf '%-26s %-14s %-14s\n' "Component" "In use" "Latest"
  row "VictoriaMetrics" "$(grep -oP 'victoria-metrics:v\K[0-9.]+' compose.yml)" "$(latest_github VictoriaMetrics/VictoriaMetrics)"
  row "Grafana" "$(grep -oP 'grafana/grafana:\K[0-9.]+' compose.yml)" "$(latest_github grafana/grafana)"
  grep -E '^[A-Za-z0-9_.-]+==' collector/requirements.in | while IFS='=' read -r pkg _ version; do
    row "$pkg" "$version" "$(latest_pypi "$pkg")"
  done
  echo
  echo "Read the release notes before a new major version (first number) of Grafana."
  if [ -f tls/server.crt ]; then
    echo; tools/tls.sh status | grep -E "valid until|days left|Renew"
  fi
}

apply() {
  tools/backup.sh
  docker compose pull victoriametrics grafana
  docker compose build --pull collector
  docker compose up -d
  echo "Waiting for the stack to come up..."
  port=$(grep -oP "^GRAFANA_PORT=\K[0-9]+" .env 2>/dev/null || echo 3000)
  proto=$(grep -oP "^GRAFANA_PROTOCOL=\K\w+" .env 2>/dev/null || echo http)
  for _ in $(seq 30); do
    if curl -fsS -m 3 -k "$proto://127.0.0.1:$port/api/health" >/dev/null 2>&1; then break; fi
    sleep 3
  done
  sleep 15
  docker compose ps --format 'table {{.Service}}\t{{.Status}}'
  docker compose logs --since 1m collector | tail -n 8
  docker image prune -f >/dev/null
}

case "${1:-check}" in
  check) check ;;
  apply) apply ;;
  *) sed -n '2,10p' "$0"; exit 1 ;;
esac

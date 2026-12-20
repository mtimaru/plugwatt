#!/usr/bin/env bash
# Regenerates collector/requirements.txt from collector/requirements.in, pinning
# every package (dependencies included) to an exact version and checksum.
# Runs in the same Python image as the collector, so the result matches it.
set -euo pipefail
cd "$(dirname "$0")/../collector"
image=$(awk '/^FROM/ {print $2; exit}' Dockerfile)
docker run --rm -v "$PWD":/work -w /work -u "$(id -u):$(id -g)" -e HOME=/tmp "$image" sh -c '
  pip install --quiet --disable-pip-version-check --user pip-tools &&
  python -m piptools compile --quiet --generate-hashes --strip-extras --allow-unsafe \
    --no-header --output-file requirements.txt requirements.in'
echo "Updated collector/requirements.txt. Rebuild with: docker compose up -d --build"

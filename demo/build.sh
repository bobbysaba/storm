#!/bin/sh
# Build the session image (demo/Dockerfile) from the files git knows about,
# so .env, broker keys, tiles and other ignored files never reach it.
#
#   demo/build.sh [image tag]       default: storm-demo
set -eu
cd "$(dirname "$0")/.."
tag="${1:-storm-demo}"
git rev-parse --is-inside-work-tree >/dev/null || { echo "build.sh: run it from a git checkout of STORM" >&2; exit 1; }

git ls-files -co --exclude-standard | tar -cf - -T - | docker build -t "$tag" -f demo/Dockerfile -

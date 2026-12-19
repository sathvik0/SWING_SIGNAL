#!/usr/bin/env bash
# Build the read-only website (React UI in static mode + today's snapshot JSON) into site/.
#   python -m backend.pipeline          # writes data/snapshot/
#   scripts/build_static_site.sh        # VITE_BASE defaults to /techgig_h2/ (GitHub Pages)
set -euo pipefail
cd "$(dirname "$0")/.."
[ -f data/snapshot/summary.json ] || { echo "no snapshot: run python -m backend.pipeline"; exit 1; }
(cd frontend && { [ -d node_modules ] || npm ci --no-audit --no-fund; } \
  && VITE_STATIC=1 VITE_BASE="${VITE_BASE:-/techgig_h2/}" npx tsc -b \
  && VITE_STATIC=1 VITE_BASE="${VITE_BASE:-/techgig_h2/}" npx vite build --outDir ../site --emptyOutDir)
mkdir -p site/data
cp -r data/snapshot/. site/data/
rm -f site/data/commentary_*.json site/data/*.tmp
touch site/.nojekyll
echo "site/ ready ($(du -sh site | cut -f1))"

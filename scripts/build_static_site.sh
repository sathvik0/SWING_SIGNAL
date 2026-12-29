#!/usr/bin/env bash
# Build the read-only website (React UI in static mode + today's snapshot JSON) into site/.
#   python -m backend.pipeline          # writes data/snapshot/
#   scripts/build_static_site.sh        # relative paths: works under any repo name / URL
set -euo pipefail
cd "$(dirname "$0")/.."
[ -f data/snapshot/summary.json ] || { echo "no snapshot: run python -m backend.pipeline"; exit 1; }
(cd frontend && { [ -d node_modules ] || npm ci --no-audit --no-fund; } \
  && VITE_STATIC=1 VITE_BASE="${VITE_BASE:-./}" npx tsc -b \
  && VITE_STATIC=1 VITE_BASE="${VITE_BASE:-./}" npx vite build --outDir ../site --emptyOutDir)
mkdir -p site/data
cp -r data/snapshot/. site/data/
rm -f site/data/commentary_*.json site/data/*.tmp
touch site/.nojekyll
# the same pages built for the full app: refresh.bat downloads them, so a PC needs no Node.js
(cd frontend && VITE_STATIC= VITE_BASE=/ npx vite build --outDir dist --emptyOutDir --logLevel warn)
python3 -c "import shutil; shutil.make_archive('site/ui', 'zip', 'frontend/dist')"
echo "site/ ready ($(du -sh site | cut -f1))"

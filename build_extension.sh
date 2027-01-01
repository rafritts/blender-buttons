#!/usr/bin/env bash
# Build blender_buttons.zip from extension/ for installation in Blender.
set -euo pipefail

cd "$(dirname "$0")"

OUT=blender_buttons.zip
rm -f "$OUT"
# Bundle every .py in extension/ plus the manifest. Adding a new module
# (e.g. extension/decorate.py) needs no build script change.
(
  cd extension
  if command -v zip >/dev/null 2>&1; then
    zip -r "../$OUT" *.py blender_manifest.toml
  else
    python3 -c "
import glob, zipfile
with zipfile.ZipFile('../$OUT', 'w', zipfile.ZIP_DEFLATED) as zf:
    for f in sorted(glob.glob('*.py')) + ['blender_manifest.toml']:
        zf.write(f)
"
  fi
)

echo "Built $OUT:"
if command -v unzip >/dev/null 2>&1; then
  unzip -l "$OUT"
else
  python3 -m zipfile -l "$OUT"
fi

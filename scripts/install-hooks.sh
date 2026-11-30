#!/bin/sh
# Install the SAKSI pre-commit secret-scan hook.
# Usage: ./scripts/install-hooks.sh   (run from the repo root)
# Refuses to overwrite an existing hook that is not ours.
set -eu
cd "$(dirname "$0")/.."
HOOK=".git/hooks/pre-commit"
if [ -e "$HOOK" ] && ! grep -q "SAKSI pre-commit hook" "$HOOK" 2>/dev/null; then
    echo "Refusing to overwrite an existing non-SAKSI hook at $HOOK." >&2
    echo "Merge scripts/pre-commit into it by hand, or move it aside first." >&2
    exit 1
fi
cp scripts/pre-commit "$HOOK"
chmod +x "$HOOK"
echo "Installed pre-commit secret-scan hook: $HOOK"

#!/bin/bash
# SpyderMonkey install sync — keep every DEPLOYED copy on this repo's version.
#
#   ./scripts/sync_installs.sh          sync + deploy carriers + audit
#   ./scripts/sync_installs.sh --check  audit only (no writes)
#
# The repo is the single source of truth. A checkout in ~/.hermes/skills/
# security/spydermonkey that is five releases behind is invisible to
# version_audit's in-repo homes, yet it is what a Hermes agent actually runs.
# This mirrors the source files (never the 565MB generated corpus, never .git)
# and refuses to finish while a deployed copy is stale.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VERSION="$(grep -h '^VERSION = ' "$REPO/scripts/spydermonkey.py" | cut -d'"' -f2)"
SKILL="${SMK_HERMES_SKILL:-$HOME/.hermes/skills/security/spydermonkey}"

if [[ "${1:-}" == "--check" ]]; then
    exec python3 "$REPO/scripts/version_audit.py"
fi

echo "═══ SPYDERMONKEY INSTALL SYNC — v$VERSION ═══"

if [[ -d "$SKILL" ]]; then
    # tar, not rsync: this project's promise is zero dependencies.
    # Excludes never remove: the operator's campaign artifacts that live next
    # to the skill (demo/klab reports, notes) and the 565MB generated corpus
    # stay exactly where they are.
    tar -C "$REPO" -cf - \
        --exclude='.git' --exclude='.mochi' --exclude='.pytest_cache' \
        --exclude='__pycache__' --exclude='*.pyc' --exclude='./dist' \
        --exclude='./references/skills' . \
        | tar -C "$SKILL" -xpf -
    echo "✓ skill     $SKILL (corpus left in place)"
else
    echo "· skill     absent — $SKILL (install into Hermes to enable /spydermonkey)"
fi

# Carriers (Claude Code command + OpenCode agent) embed the session contract.
"$REPO/agents/deploy.sh"

echo "── deployed-copy audit ──"
python3 "$REPO/scripts/version_audit.py"
echo "═══ INSTALL SYNC COMPLETE — v$VERSION ═══"

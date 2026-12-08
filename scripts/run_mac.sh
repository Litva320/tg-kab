#!/bin/zsh
set -euo pipefail
umask 077

PROJECT_DIR="${0:A:h:h}"
cd "$PROJECT_DIR"
export TZ="Europe/Kyiv"
exec /usr/bin/caffeinate -i "$PROJECT_DIR/.venv/bin/tg-kab"

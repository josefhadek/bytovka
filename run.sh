#!/usr/bin/env bash
# Pro cron: jeden běh, log do logs/, zámek proti překrývání běhů.
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p logs
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"   # ať cron najde `claude`
exec 9>.bytovka.lock
if command -v flock >/dev/null; then flock -n 9 || exit 0; fi
.venv/bin/python -m bytovka run >> "logs/$(date +%Y-%m).log" 2>&1

#!/usr/bin/env bash
set -Eeuo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
AGENT_DIR="$ROOT/agent"
cd "$AGENT_DIR"

bash -n "$ROOT/scripts/start-lan.sh"
bash -n "$ROOT/scripts/provision-linux-identities.sh"
bash "$ROOT/scripts/provision-linux-identities.sh" --help >/dev/null

# Unit tests cover local logic and do not need the websockets runtime package.
# Prefer the Agent venv when it already exists; otherwise use system Python so
# QA can run offline without downloading a dependency just for unit tests.
if [[ -x .venv/bin/python ]]; then
  PYTHON="$AGENT_DIR/.venv/bin/python"
else
  PYTHON="$(command -v python3)"
fi

"$PYTHON" -m unittest discover -s tests -v

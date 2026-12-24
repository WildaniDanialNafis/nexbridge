#!/usr/bin/env bash
set -Eeuo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
AGENT_DIR="$ROOT/agent"
cd "$AGENT_DIR"

bash -n "$AGENT_DIR/run.sh"

# Unit tests include Ed25519 grant verification and require the declared cryptography package.
# Prefer the Agent venv when it already exists; otherwise use system Python.
if [[ -x .venv/bin/python ]]; then
  PYTHON="$AGENT_DIR/.venv/bin/python"
else
  PYTHON="$(command -v python3)"
fi

if ! "$PYTHON" -c 'import cryptography' >/dev/null 2>&1; then
  if [[ -x .venv/bin/python ]]; then
    "$PYTHON" -m pip install -r requirements.txt
  else
    echo "cryptography is required; create agent/.venv and install agent/requirements.txt." >&2
    exit 1
  fi
fi

"$PYTHON" -m unittest discover -s tests -v

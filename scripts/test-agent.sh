#!/usr/bin/env bash
set -Eeuo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
AGENT_DIR="$ROOT/agent"
cd "$AGENT_DIR"

bash -n "$ROOT/scripts/start-lan.sh"
bash -n "$ROOT/scripts/run-broker-console.sh"

# Ed25519 grant tests require cryptography; the websocket runtime is not needed.
# Prefer the Agent venv. Otherwise use system Python if cryptography is already
# installed, or create a disposable QA venv instead of modifying system Python.
if [[ -x .venv/bin/python ]]; then
  PYTHON="$AGENT_DIR/.venv/bin/python"
else
  PYTHON="$(command -v python3)"
fi

if ! "$PYTHON" -c "import cryptography" >/dev/null 2>&1; then
  if [[ -x .venv/bin/python ]]; then
    "$PYTHON" -m pip install --disable-pip-version-check -q "cryptography>=42"
  else
    QA_VENV="${TMPDIR:-/tmp}/nexbridge-agent-qa-$(id -u)"
    if [[ ! -x "$QA_VENV/bin/python" ]]; then
      python3 -m venv "$QA_VENV"
    fi
    PYTHON="$QA_VENV/bin/python"
    "$PYTHON" -m pip install --disable-pip-version-check -q "cryptography>=42"
  fi
fi

"$PYTHON" -m unittest discover -s tests -v

#!/usr/bin/env bash
set -Eeuo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
AGENT_DIR="$ROOT/agent"
cd "$AGENT_DIR"

bash -n "$AGENT_DIR/run.sh"

# Exercise the first-run bootstrap without starting the Agent or using real credentials.
BOOTSTRAP_ROOT="$(mktemp -d)"
trap 'rm -rf "$BOOTSTRAP_ROOT"' EXIT
mkdir -p "$BOOTSTRAP_ROOT/home" "$BOOTSTRAP_ROOT/agent"
cp "$AGENT_DIR/run.sh" "$AGENT_DIR/.env.example" "$BOOTSTRAP_ROOT/agent/"
HOME="$BOOTSTRAP_ROOT/home" "$BOOTSTRAP_ROOT/agent/run.sh"
test -d "$BOOTSTRAP_ROOT/home/Downloads"
test -f "$BOOTSTRAP_ROOT/agent/.env"
test "$(stat -c '%a' "$BOOTSTRAP_ROOT/agent/.env")" = "600"
cmp "$BOOTSTRAP_ROOT/agent/.env.example" "$BOOTSTRAP_ROOT/agent/.env"
test ! -e "$BOOTSTRAP_ROOT/agent/.venv"

# Refuse a symlinked environment file before reading any secret.
rm "$BOOTSTRAP_ROOT/agent/.env"
ln -s .env.example "$BOOTSTRAP_ROOT/agent/.env"
if HOME="$BOOTSTRAP_ROOT/home" "$BOOTSTRAP_ROOT/agent/run.sh" >"$BOOTSTRAP_ROOT/symlink-test.log" 2>&1; then
  echo "Launcher unexpectedly accepted a symlinked .env." >&2
  exit 1
fi
grep -Fq "tidak boleh berupa symbolic link" "$BOOTSTRAP_ROOT/symlink-test.log"
rm -f "$BOOTSTRAP_ROOT/agent/.env"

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

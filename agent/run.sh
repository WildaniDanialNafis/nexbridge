#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
if [[ ! -d .venv ]]; then python3 -m venv .venv; fi
if [[ ! -f .env ]]; then
  cp .env.example .env
  echo "Created agent/.env. Configure it, then run this script again."
  exit 1
fi
if ! .venv/bin/python -c 'import websockets, cryptography' >/dev/null 2>&1; then
  .venv/bin/python -m pip install -r requirements.txt
fi
set -a
# shellcheck disable=SC1091
source .env
set +a
exec .venv/bin/python -u -m nexbridge_agent.agent

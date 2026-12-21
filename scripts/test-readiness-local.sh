#!/usr/bin/env bash
set -uo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

FAILURES=0
BLOCKERS=0

run_step() {
  local label="$1"
  shift
  printf '\n===== %s =====\n' "$label"
  if "$@"; then
    printf 'RESULT: PASS — %s\n' "$label"
  else
    local status=$?
    printf 'RESULT: FAIL (exit %s) — %s\n' "$status" "$label"
    FAILURES=$((FAILURES + 1))
  fi
}

block_step() {
  printf '\nRESULT: BLOCKED — %s\n' "$1"
  BLOCKERS=$((BLOCKERS + 1))
}

printf 'NexBridge local readiness validation\n'
printf 'Repository: %s\n' "$(git rev-parse --show-toplevel 2>/dev/null || printf '%s' "$ROOT")"
printf 'Candidate: %s\n' "$(git rev-parse HEAD 2>/dev/null || printf 'not a Git checkout')"
printf 'Node: %s\n' "$(node --version 2>/dev/null || printf 'missing')"
printf 'npm: %s\n' "$(npm --version 2>/dev/null || printf 'missing')"
printf 'Python: %s\n' "$(python3 --version 2>/dev/null || printf 'missing')"
printf 'Kernel: %s\n' "$(uname -srmo 2>/dev/null || printf 'unknown')"

run_step "Repository installation" npm run verify:install
run_step "TEST-RUN architecture contract" node scripts/validate-test-architecture.mjs
run_step "Canonical registry schema" node scripts/validate-test-registry-schema.mjs
run_step "Decision, registry, collection and ledger contract tests" node --test \
  scripts/evaluate-test-run.test.mjs \
  scripts/validate-test-registry.test.mjs \
  scripts/build-test-collection-manifest.test.mjs \
  scripts/build-readiness-ledger.test.mjs
run_step "ESLint with zero warnings" npx eslint . --max-warnings=0
run_step "Next.js production build and TypeScript validation" npm run build
run_step "Bridge regression" npm run test:bridge
run_step "Worker unit/configuration tests" npm run test:worker
PYTHON_BIN="python3"
if [[ -x "$ROOT/agent/.venv/bin/python" ]]; then
  PYTHON_BIN="$ROOT/agent/.venv/bin/python"
fi
if "$PYTHON_BIN" -c 'import pytest, cryptography' >/dev/null 2>&1; then
  run_step "Python Agent pytest discovery" env PYTHONPATH=agent "$PYTHON_BIN" -W error -m pytest agent/tests --collect-only -q
  mkdir -p test-results
  run_step "Python Agent pytest execution" env PYTHONPATH=agent "$PYTHON_BIN" -W error -m pytest agent/tests -q --junitxml=test-results/agent-local-junit.xml
  run_step "Python Agent warning-strict compilation" "$PYTHON_BIN" -W error -m compileall -q agent/nexbridge_agent agent/tests
else
  block_step "pytest/cryptography are unavailable in $PYTHON_BIN. Install agent/requirements.txt and pytest in agent/.venv before rerunning."
fi
run_step "Python Agent unittest compatibility suite" npm run test:agent
run_step "Cloudflare Worker local-runtime integration" npm run test:worker:runtime

if node --input-type=module -e 'await import("@playwright/test")' >/dev/null 2>&1; then
  run_step "Dashboard browser and Relay E2E" npm run test:dashboard:browser
else
  block_step "Playwright is not installed. Run: npm install --no-save --package-lock=false @playwright/test@1.57.0 && npx playwright install chromium"
fi

if [[ ! -f agent/tests/test_full_service_graph_e2e.py ]]; then
  block_step "Full production service-graph E2E harness is not implemented; Dashboard-to-Relay E2E does not prove Agent → Broker → Project Store → Executor."
fi
if [[ ! -f scripts/run-host-acceptance-fixture.sh ]]; then
  block_step "Controlled target-host acceptance fixture is not implemented. Use docs/PRODUCTION_READINESS_HOST_TESTS.md for manual host evidence; this does not produce an automated Production GO."
fi

printf '\n===== SUMMARY =====\n'
printf 'Failures: %s\n' "$FAILURES"
printf 'Blockers: %s\n' "$BLOCKERS"
if (( FAILURES > 0 )); then
  printf 'LOCAL TEST RESULT: FAIL\n'
  exit 1
elif (( BLOCKERS > 0 )); then
  printf 'LOCAL TEST RESULT: INCOMPLETE (BLOCKED)\n'
  exit 2
else
  printf 'LOCAL TEST RESULT: PASS (automated local scope only; Production GO remains a separate decision)\n'
fi

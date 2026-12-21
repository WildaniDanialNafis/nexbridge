#!/usr/bin/env bash
set -euo pipefail

if [[ "$GITHUB_EVENT_NAME" == "pull_request" ]]; then
  # Pull requests never execute privileged target-host acceptance.
  node --input-type=module -e '
    import { writeFileSync } from "node:fs";
    const now = new Date().toISOString();
    const sha = process.env.GITHUB_SHA;
    const cases = Array.from({ length: 10 }, (_, index) => ({
      test_id: `HOST-${String(index + 1).padStart(3, "0")}`,
      status: "BLOCKED",
      reason: "Privileged target-host acceptance is intentionally not executed from pull_request events; it must run on an approved owner push.",
      timestamp: now,
      environment: { candidate_sha: sha },
    }));
    const evidence = {
      schema_version: 1,
      repository: process.env.GITHUB_REPOSITORY,
      candidate_sha: sha,
      timestamp: now,
      cases,
    };
    writeFileSync("host-acceptance-evidence.json", JSON.stringify(evidence, null, 2) + "\n");
    console.log("BLOCKED: privileged target-host acceptance is not run for pull_request events.");
  '
elif [[ "$GITHUB_REF" == "refs/heads/main" && "$GITHUB_ACTOR" == "WildaniDanialNafis" ]]; then
  TRUSTED_HOST_BRANCH="security/pinned-root-host-bootstrap"
  TRUSTED_WORKFLOW="trusted-host-acceptance.yml"
  CANDIDATE_SHA="$GITHUB_SHA"

  git fetch --no-tags origin "refs/heads/${TRUSTED_HOST_BRANCH}:refs/remotes/origin/${TRUSTED_HOST_BRANCH}"
  TRUSTED_HOST_SHA=$(git rev-parse "refs/remotes/origin/${TRUSTED_HOST_BRANCH}")

  echo "Dispatching trusted host acceptance for main candidate ${CANDIDATE_SHA}."
  # workflow_dispatch returns HTTP 204 (no run ID in the response). Snapshot
  # existing run IDs first, then identify only the new run created by this dispatch.
  WORKFLOW_RUNS_ENDPOINT="repos/${GITHUB_REPOSITORY}/actions/workflows/${TRUSTED_WORKFLOW}/runs?branch=${TRUSTED_HOST_BRANCH}&event=workflow_dispatch&per_page=100"
  BEFORE_RUN_IDS=$(gh api "$WORKFLOW_RUNS_ENDPOINT" | jq -c '[.workflow_runs[].id]')
  DISPATCH_STARTED_AT=$(date -u +%Y-%m-%dT%H:%M:%SZ)
  DISPATCH_RESPONSE=$(gh api --method POST \
    "repos/${GITHUB_REPOSITORY}/actions/workflows/${TRUSTED_WORKFLOW}/dispatches" \
    -f "ref=${TRUSTED_HOST_BRANCH}" \
    -f "inputs[candidate_sha]=${CANDIDATE_SHA}" \
    -F "return_run_details=true")
  TRUSTED_HOST_RUN_ID=$(jq -r '.workflow_run_id // empty' <<< "$DISPATCH_RESPONSE" 2>/dev/null || true)

  # Older API behavior may still return 204; fall back to a before/after run-ID
  # comparison rather than assuming the dispatch response always contains JSON.
  dispatch_deadline=$((SECONDS + 180))
  while [[ -z "$TRUSTED_HOST_RUN_ID" ]]; do
    RUNS=$(gh api "$WORKFLOW_RUNS_ENDPOINT")
    TRUSTED_HOST_RUN_ID=$(jq -r --argjson before "$BEFORE_RUN_IDS" \
      --arg trusted_sha "$TRUSTED_HOST_SHA" \
      --arg candidate_sha "$CANDIDATE_SHA" \
      '[.workflow_runs[]
        | select((.id as $id | ($before | index($id)) == null)
          and .head_sha == $trusted_sha
          and .display_title == ("Trusted host acceptance for " + $candidate_sha))]
        | sort_by(.created_at) | last | .id // empty' <<< "$RUNS")
    if [[ -n "$TRUSTED_HOST_RUN_ID" ]]; then
      break
    fi
    if (( SECONDS >= dispatch_deadline )); then
      echo "FAIL: no new candidate-bound trusted host workflow run appeared after dispatch at $DISPATCH_STARTED_AT." >&2
      exit 1
    fi
    sleep 5
  done

  echo "Trusted host acceptance run: https://github.com/${GITHUB_REPOSITORY}/actions/runs/${TRUSTED_HOST_RUN_ID}"
  deadline=$((SECONDS + 1200))
  while true; do
    RUN_INFO=$(gh api "repos/${GITHUB_REPOSITORY}/actions/runs/${TRUSTED_HOST_RUN_ID}")
    RUN_STATUS=$(jq -r '.status // empty' <<< "$RUN_INFO")
    RUN_CONCLUSION=$(jq -r '.conclusion // empty' <<< "$RUN_INFO")
    if [[ "$RUN_STATUS" == "completed" ]]; then
      break
    fi
    if (( SECONDS >= deadline )); then
      echo "FAIL: trusted host acceptance timed out; run status=${RUN_STATUS:-unknown}." >&2
      exit 1
    fi
    sleep 10
  done

  if [[ "$(jq -r '.event' <<< "$RUN_INFO")" != "workflow_dispatch" ||
        "$(jq -r '.head_branch' <<< "$RUN_INFO")" != "$TRUSTED_HOST_BRANCH" ||
        "$(jq -r '.head_sha' <<< "$RUN_INFO")" != "$TRUSTED_HOST_SHA" ]]; then
    echo "FAIL: trusted host workflow identity or conclusion is invalid (status=$RUN_STATUS, conclusion=${RUN_CONCLUSION:-missing})." >&2
    exit 1
  fi

  RUN_JOBS=$(gh api "repos/${GITHUB_REPOSITORY}/actions/runs/${TRUSTED_HOST_RUN_ID}/jobs?per_page=100")
  HOST_CONCLUSION=$(jq -r '[.jobs[] | select(.name == "Verify trusted target-host acceptance")] | first | .conclusion // empty' <<< "$RUN_JOBS")
  if [[ "$HOST_CONCLUSION" != "success" ]]; then
    echo "FAIL: trusted target-host job conclusion=${HOST_CONCLUSION:-missing}." >&2
    exit 1
  fi

  mkdir -p host-attestation
  gh run download "$TRUSTED_HOST_RUN_ID" --repo "$GITHUB_REPOSITORY" \
    --name "linux-host-verification-${CANDIDATE_SHA}" --dir host-attestation
  node --input-type=module -e '
    import { readFileSync, copyFileSync } from "node:fs";
    const evidence = JSON.parse(readFileSync("host-attestation/host-acceptance-evidence.json", "utf8"));
    if (evidence.repository !== process.env.GITHUB_REPOSITORY || evidence.candidate_sha !== process.env.GITHUB_SHA) {
      throw new Error("Trusted host evidence is not bound to this exact main candidate.");
    }
    const expected = Array.from({ length: 10 }, (_, index) => `HOST-${String(index + 1).padStart(3, "0")}`);
    const seen = new Set();
    for (const item of evidence.cases ?? []) {
      if (!expected.includes(item.test_id) || seen.has(item.test_id)) throw new Error("Unknown or duplicate trusted host case.");
      seen.add(item.test_id);
      if (item.status !== "PASS" || !item.evidence || !item.timestamp ||
          Number.isNaN(Date.parse(item.timestamp)) || !item.environment ||
          item.environment.candidate_sha !== process.env.GITHUB_SHA) {
        throw new Error(`Trusted host case is not a fully evidenced PASS: ${item.test_id}`);
      }
    }
    if (seen.size !== 10) throw new Error("Expected all ten trusted HOST cases.");
    copyFileSync("host-attestation/host-acceptance-evidence.json", "host-acceptance-evidence.json");
    console.log("PASS: all ten trusted host cases verified for the exact main candidate.");
  '
  HOST_EVIDENCE_CANDIDATE_SHA="$CANDIDATE_SHA"
elif [[ "$GITHUB_ACTOR" == "WildaniDanialNafis" ]] && [[ "$GITHUB_REF" == "refs/heads/test/go-decision-contract" || "$GITHUB_REF" == "refs/heads/security/pinned-root-host-bootstrap" ]]; then
  bash -n scripts/provision-host-acceptance.sh
  rm -rf /tmp/nexbridge-host-venv
  python -m venv /tmp/nexbridge-host-venv
  /tmp/nexbridge-host-venv/bin/python -m pip install --disable-pip-version-check -r agent/requirements.txt
  /tmp/nexbridge-host-venv/bin/python -m py_compile scripts/host-acceptance-worker.py scripts/nexbridge-host-acceptance-root.py
  bash scripts/run-host-acceptance-fixture.sh --preflight-only
  sudo -n /usr/local/libexec/nexbridge-host-acceptance "$GITHUB_WORKSPACE" "$GITHUB_SHA" /tmp/nexbridge-host-venv/bin/python
else
  python3 - <<'PY'
import json
import os
from datetime import datetime, timezone

now = datetime.now(timezone.utc).isoformat()
sha = os.environ["GITHUB_SHA"]
cases = [
    {
        "test_id": f"HOST-{index:03d}",
        "status": "BLOCKED",
        "reason": "Trusted target-host acceptance is restricted to approved owner pushes on the designated security and decision-contract branches.",
        "timestamp": now,
        "environment": {"candidate_sha": sha},
    }
    for index in range(1, 11)
]
with open("host-acceptance-evidence.json", "w", encoding="utf-8") as output:
    json.dump(
        {
            "schema_version": 1,
            "repository": os.environ["GITHUB_REPOSITORY"],
            "candidate_sha": sha,
            "timestamp": now,
            "cases": cases,
        },
        output,
        indent=2,
        sort_keys=True,
    )
    output.write("\n")
print("BLOCKED: trusted host acceptance is not applicable to this event/branch/actor.")
PY
fi

if [[ -z "${HOST_EVIDENCE_CANDIDATE_SHA:-}" ]]; then
  HOST_EVIDENCE_CANDIDATE_SHA="$GITHUB_SHA"
fi
echo "evidence_candidate_sha=$HOST_EVIDENCE_CANDIDATE_SHA" >> "$GITHUB_OUTPUT"

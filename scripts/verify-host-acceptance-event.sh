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
    const components = Object.fromEntries(["runner", "agent", "executor", "integration"].map(name => [name, {
      status: "BLOCKED",
      reason: "Privileged target-host component acceptance is intentionally not executed for pull_request events.",
      evidence: { candidate_sha: sha },
    }]));
    writeFileSync("component-go-evidence.json", JSON.stringify({
      schema_version: 1, repository: process.env.GITHUB_REPOSITORY,
      candidate_sha: sha, timestamp: now, components,
    }, null, 2) + "\n");
    console.log("BLOCKED: privileged target-host acceptance is not run for pull_request events.");
  '
elif [[ "$GITHUB_REF" == "refs/heads/main" && "$GITHUB_ACTOR" == "WildaniDanialNafis" ]]; then
  TRUSTED_HOST_BRANCH="main"
  TRUSTED_WORKFLOW="trusted-host-acceptance.yml"
  CANDIDATE_SHA="$GITHUB_SHA"

  git fetch --no-tags origin main
  TRUSTED_HOST_SHA=$(git rev-parse FETCH_HEAD)
  if [[ "$TRUSTED_HOST_SHA" != "$CANDIDATE_SHA" ]]; then
    echo "FAIL: main advanced or no longer points to this exact candidate before trusted dispatch." >&2
    exit 1
  fi

  echo "Dispatching trusted host acceptance for main candidate ${CANDIDATE_SHA}."
  # workflow_dispatch returns HTTP 204 (no run ID in the response). Snapshot
  # existing run IDs first, then identify only the new run created by this dispatch.
  WORKFLOW_RUNS_ENDPOINT="repos/${GITHUB_REPOSITORY}/actions/workflows/${TRUSTED_WORKFLOW}/runs?branch=${TRUSTED_HOST_BRANCH}&event=workflow_dispatch&per_page=100"
  BEFORE_RUN_IDS=$(gh api "$WORKFLOW_RUNS_ENDPOINT" | jq -c '[.workflow_runs[].id]')
  DISPATCH_STARTED_AT=$(date -u +%Y-%m-%dT%H:%M:%SZ)
  DISPATCH_RESPONSE=$(gh api --method POST \
    "repos/${GITHUB_REPOSITORY}/actions/workflows/${TRUSTED_WORKFLOW}/dispatches" \
    -f "ref=main" \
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
    if ! RUN_INFO=$(gh api "repos/${GITHUB_REPOSITORY}/actions/runs/${TRUSTED_HOST_RUN_ID}" 2>&1); then
      if [[ "$RUN_INFO" == *"HTTP 404"* || "$RUN_INFO" == *"Not Found"* ]]; then
        if (( SECONDS >= deadline )); then
          echo "FAIL: trusted host acceptance run remained unavailable after dispatch (run_id=${TRUSTED_HOST_RUN_ID})." >&2
          exit 1
        fi
        sleep 5
        continue
      fi
      echo "FAIL: could not read trusted host acceptance run ${TRUSTED_HOST_RUN_ID}: $RUN_INFO" >&2
      exit 1
    fi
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

  RUN_ACTOR=$(jq -r '.actor.login // empty' <<< "$RUN_INFO")
  if [[ "$(jq -r '.event' <<< "$RUN_INFO")" != "workflow_dispatch" ||
        "$(jq -r '.head_branch' <<< "$RUN_INFO")" != "main" ||
        "$(jq -r '.head_sha' <<< "$RUN_INFO")" != "$CANDIDATE_SHA" ||
        ( "$RUN_ACTOR" != "WildaniDanialNafis" && "$RUN_ACTOR" != "github-actions[bot]" ) ]]; then
    echo "FAIL: trusted host workflow identity or conclusion is invalid (status=$RUN_STATUS, conclusion=${RUN_CONCLUSION:-missing})." >&2
    exit 1
  fi

  RUN_JOBS=$(gh api "repos/${GITHUB_REPOSITORY}/actions/runs/${TRUSTED_HOST_RUN_ID}/jobs?per_page=100")
  HOST_CONCLUSION=$(jq -r '[.jobs[] | select(.name == "Verify trusted target-host acceptance")] | first | .conclusion // empty' <<< "$RUN_JOBS")
  if [[ "$HOST_CONCLUSION" != "success" ]]; then
    # Preserve the exact candidate-bound host report even when HOST acceptance
    # fails. This lets the parent readiness run publish a truthful NO-GO ledger.
    mkdir -p host-attestation
    if ! gh run download "$TRUSTED_HOST_RUN_ID" --repo "$GITHUB_REPOSITORY" \
      --name "linux-host-verification-${CANDIDATE_SHA}" --dir host-attestation; then
      echo "WARNING: trusted host evidence artifact was unavailable; recording explicit BLOCKED evidence." >&2
    fi
    node --input-type=module <<'NODE'
    import { existsSync, readFileSync, writeFileSync, copyFileSync } from "node:fs";
    const sha = process.env.GITHUB_SHA;
    const repository = process.env.GITHUB_REPOSITORY;
    const source = "host-attestation/host-acceptance-evidence.json";
    if (existsSync(source)) {
      const evidence = JSON.parse(readFileSync(source, "utf8"));
      const expected = Array.from({ length: 10 }, (_, index) => `HOST-${String(index + 1).padStart(3, "0")}`);
      const cases = evidence.cases ?? [];
      const seen = new Set();
      if (evidence.schema_version !== 1 || evidence.repository !== repository ||
          evidence.candidate_sha !== sha || cases.length !== 10) {
        throw new Error("Failed host report is not bound to the exact candidate or complete.");
      }
      for (const item of cases) {
        if (!expected.includes(item.test_id) || seen.has(item.test_id) ||
            !["PASS", "FAIL", "BLOCKED", "NOT RUN"].includes(item.status) ||
            item.environment?.candidate_sha !== sha ||
            !item.timestamp || Number.isNaN(Date.parse(item.timestamp)) ||
            (item.status === "PASS" && !item.evidence)) {
          throw new Error("Failed host report contains an invalid or unbound case: " + item.test_id);
        }
        seen.add(item.test_id);
      }
      if (seen.size !== 10) throw new Error("Failed host report is missing required cases.");
      copyFileSync(source, "host-acceptance-evidence.json");
    } else {
      const now = new Date().toISOString();
      const cases = Array.from({ length: 10 }, (_, index) => ({
        test_id: `HOST-${String(index + 1).padStart(3, "0")}`,
        status: "BLOCKED",
        reason: "Trusted host run failed without publishing its case report; no host PASS is inferred.",
        timestamp: now,
        environment: { candidate_sha: sha },
      }));
      writeFileSync("host-acceptance-evidence.json", JSON.stringify({
        schema_version: 1, repository, candidate_sha: sha, timestamp: now, cases,
      }, null, 2) + "\\n");
    }
    for (const file of ["host-008-diagnostic.json", "runner-identity.json", "agent-host-acceptance.junit"]) {
      const path = "host-attestation/" + file;
      if (existsSync(path)) copyFileSync(path, file);
    }
    NODE
    echo "FAIL: trusted target-host job conclusion=${HOST_CONCLUSION:-missing}; candidate-bound failure evidence preserved." >&2
    exit 1
  fi

  mkdir -p host-attestation
  gh run download "$TRUSTED_HOST_RUN_ID" --repo "$GITHUB_REPOSITORY" \
    --name "linux-host-verification-${CANDIDATE_SHA}" --dir host-attestation
  node --input-type=module -e '
    import { readFileSync, copyFileSync } from "node:fs";
    const component = JSON.parse(readFileSync("host-attestation/component-go-evidence.json", "utf8"));
    if (component.repository !== process.env.GITHUB_REPOSITORY ||
        component.candidate_sha !== process.env.GITHUB_SHA || component.schema_version !== 1) {
      throw new Error("Component GO evidence is not bound to this exact main candidate.");
    }
    for (const name of ["runner", "agent", "executor", "integration"]) {
      if (component.components?.[name]?.status !== "PASS" || !component.components[name].evidence) {
        throw new Error("Trusted component acceptance is not PASS: " + name);
      }
    }
    copyFileSync("host-attestation/component-go-evidence.json", "component-go-evidence.json");
    // Preserve every file referenced by the component evidence bundle. The
    // downstream readiness ledger validates these digests from this artifact.
    for (const file of ["runner-identity.json", "agent-host-acceptance.junit"]) {
      copyFileSync("host-attestation/" + file, file);
    }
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
    copyFileSync("host-attestation/component-go-evidence.json", "component-go-evidence.json");
    console.log("PASS: all ten trusted host cases verified for the exact main candidate.");
  '
  HOST_EVIDENCE_CANDIDATE_SHA="$CANDIDATE_SHA"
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
        "reason": "Trusted target-host acceptance runs only from the main branch through the owner-gated dispatch workflow; all other events remain unprivileged and BLOCKED.",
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
components = {
    name: {"status": "BLOCKED", "reason": "Trusted component acceptance is restricted to the owner-gated main workflow.", "evidence": {"candidate_sha": sha}}
    for name in ("runner", "agent", "executor", "integration")
}
with open("component-go-evidence.json", "w", encoding="utf-8") as output:
    json.dump({"schema_version": 1, "repository": os.environ["GITHUB_REPOSITORY"], "candidate_sha": sha, "timestamp": now, "components": components}, output, indent=2, sort_keys=True)
    output.write("\n")
print("BLOCKED: trusted host acceptance is not applicable to this event/branch/actor.")
PY
fi

if [[ -z "${HOST_EVIDENCE_CANDIDATE_SHA:-}" ]]; then
  HOST_EVIDENCE_CANDIDATE_SHA="$GITHUB_SHA"
fi
echo "evidence_candidate_sha=$HOST_EVIDENCE_CANDIDATE_SHA" >> "$GITHUB_OUTPUT"

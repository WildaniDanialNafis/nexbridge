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
  git fetch --no-tags origin "refs/heads/${TRUSTED_HOST_BRANCH}:refs/remotes/origin/${TRUSTED_HOST_BRANCH}"
  TRUSTED_HOST_SHA=$(git rev-parse "refs/remotes/origin/${TRUSTED_HOST_BRANCH}")
  TRUSTED_HOST_TREE=$(git rev-parse "${TRUSTED_HOST_SHA}^{tree}")
  CANDIDATE_TREE=$(git rev-parse "${GITHUB_SHA}^{tree}")
  if [[ "$TRUSTED_HOST_TREE" != "$CANDIDATE_TREE" ]]; then
    echo "FAIL: trusted-host attestation tree does not exactly match the main candidate tree." >&2
    exit 1
  fi

  TRUSTED_RUNS=$(gh api "repos/$GITHUB_REPOSITORY/actions/workflows/production-readiness.yml/runs?branch=$TRUSTED_HOST_BRANCH&event=workflow_dispatch&head_sha=$TRUSTED_HOST_SHA&status=completed&per_page=100")
  TRUSTED_HOST_RUN_ID=$(jq -r --arg sha "$TRUSTED_HOST_SHA" '[.workflow_runs[] | select(.head_sha == $sha and .head_branch == "security/pinned-root-host-bootstrap" and .event == "workflow_dispatch" and .conclusion == "success" and .actor.login == "WildaniDanialNafis")] | sort_by(.run_number) | last | .id // empty' <<< "$TRUSTED_RUNS")
  if [[ -z "$TRUSTED_HOST_RUN_ID" ]]; then
    echo "FAIL: no successful owner-dispatched trusted-host run exists for the exact trusted source SHA." >&2
    exit 1
  fi

  RUN_INFO=$(gh api "repos/$GITHUB_REPOSITORY/actions/runs/$TRUSTED_HOST_RUN_ID")
  if [[ "$(jq -r '.conclusion' <<< "$RUN_INFO")" != "success" || "$(jq -r '.head_sha' <<< "$RUN_INFO")" != "$TRUSTED_HOST_SHA" || "$(jq -r '.head_branch' <<< "$RUN_INFO")" != "$TRUSTED_HOST_BRANCH" || "$(jq -r '.event' <<< "$RUN_INFO")" != "workflow_dispatch" || "$(jq -r '.actor.login' <<< "$RUN_INFO")" != "WildaniDanialNafis" ]]; then
    echo "FAIL: trusted-host workflow run identity, actor, branch, or source SHA is invalid." >&2
    exit 1
  fi

  RUN_JOBS=$(gh api "repos/$GITHUB_REPOSITORY/actions/runs/$TRUSTED_HOST_RUN_ID/jobs?per_page=100")
  HOST_CONCLUSION=$(jq -r '[.jobs[] | select(.name == "Verify trusted target-host acceptance")] | first | .conclusion // empty' <<< "$RUN_JOBS")
  if [[ "$HOST_CONCLUSION" != "success" ]]; then
    echo "FAIL: trusted target-host job conclusion=${HOST_CONCLUSION:-missing}." >&2
    exit 1
  fi

  mkdir -p host-attestation
  gh run download "$TRUSTED_HOST_RUN_ID" --repo "$GITHUB_REPOSITORY" --name linux-host-verification-results --dir host-attestation
  export TRUSTED_HOST_SHA
  node --input-type=module -e '
    import { readFileSync, copyFileSync } from "node:fs";
    const evidence = JSON.parse(readFileSync("host-attestation/host-acceptance-evidence.json", "utf8"));
    if (evidence.repository !== process.env.GITHUB_REPOSITORY || evidence.candidate_sha !== process.env.TRUSTED_HOST_SHA) {
      throw new Error("Host evidence is not bound to this repository and exact trusted source SHA.");
    }
    const expected = Array.from({ length: 10 }, (_, index) => `HOST-${String(index + 1).padStart(3, "0")}`);
    const seen = new Set();
    for (const item of evidence.cases ?? []) {
      if (!expected.includes(item.test_id) || seen.has(item.test_id)) throw new Error("Unknown or duplicate host case.");
      seen.add(item.test_id);
      if (item.status !== "PASS" || !item.evidence || !item.timestamp || Number.isNaN(Date.parse(item.timestamp)) || !item.environment) {
        throw new Error(`Host case is not a fully evidenced PASS: ${item.test_id}`);
      }
    }
    if (seen.size !== 10) throw new Error("Expected all ten trusted HOST cases.");
    copyFileSync("host-attestation/host-acceptance-evidence.json", "host-acceptance-evidence.json");
    console.log("PASS: all ten trusted host cases verified against the exact main candidate tree.");
  '
  HOST_EVIDENCE_CANDIDATE_SHA="$TRUSTED_HOST_SHA"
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

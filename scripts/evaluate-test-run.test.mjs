import test from "node:test";
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { mkdtemp, mkdir, readFile, rm, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { spawnSync } from "node:child_process";

const sha = "a".repeat(64);
const digest = value => createHash("sha256").update(value).digest("hex");

async function fixture(t) {
  const root = await mkdtemp(path.join(os.tmpdir(), "nexbridge-test-run-"));
  t.after(() => rm(root, { recursive: true, force: true }));
  const evidence = path.join(root, "evidence");
  await mkdir(evidence);
  const report = "<testsuite><testcase name=\"AUTH-001 approval\"/></testsuite>";
  const provenance = JSON.stringify({
    repository: "WildaniDanialNafis/nexbridge",
    candidate_sha: sha,
    scope_id: "approval-contract",
    workflow_run_id: 1234,
    run_attempt: 1,
    environment_id: "ubuntu-24.04-node24-python3",
  });
  await writeFile(path.join(evidence, "report.xml"), report);
  await writeFile(path.join(evidence, "provenance.json"), provenance);
  const bundle = {
    schema_version: 1,
    decision_type: "TEST-RUN",
    repository: "WildaniDanialNafis/nexbridge",
    candidate_sha: sha,
    scope_id: "approval-contract",
    environment: { id: "ubuntu-24.04-node24-python3" },
    workflow: { run_id: 1234, attempt: 1 },
    evidence_root: "evidence",
    provenance: { path: "provenance.json", sha256: digest(provenance) },
    required_test_ids: ["AUTH-001"],
    results: [{
      test_id: "AUTH-001",
      status: "PASS",
      selector: "agent/tests/test_approval_protocol.py::ApprovalProtocolTest::test_grant_binds_argv",
      job: "python-agent",
      assertions: [{ assertion_id: "grant-binds-argv", status: "PASS" }],
      report: { path: "report.xml", sha256: digest(report) },
    }],
  };
  const bundlePath = path.join(root, "decision.json");
  await writeFile(bundlePath, JSON.stringify(bundle));
  return { root, evidence, bundle, bundlePath };
}

function run(bundlePath) {
  return spawnSync(process.execPath, ["scripts/evaluate-test-run.mjs", bundlePath], { encoding: "utf8" });
}

test("TEST-RUN GO requires exact inventory, passing assertions and SHA-bound evidence", async t => {
  const paths = await fixture(t);
  const result = run(paths.bundlePath);
  assert.equal(result.status, 0, result.stderr);
  const decision = JSON.parse(result.stdout);
  assert.equal(decision.decision, "GO");
  assert.equal(decision.candidate_sha, sha);
  assert.deepEqual(decision.counts, { required: 1, PASS: 1, FAIL: 0, BLOCKED: 0, NOT_RUN: 0, INVALID: 0 });
});

test("missing required Test ID produces INVALID / NO-GO", async t => {
  const paths = await fixture(t);
  paths.bundle.results = [];
  await writeFile(paths.bundlePath, JSON.stringify(paths.bundle));
  const result = run(paths.bundlePath);
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /inventory mismatch/);
});

test("skipped or blocked assertions cannot produce GO", async t => {
  const paths = await fixture(t);
  paths.bundle.results[0].assertions[0].status = "NOT RUN";
  await writeFile(paths.bundlePath, JSON.stringify(paths.bundle));
  const result = run(paths.bundlePath);
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /NO-GO/);
});

test("stale candidate provenance is rejected", async t => {
  const paths = await fixture(t);
  const provenance = JSON.stringify({
    repository: "WildaniDanialNafis/nexbridge",
    candidate_sha: "b".repeat(64),
    scope_id: "approval-contract",
    workflow_run_id: 1234,
    run_attempt: 1,
    environment_id: "ubuntu-24.04-node24-python3",
  });
  await writeFile(path.join(paths.evidence, "provenance.json"), provenance);
  paths.bundle.provenance.sha256 = digest(provenance);
  await writeFile(paths.bundlePath, JSON.stringify(paths.bundle));
  const result = run(paths.bundlePath);
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /Provenance identity/);
});

test("tampered report digest is rejected", async t => {
  const paths = await fixture(t);
  paths.bundle.results[0].report.sha256 = "0".repeat(64);
  await writeFile(paths.bundlePath, JSON.stringify(paths.bundle));
  const result = run(paths.bundlePath);
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /digest mismatch/);
});

test("duplicate results and unsafe evidence paths are rejected", async t => {
  const paths = await fixture(t);
  paths.bundle.results.push({ ...paths.bundle.results[0] });
  await writeFile(paths.bundlePath, JSON.stringify(paths.bundle));
  const duplicate = run(paths.bundlePath);
  assert.notEqual(duplicate.status, 0);
  assert.match(duplicate.stderr, /Duplicate Test ID results/);

  paths.bundle.results[0].report.path = "../outside.xml";
  await writeFile(paths.bundlePath, JSON.stringify(paths.bundle));
  const traversal = run(paths.bundlePath);
  assert.notEqual(traversal.status, 0);
  assert.match(traversal.stderr, /unsafe/);
});

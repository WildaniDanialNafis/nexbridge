import test from "node:test";
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { mkdtemp, mkdir, rm, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { spawnSync } from "node:child_process";

const sha = "a".repeat(64);
const digest = value => createHash("sha256").update(value).digest("hex");
const selector = "agent/tests/test_approval_protocol.py::ApprovalProtocolTest::test_grant_binds_argv";

async function fixture(t) {
  const root = await mkdtemp(path.join(os.tmpdir(), "nexbridge-test-run-"));
  t.after(() => rm(root, { recursive: true, force: true }));
  const evidence = path.join(root, "evidence");
  await mkdir(evidence);
  const report = "<testsuite><testcase classname=\"ApprovalProtocolTest\" name=\"AUTH-001 approval\"><properties><property name=\"test_id\" value=\"AUTH-001\"/></properties></testcase></testsuite>";
  const provenance = JSON.stringify({
    repository: "WildaniDanialNafis/nexbridge", candidate_sha: sha,
    scope_id: "approval-contract", workflow_run_id: 1234, run_attempt: 1,
    environment_id: "ubuntu-24.04-node24-python3",
  });
  const mappings = [{
    mapping_id: "AUTH-001-python-approval", kind: "automated",
    test_path: "agent/tests/test_approval_protocol.py", test_selector: selector,
    assertion_id: "grant-binds-argv", report_identity: "ApprovalProtocolTest AUTH-001 approval",
    command: "pytest agent/tests/test_approval_protocol.py::ApprovalProtocolTest::test_grant_binds_argv",
    report_path: "report.xml",
    layer: "L2", environment: "ubuntu-24.04-node24-python3",
    ci_job: "python-agent", evidence_format: "junit",
  }];
  const registry = JSON.stringify({
    schema_version: 1, registry_version: "test-fixture-v1",
    tests: [{ test_id: "AUTH-001", required_for_test_go: true, lifecycle: "implemented", mappings }],
    scopes: [{ scope_id: "approval-contract", description: "Approval protocol contract test scope.", required_for_production_go: false, required_test_ids: ["AUTH-001"] }],
  });
  const collection = JSON.stringify({
    schema_version: 1, repository: "WildaniDanialNafis/nexbridge", candidate_sha: sha,
    workflow_run_id: 1234, run_attempt: 1, environment_id: "ubuntu-24.04-node24-python3",
    job: "python-agent",
    collected_tests: [{
      test_id: "AUTH-001", mapping_id: "AUTH-001-python-approval",
      test_path: "agent/tests/test_approval_protocol.py", selector,
      command: "pytest agent/tests/test_approval_protocol.py::ApprovalProtocolTest::test_grant_binds_argv",
    }],
  });
  await writeFile(path.join(evidence, "collection.json"), collection);
  await writeFile(path.join(evidence, "report.xml"), report);
  await writeFile(path.join(evidence, "provenance.json"), provenance);
  await writeFile(path.join(evidence, "registry.json"), registry);
  const bundle = {
    schema_version: 1, decision_type: "TEST-RUN",
    repository: "WildaniDanialNafis/nexbridge", candidate_sha: sha,
    scope_id: "approval-contract", environment: { id: "ubuntu-24.04-node24-python3" },
    workflow: { run_id: 1234, attempt: 1 }, evidence_root: "evidence",
    provenance: { path: "provenance.json", sha256: digest(provenance) },
    registry: { path: "registry.json", sha256: digest(registry), version: "test-fixture-v1" },
    job_results: [{ job: "python-agent", status: "success" }],
    collections: [{ job: "python-agent", path: "collection.json", sha256: digest(collection) }],
    required_test_ids: ["AUTH-001"],
    results: [{
      test_id: "AUTH-001",
      mappings: [{
        mapping_id: "AUTH-001-python-approval", status: "PASS",
        test_path: "agent/tests/test_approval_protocol.py", selector,
        layer: "L2", job: "python-agent",
        command: "pytest agent/tests/test_approval_protocol.py::ApprovalProtocolTest::test_grant_binds_argv",
        assertions: [{ assertion_id: "grant-binds-argv", status: "PASS" }],
        report: { path: "report.xml", sha256: digest(report) },
      }],
    }],
  };
  const bundlePath = path.join(root, "decision.json");
  await writeFile(bundlePath, JSON.stringify(bundle));
  return { root, evidence, bundle, bundlePath, report };
}


async function hostFixture(t) {
  const paths = await fixture(t);
  const registry = JSON.parse(await (await import("node:fs/promises")).readFile(path.join(paths.evidence, "registry.json"), "utf8"));
  const mapping = registry.tests[0].mappings[0];
  for (const key of ["test_path", "test_selector", "assertion_id", "command", "report_path", "report_identity"]) delete mapping[key];
  Object.assign(mapping, {
    kind: "host_procedure", requires_target_host: true,
    procedure: "verify-isolated-executor-boundary",
    ci_job: "linux-host-contract", evidence_format: "host-attestation",
  });
  const serializedRegistry = JSON.stringify(registry);
  await writeFile(path.join(paths.evidence, "registry.json"), serializedRegistry);
  paths.bundle.registry.sha256 = digest(serializedRegistry);
  paths.bundle.job_results = [];
  paths.bundle.collections = [];
  const proof = "Target-host fixture output: isolation boundary verified.\\n";
  await writeFile(path.join(paths.evidence, "host-proof.txt"), proof);
  const attestation = JSON.stringify({
    schema_version: 1, repository: "WildaniDanialNafis/nexbridge", candidate_sha: sha,
    scope_id: "approval-contract", workflow_run_id: 1234, run_attempt: 1,
    environment_id: "ubuntu-24.04-node24-python3",
    test_id: "AUTH-001", mapping_id: "AUTH-001-python-approval",
    procedure: "verify-isolated-executor-boundary", status: "PASS",
    target_host: { hostname: "ubuntu-host-fixture", os: "Ubuntu 24.04", architecture: "x86_64" },
    started_at: "2026-12-20T00:00:00.000Z", completed_at: "2026-12-20T00:01:00.000Z",
    evidence: [{ path: "host-proof.txt", sha256: digest(proof) }],
  });
  await writeFile(path.join(paths.evidence, "host-attestation.json"), attestation);
  paths.bundle.results[0].mappings = [{
    mapping_id: "AUTH-001-python-approval",
    procedure: "verify-isolated-executor-boundary",
    layer: "L2", job: "linux-host-contract",
    attestation: { path: "host-attestation.json", sha256: digest(attestation) },
  }];
  await writeFile(paths.bundlePath, JSON.stringify(paths.bundle));
  return { ...paths, attestation };
}

function run(bundlePath) {
  return spawnSync(process.execPath, ["scripts/evaluate-test-run.mjs", bundlePath], { encoding: "utf8" });
}


test("TEST-RUN GO accepts only exact-SHA target-host procedure attestations with verified evidence", async t => {
  const paths = await hostFixture(t);
  const result = run(paths.bundlePath);
  assert.equal(result.status, 0, result.stderr);
  const decision = JSON.parse(result.stdout);
  assert.equal(decision.decision, "GO");
  assert.equal(decision.results[0].status, "PASS");
  assert.equal(decision.evidence[0].host_evidence.length, 1);
});

test("stale target-host attestation cannot produce GO", async t => {
  const paths = await hostFixture(t);
  const attestation = JSON.parse(paths.attestation);
  attestation.candidate_sha = "b".repeat(64);
  const serialized = JSON.stringify(attestation);
  await writeFile(path.join(paths.evidence, "host-attestation.json"), serialized);
  paths.bundle.results[0].mappings[0].attestation.sha256 = digest(serialized);
  await writeFile(paths.bundlePath, JSON.stringify(paths.bundle));
  const result = run(paths.bundlePath);
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /host attestation identity/);
});

test("TEST-RUN GO requires every canonical mapping, assertion, testcase and SHA-bound evidence", async t => {
  const paths = await fixture(t);
  const result = run(paths.bundlePath);
  assert.equal(result.status, 0, result.stderr);
  const decision = JSON.parse(result.stdout);
  assert.equal(decision.decision, "GO");
  assert.equal(decision.candidate_sha, sha);
  assert.deepEqual(decision.counts, { PASS: 1, FAIL: 0, BLOCKED: 0, "NOT RUN": 0, INVALID: 0, required: 1 });
});


test("a decision bundle cannot shrink or invent its canonical scope inventory", async t => {
  const paths = await fixture(t);
  paths.bundle.required_test_ids = ["AUTH-002"];
  await writeFile(paths.bundlePath, JSON.stringify(paths.bundle));
  const result = run(paths.bundlePath);
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /Scope inventory mismatch/);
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
  paths.bundle.results[0].mappings[0].assertions[0].status = "NOT RUN";
  await writeFile(paths.bundlePath, JSON.stringify(paths.bundle));
  const result = run(paths.bundlePath);
  assert.notEqual(result.status, 0);
  const decision = JSON.parse(result.stdout);
  assert.equal(decision.decision, "NO-GO");
  assert.equal(decision.results[0].status, "NOT RUN");
});

test("stale candidate provenance is rejected", async t => {
  const paths = await fixture(t);
  const provenance = JSON.stringify({
    repository: "WildaniDanialNafis/nexbridge", candidate_sha: "b".repeat(64),
    scope_id: "approval-contract", workflow_run_id: 1234, run_attempt: 1,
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
  paths.bundle.results[0].mappings[0].report.sha256 = "0".repeat(64);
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

  paths.bundle.results = [paths.bundle.results[0]];
  const registry = JSON.parse(await (await import("node:fs/promises")).readFile(path.join(paths.evidence, "registry.json"), "utf8"));
  registry.tests[0].mappings[0].report_path = "../outside.xml";
  const serializedRegistry = JSON.stringify(registry);
  await writeFile(path.join(paths.evidence, "registry.json"), serializedRegistry);
  paths.bundle.registry.sha256 = digest(serializedRegistry);
  paths.bundle.results[0].mappings[0].report.path = "../outside.xml";
  await writeFile(paths.bundlePath, JSON.stringify(paths.bundle));
  const traversal = run(paths.bundlePath);
  assert.notEqual(traversal.status, 0);
  assert.match(traversal.stderr, /unsafe/);
});

test("a passing assertion cannot be attached to a different registry selector", async t => {
  const paths = await fixture(t);
  paths.bundle.results[0].mappings[0].selector = "agent/tests/test_approval_protocol.py::ApprovalProtocolTest::test_other";
  await writeFile(paths.bundlePath, JSON.stringify(paths.bundle));
  const result = run(paths.bundlePath);
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /differs from its canonical registry mapping/);
});

test("a report without the mapped testcase cannot produce GO", async t => {
  const paths = await fixture(t);
  const report = "<testsuite><testcase classname=\"ApprovalProtocolTest\" name=\"unrelated test\"/></testsuite>";
  await writeFile(path.join(paths.evidence, "report.xml"), report);
  paths.bundle.results[0].mappings[0].report.sha256 = digest(report);
  await writeFile(paths.bundlePath, JSON.stringify(paths.bundle));
  const result = run(paths.bundlePath);
  assert.notEqual(result.status, 0);
  const decision = JSON.parse(result.stdout);
  assert.equal(decision.decision, "NO-GO");
  assert.equal(decision.results[0].status, "NOT RUN");
});



test("a selector absent from the SHA-bound collection manifest is NOT RUN", async t => {
  const paths = await fixture(t);
  const collection = JSON.parse(await (await import("node:fs/promises")).readFile(path.join(paths.evidence, "collection.json"), "utf8"));
  collection.collected_tests = [];
  const serialized = JSON.stringify(collection);
  await writeFile(path.join(paths.evidence, "collection.json"), serialized);
  paths.bundle.collections[0].sha256 = digest(serialized);
  await writeFile(paths.bundlePath, JSON.stringify(paths.bundle));
  const result = run(paths.bundlePath);
  assert.notEqual(result.status, 0);
  const decision = JSON.parse(result.stdout);
  assert.equal(decision.decision, "NO-GO");
  assert.equal(decision.results[0].status, "NOT RUN");
});

test("a cancelled owning CI job is NOT RUN rather than FAIL", async t => {
  const paths = await fixture(t);
  paths.bundle.job_results[0].status = "cancelled";
  await writeFile(paths.bundlePath, JSON.stringify(paths.bundle));
  const result = run(paths.bundlePath);
  assert.notEqual(result.status, 0);
  const decision = JSON.parse(result.stdout);
  assert.equal(decision.results[0].status, "NOT RUN");
});

test("a failing owning CI job cannot be overridden by a passing testcase", async t => {
  const paths = await fixture(t);
  paths.bundle.job_results[0].status = "failure";
  await writeFile(paths.bundlePath, JSON.stringify(paths.bundle));
  const result = run(paths.bundlePath);
  assert.notEqual(result.status, 0);
  const decision = JSON.parse(result.stdout);
  assert.equal(decision.decision, "NO-GO");
  assert.equal(decision.results[0].status, "FAIL");
});

test("a missing required JUnit report is NOT RUN, never PASS", async t => {
  const paths = await fixture(t);
  await rm(path.join(paths.evidence, "report.xml"));
  await writeFile(paths.bundlePath, JSON.stringify(paths.bundle));
  const result = run(paths.bundlePath);
  assert.notEqual(result.status, 0);
  const decision = JSON.parse(result.stdout);
  assert.equal(decision.decision, "NO-GO");
  assert.equal(decision.results[0].status, "NOT RUN");
});

test("a registry entry without implemented mapping cannot produce GO", async t => {
  const paths = await fixture(t);
  const registry = JSON.stringify({
    schema_version: 1, registry_version: "test-fixture-v1",
    tests: [{ test_id: "AUTH-001", required_for_test_go: true, lifecycle: "not_implemented", mappings: [] }],
    scopes: [{ scope_id: "approval-contract", description: "Approval protocol contract test scope.", required_for_production_go: false, required_test_ids: ["AUTH-001"] }],
  });
  await writeFile(path.join(paths.evidence, "registry.json"), registry);
  paths.bundle.registry.sha256 = digest(registry);
  paths.bundle.job_results = [];
  paths.bundle.collections = [];
  await writeFile(paths.bundlePath, JSON.stringify(paths.bundle));
  const result = run(paths.bundlePath);
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /not marked implemented/);
});

test("every mapping for a Test ID must execute and pass", async t => {
  const paths = await fixture(t);
  const registry = JSON.parse(await (await import("node:fs/promises")).readFile(path.join(paths.evidence, "registry.json"), "utf8"));
  registry.tests[0].mappings.push({
    ...registry.tests[0].mappings[0],
    mapping_id: "AUTH-001-second-check",
    assertion_id: "grant-binds-argv-second",
    test_selector: "agent/tests/test_approval_protocol.py::ApprovalProtocolTest::test_grant_binds_argv_again",
  });
  await writeFile(path.join(paths.evidence, "registry.json"), JSON.stringify(registry));
  paths.bundle.registry.sha256 = digest(JSON.stringify(registry));
  await writeFile(paths.bundlePath, JSON.stringify(paths.bundle));
  const result = run(paths.bundlePath);
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /exact canonical mapping inventory/);
});

test("a JUnit testcase with only a substring identity match cannot produce GO", async t => {
  const paths = await fixture(t);
  const report = '<testsuite><testcase classname="ApprovalProtocolTest" name="AUTH-001 approval forged suffix"/></testsuite>';
  await writeFile(path.join(paths.evidence, "report.xml"), report);
  paths.bundle.results[0].mappings[0].report.sha256 = digest(report);
  await writeFile(paths.bundlePath, JSON.stringify(paths.bundle));
  const result = run(paths.bundlePath);
  assert.notEqual(result.status, 0);
  const decision = JSON.parse(result.stdout);
  assert.equal(decision.decision, "NO-GO");
  assert.equal(decision.results[0].status, "NOT RUN");
});

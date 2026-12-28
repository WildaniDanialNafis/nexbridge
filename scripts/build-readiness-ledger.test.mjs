import test from "node:test";
import assert from "node:assert/strict";
import { mkdtemp, mkdir, readFile, rm, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { spawnSync } from "node:child_process";

const sha = "a".repeat(64);
const matrix = [
  "| Test ID | Priority | Requirement / expected result | Existing coverage / target |",
  "|---|---|---|---|",
  "| E2E-001 | Critical | Browser round trip | browser suite |",
  "| BASE-008 | Critical | Full QA | application QA |",
  "| AUTH-001 | High | Grant rejection | Python suite |",
  "| HOST-001 | Critical | Host identity | target Ubuntu |",
].join("\n");

async function fixture(t, xml = "", mapped = {}) {
  const root = await mkdtemp(path.join(os.tmpdir(), "nexbridge-ledger-"));
  t.after(() => rm(root, { recursive: true, force: true }));
  const matrixPath = path.join(root, "matrix.md");
  const registryPath = path.join(root, "registry.json");
  const reports = path.join(root, "reports");
  await mkdir(reports);
  await writeFile(matrixPath, matrix);
  if (xml) await writeFile(path.join(reports, "junit.xml"), xml);
  const rows = [
    ["E2E-001", "Critical", "Browser round trip"],
    ["BASE-008", "Critical", "Full QA"],
    ["AUTH-001", "High", "Grant rejection"],
    ["HOST-001", "Critical", "Host identity"],
  ];
  const tests = rows.map(([test_id, priority, requirement]) => ({
    test_id, priority, requirement,
    lifecycle: mapped[test_id] ? "implemented" : "not_implemented",
    ...(mapped[test_id] ? {} : { lifecycle_reason: "No verified executable mapping is declared in this fixture." }),
    mappings: mapped[test_id] ? [{
      mapping_id: test_id + "-mapping",
      kind: "automated",
      test_path: "tests/fixture.test.mjs",
      test_selector: "tests/fixture.test.mjs::" + test_id,
      assertion_id: test_id + "-assertion",
      command: "node --test tests/fixture.test.mjs",
      layer: "L2",
      environment: "ubuntu-24.04",
      ci_job: mapped[test_id].ci_job ?? "dashboard-browser",
      evidence_format: "junit",
      report_path: "junit.xml",
      report_identity: mapped[test_id].identity,
    }] : [],
  }));
  await writeFile(registryPath, JSON.stringify({ schema_version: 1, registry_version: "fixture-v1", tests }));
  return { root, matrixPath, registryPath, reports, output: path.join(root, "ledger.json") };
}

function run(paths, extra = [], jobResults = {
  "application-qa": { result: "success", outputs: { qa_result: "success", lint_result: "success", audit_result: "success" } },
  "dashboard-browser": { result: "success", outputs: {} },
  "python-agent": { result: "success", outputs: { pytest_result: "success", compile_result: "success" } },
}, hostEvidenceCandidateSha = sha, runAttempt = "1") {
  return spawnSync(process.execPath, [
    "scripts/build-readiness-ledger.mjs",
    "--matrix", paths.matrixPath,
    "--registry", paths.registryPath,
    "--reports", paths.reports,
    "--output", paths.output,
    "--sha", sha,
    ...extra,
  ], { encoding: "utf8", env: { ...process.env, GITHUB_SHA: sha, HOST_EVIDENCE_CANDIDATE_SHA: hostEvidenceCandidateSha, READINESS_JOB_RESULTS: JSON.stringify(jobResults),
    GITHUB_REPOSITORY: "WildaniDanialNafis/nexbridge",
    GITHUB_WORKFLOW: "NexBridge Production Readiness",
    GITHUB_WORKFLOW_SHA: sha,
    GITHUB_RUN_ID: "50595808944",
    GITHUB_RUN_ATTEMPT: runAttempt,
    GITHUB_JOB: "ledger-test",
    RUNNER_ENVIRONMENT: "github-hosted",
    RUNNER_OS: "Linux",
    RUNNER_ARCH: "X64",
  } });
}

test("only explicitly tagged passing JUnit cases produce PASS", async t => {
  const paths = await fixture(t, '<testsuite><testcase classname="browser" name="E2E-001 browser round trip"/></testsuite>', { "E2E-001": { identity: "browser E2E-001 browser round trip" } });
  const result = run(paths);
  assert.equal(result.status, 0, result.stderr);
  const ledger = JSON.parse(await readFile(paths.output, "utf8"));
  assert.equal(ledger.candidate_sha, sha);
  assert.equal(ledger.entries.find(item => item.test_id === "E2E-001").status, "PASS");
  assert.equal(ledger.entries.find(item => item.test_id === "AUTH-001").status, "NOT RUN");
  assert.equal(ledger.entries.find(item => item.test_id === "BASE-008").status, "NOT RUN");
  assert.equal(ledger.entries.find(item => item.test_id === "HOST-001").status, "BLOCKED");
  assert.equal(ledger.decision, "NO-GO");
});



test("explicit FAIL or outstanding coverage declarations cannot be overridden by JUnit files", async t => {
  const paths = await fixture(t, '<testsuite><testcase classname="browser" name="E2E-001 browser round trip"/></testsuite>', {
    "E2E-001": { identity: "browser E2E-001 browser round trip", ci_job: "dashboard-browser" },
  });
  const originalMatrix = await readFile(paths.matrixPath, "utf8");
  await writeFile(paths.matrixPath, originalMatrix.replace(
    "| E2E-001 | Critical | Browser round trip | browser suite |",
    "| E2E-001 | Critical | Browser round trip | browser suite; currently FAILS against the active runtime |",
  ));
  const failed = run(paths);
  assert.equal(failed.status, 0, failed.stderr);
  let ledger = JSON.parse(await readFile(paths.output, "utf8"));
  assert.equal(ledger.entries.find(item => item.test_id === "E2E-001").status, "FAIL");

  await writeFile(paths.matrixPath, originalMatrix.replace(
    "| E2E-001 | Critical | Browser round trip | browser suite |",
    "| E2E-001 | Critical | Browser round trip | browser suite; full integration matrix still required |",
  ));
  const pending = run(paths);
  assert.equal(pending.status, 0, pending.stderr);
  ledger = JSON.parse(await readFile(paths.output, "utf8"));
  assert.equal(ledger.entries.find(item => item.test_id === "E2E-001").status, "NOT RUN");
  assert.equal(ledger.decision, "NO-GO");
});

test("a passing JUnit testcase cannot override a failed owning CI job", async t => {
  const paths = await fixture(t, '<testsuite><testcase classname="browser" name="E2E-001 browser round trip"/></testsuite>', {
    "E2E-001": { identity: "browser E2E-001 browser round trip", ci_job: "dashboard-browser" },
  });
  const result = run(paths, [], {
    "dashboard-browser": { result: "failure", outputs: {} },
    "python-agent": { result: "success", outputs: {} },
  });
  assert.equal(result.status, 0, result.stderr);
  const ledger = JSON.parse(await readFile(paths.output, "utf8"));
  const entry = ledger.entries.find(item => item.test_id === "E2E-001");
  assert.equal(entry.status, "FAIL");
  assert.match(entry.reason, /CI job owning.*did not succeed/);
  assert.equal(ledger.decision, "NO-GO");
});

test("a skipped or cancelled owning CI job cannot produce PASS", async t => {
  const paths = await fixture(t, '<testsuite><testcase classname="browser" name="E2E-001 browser round trip"/></testsuite>', {
    "E2E-001": { identity: "browser E2E-001 browser round trip", ci_job: "dashboard-browser" },
  });
  const result = run(paths, [], {
    "dashboard-browser": { result: "skipped", outputs: {} },
    "python-agent": { result: "success", outputs: {} },
  });
  assert.equal(result.status, 0, result.stderr);
  const ledger = JSON.parse(await readFile(paths.output, "utf8"));
  assert.equal(ledger.entries.find(item => item.test_id === "E2E-001").status, "NOT RUN");
  assert.equal(ledger.decision, "NO-GO");
});

test("missing owning CI job conclusion blocks a mapped JUnit testcase", async t => {
  const paths = await fixture(t, '<testsuite><testcase classname="browser" name="E2E-001 browser round trip"/></testsuite>', {
    "E2E-001": { identity: "browser E2E-001 browser round trip", ci_job: "dashboard-browser" },
  });
  const result = run(paths, [], {
    "python-agent": { result: "success", outputs: {} },
  });
  assert.equal(result.status, 0, result.stderr);
  const ledger = JSON.parse(await readFile(paths.output, "utf8"));
  assert.equal(ledger.entries.find(item => item.test_id === "E2E-001").status, "BLOCKED");
  assert.equal(ledger.decision, "NO-GO");
});

test("CI job failures remain visible separately from unmapped Test ID evidence", async t => {
  const paths = await fixture(t);
  const result = run(paths, [], {
    "python-agent": { result: "failure", outputs: { pytest_result: "failure", compile_result: "success" } },
    "dashboard-browser": { result: "failure", outputs: {} },
    "worker-runtime": { result: "success", outputs: {} },
  });
  assert.equal(result.status, 0, result.stderr);
  const ledger = JSON.parse(await readFile(paths.output, "utf8"));
  assert.deepEqual(ledger.ci_job_summary.counts, {
    success: 1, failure: 2, cancelled: 0, skipped: 0,
  });
  assert.equal(ledger.ci_job_summary.jobs["python-agent"].conclusion, "failure");
  assert.equal(ledger.entries.find(item => item.test_id === "AUTH-001").status, "NOT RUN");
  assert.equal(ledger.counts.FAIL, 0);
  assert.equal(ledger.decision, "NO-GO");
});

test("a JUnit Test ID label without a canonical mapping cannot produce PASS", async t => {
  const paths = await fixture(t, '<testsuite><testcase classname="browser" name="E2E-001 forged label"/></testsuite>');
  const result = run(paths);
  assert.equal(result.status, 0, result.stderr);
  const ledger = JSON.parse(await readFile(paths.output, "utf8"));
  assert.equal(ledger.entries.find(item => item.test_id === "E2E-001").status, "NOT RUN");
  assert.equal(ledger.execution_summary.mapped_testcase_count, 0);
  assert.equal(ledger.unmapped_testcases[0].status, "EXECUTED_UNMAPPED");
});

test("one JUnit testcase cannot satisfy two canonical mappings", async t => {
  const paths = await fixture(t, '<testsuite><testcase classname="browser" name="E2E-001 browser round trip"/></testsuite>', {
    "E2E-001": { identity: "browser E2E-001 browser round trip" },
  });
  const registry = JSON.parse(await readFile(paths.registryPath, "utf8"));
  registry.tests.find(item => item.test_id === "E2E-001").mappings.push({
    ...registry.tests.find(item => item.test_id === "E2E-001").mappings[0],
    mapping_id: "E2E-001-second-mapping",
    test_selector: "tests/fixture.test.mjs::E2E-001-second",
    assertion_id: "E2E-001-second-assertion",
  });
  await writeFile(paths.registryPath, JSON.stringify(registry));
  const result = run(paths);
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /cannot satisfy multiple canonical registry mappings/);
});

test("a matching Test ID with a non-canonical JUnit identity cannot produce PASS", async t => {
  const paths = await fixture(t, '<testsuite><testcase classname="browser" name="E2E-001 forged identity"/></testsuite>', {
    "E2E-001": { identity: "browser E2E-001 expected identity" },
  });
  const result = run(paths);
  assert.equal(result.status, 0, result.stderr);
  const ledger = JSON.parse(await readFile(paths.output, "utf8"));
  assert.equal(ledger.entries.find(item => item.test_id === "E2E-001").status, "NOT RUN");
  assert.equal(ledger.execution_summary.mapped_testcase_count, 0);
});

test("successful CI job outputs and report-file presence never substitute for Test ID assertions", async t => {
  const paths = await fixture(t);
  const result = run(paths);
  assert.equal(result.status, 0, result.stderr);
  const ledger = JSON.parse(await readFile(paths.output, "utf8"));
  for (const id of ["BASE-008", "AUTH-001", "E2E-001"]) {
    assert.equal(ledger.entries.find(item => item.test_id === id).status, "NOT RUN");
  }
  assert.equal(ledger.decision, "NO-GO");
});

test("a tagged JUnit failure is never counted as PASS", async t => {
  const paths = await fixture(t, '<testsuite><testcase classname="approval" name="AUTH-001 grant"><failure message="denied"/></testcase></testsuite>', { "AUTH-001": { identity: "approval AUTH-001 grant" } });
  const result = run(paths);
  assert.equal(result.status, 0, result.stderr);
  const ledger = JSON.parse(await readFile(paths.output, "utf8"));
  assert.equal(ledger.entries.find(item => item.test_id === "AUTH-001").status, "FAIL");
  assert.equal(ledger.decision, "NO-GO");
});

test("skipped tagged tests remain NOT RUN", async t => {
  const paths = await fixture(t, '<testsuite><testcase classname="approval" name="AUTH-001 grant"><skipped/></testcase></testsuite>', { "AUTH-001": { identity: "approval AUTH-001 grant" } });
  const result = run(paths);
  assert.equal(result.status, 0, result.stderr);
  const ledger = JSON.parse(await readFile(paths.output, "utf8"));
  assert.equal(ledger.entries.find(item => item.test_id === "AUTH-001").status, "NOT RUN");
});

test("PR integration ledger accepts host evidence only for its explicitly verified head SHA", async t => {
  const paths = await fixture(t);
  const hostHeadSha = "b".repeat(64);
  const hostPath = path.join(paths.root, "host.json");
  await writeFile(hostPath, JSON.stringify({
    candidate_sha: hostHeadSha,
    cases: [{
      test_id: "HOST-001",
      status: "PASS",
      evidence: "host-acceptance-report.json",
      timestamp: "2026-12-21T06:19:13Z",
      environment: { runner: "self-hosted-linux-x64", candidate_sha: hostHeadSha },
    }],
  }));
  const result = run(paths, ["--host-evidence", hostPath], undefined, hostHeadSha);
  assert.equal(result.status, 0, result.stderr);
  const ledger = JSON.parse(await readFile(paths.output, "utf8"));
  assert.equal(ledger.candidate_sha, sha);
  assert.equal(ledger.host_evidence_candidate_sha, hostHeadSha);
  assert.equal(ledger.entries.find(item => item.test_id === "HOST-001").status, "PASS");
  assert.equal(ledger.decision, "NO-GO");
});

test("stale host evidence is rejected instead of being reused", async t => {
  const paths = await fixture(t);
  const hostPath = path.join(paths.root, "host.json");
  await writeFile(hostPath, JSON.stringify({
    candidate_sha: "b".repeat(64),
    cases: [{ test_id: "HOST-001", status: "PASS", evidence: "host-report", timestamp: "2026-12-20T00:00:00Z", environment: "Ubuntu" }],
  }));
  const result = run(paths, ["--host-evidence", hostPath]);
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /does not match the explicitly expected host source SHA/);
});

test("host PASS requires evidence, valid timestamp and environment", async t => {
  const paths = await fixture(t);
  const hostPath = path.join(paths.root, "host.json");
  await writeFile(hostPath, JSON.stringify({
    candidate_sha: sha,
    cases: [{ test_id: "HOST-001", status: "PASS", evidence: "report.json", timestamp: "not-a-date", environment: "Ubuntu" }],
  }));
  const result = run(paths, ["--host-evidence", hostPath]);
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /timestamp is invalid/);
});

test("unknown Test IDs in JUnit reports are rejected", async t => {
  const paths = await fixture(t, '<testsuite><testcase classname="bad" name="UNKNOWN-001 unregistered"/></testsuite>');
  const result = run(paths);
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /absent from the canonical matrix/);
});


test("JUnit parser handles XML entities and ignores markup inside CDATA", async t => {
  const paths = await fixture(t, '<testsuite><testcase classname="browser &amp; relay" name="E2E-001 browser &quot;round trip&quot;"><system-out><![CDATA[<failure message="not a test failure"/>]]></system-out></testcase></testsuite>', { "E2E-001": { identity: 'browser & relay E2E-001 browser "round trip"' } });
  const result = run(paths);
  assert.equal(result.status, 0, result.stderr);
  const ledger = JSON.parse(await readFile(paths.output, "utf8"));
  const entry = ledger.entries.find(item => item.test_id === "E2E-001");
  assert.equal(entry.status, "PASS");
  assert.deepEqual(entry.evidence, [path.join(paths.reports, "junit.xml")]);
});

test("malformed JUnit XML is rejected instead of silently producing missing evidence", async t => {
  const paths = await fixture(t, '<testsuite><testcase name="E2E-001"><failure></testcase>');
  const result = run(paths);
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /JUnit report parsing failed/);
});


test("CI report provenance must cover every required job and exact candidate SHA", async t => {
  const paths = await fixture(t);
  const jobs = [
    ["python-agent", "agent-pytest-results.xml"],
    ["dashboard-browser", "test-results/dashboard-junit.xml"],
    ["worker-runtime", "test-results/worker-runtime-junit.xml"],
  ];
  for (const [job, report] of jobs) {
    await mkdir(path.dirname(path.join(paths.reports, report)), { recursive: true });
    await writeFile(path.join(paths.reports, report), "<testsuite/>");
    const { createHash } = await import("node:crypto");
    const manifest = {
      schema_version: 2,
      candidate_sha: sha,
      repository: "WildaniDanialNafis/nexbridge",
      workflow: "NexBridge Production Readiness",
      workflow_sha: sha,
      run_id: "50595808944",
      run_attempt: "1",
      job,
      job_id: job,
      runner_environment: "github-hosted",
      runner_os: "Linux",
      runner_arch: "X64",
      reports: [report],
      report_sha256: { [report]: createHash("sha256").update(await readFile(path.join(paths.reports, report))).digest("hex") },
    };
    await writeFile(path.join(paths.reports, job + "-evidence.json"), JSON.stringify(manifest));
  }
  const result = run(paths, ["--require-manifests"]);
  assert.equal(result.status, 0, result.stderr);
});

test("CI report provenance rejects a stale SHA", async t => {
  const paths = await fixture(t);
  const jobs = [
    ["python-agent", "agent-pytest-results.xml"],
    ["dashboard-browser", "test-results/dashboard-junit.xml"],
    ["worker-runtime", "test-results/worker-runtime-junit.xml"],
  ];
  for (const [job, report] of jobs) {
    await mkdir(path.dirname(path.join(paths.reports, report)), { recursive: true });
    await writeFile(path.join(paths.reports, report), "<testsuite/>");
    await writeFile(path.join(paths.reports, job + "-evidence.json"), JSON.stringify({
      schema_version: 2,
      candidate_sha: job === "worker-runtime" ? "b".repeat(64) : sha,
      repository: "WildaniDanialNafis/nexbridge",
      workflow: "NexBridge Production Readiness",
      workflow_sha: sha,
      run_id: "50595808944",
      run_attempt: "1",
      job,
      job_id: job,
      runner_environment: "github-hosted",
      runner_os: "Linux",
      runner_arch: "X64",
      reports: [report],
      report_sha256: { [report]: "0".repeat(64) },
    }));
  }
  const result = run(paths, ["--require-manifests"]);
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /stale candidate SHA/);
});

test("CI report provenance accepts prior successful attempts but rejects future attempts", async t => {
  const paths = await fixture(t);
  const jobs = [
    ["python-agent", "agent-pytest-results.xml"],
    ["dashboard-browser", "test-results/dashboard-junit.xml"],
    ["worker-runtime", "test-results/worker-runtime-junit.xml"],
  ];
  for (const [job, report] of jobs) {
    await mkdir(path.dirname(path.join(paths.reports, report)), { recursive: true });
    await writeFile(path.join(paths.reports, report), "<testsuite/>");
    const { createHash } = await import("node:crypto");
    await writeFile(path.join(paths.reports, job + "-evidence.json"), JSON.stringify({
      schema_version: 2, candidate_sha: sha,
      repository: "WildaniDanialNafis/nexbridge",
      workflow: "NexBridge Production Readiness", workflow_sha: sha,
      run_id: "50595808944", run_attempt: job === "worker-runtime" ? "3" : "1",
      job, job_id: job, runner_environment: "github-hosted",
      runner_os: "Linux", runner_arch: "X64", reports: [report],
      report_sha256: { [report]: createHash("sha256").update(await readFile(path.join(paths.reports, report))).digest("hex") },
    }));
  }
  const futureAttempt = run(paths, ["--require-manifests"], undefined, sha, "2");
  assert.notEqual(futureAttempt.status, 0);
  assert.match(futureAttempt.stderr, /run_attempt is outside this workflow run/);

  await writeFile(path.join(paths.reports, "worker-runtime-evidence.json"), JSON.stringify({
    schema_version: 2, candidate_sha: sha,
    repository: "WildaniDanialNafis/nexbridge",
    workflow: "NexBridge Production Readiness", workflow_sha: sha,
    run_id: "50595808944", run_attempt: "1",
    job: "worker-runtime", job_id: "worker-runtime", runner_environment: "github-hosted",
    runner_os: "Linux", runner_arch: "X64", reports: ["test-results/worker-runtime-junit.xml"],
    report_sha256: { "test-results/worker-runtime-junit.xml": (await import("node:crypto")).createHash("sha256").update(await readFile(path.join(paths.reports, "test-results/worker-runtime-junit.xml"))).digest("hex") },
  }));
  const priorArtifacts = run(paths, ["--require-manifests"], undefined, sha, "2");
  assert.equal(priorArtifacts.status, 0, priorArtifacts.stderr);
});

test("CI report provenance rejects a report whose bytes changed after manifest creation", async t => {
  const paths = await fixture(t);
  const jobs = [
    ["python-agent", "agent-pytest-results.xml"],
    ["dashboard-browser", "test-results/dashboard-junit.xml"],
    ["worker-runtime", "test-results/worker-runtime-junit.xml"],
  ];
  for (const [job, report] of jobs) {
    await mkdir(path.dirname(path.join(paths.reports, report)), { recursive: true });
    await writeFile(path.join(paths.reports, report), "<testsuite/>");
    const { createHash } = await import("node:crypto");
    const reportBytes = await readFile(path.join(paths.reports, report));
    await writeFile(path.join(paths.reports, job + "-evidence.json"), JSON.stringify({
      schema_version: 2, candidate_sha: sha,
      repository: "WildaniDanialNafis/nexbridge",
      workflow: "NexBridge Production Readiness", workflow_sha: sha,
      run_id: "50595808944", run_attempt: "1",
      job, job_id: job, runner_environment: "github-hosted",
      runner_os: "Linux", runner_arch: "X64", reports: [report],
      report_sha256: { [report]: createHash("sha256").update(reportBytes).digest("hex") },
    }));
  }
  await writeFile(path.join(paths.reports, "test-results/dashboard-junit.xml"), "<testsuite><testcase/></testsuite>");
  const result = run(paths, ["--require-manifests"]);
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /content digest does not match provenance/);
});


test("unmapped JUnit executions remain visible without being promoted to requirement PASS", async t => {
  const paths = await fixture(t, '<testsuite name="agent"><testcase classname="agent.tests.test_approval" name="test_approval_is_local"/><testcase classname="agent.tests.test_runtime" name="test_runtime_rejects_bad_input"><failure message="bad input"/></testcase><testcase classname="agent.tests.test_skip" name="test_optional"><skipped/></testcase></testsuite>');
  const result = run(paths);
  assert.equal(result.status, 0, result.stderr);
  const ledger = JSON.parse(await readFile(paths.output, "utf8"));
  assert.deepEqual(ledger.execution_summary, {
    junit_testcase_count: 3,
    mapped_testcase_count: 0,
    unmapped_testcase_count: 3,
  });
  assert.deepEqual(ledger.unmapped_testcases.map(item => item.status), [
    "EXECUTED_UNMAPPED", "FAIL", "NOT RUN",
  ]);
  assert.equal(ledger.entries.find(item => item.test_id === "AUTH-001").status, "NOT RUN");
  assert.equal(ledger.decision, "NO-GO");
});


async function addMappedCiProvenance(paths, { includeCollection }) {
  const { createHash } = await import("node:crypto");
  const registry = JSON.parse(await readFile(paths.registryPath, "utf8"));
  const mapping = registry.tests.find(item => item.test_id === "E2E-001").mappings[0];
  mapping.report_path = "test-results/dashboard-junit.xml";
  await writeFile(paths.registryPath, JSON.stringify(registry));
  const reports = [
    ["python-agent", "agent-pytest-results.xml", "<testsuite/>"],
    ["dashboard-browser", "test-results/dashboard-junit.xml",
      '<testsuite><testcase classname="browser" name="E2E-001 browser round trip"/></testsuite>'],
    ["worker-runtime", "test-results/worker-runtime-junit.xml", "<testsuite/>"],
  ];
  for (const [job, report, xml] of reports) {
    const full = path.join(paths.reports, report);
    await mkdir(path.dirname(full), { recursive: true });
    await writeFile(full, xml);
    const manifest = {
      schema_version: 2,
      candidate_sha: sha,
      repository: "WildaniDanialNafis/nexbridge",
      workflow: "NexBridge Production Readiness",
      workflow_sha: sha,
      run_id: "50595808944",
      run_attempt: "1",
      job,
      job_id: job,
      runner_environment: "github-hosted",
      runner_os: "Linux",
      runner_arch: "X64",
      reports: [report],
      report_sha256: { [report]: createHash("sha256").update(await readFile(full)).digest("hex") },
    };
    if (job === "dashboard-browser" && includeCollection) {
      const discoveryPath = "dashboard-discovery.txt";
      const discovery = mapping.test_path + "\\n" + mapping.test_selector + "\\n";
      await writeFile(path.join(paths.reports, discoveryPath), discovery);
      const collection = {
        schema_version: 1,
        candidate_sha: sha,
        repository: "WildaniDanialNafis/nexbridge",
        workflow: "NexBridge Production Readiness",
        workflow_sha: sha,
        run_id: "50595808944",
        run_attempt: "1",
        job,
        execution_command: mapping.command,
        discovery_report: {
          path: discoveryPath,
          sha256: createHash("sha256").update(discovery).digest("hex"),
        },
        collected_tests: [{
          test_id: "E2E-001",
          mapping_id: mapping.mapping_id,
          test_path: mapping.test_path,
          selector: mapping.test_selector,
          command: mapping.command,
        }],
      };
      const collectionPath = "dashboard-collection.json";
      const bytes = JSON.stringify(collection);
      await writeFile(path.join(paths.reports, collectionPath), bytes);
      manifest.collection_manifest = {
        path: collectionPath,
        sha256: createHash("sha256").update(bytes).digest("hex"),
      };
    }
    await writeFile(path.join(paths.reports, job + "-evidence.json"), JSON.stringify(manifest));
  }
}

test("a mapped CI job without a SHA-bound selector collection is rejected", async t => {
  const paths = await fixture(t, "", {
    "E2E-001": { identity: "browser E2E-001 browser round trip" },
  });
  await addMappedCiProvenance(paths, { includeCollection: false });
  const result = run(paths, ["--require-manifests"]);
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /Required SHA-bound test collection manifest is missing/);
});

test("a passing JUnit testcase with exact SHA-bound selector collection can produce PASS", async t => {
  const paths = await fixture(t, "", {
    "E2E-001": { identity: "browser E2E-001 browser round trip" },
  });
  await addMappedCiProvenance(paths, { includeCollection: true });
  const result = run(paths, ["--require-manifests"]);
  assert.equal(result.status, 0, result.stderr);
  const ledger = JSON.parse(await readFile(paths.output, "utf8"));
  assert.equal(ledger.entries.find(item => item.test_id === "E2E-001").status, "PASS");
});


test("tampered discovery output invalidates selector collection evidence", async t => {
  const paths = await fixture(t, "", {
    "E2E-001": { identity: "browser E2E-001 browser round trip" },
  });
  await addMappedCiProvenance(paths, { includeCollection: true });
  await writeFile(path.join(paths.reports, "dashboard-discovery.txt"), "tampered discovery output");
  const result = run(paths, ["--require-manifests"]);
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /Collection discovery report digest does not match/);
});

test("collection evidence with a different execution command cannot produce PASS", async t => {
  const { createHash } = await import("node:crypto");
  const paths = await fixture(t, "", {
    "E2E-001": { identity: "browser E2E-001 browser round trip" },
  });
  await addMappedCiProvenance(paths, { includeCollection: true });
  const collectionPath = path.join(paths.reports, "dashboard-collection.json");
  const collection = JSON.parse(await readFile(collectionPath, "utf8"));
  collection.execution_command = "npm run unrelated";
  const bytes = JSON.stringify(collection);
  await writeFile(collectionPath, bytes);
  const provenancePath = path.join(paths.reports, "dashboard-browser-evidence.json");
  const provenance = JSON.parse(await readFile(provenancePath, "utf8"));
  provenance.collection_manifest.sha256 = createHash("sha256").update(bytes).digest("hex");
  await writeFile(provenancePath, JSON.stringify(provenance));
  const result = run(paths, ["--require-manifests"]);
  assert.equal(result.status, 0, result.stderr);
  const ledger = JSON.parse(await readFile(paths.output, "utf8"));
  assert.equal(ledger.entries.find(item => item.test_id === "E2E-001").status, "NOT RUN");
});

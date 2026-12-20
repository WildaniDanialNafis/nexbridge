import { createHash } from "node:crypto";
import { readFile, realpath } from "node:fs/promises";
import path from "node:path";
import { spawnSync } from "node:child_process";

function fail(message) { throw new Error(message); }
function sha256(value) { return createHash("sha256").update(value).digest("hex"); }

async function verifiedFile(root, relativePath, expectedDigest, label) {
  if (typeof relativePath !== "string" || !relativePath || path.isAbsolute(relativePath) || relativePath.split(/[\\/]/).includes("..")) {
    fail(label + " path is missing or unsafe.");
  }
  const rootReal = await realpath(root);
  const fileReal = await realpath(path.resolve(rootReal, relativePath));
  if (!fileReal.startsWith(rootReal + path.sep)) fail(label + " path escapes evidence_root.");
  const bytes = await readFile(fileReal);
  if (!/^[a-f0-9]{64}$/.test(expectedDigest ?? "") || sha256(bytes) !== expectedDigest) {
    fail(label + " SHA-256 digest mismatch.");
  }
  return { path: relativePath, absolutePath: fileReal, sha256: expectedDigest };
}

function parseJUnit(reportPath) {
  const parsed = spawnSync("python3", ["scripts/parse-junit-reports.py", path.dirname(reportPath)], { encoding: "utf8" });
  if (parsed.error || parsed.status !== 0) fail("JUnit report parsing failed: " + (parsed.stderr || parsed.error?.message || "unknown error"));
  const document = JSON.parse(parsed.stdout);
  return document.reportCases.filter(item => path.resolve(item.file) === path.resolve(reportPath));
}

export async function evaluateTestRun(bundlePath) {
  const absoluteBundle = path.resolve(bundlePath);
  const bundle = JSON.parse(await readFile(absoluteBundle, "utf8"));
  const root = path.resolve(path.dirname(absoluteBundle), bundle.evidence_root ?? ".");
  if (bundle.schema_version !== 1 || bundle.decision_type !== "TEST-RUN") fail("Unsupported test-run decision bundle.");
  if (!/^[a-f0-9]{40}([a-f0-9]{24})?$/i.test(bundle.candidate_sha ?? "")) fail("Full candidate SHA is required.");
  if (!bundle.repository || !bundle.scope_id || !bundle.environment?.id || !bundle.workflow?.run_id || !bundle.workflow?.attempt) {
    fail("Repository, scope, environment, workflow run and attempt are required.");
  }

  const provenanceFile = await verifiedFile(root, bundle.provenance?.path, bundle.provenance?.sha256, "Provenance");
  const provenance = JSON.parse(await readFile(provenanceFile.absolutePath, "utf8"));
  if (provenance.repository !== bundle.repository ||
      provenance.candidate_sha !== bundle.candidate_sha ||
      provenance.scope_id !== bundle.scope_id ||
      String(provenance.workflow_run_id) !== String(bundle.workflow.run_id) ||
      String(provenance.run_attempt) !== String(bundle.workflow.attempt) ||
      provenance.environment_id !== bundle.environment.id) {
    fail("Provenance identity does not match the decision bundle.");
  }

  const registryFile = await verifiedFile(root, bundle.registry?.path, bundle.registry?.sha256, "Registry");
  const registry = JSON.parse(await readFile(registryFile.absolutePath, "utf8"));
  if (registry.schema_version !== 1 || registry.registry_version !== bundle.registry.version || !Array.isArray(registry.tests)) {
    fail("Registry schema/version is invalid or does not match the decision bundle.");
  }
  if (!Array.isArray(bundle.required_test_ids) || bundle.required_test_ids.length === 0) fail("A non-empty required_test_ids inventory is required.");
  const required = bundle.required_test_ids;
  if (new Set(required).size !== required.length || required.some(id => !/^[A-Z][A-Z0-9]*-\\d{3}$/.test(id))) {
    fail("Required Test IDs must be valid and unique.");
  }
  const registryIds = registry.tests.map(item => item.test_id);
  if (new Set(registryIds).size !== registryIds.length) fail("Registry contains duplicate Test IDs.");
  const missingRegistry = required.filter(id => !registryIds.includes(id));
  if (missingRegistry.length) fail("Required Test IDs absent from registry: " + missingRegistry.join(", "));

  if (!Array.isArray(bundle.results)) fail("results must be an array.");
  const resultIds = bundle.results.map(item => item.test_id);
  if (new Set(resultIds).size !== resultIds.length) fail("Duplicate Test ID results are invalid.");
  const expected = new Set(required);
  const actual = new Set(resultIds);
  const missing = required.filter(id => !actual.has(id));
  const extra = resultIds.filter(id => !expected.has(id));
  if (missing.length || extra.length) fail("Test result inventory mismatch; missing=" + missing.join(",") + "; extra=" + extra.join(","));

  const evidence = [];
  const statuses = [];
  for (const result of bundle.results) {
    const validStatuses = ["PASS", "FAIL", "BLOCKED", "NOT RUN", "INVALID"];
    if (!validStatuses.includes(result.status)) fail(result.test_id + " has an unknown status.");
    const registryEntry = registry.tests.find(item => item.test_id === result.test_id);
    if (registryEntry.lifecycle !== "implemented") fail(result.test_id + " is not marked implemented in the registry.");
    if (!Array.isArray(registryEntry.mappings)) fail(result.test_id + " registry mappings are invalid.");
    const mapping = registryEntry.mappings.find(item => item.mapping_id === result.mapping_id);
    if (!mapping || mapping.kind !== "automated") fail(result.test_id + " has no matching automated registry mapping.");
    if (mapping.test_selector !== result.selector ||
        mapping.test_path !== result.test_path ||
        mapping.ci_job !== result.job ||
        mapping.layer !== result.layer) {
      fail(result.test_id + " execution identity differs from its canonical registry mapping.");
    }
    if (!Array.isArray(result.assertions) || result.assertions.length === 0) fail(result.test_id + " has no assertion evidence.");
    const expectedAssertions = new Set([mapping.assertion_id]);
    const actualAssertions = result.assertions.map(item => item.assertion_id);
    if (actualAssertions.length !== expectedAssertions.size || actualAssertions.some(id => !expectedAssertions.has(id))) {
      fail(result.test_id + " assertion evidence differs from the canonical registry mapping.");
    }
    if (result.assertions.some(item => !validStatuses.includes(item.status))) fail(result.test_id + " has an unknown assertion status.");

    const report = await verifiedFile(root, result.report?.path, result.report?.sha256, result.test_id + " report");
    if (mapping.evidence_format !== "junit") fail(result.test_id + " uses an unsupported evidence format for this evaluator.");
    const cases = parseJUnit(report.absolutePath);
    const matching = cases.filter(item =>
      item.taggedIds.includes(result.test_id) &&
      item.identity.includes(mapping.report_identity)
    );
    if (matching.length !== 1) fail(result.test_id + " must resolve to exactly one JUnit testcase matching its Test ID and report_identity.");
    if (matching[0].failed) statuses.push({ test_id: result.test_id, status: "FAIL", reason: "JUnit testcase contains failure/error." });
    else if (matching[0].skipped) statuses.push({ test_id: result.test_id, status: "NOT RUN", reason: "JUnit testcase was skipped." });
    else if (result.status !== "PASS") statuses.push({ test_id: result.test_id, status: result.status, reason: "Execution result is not PASS." });
    else if (result.assertions.some(item => item.status !== "PASS")) {
      const first = result.assertions.find(item => item.status !== "PASS");
      statuses.push({ test_id: result.test_id, status: first.status, reason: "A required assertion did not PASS." });
    } else statuses.push({ test_id: result.test_id, status: "PASS", reason: "Registry mapping, assertion, JUnit testcase and SHA-bound evidence all verified." });
    evidence.push({ test_id: result.test_id, mapping_id: result.mapping_id, selector: result.selector, job: result.job, report: { path: report.path, sha256: report.sha256 } });
  }

  const counts = Object.fromEntries(["PASS", "FAIL", "BLOCKED", "NOT RUN", "INVALID"].map(status => [status, statuses.filter(item => item.status === status).length]));
  counts.required = required.length;
  const decision = statuses.every(item => item.status === "PASS") ? "GO" : "NO-GO";
  return {
    schema_version: 1, decision_type: "TEST-RUN", decision,
    repository: bundle.repository, candidate_sha: bundle.candidate_sha, scope_id: bundle.scope_id,
    environment: bundle.environment, workflow: bundle.workflow, counts,
    results: statuses, evidence, provenance: bundle.provenance, registry: bundle.registry,
  };
}

if (process.argv[1] && path.resolve(process.argv[1]) === path.resolve(new URL(import.meta.url).pathname)) {
  try {
    const result = await evaluateTestRun(process.argv[2] ?? "");
    console.log(JSON.stringify(result, null, 2));
    if (result.decision !== "GO") process.exitCode = 1;
  } catch (error) {
    console.error("TEST-RUN decision: INVALID / NO-GO");
    console.error(error instanceof Error ? error.message : String(error));
    process.exitCode = 1;
  }
}

import { createHash } from "node:crypto";
import { readFile, realpath } from "node:fs/promises";
import path from "node:path";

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
  return { path: relativePath, sha256: expectedDigest };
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
  const provenance = JSON.parse(await readFile(path.resolve(root, provenanceFile.path), "utf8"));
  if (provenance.repository !== bundle.repository ||
      provenance.candidate_sha !== bundle.candidate_sha ||
      provenance.scope_id !== bundle.scope_id ||
      String(provenance.workflow_run_id) !== String(bundle.workflow.run_id) ||
      String(provenance.run_attempt) !== String(bundle.workflow.attempt) ||
      provenance.environment_id !== bundle.environment.id) {
    fail("Provenance identity does not match the decision bundle.");
  }
  if (!Array.isArray(bundle.required_test_ids) || bundle.required_test_ids.length === 0) fail("A non-empty required_test_ids inventory is required.");
  const required = bundle.required_test_ids;
  if (new Set(required).size !== required.length || required.some(id => !/^[A-Z][A-Z0-9]*-\\d{3}$/.test(id))) {
    fail("Required Test IDs must be valid and unique.");
  }
  if (!Array.isArray(bundle.results)) fail("results must be an array.");
  const resultIds = bundle.results.map(item => item.test_id);
  if (new Set(resultIds).size !== resultIds.length) fail("Duplicate Test ID results are invalid.");
  const expected = new Set(required);
  const actual = new Set(resultIds);
  const missing = required.filter(id => !actual.has(id));
  const extra = resultIds.filter(id => !expected.has(id));
  if (missing.length || extra.length) fail("Test result inventory mismatch; missing=" + missing.join(",") + "; extra=" + extra.join(","));
  const evidence = [];
  const nonPassing = [];
  for (const result of bundle.results) {
    if (result.status !== "PASS") nonPassing.push(result.test_id + "=" + result.status);
    if (!result.selector || !result.job || !Array.isArray(result.assertions) || result.assertions.length === 0) {
      fail(result.test_id + " lacks a stable selector, job, or assertion evidence.");
    }
    if (result.assertions.some(assertion => assertion.status !== "PASS" || !assertion.assertion_id)) {
      nonPassing.push(result.test_id + "=assertion-not-pass");
    }
    const report = await verifiedFile(root, result.report?.path, result.report?.sha256, result.test_id + " report");
    evidence.push({ test_id: result.test_id, selector: result.selector, job: result.job, report });
  }
  const counts = {
    required: required.length,
    PASS: bundle.results.filter(item => item.status === "PASS" && item.assertions.every(assertion => assertion.status === "PASS")).length,
    FAIL: bundle.results.filter(item => item.status === "FAIL" || item.assertions.some(assertion => assertion.status === "FAIL")).length,
    BLOCKED: bundle.results.filter(item => item.status === "BLOCKED" || item.assertions.some(assertion => assertion.status === "BLOCKED")).length,
    NOT_RUN: bundle.results.filter(item => item.status === "NOT RUN" || item.assertions.some(assertion => assertion.status === "NOT RUN")).length,
    INVALID: nonPassing.filter(item => item.endsWith("=INVALID")).length,
  };
  const decision = nonPassing.length === 0 ? "GO" : "NO-GO";
  return {
    schema_version: 1,
    decision_type: "TEST-RUN",
    decision,
    repository: bundle.repository,
    candidate_sha: bundle.candidate_sha,
    scope_id: bundle.scope_id,
    environment: bundle.environment,
    workflow: bundle.workflow,
    counts,
    non_passing: nonPassing,
    evidence,
    provenance: bundle.provenance,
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

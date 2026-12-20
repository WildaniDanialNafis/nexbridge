import { createHash } from "node:crypto";
import { readFile, realpath } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";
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

function aggregateMappingStatuses(items) {
  for (const status of ["INVALID", "FAIL", "BLOCKED", "NOT RUN"]) {
    if (items.some(item => item.status === status)) return status;
  }
  return items.every(item => item.status === "PASS") ? "PASS" : "INVALID";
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
  if (registry.schema_version !== 1 || registry.registry_version !== bundle.registry.version ||
      !Array.isArray(registry.tests) || !Array.isArray(registry.scopes)) {
    fail("Registry schema/version/scopes are invalid or do not match the decision bundle.");
  }
  if (!Array.isArray(bundle.required_test_ids) || bundle.required_test_ids.length === 0) fail("A non-empty required_test_ids inventory is required.");
  const required = bundle.required_test_ids;
  if (new Set(required).size !== required.length || required.some(id => !/^[A-Z][A-Z0-9]*-\d{3}$/.test(id))) {
    fail("Required Test IDs must be valid and unique.");
  }
  const scope = registry.scopes.find(item => item.scope_id === bundle.scope_id);
  if (!scope) fail("Decision scope is not declared in the canonical registry.");
  if (JSON.stringify(required) !== JSON.stringify(scope.required_test_ids)) {
    fail("Scope inventory mismatch: required_test_ids must exactly match the canonical registry scope.");
  }
  const registryIds = registry.tests.map(item => item.test_id);
  if (new Set(registryIds).size !== registryIds.length) fail("Registry contains duplicate Test IDs.");
  const missingRegistry = required.filter(id => !registryIds.includes(id));
  if (required.some(id => registry.tests.find(item => item.test_id === id)?.required_for_test_go !== true)) {
    fail("Every Test ID in a TEST-RUN scope must be marked required_for_test_go in the canonical registry.");
  }
  if (missingRegistry.length) fail("Required Test IDs absent from registry: " + missingRegistry.join(", "));

  if (!Array.isArray(bundle.job_results)) fail("job_results must declare the outcome of every mapped CI job.");
  const jobNames = bundle.job_results.map(item => item.job);
  if (new Set(jobNames).size !== jobNames.length || bundle.job_results.some(item => !item.job || !["success", "failure", "cancelled", "skipped"].includes(item.status))) {
    fail("job_results contains duplicate jobs or an unsupported job status.");
  }
  if (!Array.isArray(bundle.results)) fail("results must be an array.");
  const resultIds = bundle.results.map(item => item.test_id);
  if (new Set(resultIds).size !== resultIds.length) fail("Duplicate Test ID results are invalid.");
  const expected = new Set(required);
  const actual = new Set(resultIds);
  const missing = required.filter(id => !actual.has(id));
  const extra = resultIds.filter(id => !expected.has(id));
  if (missing.length || extra.length) fail("Test result inventory mismatch; missing=" + missing.join(",") + "; extra=" + extra.join(","));

  const expectedJobs = new Set(registry.tests.filter(item => required.includes(item.test_id)).flatMap(item => item.mappings.filter(mapping => mapping.kind === "automated").map(mapping => mapping.ci_job)));
  if (expectedJobs.size !== jobNames.length || [...expectedJobs].some(name => !jobNames.includes(name))) {
    fail("job_results must cover the exact CI job inventory required by the selected Test IDs.");
  }
  if (!Array.isArray(bundle.collections)) fail("collections must contain one test-discovery manifest for every mapped CI job.");
  const collectionJobs = bundle.collections.map(item => item.job);
  if (new Set(collectionJobs).size !== collectionJobs.length ||
      collectionJobs.length !== expectedJobs.size ||
      [...expectedJobs].some(name => !collectionJobs.includes(name))) {
    fail("Collection manifests must cover the exact canonical CI job inventory.");
  }
  const collectionManifests = new Map();
  for (const item of bundle.collections) {
    const file = await verifiedFile(root, item.path, item.sha256, "Test collection manifest");
    const manifest = JSON.parse(await readFile(file.absolutePath, "utf8"));
    if (manifest.schema_version !== 1 ||
        manifest.repository !== bundle.repository ||
        manifest.candidate_sha !== bundle.candidate_sha ||
        String(manifest.workflow_run_id) !== String(bundle.workflow.run_id) ||
        String(manifest.run_attempt) !== String(bundle.workflow.attempt) ||
        manifest.environment_id !== bundle.environment.id ||
        manifest.job !== item.job ||
        !Array.isArray(manifest.collected_tests)) {
      fail("Test collection manifest identity or structure is invalid for job " + item.job + ".");
    }
    const collectedKeys = new Set();
    for (const collectedTest of manifest.collected_tests) {
      const key = collectedTest.test_id + "::" + collectedTest.mapping_id;
      if (collectedKeys.has(key)) fail("Collection manifest contains a duplicate test/mapping identity.");
      collectedKeys.add(key);
      if (!required.includes(collectedTest.test_id)) fail("Collection manifest contains a Test ID outside the canonical scope.");
      const entry = registry.tests.find(test => test.test_id === collectedTest.test_id);
      const canonical = entry?.mappings?.find(mapping => mapping.mapping_id === collectedTest.mapping_id);
      if (!canonical || canonical.kind !== "automated" ||
          canonical.ci_job !== item.job ||
          canonical.test_path !== collectedTest.test_path ||
          canonical.test_selector !== collectedTest.selector ||
          canonical.command !== collectedTest.command) {
        fail("Collection manifest contains an unknown or non-canonical test selector.");
      }
    }
    collectionManifests.set(item.job, { manifest, file });
  }
  const testResults = [];
  const evidence = [];
  for (const result of bundle.results) {
    const registryEntry = registry.tests.find(item => item.test_id === result.test_id);
    if (registryEntry.lifecycle !== "implemented") fail(result.test_id + " is not marked implemented in the registry.");
    if (!Array.isArray(registryEntry.mappings) || registryEntry.mappings.length === 0) fail(result.test_id + " has no canonical mappings.");
    if (!Array.isArray(result.mappings)) fail(result.test_id + " result mappings must be an array.");
    const expectedMappingIds = registryEntry.mappings.map(item => item.mapping_id);
    const actualMappingIds = result.mappings.map(item => item.mapping_id);
    if (new Set(actualMappingIds).size !== actualMappingIds.length ||
        expectedMappingIds.length !== actualMappingIds.length ||
        expectedMappingIds.some(id => !actualMappingIds.includes(id))) {
      fail(result.test_id + " execution does not cover the exact canonical mapping inventory.");
    }

    const mappingResults = [];
    for (const mappingResult of result.mappings) {
      const mapping = registryEntry.mappings.find(item => item.mapping_id === mappingResult.mapping_id);
      if (!mapping) fail(result.test_id + " has no matching canonical registry mapping.");
      if (mapping.layer !== mappingResult.layer || mapping.environment !== bundle.environment.id) {
        fail(result.test_id + " execution environment/layer differs from its canonical registry mapping.");
      }
      if (mapping.kind === "host_procedure") {
        if (!mapping.requires_target_host || mapping.evidence_format !== "host-attestation" ||
            mapping.procedure !== mappingResult.procedure || mapping.ci_job !== mappingResult.job) {
          fail(result.test_id + " host procedure identity differs from its canonical registry mapping.");
        }
        const attestationFile = await verifiedFile(root, mappingResult.attestation?.path, mappingResult.attestation?.sha256, result.test_id + " host attestation");
        const attestation = JSON.parse(await readFile(attestationFile.absolutePath, "utf8"));
        if (attestation.schema_version !== 1 ||
            attestation.repository !== bundle.repository ||
            attestation.candidate_sha !== bundle.candidate_sha ||
            attestation.scope_id !== bundle.scope_id ||
            String(attestation.workflow_run_id) !== String(bundle.workflow.run_id) ||
            String(attestation.run_attempt) !== String(bundle.workflow.attempt) ||
            attestation.environment_id !== bundle.environment.id ||
            attestation.test_id !== result.test_id ||
            attestation.mapping_id !== mapping.mapping_id ||
            attestation.procedure !== mapping.procedure) {
          fail(result.test_id + " host attestation identity does not match the decision bundle and registry.");
        }
        if (!["PASS", "FAIL", "BLOCKED", "NOT RUN"].includes(attestation.status)) {
          fail(result.test_id + " host attestation has an unsupported status.");
        }
        const target = attestation.target_host;
        if (!target || !target.hostname || !target.os || !target.architecture) {
          fail(result.test_id + " host attestation lacks target host identity.");
        }
        if (!attestation.started_at || !attestation.completed_at ||
            Number.isNaN(Date.parse(attestation.started_at)) ||
            Number.isNaN(Date.parse(attestation.completed_at)) ||
            Date.parse(attestation.completed_at) < Date.parse(attestation.started_at)) {
          fail(result.test_id + " host attestation has invalid execution timestamps.");
        }
        if (attestation.status === "PASS" || attestation.status === "FAIL") {
          if (!Array.isArray(attestation.evidence) || attestation.evidence.length === 0) {
            fail(result.test_id + " host attestation requires supporting evidence for PASS/FAIL.");
          }
        } else if (typeof attestation.reason !== "string" || !attestation.reason) {
          fail(result.test_id + " blocked/not-run host attestation requires a reason.");
        }
        const verifiedHostEvidence = [];
        for (const item of attestation.evidence ?? []) {
          const verified = await verifiedFile(root, item.path, item.sha256, result.test_id + " host evidence");
          verifiedHostEvidence.push({ path: verified.path, sha256: verified.sha256 });
        }
        mappingResults.push({
          mapping_id: mapping.mapping_id, status: attestation.status,
          reason: attestation.reason ?? "Target-host procedure attestation verified.",
          job: mapping.ci_job,
        });
        evidence.push({
          test_id: result.test_id, mapping_id: mapping.mapping_id,
          attestation: { path: attestationFile.path, sha256: attestationFile.sha256 },
          host_evidence: verifiedHostEvidence,
        });
        continue;
      }
      if (mapping.kind !== "automated") fail(result.test_id + " uses an unsupported mapping kind.");
      if (mapping.test_selector !== mappingResult.selector ||
          mapping.test_path !== mappingResult.test_path ||
          mapping.ci_job !== mappingResult.job ||
          mapping.command !== mappingResult.command ||
          mapping.report_path !== mappingResult.report?.path) {
        fail(result.test_id + " execution identity differs from its canonical registry mapping.");
      }
      if (!Array.isArray(mappingResult.assertions) || mappingResult.assertions.length === 0) fail(result.test_id + " mapping has no assertion evidence.");
      const expectedAssertions = new Set([mapping.assertion_id]);
      const actualAssertions = mappingResult.assertions.map(item => item.assertion_id);
      if (actualAssertions.length !== expectedAssertions.size || actualAssertions.some(id => !expectedAssertions.has(id))) {
        fail(result.test_id + " assertion evidence differs from its canonical registry mapping.");
      }

      const jobOutcome = bundle.job_results.find(item => item.job === mapping.ci_job);
      if (!jobOutcome) fail(result.test_id + " mapping has no corresponding CI job result.");
      const collection = collectionManifests.get(mapping.ci_job);
      if (!collection) fail(result.test_id + " mapping has no test collection manifest.");
      const collected = collection.manifest.collected_tests.filter(item =>
        item.test_id === result.test_id && item.mapping_id === mapping.mapping_id
      );
      if (collected.length > 1) fail(result.test_id + " mapping appears more than once in the test collection manifest.");
      if (collected.length === 1 &&
          (collected[0].test_path !== mapping.test_path ||
           collected[0].selector !== mapping.test_selector ||
           collected[0].command !== mapping.command)) {
        fail(result.test_id + " collected selector differs from its canonical registry mapping.");
      }
      if (mapping.evidence_format !== "junit") fail(result.test_id + " uses an unsupported evidence format for this evaluator.");
      let report;
      try {
        report = await verifiedFile(root, mappingResult.report?.path, mappingResult.report?.sha256, result.test_id + " report");
      } catch (error) {
        if (error?.code !== "ENOENT") throw error;
        mappingResults.push({ mapping_id: mapping.mapping_id, status: "NOT RUN", reason: "Required JUnit report is missing.", selector: mappingResult.selector, job: mappingResult.job });
        evidence.push({ test_id: result.test_id, mapping_id: mapping.mapping_id, selector: mappingResult.selector, job: mappingResult.job, report: { path: mappingResult.report?.path ?? null, missing: true } });
        continue;
      }
      const cases = parseJUnit(report.absolutePath);
      for (const item of cases) {
        for (const id of item.taggedIds) if (!registryIds.includes(id)) fail("JUnit report contains a Test ID absent from the canonical registry: " + id);
      }
      const matching = cases.filter(item =>
        item.taggedIds.includes(result.test_id) &&
        item.identity.includes(mapping.report_identity)
      );
      if (matching.length > 1) fail(result.test_id + " resolves to duplicate JUnit testcases for one canonical mapping.");
      let status = mappingResult.status;
      let reason = "Mapping execution did not PASS.";
      if (jobOutcome.status === "failure") {
        status = "FAIL";
        reason = "Owning CI job failed.";
      } else if (jobOutcome.status === "cancelled" || jobOutcome.status === "skipped") {
        status = "NOT RUN";
        reason = "Owning CI job did not execute to completion (" + jobOutcome.status + ").";
      } else if (collected.length === 0) {
        status = "NOT RUN";
        reason = "Canonical test selector was not discovered by the owning CI job.";
      } else if (matching.length === 0) {
        status = "NOT RUN";
        reason = "No JUnit testcase matches the canonical Test ID and report_identity.";
      } else if (matching[0].failed) { status = "FAIL"; reason = "JUnit testcase contains failure/error."; }
      else if (matching[0].skipped) { status = "NOT RUN"; reason = "JUnit testcase was skipped."; }
      else if (mappingResult.assertions.some(item => item.status !== "PASS")) {
        status = mappingResult.assertions.find(item => item.status !== "PASS").status;
        reason = "A required assertion did not PASS.";
      } else if (status === "PASS") reason = "Registry mapping, assertion, JUnit testcase and SHA-bound evidence all verified.";
      if (!["PASS", "FAIL", "BLOCKED", "NOT RUN", "INVALID"].includes(status)) fail(result.test_id + " has an unknown mapping status.");
      mappingResults.push({ mapping_id: mapping.mapping_id, status, reason, selector: mappingResult.selector, job: mappingResult.job });
      evidence.push({ test_id: result.test_id, mapping_id: mapping.mapping_id, selector: mappingResult.selector, job: mappingResult.job, collection_manifest: { path: collection.file.path, sha256: collection.file.sha256 }, report: { path: report.path, sha256: report.sha256 } });
    }
    testResults.push({
      test_id: result.test_id,
      status: aggregateMappingStatuses(mappingResults),
      mappings: mappingResults,
    });
  }

  const counts = Object.fromEntries(["PASS", "FAIL", "BLOCKED", "NOT RUN", "INVALID"].map(status => [status, testResults.filter(item => item.status === status).length]));
  counts.required = required.length;
  const decision = testResults.every(item => item.status === "PASS") ? "GO" : "NO-GO";
  return {
    schema_version: 1, decision_type: "TEST-RUN", decision,
    repository: bundle.repository, candidate_sha: bundle.candidate_sha, scope_id: bundle.scope_id,
    environment: bundle.environment, workflow: bundle.workflow, counts,
    results: testResults, evidence, provenance: bundle.provenance, registry: bundle.registry,
  };
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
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

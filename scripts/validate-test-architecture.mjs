import { access, readFile } from "node:fs/promises";

const requiredFiles = [
  "docs/PRODUCTION_READINESS_GO_CONTRACT.md",
  "docs/PRODUCTION_READINESS_TEST_MATRIX.md",
  "docs/PRODUCTION_READINESS_TEST_REGISTRY.schema.json",
  "docs/PRODUCTION_READINESS_TEST_REGISTRY.json",
  "scripts/validate-test-registry-schema.mjs",
  "scripts/evaluate-test-run.mjs",
  "scripts/evaluate-test-run.test.mjs",
  "scripts/build-test-collection-manifest.mjs",
  "scripts/build-test-collection-manifest.test.mjs",
  "scripts/parse-junit-reports.py",
  "scripts/validate-production-readiness-architecture.mjs",
];
const failures = [];
for (const file of requiredFiles) {
  try { await access(file); }
  catch { failures.push("Required TEST-RUN architecture component is missing: " + file); }
}

const [contract, workflow, evaluator, evaluatorTests, ledger, ledgerTests] = await Promise.all([
  readFile("docs/PRODUCTION_READINESS_GO_CONTRACT.md", "utf8"),
  readFile(".github/workflows/production-readiness.yml", "utf8"),
  readFile("scripts/evaluate-test-run.mjs", "utf8"),
  readFile("scripts/evaluate-test-run.test.mjs", "utf8"),
  readFile("scripts/build-readiness-ledger.mjs", "utf8"),
  readFile("scripts/build-readiness-ledger.test.mjs", "utf8"),
]);

for (const term of ["TEST-RUN GO", "PRODUCTION GO", "candidate_sha", "BLOCKED", "NOT RUN", "INVALID", "evidence"]) {
  if (!contract.includes(term)) failures.push("Normative GO contract is missing: " + term);
}
for (const term of [
  "  decision-engine-contract:",
  "scripts/validate-test-registry-schema.mjs",
  "scripts/evaluate-test-run.test.mjs",
  "scripts/build-test-collection-manifest.test.mjs",
  "build-test-collection-manifest.mjs",
  "manifest.collection_manifest =",
  "permissions:",
  "contents: read",
  "pull_request:",
]) {
  if (!workflow.includes(term)) failures.push("CI workflow is missing TEST-RUN contract wiring: " + term);
}
for (const term of ["evaluateTestRun", "candidate_sha", "job_results", "collectionManifests", "verifiedFile", "NO-GO", "report_identity"]) {
  if (!evaluator.includes(term)) failures.push("TEST-RUN evaluator is missing a fail-closed control: " + term);
}
for (const term of ["ciJobSummary", "ci_job_summary", "CI job failures remain visible separately from unmapped Test ID evidence"]) {
  if (!ledger.includes(term) && !ledgerTests.includes(term)) failures.push("Evidence ledger is missing CI execution-health separation: " + term);
}

const architectureJob = workflow.split("\n  architecture-validation:")[1]?.split("\n  python-agent:")[0] ?? "";
if (!architectureJob.includes("node scripts/validate-production-readiness-architecture.mjs") ||
    !architectureJob.includes("node scripts/validate-test-registry.mjs")) {
  failures.push("Architecture validation must execute both completeness validators.");
}
if (/continue-on-error:\s*true/.test(architectureJob) || /exit 0/.test(architectureJob)) {
  failures.push("Architecture completeness and requirement mapping failures must block the architecture-validation job.");
}
if (!architectureJob.includes("if: always()") || !architectureJob.includes("actions/upload-artifact@v7.0.2")) {
  failures.push("Architecture diagnostics must still be uploaded when blocking validation fails.");
}

for (const term of [
  "TEST-RUN GO requires every canonical mapping",
  "stale candidate provenance is rejected",
  "tampered report digest is rejected",
  "a failing owning CI job",
  "a missing required JUnit report",
  "a selector absent from the SHA-bound collection manifest",
  "TEST-RUN GO accepts only exact-SHA target-host procedure attestations",
  "stale target-host attestation cannot produce GO",
  "a report without the mapped testcase",
]) {
  if (!evaluatorTests.includes(term)) failures.push("TEST-RUN negative/positive control is missing: " + term);
}

if (failures.length) {
  for (const failure of failures) console.error("FAIL: " + failure);
  process.exitCode = 1;
} else {
  console.log("TEST-RUN architecture contract: PASS");
  console.log("Decision engine, registry schema, provenance, job outcomes and evidence controls are wired.");
  console.log("Production coverage and host readiness are evaluated by a separate gate.");
}

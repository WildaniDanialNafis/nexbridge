import { readFile, access } from "node:fs/promises";

const matrixPath = "docs/PRODUCTION_READINESS_TEST_MATRIX.md";
const architecturePath = "docs/PRODUCTION_READINESS_TEST_ARCHITECTURE.md";
const hostRunbookPath = "docs/PRODUCTION_READINESS_HOST_TESTS.md";
const workflowPath = ".github/workflows/production-readiness.yml";
const [matrix, architecture, hostRunbook, workflow] = await Promise.all([
  readFile(matrixPath, "utf8"),
  readFile(architecturePath, "utf8"),
  readFile(hostRunbookPath, "utf8"),
  readFile(workflowPath, "utf8"),
]);

// Parse only the first cell of Markdown table rows. This avoids counting IDs
// mentioned in prose while accepting all matrix sections, including E2E.
const ids = [...matrix.matchAll(/^\s*\|\s*([A-Z][A-Z0-9]*-\d{3})\s*\|/gm)].map(match => match[1]);
const uniqueIds = new Set(ids);
const requiredPrefixes = ["BASE", "RUN", "ISO", "OS", "AUTH", "PROC", "PUB", "REC", "QUAL", "HOST", "UI", "RELAY", "E2E"];
const missingPrefixes = requiredPrefixes.filter(prefix => !ids.some(id => id.startsWith(prefix + "-")));
const requiredLayers = ["L0", "L1", "L2", "L3", "L4", "L5", "L6"];
const missingLayers = requiredLayers.filter(layer => !architecture.includes(layer));
const requiredJobs = ["python-agent", "application-qa", "dashboard-browser", "worker-runtime", "evidence-ledger", "readiness-gate"];
const missingJobs = requiredJobs.filter(job => !workflow.includes("  " + job + ":"));
const gateNeeds = ["python-agent", "application-qa", "dashboard-browser", "worker-runtime", "evidence-ledger"];
const missingGateDependencies = gateNeeds.filter(job => !workflow.includes("      - " + job));
const hostIds = Array.from({ length: 10 }, (_, index) => "HOST-" + String(index + 1).padStart(3, "0"));
const missingHostCases = hostIds.filter(id => !hostRunbook.includes(id));
const harnesses = [
  "tests/dashboard/dashboard.spec.ts",
  "tests/e2e/dashboard-relay.spec.ts",
  "tests/worker-runtime.test.mjs",
  "agent/tests",
  "scripts/bridge-utils.test.mjs",
  "scripts/build-readiness-ledger.mjs",
  "scripts/build-readiness-ledger.test.mjs",
];
const missingHarnesses = [];
for (const harness of harnesses) {
  try { await access(harness); } catch { missingHarnesses.push(harness); }
}
const fullGraphHarness = "agent/tests/test_full_service_graph_e2e.py";
const hostFixture = "scripts/run-host-acceptance-fixture.sh";
let fullGraphHarnessExists = true;
let hostFixtureExists = true;
try { await access(fullGraphHarness); } catch { fullGraphHarnessExists = false; }
try { await access(hostFixture); } catch { hostFixtureExists = false; }

const ledgerWired = workflow.includes("scripts/build-readiness-ledger.mjs") &&
  workflow.includes("actions/download-artifact@v6") &&
  workflow.includes("actions/upload-artifact@v6") &&
  workflow.includes('ledger.decision !== "GO"');
const workflowPolicyValid = workflow.includes("permissions:") &&
  workflow.includes("contents: read") && workflow.includes("pull_request:") &&
  workflow.includes('"feat/**"') && workflow.includes('"security/**"') && workflow.includes('"test/**"');
const reportWiringValid = workflow.includes("--junitxml=agent-pytest-results.xml") &&
  workflow.includes("test-results/dashboard-junit.xml") &&
  workflow.includes("test-results/worker-runtime-junit.xml");
const hostEvidenceHandoffValid = workflow.includes("host_evidence_json") &&
  workflow.includes("--host-evidence host-acceptance-evidence.json") &&
  hostRunbook.includes("candidate_sha");

const problems = [];
if (!ids.length) problems.push("No Test ID rows found in the canonical matrix.");
if (uniqueIds.size !== ids.length) problems.push("Duplicate Test IDs found in the canonical matrix.");
if (missingPrefixes.length) problems.push("Missing matrix domains: " + missingPrefixes.join(", "));
if (missingLayers.length) problems.push("Missing test layers: " + missingLayers.join(", "));
if (missingJobs.length) problems.push("Missing CI jobs: " + missingJobs.join(", "));
if (missingGateDependencies.length) problems.push("Readiness gate omits jobs: " + missingGateDependencies.join(", "));
if (missingHostCases.length) problems.push("Host runbook cases missing: " + missingHostCases.join(", "));
if (missingHarnesses.length) problems.push("Harness paths missing: " + missingHarnesses.join(", "));
if (!fullGraphHarnessExists) problems.push("Full production service-graph E2E harness is not implemented.");
if (!hostFixtureExists) problems.push("Controlled, fixture-confined target-host acceptance harness is not implemented.");
if (!ledgerWired) problems.push("Commit-bound per-Test-ID evidence ledger is not fully wired into CI.");
if (!reportWiringValid) problems.push("One or more test jobs do not publish the expected machine-readable JUnit report.");
if (!workflowPolicyValid) problems.push("Read-only permissions or required branch/PR triggers are missing.");
if (!hostEvidenceHandoffValid) problems.push("Target-host evidence handoff is not connected to the exact-SHA ledger.");

console.log("Test architecture inventory: " + ids.length + " unique Test IDs");
console.log("Layers: " + requiredLayers.join(", "));
console.log("CI gate dependencies: " + gateNeeds.join(", "));
console.log("Host runbook cases: " + hostIds.length);
console.log("Full service-graph E2E harness: " + (fullGraphHarnessExists ? "present" : "MISSING"));
console.log("Controlled host fixture: " + (hostFixtureExists ? "present" : "MISSING"));
console.log("Machine-readable report wiring: " + (reportWiringValid ? "present" : "MISSING"));
console.log("Commit-bound evidence ledger: " + (ledgerWired ? "wired" : "MISSING"));
if (problems.length) {
  for (const problem of problems) console.error("FAIL: " + problem);
  process.exitCode = 1;
} else {
  console.log("Architecture completeness: PASS");
}

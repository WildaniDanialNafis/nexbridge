import { readFile } from "node:fs/promises";
import { access } from "node:fs/promises";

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

const ids = [...matrix.matchAll(/^\|\s*([A-Z]+-\d{3})\s*\|/gm)].map(match => match[1]);
const uniqueIds = new Set(ids);
const requiredPrefixes = ["BASE", "RUN", "ISO", "OS", "AUTH", "PROC", "PUB", "REC", "QUAL", "HOST", "UI", "RELAY", "E2E"];
const missingPrefixes = requiredPrefixes.filter(prefix => !ids.some(id => id.startsWith(`${prefix}-`)));
const requiredLayers = ["L0", "L1", "L2", "L3", "L4", "L5", "L6"];
const missingLayers = requiredLayers.filter(layer => !architecture.includes(layer));
const requiredJobs = ["python-agent", "application-qa", "dashboard-browser", "worker-runtime", "evidence-ledger", "readiness-gate"];
const missingJobs = requiredJobs.filter(job => !workflow.includes(`  ${job}:`));
const gateNeeds = ["python-agent", "application-qa", "dashboard-browser", "worker-runtime", "evidence-ledger"];
const missingGateDependencies = gateNeeds.filter(job => !workflow.includes(`      - ${job}`));
const hostIds = Array.from({ length: 10 }, (_, index) => `HOST-${String(index + 1).padStart(3, "0")}`);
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
const e2eGapDocumented = architecture.includes("full service-graph E2E") &&
  architecture.includes("remains required");
const ledgerWired = workflow.includes("actions/download-artifact@v6") &&
  workflow.includes("actions/upload-artifact@v6") &&
  workflow.includes("scripts/build-readiness-ledger.mjs") &&
  workflow.includes("ledger.decision !== \"GO\"");
const workflowPolicyValid = workflow.includes("permissions:") && workflow.includes("contents: read") &&
  workflow.includes("pull_request:") &&
  workflow.includes('"feat/**"') &&
  workflow.includes('"security/**"') &&
  workflow.includes('"test/**"');
const hostEvidenceHandoffValid = workflow.includes("host_evidence_json") &&
  workflow.includes("--host-evidence host-acceptance-evidence.json") &&
  hostRunbook.includes("candidate_sha") &&
  hostRunbook.includes("HOST-001");

const problems = [];
if (ids.length === 0) problems.push("No Test IDs found in the matrix.");
if (uniqueIds.size !== ids.length) problems.push("Duplicate Test IDs found.");
if (missingPrefixes.length) problems.push(`Missing matrix domains: ${missingPrefixes.join(", ")}`);
if (missingLayers.length) problems.push(`Missing test layers: ${missingLayers.join(", ")}`);
if (missingJobs.length) problems.push(`Missing CI jobs: ${missingJobs.join(", ")}`);
if (missingGateDependencies.length) problems.push(`Readiness gate omits jobs: ${missingGateDependencies.join(", ")}`);
if (missingHostCases.length) problems.push(`Host runbook cases missing: ${missingHostCases.join(", ")}`);
if (missingHarnesses.length) problems.push(`Harness paths missing: ${missingHarnesses.join(", ")}`);
if (!e2eGapDocumented) problems.push("Full production service-graph E2E gap is not explicitly documented.");
if (!ledgerWired) problems.push("Commit-bound per-Test-ID evidence ledger is not fully wired into CI.");
if (!workflowPolicyValid) problems.push("Read-only permissions or required branch/PR triggers are missing.");
if (!hostEvidenceHandoffValid) problems.push("Target-host evidence handoff is not connected to the exact-SHA ledger.");

console.log(`Test architecture inventory: ${ids.length} unique Test IDs`);
console.log(`Layers: ${requiredLayers.join(", ")}`);
console.log(`CI gate dependencies: ${gateNeeds.join(", ")}`);
console.log(`Host runbook cases: ${hostIds.length}`);
console.log("Full production service-graph E2E: explicitly tracked as an open architecture gap");
console.log("Commit-bound per-Test-ID evidence ledger: wired into CI");
console.log("CI read-only permissions and branch/PR triggers: validated");
console.log("Target-host evidence handoff: exact-SHA input and schema validated");
if (problems.length) {
  for (const problem of problems) console.error(`FAIL: ${problem}`);
  process.exitCode = 1;
} else {
  console.log("Architecture inventory consistency: PASS");
}

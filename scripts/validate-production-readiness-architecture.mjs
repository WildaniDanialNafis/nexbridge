import { readFile, access, readdir } from "node:fs/promises";
import { spawnSync } from "node:child_process";

const matrixPath = "docs/PRODUCTION_READINESS_TEST_MATRIX.md";
const architecturePath = "docs/PRODUCTION_READINESS_TEST_ARCHITECTURE.md";
const hostRunbookPath = "docs/PRODUCTION_READINESS_HOST_TESTS.md";
const workflowPath = ".github/workflows/production-readiness.yml";
const hostVerificationScriptPath = "scripts/verify-host-acceptance-event.sh";
const trustedHostWorkflowPath = ".github/workflows/trusted-host-acceptance.yml";
const trustedHostInventoryPath = ".github/workflows/trusted-host-inventory.yml";
const provisionerPath = "scripts/provision-host-acceptance.sh";
const componentGoBuilderPath = "scripts/build-component-go-evidence.mjs";
const componentGoValidatorPath = "scripts/validate-component-go-evidence.mjs";
const componentGoTestPath = "scripts/validate-component-go-evidence.test.mjs";
const [matrix, architecture, hostRunbook, workflow, hostVerificationScript, trustedHostWorkflow, trustedHostInventory, provisioner, componentGoBuilder, componentGoValidator, componentGoTests] = await Promise.all([
  readFile(matrixPath, "utf8"),
  readFile(architecturePath, "utf8"),
  readFile(hostRunbookPath, "utf8"),
  readFile(workflowPath, "utf8"),
  readFile(hostVerificationScriptPath, "utf8"),
  readFile(trustedHostWorkflowPath, "utf8"),
  readFile(trustedHostInventoryPath, "utf8"),
  readFile(provisionerPath, "utf8"),
  readFile(componentGoBuilderPath, "utf8"),
  readFile(componentGoValidatorPath, "utf8"),
  readFile(componentGoTestPath, "utf8"),
]);

const hostDispatchVerifier = hostVerificationScript;

// Parse only the first cell of Markdown table rows. This avoids counting IDs
// mentioned in prose while accepting all matrix sections, including E2E.
const ids = [...matrix.matchAll(/^\s*\|\s*([A-Z][A-Z0-9]*-\d{3})\s*\|/gm)].map(match => match[1]);
const uniqueIds = new Set(ids);
const requiredPrefixes = ["BASE", "RUN", "ISO", "OS", "AUTH", "PROC", "PUB", "REC", "QUAL", "HOST", "UI", "RELAY", "E2E"];
const missingPrefixes = requiredPrefixes.filter(prefix => !ids.some(id => id.startsWith(prefix + "-")));
const requiredLayers = ["L0", "L1", "L2", "L3", "L4", "L5", "L6"];
const missingLayers = requiredLayers.filter(layer => !architecture.includes(layer));
const requiredJobs = ["architecture-validation", "python-agent", "application-qa", "dashboard-browser", "worker-runtime", "full-service-graph-e2e", "linux-host-verification", "main-trusted-host-dispatch", "host-fixture-validation", "evidence-ledger", "readiness-gate"];
const missingJobs = requiredJobs.filter(job => !workflow.includes("  " + job + ":"));
const gateNeeds = ["architecture-validation", "python-agent", "application-qa", "dashboard-browser", "worker-runtime", "full-service-graph-e2e", "linux-host-verification", "main-trusted-host-dispatch", "host-fixture-validation", "evidence-ledger"];
const missingGateDependencies = gateNeeds.filter(job => !workflow.includes("      - " + job));
const evidenceLedgerJob = workflow.match(/  evidence-ledger:\n([\s\S]*?)(?=\n  [a-z0-9-]+:\n|$)/)?.[1] ?? "";
const evidenceLedgerNeedsDispatch = evidenceLedgerJob.includes("      - main-trusted-host-dispatch");
const hostIds = Array.from({ length: 10 }, (_, index) => "HOST-" + String(index + 1).padStart(3, "0"));
const missingHostCases = hostIds.filter(id => !hostRunbook.includes(id));
const harnesses = [
  "tests/dashboard/dashboard.spec.ts",
  "tests/e2e/dashboard-relay.spec.ts",
  "tests/worker-runtime.test.mjs",
  "agent/tests",
  "scripts/bridge-utils.test.mjs",
  "scripts/build-readiness-ledger.mjs",
  "scripts/parse-junit-reports.py",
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
  workflow.includes("gh run download") &&
  workflow.includes("actions/upload-artifact@v7.0.2") &&
  workflow.includes('ledger.decision !== "GO"');
const mainDispatchJob = workflow.match(/  main-trusted-host-dispatch:\n([\s\S]*?)(?=\n  [a-z0-9-]+:\n|$)/)?.[1] ?? "";
const privilegedDispatchActionsPinned =
  mainDispatchJob.includes("actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1") &&
  mainDispatchJob.includes("actions/setup-node@8fccf151e3ba8038c300f83b40c8fd1e94f9c5ce") &&
  mainDispatchJob.includes("actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9") &&
  !/uses:\s*actions\/[^@\s]+@v[0-9]/.test(mainDispatchJob);
const workflowPolicyValid = workflow.includes("permissions:") &&
  workflow.includes("contents: read") && workflow.includes("pull_request:") &&
  workflow.includes('"feat/**"') && workflow.includes('"security/**"') && workflow.includes('"test/**"') &&
  /linux-host-verification:\s*\n[\s\S]*?permissions:\s*\n\s+actions:\s*read\s*\n\s+contents:\s*read/.test(workflow) &&
  /main-trusted-host-dispatch:\s*\n\s+name: Dispatch candidate-bound trusted host acceptance\s*\n\s+if: \$\{\{ github\.event_name == 'push' && github\.ref == 'refs\/heads\/main' && github\.actor == 'WildaniDanialNafis' \}\}\s*\n\s+permissions:\s*\n\s+actions:\s*write\s*\n\s+contents:\s*read/.test(workflow) &&
  workflow.includes("if: ${{ !(github.event_name == 'push' && github.ref == 'refs/heads/main' && github.actor == 'WildaniDanialNafis') }}") &&
  /linux-host-verification:\s*\n[\s\S]*?runs-on: ubuntu-24\.04/.test(workflow) &&
  privilegedDispatchActionsPinned &&
  (workflow.match(/^\s+actions:\s*write\s*$/gm) ?? []).length === 1 &&
  !/contents:\s*write|pull-requests:\s*write|id-token:\s*write/.test(workflow);
const reportWiringValid = workflow.includes("--junitxml=agent-pytest-results.xml") &&
  workflow.includes("test-results/dashboard-junit.xml") &&
  workflow.includes("test-results/worker-runtime-junit.xml") &&
  workflow.includes("python-agent-evidence.json") &&
  workflow.includes("dashboard-browser-evidence.json") &&
  workflow.includes("worker-runtime-evidence.json") &&
  workflow.includes("application-quality-evidence.json") &&
  workflow.includes("full-service-graph-e2e-evidence.json") &&
  workflow.includes("--require-manifests");
const hostEvidenceHandoffValid = workflow.includes("host_evidence_json") &&
  workflow.includes("--host-evidence host-acceptance-evidence.json") &&
  hostRunbook.includes("candidate_sha");
const hostJobScopedHandoffValid = hostVerificationScript.includes('TRUSTED_HOST_BRANCH="main"') &&
  hostVerificationScript.includes('-f "ref=main"') &&
  !hostVerificationScript.includes("sudo -n") &&
  hostVerificationScript.includes("HOST_CONCLUSION=") &&
  hostVerificationScript.includes('select(.name == "Verify trusted target-host acceptance")') &&
  hostVerificationScript.includes(".conclusion") &&
  hostVerificationScript.includes('"workflow_dispatch"') &&
  hostVerificationScript.includes(".head_sha") &&
  !hostVerificationScript.includes("RUN_CONCLUSION != \"success\"");
const automatedHostDispatchValid = hostVerificationScript.includes('TRUSTED_WORKFLOW="trusted-host-acceptance.yml"') &&
  hostVerificationScript.includes('TRUSTED_HOST_BRANCH="main"') &&
  hostVerificationScript.includes('-f "ref=main"') &&
  hostVerificationScript.includes('inputs[candidate_sha]') &&
  hostVerificationScript.includes("RUN_STATUS") &&
  hostVerificationScript.includes("return_run_details=true") &&
  hostVerificationScript.includes("BEFORE_RUN_IDS") &&
  hostVerificationScript.includes("event=workflow_dispatch") &&
  hostVerificationScript.includes(".display_title") &&
  hostVerificationScript.includes(".workflow_run_id") &&
  hostVerificationScript.includes('linux-host-verification-${CANDIDATE_SHA}');
const trustedHostInventoryValid = trustedHostInventory.includes("branches:\n      - main") &&
  trustedHostInventory.includes("if: github.ref == 'refs/heads/main' && github.actor == 'WildaniDanialNafis'") &&
  trustedHostInventory.includes("actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1") &&
  trustedHostInventory.includes("ref: ${{ github.ref }}") &&
  trustedHostInventory.includes("fetch-depth: 0") &&
  trustedHostInventory.includes("actions/upload-artifact@b7c566a772e6b6bfb58ed0dc250532a479d7789f") &&
  trustedHostInventory.includes("persist-credentials: false") &&
  trustedHostInventory.includes('test "$(git rev-parse HEAD)" = "$GITHUB_SHA"') &&
  !trustedHostInventory.includes("GITHUB_WORKFLOW_SHA") &&
  !trustedHostInventory.includes("test/go-decision-contract");
const componentGoContractValid =
  componentGoBuilder.includes("runner_environment === \"self-hosted\"") &&
  componentGoBuilder.includes("agent-host-acceptance") &&
  componentGoBuilder.includes("HOST-003") &&
  componentGoValidator.includes("--require-go") &&
  componentGoValidator.includes("createHash(\"sha256\")") &&
  componentGoTests.includes("COMP-GO-001") &&
  componentGoTests.includes("COMP-GO-004") &&
  trustedHostWorkflow.includes("Verify self-hosted Runner identity and service") &&
  trustedHostWorkflow.includes("actions.runner.WildaniDanialNafis-nexbridge.nafis.service") &&
  trustedHostWorkflow.includes("Run complete Agent suite on trusted Ubuntu host") &&
  trustedHostWorkflow.includes("Build candidate-bound component GO evidence") &&
  trustedHostWorkflow.includes("component-go-evidence.json") &&
  hostDispatchVerifier.includes("host-attestation/component-go-evidence.json") &&
  hostDispatchVerifier.includes("component-go-evidence.json") &&
  workflow.includes("component-go-evidence.json") &&
  workflow.includes("node scripts/validate-component-go-evidence.mjs") &&
  workflow.includes("node --test scripts/validate-component-go-evidence.test.mjs");
const trustedHostWorkflowValid = trustedHostWorkflow.includes("workflow_dispatch:") &&
  trustedHostWorkflow.includes("candidate_sha:") &&
  trustedHostWorkflow.includes("runs-on: [self-hosted, linux, x64]") &&
  trustedHostWorkflow.includes("github.ref == 'refs/heads/main'") &&
  trustedHostWorkflow.includes("ref: ${{ inputs.candidate_sha }}") &&
  trustedHostWorkflow.includes('require_equal "Dispatch event SHA" "$GITHUB_SHA" "$CANDIDATE_SHA"') &&
  trustedHostWorkflow.includes('require_equal "Dispatch candidate/current main" "$GITHUB_SHA" "$MAIN_SHA"') &&
  trustedHostWorkflow.includes("GITHUB_WORKFLOW_SHA") &&
  trustedHostWorkflow.includes("git fetch --no-tags origin main") &&
  trustedHostWorkflow.includes('require_ancestor "Candidate commit" "$CANDIDATE_SHA" "$MAIN_SHA"') &&
  trustedHostWorkflow.includes('require_commit "Workflow source SHA" "$GITHUB_WORKFLOW_SHA"') &&
  trustedHostWorkflow.includes('SOURCE_WORKFLOW_BLOB="$(git rev-parse "$GITHUB_WORKFLOW_SHA:.github/workflows/trusted-host-acceptance.yml")"') &&
  trustedHostWorkflow.includes('require_equal "Workflow source file blob" "$SOURCE_WORKFLOW_BLOB" "$CANDIDATE_WORKFLOW_BLOB"') &&
  !trustedHostWorkflow.includes('git merge-base --is-ancestor "$GITHUB_WORKFLOW_SHA" "$MAIN_SHA"') &&
  trustedHostWorkflow.includes("persist-credentials: false") &&
  trustedHostWorkflow.includes("FETCH_HEAD") &&
  trustedHostWorkflow.includes("actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1") &&
  trustedHostWorkflow.includes("actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0") &&
  trustedHostWorkflow.includes("actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9") &&
  !trustedHostWorkflow.includes("security/pinned-root-host-bootstrap") &&
  (() => {
    const workflowPin = trustedHostWorkflow.match(/EXPECTED_ROOT_CONTROLLER_BLOB:\s*([0-9a-f]{64})/)?.[1];
    const provisionerPin = provisioner.match(/HELPER_GIT_BLOB_SHA256="([0-9a-f]{64})"/)?.[1];
    return Boolean(workflowPin && provisionerPin && workflowPin === provisionerPin);
  })() &&
  trustedHostWorkflow.includes("sudo -n /usr/local/libexec/nexbridge-host-acceptance") &&
  trustedHostWorkflow.includes("linux-host-verification-${{ inputs.candidate_sha }}");

// Only explicit IDs in test declarations count as executable coverage.
// IDs in comments, fixtures, documentation, validators and ledger tests do not.
async function sourceFiles(directory) {
  let entries;
  try { entries = await readdir(directory, { withFileTypes: true }); }
  catch { return []; }
  const files = [];
  for (const entry of entries) {
    const full = directory + "/" + entry.name;
    if (entry.isDirectory()) files.push(...await sourceFiles(full));
    else if (entry.isFile() && /\.(?:py|mjs|js|ts|tsx)$/.test(entry.name)) files.push(full);
  }
  return files;
}
const executableFiles = (await Promise.all(["agent/tests", "tests"].map(sourceFiles))).flat();
const executableIds = new Set();
const pythonFiles = executableFiles.filter(file => file.endsWith(".py"));
const javascriptFiles = executableFiles.filter(file => !file.endsWith(".py"));
for (const file of javascriptFiles) {
  const source = await readFile(file, "utf8");
  // JavaScript, Node and Playwright: the stable ID must lead the test title.
  for (const match of source.matchAll(/\b(?:test|it)\s*\(\s*["']([A-Z][A-Z0-9]*-\d{3})\b/g)) {
    executableIds.add(match[1]);
  }
}
// Parse Python syntax instead of scanning function bodies with a fragile regex.
// Only a function docstring whose complete value is TEST-ID: <id> is accepted.
if (pythonFiles.length) {
  const python = [
    "import ast, re, sys",
    "pattern = re.compile(r'^TEST-ID:\\s*([A-Z][A-Z0-9]*-\\d{3})$')",
    "for filename in sys.argv[1:]:",
    "    with open(filename, encoding='utf-8') as stream:",
    "        tree = ast.parse(stream.read(), filename=filename)",
    "    for node in ast.walk(tree):",
    "        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith('test_'):",
    "            doc = ast.get_docstring(node, clean=False)",
    "            match = pattern.fullmatch(doc.strip()) if doc else None",
    "            if match:",
    "                print(match.group(1))",
  ].join("\n");
  const parsed = spawnSync("python3", ["-c", python, ...pythonFiles], { encoding: "utf8" });
  if (parsed.error || parsed.status !== 0) {
    throw new Error("Python AST test-ID discovery failed: " + (parsed.stderr || parsed.error?.message || "unknown error"));
  }
  for (const id of parsed.stdout.split(/\r?\n/).filter(Boolean)) executableIds.add(id);
}
const unboundIds = ids.filter(testId => !hostIds.includes(testId) && !executableIds.has(testId));
const fullGraphText = fullGraphHarnessExists ? await readFile(fullGraphHarness, "utf8") : "";
const missingGraphCases = ["E2E-003", "E2E-004", "E2E-005", "E2E-006", "E2E-007", "E2E-008", "E2E-009", "E2E-010"]
  .filter(testId => !new RegExp("\\b" + testId + "\\b").test(fullGraphText));
const hostFixtureText = hostFixtureExists ? await readFile(hostFixture, "utf8") : "";
const missingFixtureCases = hostIds.filter(testId => !new RegExp("\\b" + testId + "\\b").test(hostFixtureText));
const hostFixtureJob = workflow.match(/  host-fixture-validation:\n([\s\S]*?)(?=\n  [a-z0-9-]+:\n|$)/)?.[1] ?? "";
const hostJobWired = hostFixtureJob.includes("runs-on: ubuntu-24.04") &&
  hostFixtureJob.includes("bash scripts/run-host-acceptance-fixture.sh --preflight-only") &&
  workflow.includes("      - host-fixture-validation");
const graphJobWired = workflow.includes("test_full_service_graph_e2e.py");

const problems = [];
if (unboundIds.length) problems.push("Test IDs without explicit executable-source mapping: " + unboundIds.join(", "));
if (missingGraphCases.length) problems.push("Full service-graph harness lacks explicit cases: " + missingGraphCases.join(", "));
if (missingFixtureCases.length) problems.push("Host fixture lacks explicit cases: " + missingFixtureCases.join(", "));
if (!graphJobWired) problems.push("Full service-graph harness is not executed by a dedicated CI job.");
if (!hostJobWired) problems.push("Host fixture is not executed by a dedicated Linux CI job.");
if (!ids.length) problems.push("No Test ID rows found in the canonical matrix.");
if (uniqueIds.size !== ids.length) problems.push("Duplicate Test IDs found in the canonical matrix.");
if (missingPrefixes.length) problems.push("Missing matrix domains: " + missingPrefixes.join(", "));
if (missingLayers.length) problems.push("Missing test layers: " + missingLayers.join(", "));
if (missingJobs.length) problems.push("Missing CI jobs: " + missingJobs.join(", "));
if (missingGateDependencies.length) problems.push("Readiness gate omits jobs: " + missingGateDependencies.join(", "));
if (!evidenceLedgerNeedsDispatch) problems.push("Commit-bound evidence ledger does not wait for the main trusted-host dispatch job.");
if (missingHostCases.length) problems.push("Host runbook cases missing: " + missingHostCases.join(", "));
if (missingHarnesses.length) problems.push("Harness paths missing: " + missingHarnesses.join(", "));
if (!fullGraphHarnessExists) problems.push("Full production service-graph E2E harness is not implemented.");
if (!hostFixtureExists) problems.push("Controlled, fixture-confined target-host acceptance harness is not implemented.");
if (!ledgerWired) problems.push("Commit-bound per-Test-ID evidence ledger is not fully wired into CI.");
if (!reportWiringValid) problems.push("One or more test jobs do not publish the expected machine-readable JUnit report.");
if (!workflowPolicyValid) problems.push("Read-only permissions, required branch/PR triggers, or pinned privileged dispatch actions are missing.");
if (!hostEvidenceHandoffValid) problems.push("Target-host evidence handoff is not connected to the exact-SHA ledger.");
if (!hostJobScopedHandoffValid) problems.push("Trusted host evidence handoff must validate the exact-SHA dispatched run identity and dedicated host job conclusion.");
if (!automatedHostDispatchValid) problems.push("Main readiness workflow does not automatically dispatch and await candidate-bound trusted host acceptance.");
if (!trustedHostWorkflowValid) problems.push("Trusted host workflow is missing exact-candidate checkout, pinned root-controller verification, or candidate-bound evidence upload.");
if (!componentGoContractValid) problems.push("Runner, Agent, Executor and integration component GO evidence is not fully wired to trusted-host acceptance and the production ledger.");
if (!trustedHostInventoryValid) problems.push("Trusted host inventory must run only on protected main with pinned actions and exact-SHA checkout.");

console.log("Test architecture inventory: " + ids.length + " unique Test IDs");
console.log("Layers: " + requiredLayers.join(", "));
console.log("CI gate dependencies: " + gateNeeds.join(", "));
console.log("Host runbook cases: " + hostIds.length);
console.log("Test IDs explicitly referenced by executable sources: " + executableIds.size + "/" + ids.length);
console.log("Full service-graph E2E harness: " + (fullGraphHarnessExists ? "present" : "MISSING"));
console.log("Controlled host fixture: " + (hostFixtureExists ? "present" : "MISSING"));
console.log("Runner/Agent/Executor component GO contract: " + (componentGoContractValid ? "wired" : "MISSING"));
console.log("Machine-readable report wiring: " + (reportWiringValid ? "present" : "MISSING"));
console.log("Commit-bound evidence ledger: " + (ledgerWired ? "wired" : "MISSING"));
if (problems.length) {
  for (const problem of problems) console.error("FAIL: " + problem);
  process.exitCode = 1;
} else {
  console.log("Architecture completeness: PASS");
}

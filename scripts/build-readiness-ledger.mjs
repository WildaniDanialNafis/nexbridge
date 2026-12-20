import { readFile, mkdir, writeFile, access } from "node:fs/promises";
import { createHash } from "node:crypto";
import path from "node:path";
import { spawnSync } from "node:child_process";

const args = process.argv.slice(2);
function option(name, fallback) {
  const index = args.indexOf(name);
  return index === -1 ? fallback : args[index + 1];
}
const matrixPath = option("--matrix", "docs/PRODUCTION_READINESS_TEST_MATRIX.md");
const reportsRoot = option("--reports", "test-results");
const outputPath = option("--output", "test-results/production-readiness-ledger.json");
const hostEvidencePath = option("--host-evidence", process.env.READINESS_HOST_EVIDENCE ?? "");
const candidateSha = process.env.GITHUB_SHA ?? option("--sha", "");
if (!/^[a-f0-9]{40,64}$/i.test(candidateSha)) {
  throw new Error("A full candidate commit SHA is required via GITHUB_SHA or --sha.");
}

const matrix = await readFile(matrixPath, "utf8");
const rows = [...matrix.matchAll(/^\|\s*([A-Z][A-Z0-9]*-\d{3})\s*\|\s*(Critical|High|Medium|Low)\s*\|\s*([^|]+)\|\s*([^|]+)\|/gm)];
if (!rows.length) throw new Error("No Test ID rows were found in the production readiness matrix.");
const matrixIds = new Set(rows.map(row => row[1]));
if (matrixIds.size !== rows.length) throw new Error("Duplicate Test IDs exist in the production readiness matrix.");

const parser = spawnSync("python3", ["scripts/parse-junit-reports.py", reportsRoot], { encoding: "utf8" });
if (parser.error) throw parser.error;
if (parser.status !== 0) {
  throw new Error("JUnit report parsing failed: " + (parser.stderr || parser.stdout || "unknown parser error"));
}
const parsedReports = JSON.parse(parser.stdout);
const reportFiles = parsedReports.reportFiles;
const reportCases = parsedReports.reportCases;

if (args.includes("--require-manifests")) {
  const expectedManifests = {
    "python-agent-evidence.json": { job: "python-agent", report: "agent-pytest-results.xml" },
    "dashboard-browser-evidence.json": { job: "dashboard-browser", report: "test-results/dashboard-junit.xml" },
    "worker-runtime-evidence.json": { job: "worker-runtime", report: "test-results/worker-runtime-junit.xml" },
  };
  const manifestNames = Object.keys(expectedManifests);
  const manifests = [];
  for (const name of manifestNames) {
    let manifest;
    try {
      manifest = JSON.parse(await readFile(path.join(reportsRoot, name), "utf8"));
    } catch (error) {
      throw new Error("Required report provenance manifest is missing or invalid: " + name + " (" + error.message + ")");
    }
    if (manifest.schema_version !== 2 || manifest.candidate_sha !== candidateSha) {
      throw new Error("Report provenance manifest has an unsupported schema or stale candidate SHA: " + name);
    }
    const runIdentity = {
      repository: process.env.GITHUB_REPOSITORY,
      workflow: process.env.GITHUB_WORKFLOW,
      workflow_sha: process.env.GITHUB_WORKFLOW_SHA,
      run_id: process.env.GITHUB_RUN_ID,
      run_attempt: process.env.GITHUB_RUN_ATTEMPT,
    };
    for (const [field, expected] of Object.entries(runIdentity)) {
      if (!expected || manifest[field] !== expected) {
        throw new Error("Report provenance " + field + " does not match this workflow run: " + name);
      }
    }
    if (manifest.job_id !== manifest.job ||
        manifest.runner_environment !== "github-hosted" ||
        typeof manifest.runner_os !== "string" || !manifest.runner_os ||
        typeof manifest.runner_arch !== "string" || !manifest.runner_arch) {
      throw new Error("Report provenance job or runner identity is invalid: " + name);
    }
    if (!manifest.report_sha256 || typeof manifest.report_sha256 !== "object" ||
        Array.isArray(manifest.report_sha256)) {
      throw new Error("Report provenance is missing report content digests: " + name);
    }
    if (manifest.job !== expectedManifests[name].job ||
        !Array.isArray(manifest.reports) ||
        manifest.reports.length !== 1 ||
        manifest.reports[0] !== expectedManifests[name].report) {
      throw new Error("Report provenance manifest does not match its expected job/report contract: " + name);
    }
    manifests.push(manifest);
  }
  const expectedJobs = ["dashboard-browser", "python-agent", "worker-runtime"];
  const actualJobs = manifests.map(item => item.job).sort();
  if (JSON.stringify(actualJobs) !== JSON.stringify(expectedJobs)) {
    throw new Error("Report provenance manifests do not cover the exact required test jobs.");
  }
  const declaredReports = new Set();
  for (const manifest of manifests) {
    for (const report of manifest.reports) {
      if (typeof report !== "string" || path.isAbsolute(report) || report.split(/[\\/]/).includes("..")) {
        throw new Error("Report provenance contains an unsafe report path.");
      }
      const fullPath = path.resolve(reportsRoot, report);
      const rootPath = path.resolve(reportsRoot) + path.sep;
      if (!fullPath.startsWith(rootPath)) throw new Error("Report provenance path escapes the report directory.");
      try { await access(fullPath); }
      catch { throw new Error("A report declared by provenance is missing: " + report); }
      const expectedDigest = manifest.report_sha256[report];
      if (typeof expectedDigest !== "string" || !/^[a-f0-9]{64}$/.test(expectedDigest)) {
        throw new Error("Report provenance has no valid SHA-256 digest for: " + report);
      }
      const actualDigest = createHash("sha256").update(await readFile(fullPath)).digest("hex");
      if (actualDigest !== expectedDigest) {
        throw new Error("JUnit report content digest does not match provenance: " + report);
      }
      declaredReports.add(fullPath);
    }
  }
  const parsedPaths = new Set(reportFiles.map(file => path.resolve(file)));
  for (const report of declaredReports) {
    if (!parsedPaths.has(report)) throw new Error("A provenance report was not parsed as JUnit XML: " + report);
  }
  for (const report of parsedPaths) {
    if (!declaredReports.has(report)) throw new Error("JUnit report has no matching SHA-bound provenance manifest: " + report);
  }
}
const reportedIds = new Set(reportCases.flatMap(item => item.taggedIds));
const unknownReportIds = [...reportedIds].filter(testId => !matrixIds.has(testId));
if (unknownReportIds.length) {
  throw new Error(`JUnit reports contain Test IDs absent from the canonical matrix: ${unknownReportIds.join(", ")}`);
}

let hostRecords = {};
if (hostEvidencePath) {
  const evidence = JSON.parse(await readFile(hostEvidencePath, "utf8"));
  if (evidence.candidate_sha !== candidateSha) {
    throw new Error("Host evidence candidate_sha does not match this exact candidate.");
  }
  if (!Array.isArray(evidence.cases)) throw new Error("Host evidence must contain a cases array.");
  for (const item of evidence.cases) {
    if (!/^HOST-\d{3}$/.test(item.test_id) || !matrixIds.has(item.test_id) ||
        !["PASS", "FAIL", "BLOCKED", "NOT RUN"].includes(item.status)) {
      throw new Error("Host evidence contains an invalid Test ID or status.");
    }
    if (hostRecords[item.test_id]) throw new Error(`Duplicate host evidence: ${item.test_id}`);
    if (item.status === "PASS" && (!item.evidence || !item.timestamp || !item.environment)) {
      throw new Error(`Host PASS requires evidence, timestamp and environment: ${item.test_id}`);
    }
    if (item.status === "PASS" && Number.isNaN(Date.parse(item.timestamp))) {
      throw new Error(`Host PASS timestamp is invalid: ${item.test_id}`);
    }
    hostRecords[item.test_id] = item;
  }
}

const entries = rows.map((row) => {
  const [, testId, priority, requirement, coverage] = row;
  const host = hostRecords[testId];
  const matching = reportCases.filter(item => item.taggedIds.includes(testId));
  let status = "NOT RUN";
  let evidence = [];
  let reason = "No JUnit testcase explicitly tagged with this Test ID was found; job-level success is not test evidence.";
  if (testId.startsWith("HOST-")) {
    status = host?.status ?? "BLOCKED";
    evidence = host?.evidence ? [host.evidence] : [];
    reason = host?.reason ?? "Target Ubuntu host evidence has not been supplied for this candidate SHA.";
  } else if (matching.length) {
    evidence = [...new Set(matching.map(item => item.file))];
    if (matching.some(item => item.failed)) {
      status = "FAIL";
      reason = "At least one explicitly tagged JUnit testcase contains a failure or error.";
    } else if (matching.some(item => item.skipped)) {
      status = "NOT RUN";
      reason = "At least one explicitly tagged JUnit testcase was skipped.";
    } else {
      status = "PASS";
      reason = "All explicitly tagged JUnit testcases passed.";
    }
  }
  return { test_id: testId, priority, requirement: requirement.trim(), declared_coverage: coverage.trim(), status, evidence, reason };
});

const unmappedTestcases = reportCases
  .filter(item => item.taggedIds.length === 0)
  .map(item => ({
    report: item.file,
    suite: item.classname,
    testcase: item.name,
    status: item.failed ? "FAIL" : item.skipped ? "NOT RUN" : "EXECUTED_UNMAPPED",
    reason: "JUnit testcase has no explicit canonical Test ID; retained for diagnostics but excluded from requirement coverage.",
  }));
const mappedTestcaseCount = reportCases.length - unmappedTestcases.length;

const mandatory = entries.filter(item => item.priority === "Critical" || item.priority === "High");
const counts = Object.fromEntries(["PASS", "FAIL", "BLOCKED", "NOT RUN"].map(status => [status, entries.filter(item => item.status === status).length]));
const decision = mandatory.every(item => item.status === "PASS") ? "GO" : "NO-GO";
const ledger = {
  schema_version: 2,
  candidate_sha: candidateSha,
  generated_at: new Date().toISOString(),
  decision,
  rule: "GO requires every Critical and High Test ID to have explicit passing testcase evidence or validated exact-SHA host evidence. CI job success, report-file existence, skipped tests and missing evidence never count as PASS.",
  inventory_count: entries.length,
  mandatory_count: mandatory.length,
  counts,
  entries,
  report_files: reportFiles,
  execution_summary: {
    junit_testcase_count: reportCases.length,
    mapped_testcase_count: mappedTestcaseCount,
    unmapped_testcase_count: unmappedTestcases.length,
  },
  unmapped_testcases: unmappedTestcases,
};
await mkdir(path.dirname(outputPath), { recursive: true });
await writeFile(outputPath, `${JSON.stringify(ledger, null, 2)}\n`);
console.log(`Production decision: ${decision}`);
console.log(`Candidate SHA: ${candidateSha}`);
console.log(`Inventory: ${entries.length}; mandatory: ${mandatory.length}`);
for (const [status, count] of Object.entries(counts)) console.log(`${status}: ${count}`);
console.log(`JUnit testcases: ${reportCases.length}; mapped: ${mappedTestcaseCount}; unmapped: ${unmappedTestcases.length}`);
console.log(`Evidence ledger: ${outputPath}`);

import { readFile, readdir, mkdir, writeFile } from "node:fs/promises";
import path from "node:path";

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
const jobResults = JSON.parse(process.env.READINESS_JOB_RESULTS ?? "{}");
if (!/^[a-f0-9]{40,64}$/i.test(candidateSha)) {
  throw new Error("A full candidate commit SHA is required via GITHUB_SHA or --sha.");
}

const matrix = await readFile(matrixPath, "utf8");
const rows = [...matrix.matchAll(/^\|\s*([A-Z]+-\d{3})\s*\|\s*(Critical|High|Medium|Low)\s*\|\s*([^|]+)\|\s*([^|]+)\|/gm)];
if (!rows.length) throw new Error("No Test ID rows were found in the production readiness matrix.");
const matrixIds = new Set(rows.map(row => row[1]));
if (matrixIds.size !== rows.length) throw new Error("Duplicate Test IDs exist in the production readiness matrix.");

async function collectXmlFiles(target) {
  let info;
  try { info = await readdir(target, { withFileTypes: true }); }
  catch { return []; }
  const files = [];
  for (const entry of info) {
    const full = path.join(target, entry.name);
    if (entry.isDirectory()) files.push(...await collectXmlFiles(full));
    else if (entry.isFile() && entry.name.toLowerCase().endsWith(".xml")) files.push(full);
  }
  return files;
}
const reportFiles = await collectXmlFiles(reportsRoot);
const reportCases = [];
for (const file of reportFiles) {
  const xml = await readFile(file, "utf8");
  for (const match of xml.matchAll(/<testcase\b([^>]*?)(?:\/>|>([\s\S]*?)<\/testcase>)/g)) {
    const attrs = match[1];
    const body = match[2] ?? "";
    const name = attrs.match(/\bname="([^"]*)"/)?.[1] ?? "";
    const classname = attrs.match(/\bclassname="([^"]*)"/)?.[1] ?? "";
    reportCases.push({
      file,
      name,
      classname,
      identity: `${classname} ${name}`,
      failed: /<(failure|error)\b/.test(body),
      skipped: /<skipped\b/.test(body),
    });
  }
}

const reportedIds = new Set(reportCases.flatMap(test => test.identity.match(/[A-Z]+-\\d{3}/g) ?? []));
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
    if (!/^HOST-\d{3}$/.test(item.test_id) || !matrixIds.has(item.test_id) || !["PASS", "FAIL", "BLOCKED", "NOT RUN"].includes(item.status)) {
      throw new Error("Host evidence contains an invalid Test ID or status.");
    }
    if (hostRecords[item.test_id]) throw new Error(`Duplicate host evidence: ${item.test_id}`);
    if (item.status === "PASS" && (!item.evidence || !item.timestamp || !item.environment)) {
      throw new Error(`Host PASS requires evidence, timestamp and environment: ${item.test_id}`);
    }
    hostRecords[item.test_id] = item;
  }
}

const jobEvidenceMap = {
  "BASE-008": ["application-qa", "qa_result"],
  "BASE-009": ["python-agent", "compile_result"],
  "BASE-010": ["application-qa", "lint_result"],
  "QUAL-001": ["application-qa", "qa_result"],
  "QUAL-002": ["python-agent", "pytest_result"],
  "QUAL-003": ["python-agent", "compile_result"],
  "QUAL-004": ["application-qa", "lint_result"],
  "QUAL-005": ["application-qa", "qa_result"],
  "QUAL-006": ["application-qa", "audit_result"],
  "QUAL-008": ["application-qa", "qa_result"],
  "QUAL-009": ["application-qa", "qa_result"],
};
function jobStatus(jobName, outputName) {
  const outcome = jobResults[jobName]?.outputs?.[outputName];
  if (outcome === "success") return "PASS";
  if (outcome === "failure") return "FAIL";
  return "NOT RUN";
}

const entries = rows.map((row) => {
  const [, testId, priority, requirement, coverage] = row;
  const host = hostRecords[testId];
  const matching = reportCases.filter(test => new RegExp(`(?:^|[^A-Z0-9])${testId}(?:$|[^A-Z0-9])`).test(test.identity));
  let status = "NOT RUN";
  let evidence = [];
  let reason = "No JUnit testcase explicitly tagged with this Test ID was found.";
  if (testId.startsWith("HOST-")) {
    status = host?.status ?? "BLOCKED";
    evidence = host?.evidence ? [host.evidence] : [];
    reason = host?.reason ?? "Target Ubuntu host evidence has not been supplied for this candidate SHA.";
  } else if (matching.length) {
    evidence = [...new Set(matching.map(test => test.file))];
    if (matching.some(test => test.failed)) {
      status = "FAIL";
      reason = "At least one tagged JUnit testcase contains a failure or error.";
    } else if (matching.some(test => test.skipped)) {
      status = "NOT RUN";
      reason = "At least one tagged JUnit testcase was skipped.";
    } else {
      status = "PASS";
      reason = "All matching tagged JUnit testcases passed.";
    }
  } else if (jobEvidenceMap[testId]) {
    const [jobName, outputName] = jobEvidenceMap[testId];
    status = jobStatus(jobName, outputName);
    evidence = status === "NOT RUN" ? [] : [`GitHub Actions job ${jobName} step ${outputName}`];
    reason = `Status derived from the named CI step outcome: ${status}.`;
  } else if (testId === "QUAL-010" && reportFiles.length > 0) {
    status = "PASS";
    evidence = ["production-readiness-ledger.json", ...reportFiles];
    reason = "Machine-readable test reports were aggregated and bound to the validated full candidate commit SHA.";
  }
  return { test_id: testId, priority, requirement: requirement.trim(), declared_coverage: coverage.trim(), status, evidence, reason };
});

const mandatory = entries.filter(item => item.priority === "Critical" || item.priority === "High");
const counts = Object.fromEntries(["PASS", "FAIL", "BLOCKED", "NOT RUN"].map(status => [status, entries.filter(item => item.status === status).length]));
const decision = mandatory.every(item => item.status === "PASS") ? "GO" : "NO-GO";
const ledger = {
  schema_version: 1,
  candidate_sha: candidateSha,
  generated_at: new Date().toISOString(),
  decision,
  rule: "GO requires every Critical and High Test ID to be PASS on this exact candidate SHA. Missing, skipped, stale-SHA or absent evidence never counts as PASS.",
  inventory_count: entries.length,
  mandatory_count: mandatory.length,
  counts,
  entries,
  report_files: reportFiles,
};
await mkdir(path.dirname(outputPath), { recursive: true });
await writeFile(outputPath, `${JSON.stringify(ledger, null, 2)}\n`);
console.log(`Production decision: ${decision}`);
console.log(`Candidate SHA: ${candidateSha}`);
console.log(`Inventory: ${entries.length}; mandatory: ${mandatory.length}`);
for (const [status, count] of Object.entries(counts)) console.log(`${status}: ${count}`);
console.log(`Evidence ledger: ${outputPath}`);

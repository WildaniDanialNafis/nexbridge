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
const hostEvidenceCandidateSha = process.env.HOST_EVIDENCE_CANDIDATE_SHA ?? candidateSha;
if (!/^[a-f0-9]{40,64}$/i.test(candidateSha)) {
  throw new Error("A full candidate commit SHA is required via GITHUB_SHA or --sha.");
}

const matrix = await readFile(matrixPath, "utf8");
const rows = [...matrix.matchAll(/^\|\s*([A-Z][A-Z0-9]*-\d{3})\s*\|\s*(Critical|High|Medium|Low)\s*\|\s*([^|]+)\|\s*([^|]+)\|/gm)];
if (!rows.length) throw new Error("No Test ID rows were found in the production readiness matrix.");
const matrixIds = new Set(rows.map(row => row[1]));
if (matrixIds.size !== rows.length) throw new Error("Duplicate Test IDs exist in the production readiness matrix.");

const registryPath = option("--registry", "docs/PRODUCTION_READINESS_TEST_REGISTRY.json");
const registry = JSON.parse(await readFile(registryPath, "utf8"));
if (registry.schema_version !== 1 || !Array.isArray(registry.tests)) {
  throw new Error("Canonical test registry is missing or has an unsupported schema.");
}
const registryById = new Map();
for (const item of registry.tests) {
  if (!item || typeof item.test_id !== "string" || registryById.has(item.test_id) || !Array.isArray(item.mappings)) {
    throw new Error("Canonical test registry contains an invalid or duplicate Test ID record.");
  }
  registryById.set(item.test_id, item);
}
for (const row of rows) {
  const item = registryById.get(row[1]);
  if (!item) throw new Error("Canonical registry is missing matrix Test ID: " + row[1]);
  if (item.priority !== row[2] || item.requirement !== row[3].trim()) {
    throw new Error("Canonical registry requirement drift for Test ID: " + row[1]);
  }
}
for (const id of registryById.keys()) {
  if (!matrixIds.has(id)) throw new Error("Canonical registry contains Test ID absent from matrix: " + id);
}

const parser = spawnSync("python3", ["scripts/parse-junit-reports.py", reportsRoot], { encoding: "utf8" });
if (parser.error) throw parser.error;
if (parser.status !== 0) {
  throw new Error("JUnit report parsing failed: " + (parser.stderr || parser.stdout || "unknown parser error"));
}
const parsedReports = JSON.parse(parser.stdout);
const reportFiles = parsedReports.reportFiles;
const reportCases = parsedReports.reportCases;

const reportJobs = new Map();
const collectionRecordsByJob = new Map();
if (args.includes("--require-manifests")) {
  const expectedManifests = {
    "python-agent-evidence.json": { job: "python-agent", report: "agent-pytest-results.xml" },
    "application-quality-evidence.json": { job: "application-quality", report: "test-results/quality-contract-junit.xml" },
    "dashboard-browser-evidence.json": { job: "dashboard-browser", report: "test-results/dashboard-junit.xml" },
    "worker-runtime-evidence.json": { job: "worker-runtime", report: "test-results/worker-runtime-junit.xml" },
    "full-service-graph-e2e-evidence.json": { job: "full-service-graph-e2e", report: "agent-e2e-junit.xml" },
  };
  const manifestNames = [
    "python-agent-evidence.json",
    "dashboard-browser-evidence.json",
    "worker-runtime-evidence.json",
  ];
  if (registry.tests.some(item => item.mappings.some(mapping => mapping.kind === "automated" && mapping.ci_job === "application-quality"))) {
    manifestNames.push("application-quality-evidence.json");
  }
  if (registry.tests.some(item => item.mappings.some(mapping => mapping.kind === "automated" && mapping.ci_job === "full-service-graph-e2e"))) {
    manifestNames.push("full-service-graph-e2e-evidence.json");
  }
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
    };
    for (const [field, expected] of Object.entries(runIdentity)) {
      if (!expected || manifest[field] !== expected) {
        throw new Error("Report provenance " + field + " does not match this workflow run: " + name);
      }
    }
    // Failed-jobs-only reruns retain successful artifacts from earlier attempts
    // of this same run. Accept that history, but never a future attempt.
    const manifestAttempt = Number(manifest.run_attempt);
    const currentAttempt = Number(process.env.GITHUB_RUN_ATTEMPT);
    if (!Number.isSafeInteger(manifestAttempt) || manifestAttempt < 1 ||
        !Number.isSafeInteger(currentAttempt) || currentAttempt < 1 ||
        manifestAttempt > currentAttempt) {
      throw new Error("Report provenance run_attempt is outside this workflow run's attempt history: " + name);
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
    const jobHasCanonicalMappings = registry.tests.some(item =>
      item.mappings.some(mapping => mapping.kind === "automated" && mapping.ci_job === manifest.job)
    );
    if (jobHasCanonicalMappings && manifest.collection_manifest === undefined) {
      throw new Error("Required SHA-bound test collection manifest is missing: " + name);
    }
    if (manifest.collection_manifest !== undefined) {
      const collectionRef = manifest.collection_manifest;
      if (!collectionRef || typeof collectionRef.path !== "string" ||
          typeof collectionRef.sha256 !== "string" || !/^[a-f0-9]{64}$/.test(collectionRef.sha256)) {
        throw new Error("Collection manifest reference is invalid: " + name);
      }
      const collectionPath = collectionRef.path;
      if (path.isAbsolute(collectionPath) || collectionPath.split(/[\\\\/]/).includes("..")) {
        throw new Error("Collection manifest path is unsafe: " + name);
      }
      const fullCollectionPath = path.resolve(reportsRoot, collectionPath);
      const rootPath = path.resolve(reportsRoot) + path.sep;
      if (!fullCollectionPath.startsWith(rootPath)) throw new Error("Collection manifest escapes the report directory: " + name);
      let collectionBytes;
      try { collectionBytes = await readFile(fullCollectionPath); }
      catch { throw new Error("Declared collection manifest is missing: " + collectionPath); }
      if (createHash("sha256").update(collectionBytes).digest("hex") !== collectionRef.sha256) {
        throw new Error("Collection manifest content digest does not match provenance: " + collectionPath);
      }
      const collection = JSON.parse(collectionBytes.toString("utf8"));
      if (!collection.discovery_report || typeof collection.discovery_report.path !== "string" ||
          typeof collection.discovery_report.sha256 !== "string" ||
          !/^[a-f0-9]{64}$/.test(collection.discovery_report.sha256) ||
          typeof collection.execution_command !== "string" || !collection.execution_command) {
        throw new Error("Collection manifest is missing discovery provenance: " + collectionPath);
      }
      const discoveryPath = collection.discovery_report.path;
      if (path.isAbsolute(discoveryPath) || discoveryPath.split(/[\\\\/]/).includes("..")) {
        throw new Error("Collection discovery report path is unsafe: " + collectionPath);
      }
      const fullDiscoveryPath = path.resolve(reportsRoot, discoveryPath);
      const discoveryRootPath = path.resolve(reportsRoot) + path.sep;
      if (!fullDiscoveryPath.startsWith(discoveryRootPath)) {
        throw new Error("Collection discovery report escapes the report directory: " + collectionPath);
      }
      let discoveryBytes;
      try { discoveryBytes = await readFile(fullDiscoveryPath); }
      catch { throw new Error("Collection discovery report is missing: " + discoveryPath); }
      if (createHash("sha256").update(discoveryBytes).digest("hex") !== collection.discovery_report.sha256) {
        throw new Error("Collection discovery report digest does not match: " + discoveryPath);
      }
      if (collection.schema_version !== 1 ||
          collection.repository !== manifest.repository ||
          collection.candidate_sha !== manifest.candidate_sha ||
          collection.workflow !== manifest.workflow ||
          collection.workflow_sha !== manifest.workflow_sha ||
          String(collection.run_id) !== String(manifest.run_id) ||
          String(collection.run_attempt) !== String(manifest.run_attempt) ||
          collection.job !== manifest.job ||
          !Array.isArray(collection.collected_tests)) {
        throw new Error("Collection manifest identity or structure is invalid: " + collectionPath);
      }
      const seenCollectionKeys = new Set();
      for (const collected of collection.collected_tests) {
        const key = collected.test_id + "::" + collected.mapping_id;
        if (seenCollectionKeys.has(key)) throw new Error("Collection manifest contains duplicate mapping identities: " + collectionPath);
        seenCollectionKeys.add(key);
        const canonical = registryById.get(collected.test_id)?.mappings?.find(item => item.mapping_id === collected.mapping_id);
        if (!canonical || canonical.kind !== "automated" ||
            canonical.ci_job !== manifest.job ||
            canonical.test_path !== collected.test_path ||
            canonical.test_selector !== collected.selector ||
            canonical.command !== collected.command) {
          throw new Error("Collection manifest contains a non-canonical selector: " + collectionPath);
        }
      }
      collectionRecordsByJob.set(manifest.job, {
        mappingKeys: new Set([...seenCollectionKeys]),
        executionCommand: collection.execution_command,
      });
    }
    manifests.push(manifest);
  }
  const expectedJobs = manifestNames.map(name => expectedManifests[name].job).sort();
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
      reportJobs.set(report, manifest.job);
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

const reportsRootAbsolute = path.resolve(reportsRoot);
function mappedCasesFor(testId) {
  const registryItem = registryById.get(testId);
  const mappings = registryItem.mappings.filter(mapping => mapping.kind === "automated");
  return mappings.map(mapping => {
    if (typeof mapping.report_path !== "string" || !mapping.report_path ||
        typeof mapping.report_identity !== "string" || !mapping.report_identity ||
        typeof mapping.test_selector !== "string" || !mapping.test_selector ||
        typeof mapping.ci_job !== "string" || !mapping.ci_job) {
      throw new Error("Automated registry mapping is incomplete for Test ID: " + testId);
    }
    const expectedPath = mapping.report_path.replaceAll("\\\\", "/");
    if (path.isAbsolute(expectedPath) || expectedPath.split("/").includes("..")) {
      throw new Error("Canonical registry mapping has an unsafe report path for Test ID: " + testId);
    }
    if (reportJobs.has(expectedPath) && reportJobs.get(expectedPath) !== mapping.ci_job) {
      throw new Error("Canonical registry mapping CI job does not own its report for Test ID: " + testId);
    }
    const matches = reportCases.filter(item =>
      item.taggedIds.includes(testId) &&
      path.relative(reportsRootAbsolute, path.resolve(item.file)).replaceAll("\\\\", "/") === expectedPath &&
      item.identity === mapping.report_identity
    );
    if (matches.length > 1) throw new Error("Duplicate JUnit testcase evidence for canonical mapping: " + mapping.mapping_id);
    const collectionEvidence = collectionRecordsByJob.get(mapping.ci_job);
    const collectionVerified = !args.includes("--require-manifests") ||
      (collectionEvidence?.mappingKeys.has(testId + "::" + mapping.mapping_id) === true &&
       collectionEvidence.executionCommand === mapping.command);
    return { mapping, testcase: matches[0] ?? null, collectionVerified };
  });
}

const canonicalMappingResults = new Map(rows.map(row => [row[1], mappedCasesFor(row[1])]));
const evidenceOwners = new Map();
for (const results of canonicalMappingResults.values()) {
  for (const { mapping, testcase } of results) {
    if (!testcase) continue;
    const key = testcase.file + "::" + testcase.identity;
    if (evidenceOwners.has(key)) {
      throw new Error("A JUnit testcase cannot satisfy multiple canonical registry mappings: " + evidenceOwners.get(key) + " and " + mapping.mapping_id);
    }
    evidenceOwners.set(key, mapping.mapping_id);
  }
}

let hostRecords = {};
if (hostEvidencePath) {
  const evidence = JSON.parse(await readFile(hostEvidencePath, "utf8"));
  if (evidence.candidate_sha !== hostEvidenceCandidateSha ||
      !/^[a-f0-9]{40,64}$/i.test(hostEvidenceCandidateSha)) {
    throw new Error("Host evidence candidate_sha does not match the explicitly expected host source SHA.");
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

let ciJobResults = {};
if (process.env.READINESS_JOB_RESULTS) {
  ciJobResults = JSON.parse(process.env.READINESS_JOB_RESULTS);
  if (!ciJobResults || typeof ciJobResults !== "object" || Array.isArray(ciJobResults)) {
    throw new Error("READINESS_JOB_RESULTS must be a JSON object keyed by CI job.");
  }
  for (const [job, result] of Object.entries(ciJobResults)) {
    if (!/^[a-z0-9-]+$/.test(job) || !result || typeof result !== "object" ||
        !["success", "failure", "cancelled", "skipped"].includes(result.result)) {
      throw new Error("CI job result contains an invalid job identity or conclusion: " + job);
    }
    if (result.outputs !== undefined &&
        (!result.outputs || typeof result.outputs !== "object" || Array.isArray(result.outputs))) {
      throw new Error("CI job outputs must be an object: " + job);
    }
  }
}
const ciJobSummary = Object.fromEntries(Object.entries(ciJobResults).map(([job, result]) => [
  job,
  { conclusion: result.result, outputs: result.outputs ?? {} },
]));
const ciJobCounts = Object.fromEntries(
  ["success", "failure", "cancelled", "skipped"].map(conclusion => [
    conclusion,
    Object.values(ciJobResults).filter(result => result.result === conclusion).length,
  ]),
);


const entries = rows.map((row) => {
  const [, testId, priority, requirement, coverage] = row;
  const host = hostRecords[testId];
  const mapped = canonicalMappingResults.get(testId) ?? [];
  let status = "NOT RUN";
  let evidence = [];
  let reason = "No exact canonical registry mapping, report path and JUnit identity were all verified; a Test ID label alone is not evidence.";
  if (testId.startsWith("HOST-")) {
    status = host?.status ?? "BLOCKED";
    evidence = host?.evidence ? [host.evidence] : [];
    reason = host?.reason ?? "Target Ubuntu host evidence has not been supplied for this candidate SHA.";
  } else if (mapped.length > 0) {
    const missing = mapped.filter(item => !item.testcase);
    const failures = mapped.filter(item => item.testcase?.failed);
    const skipped = mapped.filter(item => item.testcase?.skipped);
    const uncollected = mapped.filter(item => !item.collectionVerified);
    const failedJobs = mapped.filter(item => ciJobResults[item.mapping.ci_job]?.result === "failure");
    const nonExecutedJobs = mapped.filter(item =>
      ["cancelled", "skipped"].includes(ciJobResults[item.mapping.ci_job]?.result)
    );
    const unknownJobs = mapped.filter(item => !ciJobResults[item.mapping.ci_job]);
    evidence = [...new Set(mapped.filter(item => item.testcase).map(item => item.testcase.file))];
    if (failures.length || failedJobs.length) {
    status = "FAIL";
      reason = failures.length
        ? "At least one exact canonical mapping produced a JUnit failure or error."
        : "The CI job owning at least one canonical mapping did not succeed.";
    } else if (missing.length || skipped.length || uncollected.length || nonExecutedJobs.length) {
    status = "NOT RUN";
      reason = nonExecutedJobs.length
        ? "The CI job owning at least one canonical mapping was cancelled or skipped."
        : uncollected.length
          ? "A matching JUnit testcase is insufficient: every canonical selector must also appear in the SHA-bound CI test-collection manifest."
          : "Every canonical mapping must have exactly one matching, non-skipped JUnit testcase.";
    } else if (unknownJobs.length) {
      status = "BLOCKED";
      reason = "The CI conclusion for at least one canonical mapping is absent; missing job evidence cannot qualify as PASS.";
    } else {
      status = "PASS";
      reason = "Every canonical mapping matched its SHA-bound collection manifest, exact report path and JUnit identity; every owning CI job succeeded.";
    }

  }
  const declaredCoverage = coverage.trim();
  const explicitlyFailed = /\b(?:remains|currently)\s+(?:a\s+)?FAIL(?:S|ED)?\b/i.test(declaredCoverage);
  const explicitlyUnverified = /\b(?:NOT\s+RUN|awaiting\s+CI|CI\s+pending|pending\s+CI|still\s+required|manual\s+review\s+(?:still\s+)?required|harness\s+required|matrix\s+still\s+required|cross-device\s+matrix\s+required|integration\s+still\s+required|assertions\s+still\s+required)\b/i.test(declaredCoverage);
  if (explicitlyFailed) {
      status = "FAIL";
    reason = "The canonical coverage declaration explicitly records this requirement as failing; a passing unrelated or stale JUnit mapping cannot override that declaration.";
  } else if (explicitlyUnverified && status === "PASS") {
      status = "NOT RUN";
    reason = "The canonical coverage declaration explicitly records outstanding or unverified coverage; JUnit file presence cannot override that gap.";
  }
  return { test_id: testId, priority, requirement: requirement.trim(), declared_coverage: coverage.trim(), status, evidence, reason };
});

const mappedEvidenceKeys = new Set();
for (const results of canonicalMappingResults.values()) {
  for (const { testcase } of results) {
    if (testcase) mappedEvidenceKeys.add(testcase.file + "::" + testcase.identity);
  }
}
const unmappedTestcases = reportCases
  .filter(item => !mappedEvidenceKeys.has(item.file + "::" + item.identity))
  .map(item => ({
    report: item.file,
    suite: item.classname,
    testcase: item.name,
    status: item.failed ? "FAIL" : item.skipped ? "NOT RUN" : "EXECUTED_UNMAPPED",
    reason: "JUnit testcase did not match an exact canonical registry mapping, report path and identity; retained for diagnostics but excluded from requirement coverage.",
  }));
const mappedTestcaseCount = mappedEvidenceKeys.size;


const mandatory = entries.filter(item => item.priority === "Critical" || item.priority === "High");
const counts = Object.fromEntries(["PASS", "FAIL", "BLOCKED", "NOT RUN"].map(status => [status, entries.filter(item => item.status === status).length]));
const decision = mandatory.every(item => item.status === "PASS") ? "GO" : "NO-GO";
const ledger = {
  schema_version: 2,
  candidate_sha: candidateSha,
  host_evidence_candidate_sha: hostEvidencePath ? hostEvidenceCandidateSha : null,
  generated_at: new Date().toISOString(),
  decision,
  rule: "GO requires every Critical and High Test ID to have explicit passing testcase evidence or validated exact-SHA host evidence. CI job success, report-file existence, skipped tests and missing evidence never count as PASS.",
  inventory_count: entries.length,
  mandatory_count: mandatory.length,
  counts,
  entries,
  report_files: reportFiles,
  ci_job_summary: { total: Object.keys(ciJobSummary).length, counts: ciJobCounts, jobs: ciJobSummary },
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

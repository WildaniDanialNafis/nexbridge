import { readFile, writeFile } from "node:fs/promises";
import { createHash } from "node:crypto";

function fail(message) { throw new Error(message); }
const candidateSha = process.env.CANDIDATE_SHA ?? "";
const repository = process.env.GITHUB_REPOSITORY ?? "";
const runnerName = process.env.RUNNER_NAME ?? "";
const runnerEnvironment = process.env.RUNNER_ENVIRONMENT ?? "";
const runnerIdentityPath = process.env.RUNNER_IDENTITY_PATH ?? "runner-identity.json";
const hostPath = process.env.HOST_EVIDENCE_PATH ?? "host-acceptance-evidence.json";
const agentReportPath = process.env.AGENT_REPORT_PATH ?? "agent-host-acceptance-junit.xml";
if (!/^[a-f0-9]{64}$/.test(candidateSha) || !repository) fail("Exact SHA-256 candidate and repository are required.");

const [runner, host, agentXml] = await Promise.all([
  readFile(runnerIdentityPath, "utf8").then(JSON.parse),
  readFile(hostPath, "utf8").then(JSON.parse),
  readFile(agentReportPath, "utf8"),
]);
if (host.repository !== repository || host.candidate_sha !== candidateSha) fail("Host acceptance evidence identity mismatch.");
const hostCases = new Map((host.cases ?? []).map(item => [item.test_id, item]));
if (hostCases.size !== 10) fail("Exactly ten unique HOST acceptance cases are required.");
for (let index = 1; index <= 10; index++) {
  const id = "HOST-" + String(index).padStart(3, "0");
  if (hostCases.get(id)?.status !== "PASS") fail("Required host acceptance did not PASS: " + id);
}
const suite = [...agentXml.matchAll(/<testsuite\\b([^>]*)>/g)].map(match => match[1]);
if (!suite.length) fail("Agent JUnit report contains no testsuite.");
const attributes = suite.map(value => Object.fromEntries([...value.matchAll(/([a-zA-Z_]+)="([0-9]+)"/g)].map(match => [match[1], Number(match[2])])));
const totals = attributes.reduce((sum, item) => ({
  tests: sum.tests + (item.tests ?? 0),
  failures: sum.failures + (item.failures ?? 0),
  errors: sum.errors + (item.errors ?? 0),
  skipped: sum.skipped + (item.skipped ?? 0),
}), { tests: 0, failures: 0, errors: 0, skipped: 0 });
if (!totals.tests || totals.failures || totals.errors || totals.skipped) fail("Agent target-host JUnit suite is not a complete PASS.");

const runnerPass = runner.runner_name === runnerName &&
  runner.runner_environment === runnerEnvironment &&
  runner.runner_environment === "self-hosted" &&
  runner.service_active === true &&
  runner.service_user === runner.process_user &&
  runner.process_uid === runner.expected_uid &&
  runner.candidate_sha === candidateSha;
if (!runnerPass) fail("Self-hosted Runner identity/service acceptance failed.");

const hostDigest = createHash("sha256").update(await readFile(hostPath)).digest("hex");
const agentDigest = createHash("sha256").update(agentXml).digest("hex");
const runnerDigest = createHash("sha256").update(await readFile(runnerIdentityPath)).digest("hex");
const pass = { status: "PASS" };
const evidence = {
  schema_version: 1,
  repository,
  candidate_sha: candidateSha,
  timestamp: new Date().toISOString(),
  components: {
    runner: {
      ...pass,
      evidence: { path: runnerIdentityPath, sha256: runnerDigest, runner_name: runnerName, service_unit: runner.service_unit, process_uid: runner.process_uid },
    },
    agent: {
      ...pass,
      evidence: { junit_path: agentReportPath, junit_sha256: agentDigest, tests: totals.tests, failures: totals.failures, errors: totals.errors, skipped: totals.skipped, host_test_ids: ["HOST-001", "HOST-002"] },
    },
    executor: {
      ...pass,
      evidence: { host_report_path: hostPath, host_report_sha256: hostDigest, host_test_ids: ["HOST-003", "HOST-004", "HOST-005", "HOST-006", "HOST-007", "HOST-008", "HOST-009", "HOST-010"] },
    },
    integration: {
      ...pass,
      evidence: { host_report_path: hostPath, host_report_sha256: hostDigest, agent_junit_sha256: agentDigest, required_host_cases: 10 },
    },
  },
};
await writeFile("component-go-evidence.json", JSON.stringify(evidence, null, 2) + "\\n");
console.log("PASS: Runner, Agent, Executor and host integration GO evidence built for " + candidateSha);

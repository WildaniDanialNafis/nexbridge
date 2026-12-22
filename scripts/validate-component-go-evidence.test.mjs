import test from "node:test";
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { mkdtemp, rm, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { spawnSync } from "node:child_process";

const sha = "a".repeat(64);
const digest = value => createHash("sha256").update(value).digest("hex");
async function fixture(t, executorStatus = "PASS", candidate = sha) {
  const root = await mkdtemp(path.join(os.tmpdir(), "nexbridge-component-go-"));
  t.after(() => rm(root, { recursive: true, force: true }));
  const runnerBytes = JSON.stringify({ runner_name: "nafis", runner_environment: "self-hosted", service_active: true, candidate_sha: candidate, service_user: "nafis", process_user: "nafis", process_uid: 1000, expected_uid: 1000 });
  const agentBytes = "<testsuites><testsuite tests=\"3\" failures=\"0\" errors=\"0\" skipped=\"0\"></testsuite></testsuites>";
  const hostBytes = JSON.stringify({ repository: "WildaniDanialNafis/nexbridge", candidate_sha: candidate, cases: Array.from({length:10}, (_,index) => ({ test_id: "HOST-" + String(index+1).padStart(3,"0"), status: "PASS", evidence: { exit_code: 0 }, environment: { candidate_sha: candidate } })) });
  await Promise.all([
    writeFile(path.join(root, "runner-identity.json"), runnerBytes),
    writeFile(path.join(root, "agent.junit"), agentBytes),
    writeFile(path.join(root, "host-acceptance-evidence.json"), hostBytes),
  ]);
  const hostIds = ["HOST-003","HOST-004","HOST-005","HOST-006","HOST-007","HOST-008","HOST-009","HOST-010"];
  const evidence = {
    schema_version: 1, repository: "WildaniDanialNafis/nexbridge", candidate_sha: candidate,
    timestamp: "2026-12-22T00:00:00.000Z",
    components: {
      runner: { status: "PASS", evidence: { path: "runner-identity.json", sha256: digest(runnerBytes), runner_name: "nafis" } },
      agent: { status: "PASS", evidence: { junit_path: "agent.junit", junit_sha256: digest(agentBytes), tests: 3, failures: 0, errors: 0, skipped: 0, host_test_ids: ["HOST-001","HOST-002"] } },
      executor: { status: executorStatus, evidence: executorStatus === "PASS" ? { host_report_path: "host-acceptance-evidence.json", host_report_sha256: digest(hostBytes), host_test_ids: hostIds } : { candidate_sha: candidate } },
      integration: { status: "PASS", evidence: { host_report_path: "host-acceptance-evidence.json", host_report_sha256: digest(hostBytes), agent_junit_sha256: digest(agentBytes), required_host_cases: 10 } },
    },
  };
  const file = path.join(root, "component-go-evidence.json");
  await writeFile(file, JSON.stringify(evidence));
  return { file };
}
test("COMP-GO-001 accepts complete candidate-bound component PASS evidence", async t => {
  const data = await fixture(t);
  const result = spawnSync(process.execPath, ["scripts/validate-component-go-evidence.mjs", data.file, "--candidate-sha", sha, "--require-go"], { encoding: "utf8" });
  assert.equal(result.status, 0, result.stderr);
});
test("COMP-GO-002 rejects a component that is not PASS", async t => {
  const data = await fixture(t, "BLOCKED");
  const result = spawnSync(process.execPath, ["scripts/validate-component-go-evidence.mjs", data.file, "--candidate-sha", sha, "--require-go"], { encoding: "utf8" });
  assert.notEqual(result.status, 0);
});
test("COMP-GO-003 rejects evidence from a different candidate SHA", async t => {
  const data = await fixture(t, "PASS", "c".repeat(64));
  const result = spawnSync(process.execPath, ["scripts/validate-component-go-evidence.mjs", data.file, "--candidate-sha", sha], { encoding: "utf8" });
  assert.notEqual(result.status, 0);
});
test("COMP-GO-004 rejects a tampered component evidence file", async t => {
  const data = await fixture(t);
  await writeFile(path.join(path.dirname(data.file), "agent.junit"), "tampered");
  const result = spawnSync(process.execPath, ["scripts/validate-component-go-evidence.mjs", data.file, "--candidate-sha", sha, "--require-go"], { encoding: "utf8" });
  assert.notEqual(result.status, 0);
});

test("COMP-GO-005 preserves every referenced trusted-host evidence file across artifact handoff", async () => {
  const handoff = await (await import("node:fs/promises")).readFile("scripts/verify-host-acceptance-event.sh", "utf8");
  const workflow = await (await import("node:fs/promises")).readFile(".github/workflows/production-readiness.yml", "utf8");
  const mainDispatch = workflow.split("  main-trusted-host-dispatch:")[1]?.split("  evidence-ledger:")[0] ?? "";
  const untrustedHostJob = workflow.split("  linux-host-verification:")[1]?.split("  main-trusted-host-dispatch:")[0] ?? "";
  for (const file of ["runner-identity.json", "agent-host-acceptance.junit"]) {
    assert.ok(handoff.includes('copyFileSync("host-attestation/" + file, file)'), "handoff must copy " + file);
    assert.ok(mainDispatch.includes("            " + file), "trusted main artifact must include " + file);
    assert.ok(!untrustedHostJob.includes("            " + file), "untrusted events must not require privileged host files");
  }
});

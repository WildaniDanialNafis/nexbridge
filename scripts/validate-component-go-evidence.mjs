import { createHash } from "node:crypto";
import { readFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";

function fail(message) { console.error("FAIL: " + message); process.exit(1); }
const [file, ...args] = process.argv.slice(2);
if (!file) fail("Usage: node scripts/validate-component-go-evidence.mjs <evidence.json> [--candidate-sha <sha>] [--require-go]");
const value = name => { const index = args.indexOf(name); return index < 0 ? undefined : args[index + 1]; };
const requireGo = args.includes("--require-go");
const expectedSha = value("--candidate-sha") ?? process.env.GITHUB_SHA;
const evidencePath = path.resolve(file);
const root = path.dirname(evidencePath);
let evidence;
try { evidence = JSON.parse(await readFile(evidencePath, "utf8")); } catch (error) { fail("Cannot read component evidence: " + error.message); }
if (evidence.schema_version !== 1 || !evidence.repository || !/^[a-f0-9]{64}$/.test(evidence.candidate_sha ?? "")) fail("Invalid component evidence identity/schema.");
if (expectedSha && evidence.candidate_sha !== expectedSha) fail("Component evidence candidate SHA mismatch.");
if (!evidence.timestamp || Number.isNaN(Date.parse(evidence.timestamp))) fail("Invalid component evidence timestamp.");
const required = ["runner", "agent", "executor", "integration"];
if (!evidence.components || Object.keys(evidence.components).length !== required.length ||
    required.some(name => !Object.hasOwn(evidence.components, name))) {
  fail("Component inventory must contain exactly Runner, Agent, Executor and integration.");
}
async function verifyFile(reference, label) {
  if (!reference || typeof reference.path !== "string" || path.isAbsolute(reference.path) ||
      reference.path.split(/[\\\\/]/).includes("..") || !/^[a-f0-9]{64}$/.test(reference.sha256 ?? "")) {
    fail(label + " evidence reference is invalid.");
  }
  const target = path.resolve(root, reference.path);
  if (!target.startsWith(root + path.sep)) fail(label + " evidence path escapes its bundle.");
  let bytes;
  try { bytes = await readFile(target); } catch { fail(label + " evidence file is missing: " + reference.path); }
  const actual = createHash("sha256").update(bytes).digest("hex");
  if (actual !== reference.sha256) fail(label + " evidence digest mismatch: " + reference.path);
}
for (const name of required) {
  const component = evidence.components[name];
  if (!component || !["PASS", "FAIL", "BLOCKED", "NOT RUN"].includes(component.status) ||
      !component.evidence || typeof component.evidence !== "object") {
    fail("Missing or malformed component result: " + name);
  }
  if (requireGo && component.status !== "PASS") fail("Production GO requires " + name + " PASS; got " + component.status + ".");
  if (component.status === "PASS") {
    if (Object.keys(component.evidence).length === 0) fail("PASS has no evidence: " + name);
    if (name === "runner") await verifyFile({path:component.evidence.path,sha256:component.evidence.sha256},"Runner");
    if (name === "agent") {
      if (!Number.isInteger(component.evidence.tests) || component.evidence.tests < 1 ||
          component.evidence.failures !== 0 || component.evidence.errors !== 0 || component.evidence.skipped !== 0 ||
          JSON.stringify(component.evidence.host_test_ids) !== JSON.stringify(["HOST-001","HOST-002"])) {
        fail("Agent component evidence is incomplete.");
      }
      await verifyFile({path:component.evidence.junit_path,sha256:component.evidence.junit_sha256},"Agent");
    }
    if (name === "executor") {
      const expectedIds = ["HOST-003","HOST-004","HOST-005","HOST-006","HOST-007","HOST-008","HOST-009","HOST-010"];
      if (JSON.stringify(component.evidence.host_test_ids) !== JSON.stringify(expectedIds)) fail("Executor host acceptance inventory is incomplete.");
      await verifyFile({path:component.evidence.host_report_path,sha256:component.evidence.host_report_sha256},"Executor");
    }
    if (name === "integration") {
      await verifyFile({path:component.evidence.host_report_path,sha256:component.evidence.host_report_sha256},"Integration host");
      if (!/^[a-f0-9]{64}$/.test(component.evidence.agent_junit_sha256 ?? "") ||
          component.evidence.required_host_cases !== 10) fail("Integration evidence is incomplete.");
    }
  }
}
console.log("PASS: component evidence schema, candidate provenance and referenced digests are valid.");
if (requireGo) console.log("PASS: Runner, Agent, Executor and integration component gates are all GO.");

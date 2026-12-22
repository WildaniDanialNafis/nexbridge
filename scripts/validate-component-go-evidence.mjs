import { readFile } from "node:fs/promises";

function fail(message) { console.error("FAIL: " + message); process.exit(1); }
const [file, ...args] = process.argv.slice(2);
if (!file) fail("Usage: node scripts/validate-component-go-evidence.mjs <evidence.json> [--candidate-sha <sha>] [--require-go]");
const value = name => { const index = args.indexOf(name); return index < 0 ? undefined : args[index + 1]; };
const requireGo = args.includes("--require-go");
const expectedSha = value("--candidate-sha") ?? process.env.GITHUB_SHA;
let evidence;
try { evidence = JSON.parse(await readFile(file, "utf8")); } catch (error) { fail("Cannot read component evidence: " + error.message); }
if (evidence.schema_version !== 1 || !evidence.repository || !/^[a-f0-9]{64}$/.test(evidence.candidate_sha ?? "")) fail("Invalid component evidence identity/schema.");
if (expectedSha && evidence.candidate_sha !== expectedSha) fail("Component evidence candidate SHA mismatch.");
if (!evidence.timestamp || Number.isNaN(Date.parse(evidence.timestamp))) fail("Invalid component evidence timestamp.");
const required = ["runner", "agent", "executor", "integration"];
if (!evidence.components || Object.keys(evidence.components).length !== required.length) fail("Component inventory must contain exactly Runner, Agent, Executor and integration.");
for (const name of required) {
  const component = evidence.components[name];
  if (!component || !["PASS", "FAIL", "BLOCKED", "NOT RUN"].includes(component.status) || !component.evidence || typeof component.evidence !== "object") {
    fail("Missing or malformed component result: " + name);
  }
  if (component.status === "PASS" && Object.keys(component.evidence).length === 0) fail("PASS has no evidence: " + name);
  if (requireGo && component.status !== "PASS") fail("Production GO requires " + name + " PASS; got " + component.status + ".");
}
console.log("PASS: component evidence schema and candidate provenance are valid.");
if (requireGo) console.log("PASS: Runner, Agent, Executor and integration component gates are all GO.");

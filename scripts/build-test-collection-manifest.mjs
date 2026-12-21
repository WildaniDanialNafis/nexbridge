import { readFile, writeFile } from "node:fs/promises";
import { createHash } from "node:crypto";

function option(name) {
  const index = process.argv.indexOf(name);
  if (index < 0 || !process.argv[index + 1]) throw new Error("Missing required option: " + name);
  return process.argv[index + 1];
}
function digest(bytes) { return createHash("sha256").update(bytes).digest("hex"); }

const job = option("--job");
const discoveryPath = option("--discovery-report");
const outputPath = option("--output");
const executionCommand = option("--execution-command");
const registryPath = option("--registry");
const discoveryBytes = await readFile(discoveryPath);
const discoveryText = discoveryBytes.toString("utf8");
if (!discoveryText.trim()) throw new Error("Test discovery report is empty: " + discoveryPath);

const registry = JSON.parse(await readFile(registryPath, "utf8"));
if (registry.schema_version !== 1 || !Array.isArray(registry.tests)) {
  throw new Error("Canonical test registry is invalid.");
}
const collected = [];
const seen = new Set();
for (const entry of registry.tests) {
  if (!Array.isArray(entry.mappings)) throw new Error("Registry mappings are invalid for " + entry.test_id);
  for (const mapping of entry.mappings) {
    if (mapping.kind !== "automated" || mapping.ci_job !== job) continue;
    if (!mapping.mapping_id || !mapping.test_path || !mapping.test_selector || !mapping.command) {
      throw new Error("Canonical mapping is incomplete: " + entry.test_id);
    }
    if (mapping.command !== executionCommand) {
      throw new Error("Executed command differs from canonical mapping " + mapping.mapping_id);
    }
    const key = entry.test_id + "::" + mapping.mapping_id;
    if (seen.has(key)) throw new Error("Duplicate canonical mapping identity: " + key);
    seen.add(key);
    const matches = discoveryText.split(/\r?\n/)
      .filter(line => line.includes(mapping.test_path) && line.includes(mapping.test_selector));
    if (matches.length > 1) {
      throw new Error("Canonical selector appears more than once in discovery output: " + mapping.mapping_id);
    }
    if (matches.length === 0) {
      throw new Error("Canonical selector was not found in discovery output: " + mapping.mapping_id + " (" + mapping.test_path + "::" + mapping.test_selector + ")");
    }
    if (matches.length === 1) {
      collected.push({
        test_id: entry.test_id,
        mapping_id: mapping.mapping_id,
        test_path: mapping.test_path,
        selector: mapping.test_selector,
        command: mapping.command,
      });
    }
  }
}

const requiredEnv = [
  "GITHUB_SHA", "GITHUB_REPOSITORY", "GITHUB_WORKFLOW",
  "GITHUB_WORKFLOW_SHA", "GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT",
];
for (const key of requiredEnv) if (!process.env[key]) throw new Error("Missing workflow identity: " + key);
if (process.env.GITHUB_JOB !== job) throw new Error("Collection job does not match GITHUB_JOB.");

const manifest = {
  schema_version: 1,
  candidate_sha: process.env.GITHUB_SHA,
  repository: process.env.GITHUB_REPOSITORY,
  workflow: process.env.GITHUB_WORKFLOW,
  workflow_sha: process.env.GITHUB_WORKFLOW_SHA,
  run_id: process.env.GITHUB_RUN_ID,
  run_attempt: process.env.GITHUB_RUN_ATTEMPT,
  job,
  execution_command: executionCommand,
  discovery_report: {
    path: discoveryPath.replaceAll("\\", "/"),
    sha256: digest(discoveryBytes),
  },
  collected_tests: collected,
};
await writeFile(outputPath, JSON.stringify(manifest, null, 2) + "\n");
console.log("Collection manifest: " + collected.length + " canonical selector(s) found for " + job);

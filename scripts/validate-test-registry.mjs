import { readFile } from "node:fs/promises";
import { execFileSync } from "node:child_process";

const matrixPath = "docs/PRODUCTION_READINESS_TEST_MATRIX.md";
const registryPath = "docs/PRODUCTION_READINESS_TEST_REGISTRY.json";
const matrix = await readFile(matrixPath, "utf8");
const registry = JSON.parse(await readFile(registryPath, "utf8"));
const matrixBlob = execFileSync("git", ["hash-object", matrixPath], { encoding: "utf8" }).trim();
const rows = [...matrix.matchAll(/^\\|\\s*([A-Z][A-Z0-9]*-\\d{3})\\s*\\|\\s*(Critical|High|Medium|Low)\\s*\\|\\s*([^|]+)\\|/gm)]
  .map(match => ({ test_id: match[1], priority: match[2], requirement: match[3].trim() }));
const failures = [];
if (registry.schema_version !== 1) failures.push("Unsupported registry schema_version.");
if (registry.matrix_blob_sha !== matrixBlob) failures.push("Registry is stale: matrix_blob_sha does not match the checked-out matrix.");
if (!Array.isArray(registry.tests)) failures.push("Registry tests must be an array.");
const registryTests = Array.isArray(registry.tests) ? registry.tests : [];
const matrixIds = new Set(rows.map(row => row.test_id));
const registryIds = registryTests.map(item => item.test_id);
const registrySet = new Set(registryIds);
for (const row of rows) {
  const matches = registryTests.filter(item => item.test_id === row.test_id);
  if (matches.length !== 1) {
    failures.push(`${row.test_id}: expected exactly one registry record; found ${matches.length}.`);
    continue;
  }
  const item = matches[0];
  if (item.priority !== row.priority || item.requirement !== row.requirement) {
    failures.push(`${row.test_id}: priority/requirement drift from canonical matrix.`);
  }
  if (item.required_for_production_go !== ["Critical", "High"].includes(row.priority)) {
    failures.push(`${row.test_id}: required_for_production_go does not match matrix priority.`);
  }
  if (!["implemented", "blocked", "not_implemented"].includes(item.lifecycle)) {
    failures.push(`${row.test_id}: invalid lifecycle state.`);
  }
  if (!Array.isArray(item.mappings)) {
    failures.push(`${row.test_id}: mappings must be an array.`);
    continue;
  }
  if (item.required_for_production_go && item.lifecycle === "implemented" && item.mappings.length === 0) {
    failures.push(`${row.test_id}: implemented mandatory requirement has no executable mapping.`);
  }
  const mappingIds = new Set();
  for (const mapping of item.mappings) {
    if (!mapping.mapping_id || mappingIds.has(mapping.mapping_id)) failures.push(`${row.test_id}: missing or duplicate mapping_id.`);
    mappingIds.add(mapping.mapping_id);
    if (!["automated", "host_procedure", "manual_attestation"].includes(mapping.kind)) failures.push(`${row.test_id}: invalid mapping kind.`);
    if (!/^L[0-6]$/.test(mapping.layer ?? "")) failures.push(`${row.test_id}: invalid/missing test layer.`);
    if (!mapping.environment || !mapping.ci_job || !mapping.evidence_format) failures.push(`${row.test_id}: mapping lacks environment, CI job, or evidence format.`);
    if (mapping.kind === "automated" && (!mapping.test_path || !mapping.test_selector || !mapping.assertion_id || !mapping.command)) {
      failures.push(`${row.test_id}: automated mapping must identify path, stable selector, assertion, and command.`);
    }
    if (mapping.kind === "host_procedure" && !mapping.requires_target_host) failures.push(`${row.test_id}: host procedure must declare requires_target_host=true.`);
  }
  if (item.required_for_production_go && item.lifecycle !== "implemented" && !item.lifecycle_reason) {
    failures.push(`${row.test_id}: blocked/unimplemented mandatory requirement needs a reason.`);
  }
}
for (const id of registrySet) if (!matrixIds.has(id)) failures.push(`${id}: registry ID is absent from canonical matrix.`);
for (const id of new Set(registryIds)) if (registryIds.filter(value => value === id).length !== 1) failures.push(`${id}: duplicate registry ID.`);
console.log(`Matrix IDs: ${rows.length}; registry records: ${registryTests.length}`);
console.log(`Mapped mandatory requirements: ${registryTests.filter(item => item.required_for_production_go && item.lifecycle === "implemented" && item.mappings?.length).length}`);
console.log(`Unmapped/blocked mandatory requirements: ${registryTests.filter(item => item.required_for_production_go && (item.lifecycle !== "implemented" || !item.mappings?.length)).length}`);
if (failures.length) {
  console.error(`Registry validation: FAIL (${failures.length} findings)`);
  for (const failure of failures) console.error("FAIL: " + failure);
  process.exitCode = 1;
} else {
  console.log("Registry validation: PASS");
}

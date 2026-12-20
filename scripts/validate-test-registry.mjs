import { readFile } from "node:fs/promises";
import { execFileSync } from "node:child_process";

const matrixPath = "docs/PRODUCTION_READINESS_TEST_MATRIX.md";
const registryPath = "docs/PRODUCTION_READINESS_TEST_REGISTRY.json";
const matrix = await readFile(matrixPath, "utf8");
const registry = JSON.parse(await readFile(registryPath, "utf8"));
const matrixBlob = execFileSync("git", ["hash-object", matrixPath], { encoding: "utf8" }).trim();
const rows = [...matrix.matchAll(/^\|\s*([A-Z][A-Z0-9]*-\d{3})\s*\|\s*(Critical|High|Medium|Low)\s*\|\s*([^|]+)\|/gm)]
  .map(match => ({ test_id: match[1], priority: match[2], requirement: match[3].trim() }));
const failures = [];
const coverageGaps = [];
if (registry.schema_version !== 1) failures.push("Unsupported registry schema_version.");
if (registry.matrix_blob_sha !== matrixBlob) failures.push("Registry is stale: matrix_blob_sha does not match the checked-out matrix.");
if (typeof registry.registry_version !== "string" || !registry.registry_version) failures.push("registry_version is required.");
if (!Array.isArray(registry.tests)) failures.push("Registry tests must be an array.");
const registryTests = Array.isArray(registry.tests) ? registry.tests : [];
const matrixIds = new Set(rows.map(row => row.test_id));
const registryIds = registryTests.map(item => item.test_id);
const registrySet = new Set(registryIds);
const globalMappingIds = new Set();
const mapped = [];
const incomplete = [];
const scopes = Array.isArray(registry.scopes) ? registry.scopes : [];
const scopeIds = new Set();
if (!scopes.length) failures.push("Registry must declare at least one canonical test scope.");
for (const scope of scopes) {
  if (!scope.scope_id || scopeIds.has(scope.scope_id)) failures.push("Missing or duplicate canonical scope_id.");
  scopeIds.add(scope.scope_id);
  if (!Array.isArray(scope.required_test_ids) || scope.required_test_ids.length === 0) {
    failures.push((scope.scope_id ?? "unknown scope") + ": required_test_ids must be non-empty.");
    continue;
  }
  if (new Set(scope.required_test_ids).size !== scope.required_test_ids.length) {
    failures.push(scope.scope_id + ": duplicate Test IDs in scope inventory.");
  }
  for (const id of scope.required_test_ids) if (!matrixIds.has(id)) failures.push(scope.scope_id + ": unknown Test ID " + id + ".");
  if (scope.required_for_production_go && scope.scope_id !== "full-production-readiness") {
    failures.push(scope.scope_id + ": only the full production scope may satisfy Production GO.");
  }
}
const fullScope = scopes.find(scope => scope.scope_id === "full-production-readiness");
const mandatoryIds = rows.filter(row => ["Critical", "High"].includes(row.priority)).map(row => row.test_id);
if (!fullScope || fullScope.required_for_production_go !== true ||
    JSON.stringify(fullScope.required_test_ids) !== JSON.stringify(mandatoryIds)) {
  failures.push("full-production-readiness scope must contain exactly the Critical/High matrix inventory in order.");
}
const fullInventoryScope = scopes.find(scope => scope.scope_id === "full-test-inventory");
if (!fullInventoryScope || fullInventoryScope.required_for_production_go !== false ||
    JSON.stringify(fullInventoryScope.required_test_ids) !== JSON.stringify(rows.map(row => row.test_id))) {
  failures.push("full-test-inventory scope must contain the complete canonical matrix and must not be a Production GO scope.");
}
const matrixPrefixes = [...new Set(rows.map(row => row.test_id.replace(/-\d{3}$/, "")))];
for (const prefix of matrixPrefixes) {
  const domainScope = scopes.find(scope => scope.scope_id === "domain:" + prefix);
  const expectedIds = rows.filter(row => row.test_id.startsWith(prefix + "-")).map(row => row.test_id);
  if (!domainScope || domainScope.required_for_production_go !== false ||
      JSON.stringify(domainScope.required_test_ids) !== JSON.stringify(expectedIds)) {
    failures.push("domain:" + prefix + " must exactly match its canonical matrix partition and remain a TEST-RUN-only scope.");
  }
}
for (const scope of scopes) {
  if (scope.scope_id !== "full-production-readiness" && scope.required_for_production_go !== false) {
    failures.push(scope.scope_id + ": only full-production-readiness may be marked for Production GO.");
  }
}
for (const row of rows) {
  const matches = registryTests.filter(item => item.test_id === row.test_id);
  if (matches.length !== 1) {
    failures.push(`${row.test_id}: expected exactly one registry record; found ${matches.length}.`);
    incomplete.push(row.test_id);
    continue;
  }
  const item = matches[0];
  if (item.priority !== row.priority || item.requirement !== row.requirement) {
    failures.push(`${row.test_id}: priority/requirement drift from canonical matrix.`);
  }
  if (item.required_for_test_go !== true) failures.push(`${row.test_id}: required_for_test_go must be explicitly true.`);
  if (item.required_for_production_go !== ["Critical", "High"].includes(row.priority)) {
    failures.push(`${row.test_id}: required_for_production_go does not match matrix priority.`);
  }
  if (!["implemented", "blocked", "not_implemented"].includes(item.lifecycle)) {
    failures.push(`${row.test_id}: invalid lifecycle state.`);
  }
  if (!Array.isArray(item.mappings)) {
    failures.push(`${row.test_id}: mappings must be an array.`);
    incomplete.push(row.test_id);
    continue;
  }
  if (item.lifecycle !== "implemented" || item.mappings.length === 0) {
    incomplete.push(row.test_id);
    const status = item.lifecycle === "blocked" ? "BLOCKED" : "UNMAPPED";
    coverageGaps.push(`${status}: ${row.test_id} has no verified executable or controlled host mapping (lifecycle=${item.lifecycle}).`);
  } else {
    mapped.push(row.test_id);
  }
  if (item.lifecycle !== "implemented" && !item.lifecycle_reason) {
    failures.push(`${row.test_id}: blocked/unimplemented requirement needs an explicit reason.`);
  }
  for (const mapping of item.mappings) {
    if (!mapping.mapping_id || globalMappingIds.has(mapping.mapping_id)) failures.push(`${row.test_id}: missing or globally duplicated mapping_id.`);
    globalMappingIds.add(mapping.mapping_id);
    if (!["automated", "host_procedure"].includes(mapping.kind)) failures.push(`${row.test_id}: invalid mapping kind.`);
    if (!/^L[0-6]$/.test(mapping.layer ?? "")) failures.push(`${row.test_id}: invalid/missing test layer.`);
    if (!mapping.environment || !mapping.ci_job || !mapping.evidence_format) failures.push(`${row.test_id}: mapping lacks environment, CI job, or evidence format.`);
    if (mapping.kind === "automated" && (!mapping.test_path || !mapping.test_selector || !mapping.assertion_id || !mapping.command || !mapping.report_path || !mapping.report_identity)) {
      failures.push(`${row.test_id}: automated mapping must identify path, stable selector, assertion, command, report path, and report identity.`);
    }
    if (mapping.kind === "host_procedure" && (!mapping.requires_target_host || !mapping.procedure || mapping.evidence_format !== "host-attestation")) {
      failures.push(`${row.test_id}: host procedure must declare target-host requirement and procedure.`);
    }
  }
}
for (const id of registrySet) if (!matrixIds.has(id)) failures.push(`${id}: registry ID is absent from canonical matrix.`);
for (const id of new Set(registryIds)) if (registryIds.filter(value => value === id).length !== 1) failures.push(`${id}: duplicate registry ID.`);
if (registryTests.length !== rows.length) failures.push("Registry record count does not equal the canonical matrix inventory.");
console.log(`Matrix IDs: ${rows.length}; registry records: ${registryTests.length}`);
console.log(`Verified mapped requirements: ${mapped.length}/${rows.length}`);
console.log(`Unmapped or blocked requirements: ${incomplete.length}`);
if (failures.length) {
  console.error(`Registry integrity: FAIL (${failures.length} findings)`);
  for (const failure of failures) console.error("FAIL: " + failure);
  process.exitCode = 1;
} else if (coverageGaps.length) {
  console.warn(`Registry coverage: INCOMPLETE (${coverageGaps.length} requirements need verified mappings)`);
  for (const gap of coverageGaps) console.warn(gap);
  process.exitCode = 2;
} else {
  console.log("Registry integrity: PASS");
  console.log("Registry coverage: COMPLETE");
}

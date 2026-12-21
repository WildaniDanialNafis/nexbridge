import { readFile } from "node:fs/promises";

const schema = JSON.parse(await readFile("docs/PRODUCTION_READINESS_TEST_REGISTRY.schema.json", "utf8"));
const registry = JSON.parse(await readFile("docs/PRODUCTION_READINESS_TEST_REGISTRY.json", "utf8"));
const errors = [];

function checkObject(value, definition, label) {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    errors.push(label + " must be an object.");
    return;
  }
  for (const key of definition.required ?? []) {
    if (!(key in value)) errors.push(label + " is missing required property " + key + ".");
  }
  if (definition.additionalProperties === false) {
    for (const key of Object.keys(value)) {
      if (!(key in definition.properties)) errors.push(label + " has unknown property " + key + ".");
    }
  }
  for (const [key, property] of Object.entries(definition.properties ?? {})) {
    if (!(key in value)) continue;
    const item = value[key];
    if (property.type === "string" && (typeof item !== "string" || item.length < (property.minLength ?? 0))) {
      errors.push(label + "." + key + " must be a non-empty string.");
    }
    if (property.type === "boolean" && typeof item !== "boolean") errors.push(label + "." + key + " must be boolean.");
    if (property.type === "array" && !Array.isArray(item)) errors.push(label + "." + key + " must be an array.");
    if (property.enum && !property.enum.includes(item)) errors.push(label + "." + key + " has unsupported value " + String(item) + ".");
    if (property.const !== undefined && item !== property.const) errors.push(label + "." + key + " must equal " + String(property.const) + ".");
    if (property.pattern && typeof item === "string" && !(new RegExp(property.pattern)).test(item)) {
      errors.push(label + "." + key + " does not match " + property.pattern + ".");
    }
  }
}

if (!schema || schema.type !== "object" || !schema.$defs?.test?.properties?.mappings?.items) {
  errors.push("Registry JSON Schema is missing the required object/test/mapping definitions.");
} else {
  if (!schema.required.includes("matrix_blob_sha") || schema.required.includes("matrix_sha256")) {
    errors.push("Schema required list must require matrix_blob_sha and must not require matrix_sha256.");
  }
  if (!schema.required.includes("scopes") || schema.properties?.scopes?.items?.$ref !== "#/$defs/scope" || !schema.$defs.scope) {
    errors.push("Schema must define canonical scopes using $defs.scope.");
  }
  if (!schema.properties?.matrix_blob_sha || schema.properties.matrix_sha256) {
    errors.push("Schema matrix identity property must be matrix_blob_sha only.");
  }
  checkObject(registry, schema, "registry");
  const testDefinition = schema.$defs.test;
  const mappingDefinition = testDefinition.properties.mappings.items;
  const scopeDefinition = schema.$defs.scope;
  if (!Array.isArray(registry.tests)) {
    errors.push("registry.tests must be an array.");
  } else {
    registry.tests.forEach((item, index) => {
      const label = "tests[" + index + "]";
      checkObject(item, testDefinition, label);
      if (item.mappings !== undefined && Array.isArray(item.mappings)) {
        item.mappings.forEach((mapping, mappingIndex) => {
          checkObject(mapping, mappingDefinition, label + ".mappings[" + mappingIndex + "]");
          if (mapping.kind === "automated" &&
              ["test_path", "test_selector", "assertion_id", "command", "report_path", "report_identity"].some(key => !mapping[key])) {
            errors.push(label + ".mappings[" + mappingIndex + "] automated mapping is missing selector/assertion/report fields.");
          }
          if (mapping.kind === "host_procedure" &&
              (mapping.requires_target_host !== true || !mapping.procedure || mapping.evidence_format !== "host-attestation")) {
            errors.push(label + ".mappings[" + mappingIndex + "] host procedure is missing target-host attestation requirements.");
          }
        });
      }
    });
  }
  if (!Array.isArray(registry.scopes) || registry.scopes.length === 0) {
    errors.push("registry.scopes must be a non-empty array.");
  } else {
    const testIds = new Set((registry.tests ?? []).map(item => item.test_id));
    const scopeIds = new Set();
    registry.scopes.forEach((scope, index) => {
      const label = "scopes[" + index + "]";
      checkObject(scope, scopeDefinition, label);
      if (scopeIds.has(scope.scope_id)) errors.push(label + " duplicates scope_id " + scope.scope_id + ".");
      scopeIds.add(scope.scope_id);
      if (!Array.isArray(scope.required_test_ids) || scope.required_test_ids.length === 0) {
        errors.push(label + ".required_test_ids must be a non-empty array.");
      } else {
        if (new Set(scope.required_test_ids).size !== scope.required_test_ids.length) errors.push(label + " contains duplicate Test IDs.");
        for (const id of scope.required_test_ids) if (!testIds.has(id)) errors.push(label + " references unknown Test ID " + id + ".");
      }
    });
  }
}
if (errors.length) {
  for (const error of errors) console.error("FAIL: " + error);
  process.exitCode = 1;
} else {
  console.log("Registry schema validation: PASS (" + registry.tests.length + " records; " + registry.tests.reduce((sum, item) => sum + item.mappings.length, 0) + " mappings)");
}

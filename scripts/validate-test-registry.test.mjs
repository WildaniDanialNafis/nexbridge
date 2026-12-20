import test from "node:test";
import assert from "node:assert/strict";
import { execFileSync, spawnSync } from "node:child_process";
import { mkdtemp, mkdir, readFile, rm, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const sourceDirectory = path.dirname(fileURLToPath(import.meta.url));
const matrix = [
  "| Test ID | Priority | Requirement / expected result | Existing coverage / target |",
  "|---|---|---|---|",
  "| BASE-001 | Critical | Dashboard route remains functional | browser suite |",
  "| HOST-001 | High | Target host isolation is verified | Ubuntu host |",
  "| UI-001 | Medium | Dashboard layout remains usable | browser suite |",
].join("\n") + "\n";

async function fixture(t, { mapped = false, staleMatrix = false } = {}) {
  const root = await mkdtemp(path.join(os.tmpdir(), "nexbridge-registry-"));
  t.after(() => rm(root, { recursive: true, force: true }));
  await mkdir(path.join(root, "docs"), { recursive: true });
  await mkdir(path.join(root, "scripts"), { recursive: true });
  execFileSync("git", ["init", "--quiet"], { cwd: root });
  await writeFile(path.join(root, "docs/PRODUCTION_READINESS_TEST_MATRIX.md"), matrix);
  const validator = await readFile(path.join(sourceDirectory, "validate-test-registry.mjs"), "utf8");
  await writeFile(path.join(root, "scripts/validate-test-registry.mjs"), validator);

  const ids = ["BASE-001", "HOST-001", "UI-001"];
  const priorities = ["Critical", "High", "Medium"];
  const prefixes = ["BASE", "HOST", "UI"];
  const tests = ids.map((test_id, index) => ({
    test_id,
    priority: priorities[index],
    requirement: [
      "Dashboard route remains functional",
      "Target host isolation is verified",
      "Dashboard layout remains usable",
    ][index],
    required_for_test_go: true,
    required_for_production_go: index < 2,
    lifecycle: mapped ? "implemented" : "not_implemented",
    ...(mapped ? {} : { lifecycle_reason: "No verified mapping is declared in this fixture." }),
    mappings: mapped ? [{
      mapping_id: test_id + "-mapping",
      kind: "automated",
      test_path: "tests/fixture.test.mjs",
      test_selector: "fixture::" + test_id,
      assertion_id: test_id + "-assertion",
      command: "node --test tests/fixture.test.mjs",
      layer: "L2",
      environment: "ubuntu-24.04",
      ci_job: "registry-fixture",
      evidence_format: "junit",
      report_path: "test-results/junit.xml",
      report_identity: "Fixture " + test_id,
    }] : [],
  }));
  const matrixBlob = execFileSync("git", ["hash-object", "docs/PRODUCTION_READINESS_TEST_MATRIX.md"], {
    cwd: root, encoding: "utf8",
  }).trim();
  const registry = {
    schema_version: 1,
    registry_version: "fixture-1",
    matrix_blob_sha: staleMatrix ? "0".repeat(64) : matrixBlob,
    tests,
    scopes: [
      { scope_id: "full-production-readiness", description: "Mandatory fixture scope.", required_for_production_go: true, required_test_ids: ids.slice(0, 2) },
      { scope_id: "full-test-inventory", description: "Complete fixture inventory.", required_for_production_go: false, required_test_ids: ids },
      ...prefixes.map((prefix, index) => ({
        scope_id: "domain:" + prefix,
        description: "Fixture domain.",
        required_for_production_go: false,
        required_test_ids: [ids[index]],
      })),
    ],
  };
  await writeFile(path.join(root, "docs/PRODUCTION_READINESS_TEST_REGISTRY.json"), JSON.stringify(registry, null, 2));
  return root;
}

async function run(root) {
  return spawnSync(process.execPath, ["scripts/validate-test-registry.mjs"], {
    cwd: root,
    encoding: "utf8",
  });
}

test("incomplete requirement coverage is diagnostic, not registry-integrity failure", async t => {
  const root = await fixture(t);
  const result = await run(root);
  assert.equal(result.status, 2, result.stderr);
  assert.match(result.stdout, /Registry coverage: INCOMPLETE/);
  assert.match(result.stderr, /UNMAPPED: BASE-001/);
  assert.doesNotMatch(result.stderr, /Registry integrity: FAIL/);
});

test("stale matrix identity remains a blocking integrity failure", async t => {
  const root = await fixture(t, { staleMatrix: true });
  const result = await run(root);
  assert.equal(result.status, 1);
  assert.match(result.stderr, /Registry integrity: FAIL/);
  assert.match(result.stderr, /matrix_blob_sha does not match/);
});

test("complete canonical mappings produce complete coverage", async t => {
  const root = await fixture(t, { mapped: true });
  const result = await run(root);
  assert.equal(result.status, 0, result.stderr);
  assert.match(result.stdout, /Registry integrity: PASS/);
  assert.match(result.stdout, /Registry coverage: COMPLETE/);
  assert.match(result.stdout, /Verified mapped requirements: 3\/3/);
});

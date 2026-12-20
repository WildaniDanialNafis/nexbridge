import test from "node:test";
import assert from "node:assert/strict";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { spawnSync } from "node:child_process";
import os from "node:os";
import path from "node:path";

const sha = "a".repeat(64);
const env = {
  ...process.env,
  GITHUB_SHA: sha,
  GITHUB_REPOSITORY: "WildaniDanialNafis/nexbridge",
  GITHUB_WORKFLOW: "NexBridge Production Readiness",
  GITHUB_WORKFLOW_SHA: sha,
  GITHUB_RUN_ID: "50600000000",
  GITHUB_RUN_ATTEMPT: "1",
  GITHUB_JOB: "dashboard-browser",
};

async function fixture(t, discovery) {
  const root = await mkdtemp(path.join(os.tmpdir(), "nexbridge-collection-"));
  t.after(() => rm(root, { recursive: true, force: true }));
  const registry = path.join(root, "registry.json");
  const report = path.join(root, "discovery.txt");
  const output = path.join(root, "collection.json");
  await writeFile(registry, JSON.stringify({
    schema_version: 1,
    tests: [{
      test_id: "E2E-002",
      mappings: [{
        mapping_id: "E2E-002-dashboard",
        kind: "automated",
        ci_job: "dashboard-browser",
        test_path: "tests/e2e/dashboard-relay.spec.ts",
        test_selector: "E2E-002 Dashboard folder refresh",
        command: "npm run test:dashboard:browser",
      }],
    }],
  }));
  await writeFile(report, discovery);
  return { root, registry, report, output };
}
function run(paths, command = "npm run test:dashboard:browser") {
  return spawnSync(process.execPath, [
    "scripts/build-test-collection-manifest.mjs",
    "--job", "dashboard-browser",
    "--registry", paths.registry,
    "--discovery-report", paths.report,
    "--output", paths.output,
    "--execution-command", command,
  ], { encoding: "utf8", env });
}

test("collection manifest binds only canonical selectors present in runner discovery output", async t => {
  const paths = await fixture(t,
    "Listing tests/e2e/dashboard-relay.spec.ts › E2E-002 Dashboard folder refresh\n");
  const result = run(paths);
  assert.equal(result.status, 0, result.stderr);
  const manifest = JSON.parse(await readFile(paths.output, "utf8"));
  assert.equal(manifest.candidate_sha, sha);
  assert.equal(manifest.job, "dashboard-browser");
  assert.equal(manifest.execution_command, "npm run test:dashboard:browser");
  assert.equal(manifest.collected_tests.length, 1);
  assert.equal(manifest.collected_tests[0].mapping_id, "E2E-002-dashboard");
  assert.equal(manifest.discovery_report.sha256.length, 64);
});

test("a canonical selector absent from discovery remains uncollected", async t => {
  const paths = await fixture(t, "Listing tests/e2e/dashboard-relay.spec.ts\nOther test title\n");
  const result = run(paths);
  assert.equal(result.status, 0, result.stderr);
  const manifest = JSON.parse(await readFile(paths.output, "utf8"));
  assert.deepEqual(manifest.collected_tests, []);
});

test("a mapping cannot claim a different command from the owning CI job", async t => {
  const paths = await fixture(t,
    "tests/e2e/dashboard-relay.spec.ts › E2E-002 Dashboard folder refresh");
  const result = run(paths, "npm run test:dashboard:browser -- --grep E2E-002");
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /Executed command differs from canonical mapping/);
});


test("duplicate selector records are rejected as ambiguous", async t => {
  const paths = await fixture(t,
    "tests/e2e/dashboard-relay.spec.ts › E2E-002 Dashboard folder refresh\\ntests/e2e/dashboard-relay.spec.ts › E2E-002 Dashboard folder refresh\\n");
  const result = run(paths);
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /appears more than once in discovery output/);
});

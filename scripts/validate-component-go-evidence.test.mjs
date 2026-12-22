import test from "node:test";
import assert from "node:assert/strict";
import { mkdtemp, rm, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { spawnSync } from "node:child_process";

const sha = "a".repeat(64);
async function run(t, status = "PASS", candidate = sha) {
  const root = await mkdtemp(path.join(os.tmpdir(), "nexbridge-component-go-"));
  t.after(() => rm(root, { recursive: true, force: true }));
  const evidence = {
    schema_version: 1, repository: "WildaniDanialNafis/nexbridge", candidate_sha: candidate,
    timestamp: "2026-12-22T00:00:00.000Z",
    components: Object.fromEntries(["runner", "agent", "executor", "integration"].map(name => [name, {
      status: name === "executor" ? status : "PASS", evidence: { digest: "b".repeat(64) },
    }])),
  };
  const file = path.join(root, "evidence.json");
  await writeFile(file, JSON.stringify(evidence));
  return { file, root };
}
test("COMP-GO-001 accepts complete candidate-bound component PASS evidence", async t => {
  const fixture = await run(t);
  const result = spawnSync(process.execPath, ["scripts/validate-component-go-evidence.mjs", fixture.file, "--candidate-sha", sha, "--require-go"], { encoding: "utf8" });
  assert.equal(result.status, 0, result.stderr);
});
test("COMP-GO-002 rejects a component that is not PASS", async t => {
  const fixture = await run(t, "BLOCKED");
  const result = spawnSync(process.execPath, ["scripts/validate-component-go-evidence.mjs", fixture.file, "--candidate-sha", sha, "--require-go"], { encoding: "utf8" });
  assert.notEqual(result.status, 0);
});
test("COMP-GO-003 rejects evidence from a different candidate SHA", async t => {
  const fixture = await run(t, "PASS", "c".repeat(64));
  const result = spawnSync(process.execPath, ["scripts/validate-component-go-evidence.mjs", fixture.file, "--candidate-sha", sha], { encoding: "utf8" });
  assert.notEqual(result.status, 0);
});

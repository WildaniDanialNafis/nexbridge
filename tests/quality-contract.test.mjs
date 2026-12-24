import test from "node:test";
import assert from "node:assert/strict";
import { chmod, lstat, mkdir, mkdtemp, readFile, readdir, rm, symlink } from "node:fs/promises";
import { existsSync } from "node:fs";
import { spawnSync } from "node:child_process";
import path from "node:path";
import os from "node:os";

const root = process.cwd();
const python = existsSync(path.join(root, "agent", ".venv", "bin", "python"))
  ? path.join(root, "agent", ".venv", "bin", "python")
  : "/usr/bin/python3";
function run(command, args, timeout = 900_000) {
  const result = spawnSync(command, args, {
    cwd: root,
    encoding: "utf8",
    timeout,
    maxBuffer: 32 * 1024 * 1024,
    env: {
      ...process.env,
      CI: "true",
      NEXT_TELEMETRY_DISABLED: "1",
      PYTHONPATH: [process.env.PYTHONPATH, path.join(root, "agent")].filter(Boolean).join(path.delimiter),
    },
  });
  assert.ifError(result.error);
  assert.equal(result.status, 0, [
    command, ...args, "exit=" + result.status,
    result.stdout?.slice(-12000), result.stderr?.slice(-12000),
  ].filter(Boolean).join("\n"));
  return result;
}
async function walk(directory) {
  if (!existsSync(directory)) return [];
  const found = [];
  for (const entry of await readdir(directory, { withFileTypes: true })) {
    const full = path.join(directory, entry.name);
    if (entry.isDirectory()) found.push(...await walk(full));
    else if (entry.isFile()) found.push(full);
  }
  return found;
}

test("QUAL-001 Full repository QA passes on the exact candidate SHA", async () => {
  const manifest = JSON.parse(await readFile(path.join(root, "package.json"), "utf8"));
  const qaCommand = manifest.scripts?.["qa:ci"];
  assert.equal(typeof qaCommand, "string");
  for (const requiredStep of [
    "verify:install",
    "lint",
    "build",
    "test:bridge",
    "test:worker",
  ]) {
    assert.ok(qaCommand.includes(requiredStep), "qa:ci is missing " + requiredStep);
  }
  const source = await readFile(new URL(import.meta.url), "utf8");
  assert.match(source, /BASE-008 Full repository QA passes on the candidate SHA/);
});

test("QUAL-002 All Python Agent tests pass with warnings treated as errors", { timeout: 600_000 }, () => {
  run(python, ["-W", "error", "-m", "pytest", "agent/tests", "-q"], 600_000);
});

test("QUAL-003 Python compileall passes with warnings treated as errors", () => {
  run("/usr/bin/python3", ["-W", "error", "-m", "compileall", "-q", "agent/nexbridge_agent", "agent/tests"]);
});

test("QUAL-004 ESLint completes with zero warnings", { timeout: 300_000 }, () => {
  run("npx", ["eslint", ".", "--max-warnings=0"], 300_000);
});

test("QUAL-005 TypeScript validation and production build pass", { timeout: 600_000 }, () => {
  run("npm", ["run", "build"], 600_000);
});

test("QUAL-006 npm audit reports no unresolved moderate or higher vulnerabilities", { timeout: 300_000 }, () => {
  run("npm", ["audit", "--audit-level=moderate"], 300_000);
});

test("QUAL-007 Generated test artifacts and logs contain no recognizable secret material", async () => {
  const candidates = [
    ...(await walk(path.join(root, "test-results"))),
    ...(await walk(path.join(root, "readiness-reports"))),
    ...(await walk(path.join(root, "agent"))).filter(file => /(?:\.log|\.jsonl)$/.test(file)),
  ];
  const secretPatterns = [
    /-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----/,
    /\bgh[pousr]_[A-Za-z0-9]{30,}\b/,
    /\bgithub_pat_[A-Za-z0-9_]{30,}\b/,
    /\bAKIA[0-9A-Z]{16}\b/,
    /\b(?:CF_API_TOKEN|CLOUDFLARE_API_TOKEN)\s*[:=]\s*[^\s"'']{20,}/i,
  ];
  for (const file of candidates) {
    const body = await readFile(file, "utf8");
    for (const pattern of secretPatterns) assert.doesNotMatch(body, pattern, "Secret-like material found in " + path.relative(root, file));
  }
});

test("Staging launcher bootstraps a private env file and rejects symlinks", async () => {
  const temporary = await mkdtemp(path.join(os.tmpdir(), "nexbridge-staging-launcher-"));
  const home = path.join(temporary, "home");
  const agent = path.join(temporary, "agent");
  try {
    await mkdir(agent, { recursive: true });
    await mkdir(home, { recursive: true });
    const launcher = path.join(agent, "run.sh");
    const example = path.join(agent, ".env.example");
    await Promise.all([
      (await import("node:fs/promises")).copyFile(path.join(root, "agent", "run.sh"), launcher),
      (await import("node:fs/promises")).copyFile(path.join(root, "agent", ".env.example"), example),
    ]);
    await chmod(launcher, 0o755);
    const firstRun = spawnSync("bash", [launcher], {
      cwd: agent,
      encoding: "utf8",
      env: { ...process.env, HOME: home },
      timeout: 15_000,
    });
    assert.ifError(firstRun.error);
    assert.equal(firstRun.status, 0, firstRun.stdout + firstRun.stderr);
    assert.equal((await lstat(path.join(home, "Downloads"))).isDirectory(), true);
    const envFile = path.join(agent, ".env");
    const envInfo = await lstat(envFile);
    assert.equal(envInfo.isFile(), true);
    assert.equal(envInfo.mode & 0o777, 0o600);
    assert.equal(await readFile(envFile, "utf8"), await readFile(example, "utf8"));
    assert.equal(existsSync(path.join(agent, ".venv")), false);

    await rm(envFile);
    await symlink(".env.example", envFile);
    const symlinkRun = spawnSync("bash", [launcher], {
      cwd: agent,
      encoding: "utf8",
      env: { ...process.env, HOME: home },
      timeout: 15_000,
    });
    assert.ifError(symlinkRun.error);
    assert.notEqual(symlinkRun.status, 0);
    assert.match(symlinkRun.stderr, /symbolic link/);
  } finally {
    await rm(temporary, { recursive: true, force: true });
  }
});

test("QUAL-008 CI workflow is configured for feature pushes and pull requests", async () => {
  const workflow = await readFile(path.join(root, ".github/workflows/production-readiness.yml"), "utf8");
  assert.match(workflow, /pull_request\s*:/);
  assert.match(workflow, /push\s*:/);
  assert.match(workflow, /"feat\/\*\*"/);
  assert.match(workflow, /"security\/\*\*"/);
  assert.match(workflow, /"test\/\*\*"/);
});

test("QUAL-009 workflow dispatch write permission is isolated to the trusted main-only job", async () => {
  const all = await readFile(path.join(root, ".github/workflows/production-readiness.yml"), "utf8");
  assert.match(all, /permissions:\s*\n\s+actions:\s*read\s*\n\s+contents:\s*read/);
  assert.match(all, /linux-host-verification:\s*\n[\s\S]*?permissions:\s*\n\s+actions:\s*read\s*\n\s+contents:\s*read/);
  assert.match(all, /linux-host-verification:\s*\n\s+name: Verify trusted target-host acceptance\s*\n\s+if: \$\{\{ !\(github\.event_name == 'push' && github\.ref == 'refs\/heads\/main' && github\.actor == 'WildaniDanialNafis'\) \}\}/);
  assert.match(all, /main-trusted-host-dispatch:\s*\n\s+name: Dispatch candidate-bound trusted host acceptance\s*\n\s+if: \$\{\{ github\.event_name == 'push' && github\.ref == 'refs\/heads\/main' && github\.actor == 'WildaniDanialNafis' \}\}\s*\n\s+permissions:\s*\n\s+actions:\s*write\s*\n\s+contents:\s*read/);
  assert.equal((all.match(/^\s+actions:\s*write\s*$/gm) ?? []).length, 1);
  const privilegedDispatch = all.match(/  main-trusted-host-dispatch:\n([\s\S]*?)(?=\n  [a-z0-9-]+:\n|$)/)?.[1] ?? "";
  assert.ok(privilegedDispatch.length > 0, "Missing trusted main-only dispatch job");
  assert.match(privilegedDispatch, /actions\/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1/);
  assert.match(privilegedDispatch, /actions\/setup-node@8fccf151e3ba8038c300f83b40c8fd1e94f9c5ce/);
  assert.match(privilegedDispatch, /actions\/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9/);
  assert.doesNotMatch(privilegedDispatch, /uses: actions\/[^@\s]+@v[0-9]/);
  const hostDispatch = await readFile(path.join(root, "scripts/verify-host-acceptance-event.sh"), "utf8");
  const trustedWorkflow = await readFile(path.join(root, ".github/workflows/trusted-host-acceptance.yml"), "utf8");
  const provisioner = await readFile(path.join(root, "scripts/provision-host-acceptance.sh"), "utf8");
  const expectedControllerBlob = trustedWorkflow.match(/EXPECTED_ROOT_CONTROLLER_BLOB:\s*([a-f0-9]{64})/)?.[1];
  const provisionerControllerBlob = provisioner.match(/readonly HELPER_GIT_BLOB_SHA256="([a-f0-9]{64})"/)?.[1];
  assert.ok(expectedControllerBlob, "Trusted workflow must declare a full root-controller blob pin");
  assert.equal(provisionerControllerBlob, expectedControllerBlob, "Provisioner and trusted workflow must pin the same root-controller blob");
  assert.match(trustedWorkflow, /grep -Fq "readonly HELPER_GIT_BLOB_SHA256=\\"\$\{EXPECTED_ROOT_CONTROLLER_BLOB\}\\""/);
  assert.match(all, /linux-host-verification:\s*\n[\s\S]*?runs-on: ubuntu-24\.04/);
  assert.match(hostDispatch, /TRUSTED_HOST_BRANCH="main"/);
  assert.match(hostDispatch, /-f "ref=main"/);
  assert.doesNotMatch(hostDispatch, /sudo -n|security\/pinned-root-host-bootstrap/);
  assert.match(trustedWorkflow, /github\.ref == 'refs\/heads\/main'/);
  assert.match(trustedWorkflow, /require_ancestor "Candidate commit" "\$CANDIDATE_SHA" "\$MAIN_SHA"/);
  assert.match(trustedWorkflow, /require_equal "Dispatch candidate\/current main" "\$GITHUB_SHA" "\$MAIN_SHA"/);
  assert.match(trustedWorkflow, /require_commit "Workflow source SHA" "\$GITHUB_WORKFLOW_SHA"/);
  assert.match(trustedWorkflow, /SOURCE_WORKFLOW_BLOB="\$\(git rev-parse "\$GITHUB_WORKFLOW_SHA:\.github\/workflows\/trusted-host-acceptance\.yml"\)"/);
  assert.match(trustedWorkflow, /require_equal "Workflow source file blob" "\$SOURCE_WORKFLOW_BLOB" "\$CANDIDATE_WORKFLOW_BLOB"/);
  assert.doesNotMatch(trustedWorkflow, /git merge-base --is-ancestor "\$GITHUB_WORKFLOW_SHA"/);
  assert.match(trustedWorkflow, /persist-credentials: false/);
  assert.match(trustedWorkflow, /git fetch --no-tags origin main/);
  assert.match(trustedWorkflow, /FETCH_HEAD/);
  assert.match(trustedWorkflow, /uses: actions\/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1/);
  assert.match(trustedWorkflow, /uses: actions\/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0/);
  assert.match(trustedWorkflow, /uses: actions\/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9/);
  assert.doesNotMatch(trustedWorkflow, /security\/pinned-root-host-bootstrap/);
  const inventoryWorkflow = await readFile(path.join(root, ".github/workflows/trusted-host-inventory.yml"), "utf8");
  assert.match(inventoryWorkflow, /branches:\s*\n\s+- main/);
  assert.match(inventoryWorkflow, /github\.ref == 'refs\/heads\/main' && github\.actor == 'WildaniDanialNafis'/);
  assert.match(inventoryWorkflow, /actions\/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1/);
  assert.match(inventoryWorkflow, /fetch-depth: 0/);
  assert.match(inventoryWorkflow, /ref: \$\{\{ github\.ref \}\}/);
  assert.match(inventoryWorkflow, /actions\/upload-artifact@b7c566a772e6b6bfb58ed0dc250532a479d7789f/);
  assert.doesNotMatch(inventoryWorkflow, /test\/go-decision-contract/);
  assert.doesNotMatch(inventoryWorkflow, /GITHUB_WORKFLOW_SHA/);
  assert.match(inventoryWorkflow, /test "\$\(git rev-parse HEAD\)" = "\$GITHUB_SHA"/);
  assert.match(inventoryWorkflow, /persist-credentials: false/);
  assert.match(hostDispatch, /return_run_details=true/);
  assert.match(hostDispatch, /BEFORE_RUN_IDS/);
  assert.match(hostDispatch, /event=workflow_dispatch/);
  assert.match(hostDispatch, /\.display_title/);
  assert.match(hostDispatch, /\.workflow_run_id/);
  assert.doesNotMatch(all, /contents:\s*write|pull-requests:\s*write|id-token:\s*write/);
  assert.doesNotMatch(all, /(?:npm run cf:web:deploy|npm run cf:deploy|wrangler deploy)/);
});

test("QUAL-011 Trusted-host Agent acceptance uses the system Python runtime", async () => {
  const workflow = await readFile(path.join(root, ".github/workflows/trusted-host-acceptance.yml"), "utf8");
  const projectStoreTests = await readFile(path.join(root, "agent/tests/test_project_store.py"), "utf8");
  const executorTests = await readFile(path.join(root, "agent/tests/test_executor_processes.py"), "utf8");
  assert.ok(workflow.includes("Prepare isolated host-test Python environment"));
  assert.ok(workflow.includes("python -m venv /tmp/nexbridge-host-venv"));
  assert.ok(workflow.includes("Prepare system-runtime Agent test environment"));
  assert.ok(workflow.includes("/usr/bin/python3 -m venv /tmp/nexbridge-agent-venv"));
  assert.ok(workflow.includes("/tmp/nexbridge-agent-venv/bin/python -W error -m pytest agent/tests -q --junitxml=agent-host-acceptance.junit"));
  assert.ok(projectStoreTests.includes('TEST-ID: ISO-007'));
  assert.ok(projectStoreTests.includes('patch.object(ProjectStore, "_mount_id_for_fd"'));
  assert.doesNotMatch(projectStoreTests, /sudo.*(?:mount|umount)/);
  assert.ok(executorTests.includes("SYSTEM_PYTHON = str(Path(sys.executable).resolve())"));
  assert.ok(!executorTests.includes("argv=[sys.executable"));
});

test("QUAL-010 Evidence provenance is bound to the exact checked-out candidate and workflow run", {
  skip: process.env.GITHUB_ACTIONS !== "true",
}, () => {
  const sha = process.env.GITHUB_SHA;
  assert.match(sha ?? "", /^[a-f0-9]{40,64}$/i);
  const checkedOut = run("git", ["rev-parse", "HEAD"]).stdout.trim();
  assert.equal(checkedOut, sha);
  for (const key of ["GITHUB_REPOSITORY", "GITHUB_WORKFLOW", "GITHUB_WORKFLOW_SHA", "GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT", "GITHUB_JOB"]) {
    assert.ok(process.env[key], "Missing workflow provenance field " + key);
  }
});

test("BASE-008 Full repository QA passes on the candidate SHA", { timeout: 1_200_000 }, () => {
  run("npm", ["run", "qa:ci"]);
  run(python, ["-W", "error", "-m", "pytest", "agent/tests", "-q"], 600_000);
  run("/usr/bin/python3", ["-W", "error", "-m", "compileall", "-q", "agent/nexbridge_agent", "agent/tests"]);
});

# NexBridge Production Readiness — Ubuntu Host Test Runbook

**Status:** Designed; NOT RUN  
**Target:** Product Owner's Ubuntu host, only after the host test fixture and runtime migration are ready.  
**Safety:** This runbook does not provision users, change service units, modify firewall/network settings, or touch real user projects.

## 1. Why host tests are separate

GitHub Actions provides repeatable Linux CI, but it cannot establish the exact target host's UID/GID configuration, systemd system-manager behavior and workspace-FD bind mounts, kernel Landlock ABI, mount behavior, socket permissions, or inherited file descriptors. The target-host suite is mandatory for HOST-* cases in the production readiness matrix.

Do not treat this runbook as permission to provision or alter the host. Any setup requiring sudo, user/group creation, ACL changes, mounts, systemd unit installation, service restarts, or persistent state changes needs separate Product Owner authorization.

## 2. Preconditions

Before running any host acceptance test, the implementation PR must provide:
- a documented, reviewed host fixture setup and teardown;
- a dedicated disposable test source tree containing synthetic files only;
- dedicated test identities and groups already provisioned through an approved procedure;
- a dedicated Project Store root and test state directory;
- a test-only Broker/Project Store/Executor configuration;
- a way to collect logs without exposing secrets;
- a cleanup procedure that refuses to delete paths outside the test fixture.

If any prerequisite is missing, mark the affected HOST-* cases BLOCKED. Do not improvise a substitute using real project directories.

## 3. Read-only host inventory

Capture, without changing the host:
- kernel release and architecture;
- effective UID/GID and supplementary groups of each service process;
- ownership and mode of service sockets, state directories and workspace roots;
- Landlock ABI availability;
- systemd version and whether the system manager accepts every mandatory scope property;
- whether the root-owned helper can bind `/proc/<Executor PID>/fd/<N>` to `/workspace` without exposing the Project Store root;
- whether the Executor service runs in the host user namespace with `NoNewPrivileges=no` (the child scope must independently enforce `NoNewPrivileges=yes`);
- whether `PrivateTmp=yes`, `ProtectSystem=strict`, `InaccessiblePaths`, `NoNewPrivileges`, and the configured UID/GID are effective inside the scope;
- whether process-group stop terminates the systemd scope and reaps every descendant;
- mount IDs and filesystem type for source root, Project Store and workspace root.

Redact usernames if not required for evidence, and never include tokens, private keys or grant material.

## 4. Required host scenarios

| Host Test ID | Scenario | Expected result |
|---|---|---|
| HOST-001 | Verify Agent, Broker, Project Store and Executor identities | Distinct identities and only documented group memberships |
| HOST-002 | Attempt Agent access to Executor socket, signing material and Project Store internals | Denied by OS permissions and peer-UID checks |
| HOST-003 | Open Project Store workspace and transfer its directory FD to Executor | Only the exact authorized workspace descriptor is accepted |
| HOST-004 | Inspect Executor and child descriptor tables in a controlled fixture | No source-root or source-file descriptor is present |
| HOST-005 | Apply Landlock before launching a child process | Child inherits the intended restrictions |
| HOST-006 | Attempt source read/write and sibling-workspace access as Executor UID | All denied; workspace read/write succeeds |
| HOST-007 | Attempt symlink traversal, hardlink alias and bind-mount crossing | Unsafe entries rejected before execution |
| HOST-008 | Start a process tree and stop the managed process | Entire process group is terminated and reaped |
| HOST-009 | Restart Broker/Executor during controlled lifecycle states | State is recovered or safely marked for recovery; no silent loss |
| HOST-010 | Remove/deny a mandatory system-manager property or invalidate the workspace-FD/record binding in the disposable fixture | The actual workspace helper/preflight rejects the launch; no direct or user-manager fallback is attempted |

## 5. Evidence capture

For every case, record Test ID, exact commit SHA, UTC timestamp, host kernel release, command/harness invocation, expected and observed result, relevant exit status and redacted log excerpt, status, and confirmation that only the disposable fixture was touched.

Do not paste complete process environments, /proc/*/environ, secrets, private key data, or full command payloads into evidence.


## 6. Machine-readable evidence handoff

The evidence ledger accepts host evidence only when its `candidate_sha` exactly equals the commit being evaluated. After running the approved host procedure, submit the report through the Production Readiness workflow's optional `host_evidence_json` input on the same branch/commit. The workflow validates the SHA and each HOST Test ID before incorporating the records.

Expected shape:

```json
{
  "candidate_sha": "<full 40- or 64-character candidate SHA>",
  "cases": [
    {
      "test_id": "HOST-001",
      "status": "PASS",
      "evidence": "host-report/HOST-001.txt",
      "timestamp": "2026-12-20T00:00:00Z",
      "environment": "Ubuntu target host; kernel version recorded",
      "reason": "Optional concise observation"
    }
  ]
}
```

Include one record for each executed HOST-* case. Use only PASS, FAIL, BLOCKED or NOT RUN. PASS requires a concrete evidence reference, timestamp and environment. Do not reuse evidence from a different SHA. A missing host record remains BLOCKED in the ledger; malformed or stale-SHA evidence rejects ledger generation.

## 7. Abort conditions

Stop immediately and mark BLOCKED if a test would touch real project/user data; required identities/services are not provisioned; mount/systemd operations require unapproved privilege changes; a test unexpectedly changes source files; cleanup cannot be proven fixture-confined; or logs could expose credentials or grant tokens.

## 8. GO interpretation

All HOST-* Critical cases must PASS against the candidate commit on the target host. A GitHub Actions run on ubuntu-24.04 is supporting evidence, not a substitute for host acceptance. No host test may be marked PASS from source inspection alone.

## Trusted-host workflow boundary

The self-hosted acceptance and inventory workflows are restricted to the protected `main` branch and the repository owner. Security/test feature branches must never execute checked-out workflow or script content on the self-hosted runner. The production-readiness workflow performs ordinary branch and pull-request host-evidence handling on GitHub-hosted `ubuntu-24.04`; only its owner-gated main-branch dispatch invokes the self-hosted acceptance workflow.

The trusted acceptance workflow requires the dispatched candidate SHA, `GITHUB_SHA`, and `GITHUB_WORKFLOW_SHA` to match, verifies that the candidate is the current `main` tip, checks the pinned root-controller blob, and uses full commit-SHA references for every action in the privileged workflow. The inventory workflow is read-only, checks out the exact event SHA, and is also main-only.

# NexBridge Production Readiness Test Plan

**Status:** Test-first readiness program — baseline not yet certified  
**Scope anchor:** Complete NexBridge application — Dashboard, Worker/Relay, bridge, Agent, Broker, Project Store, Executor, cross-component workflows and supported Ubuntu host acceptance  
**Starting revision:** `49c0cb00eaa9fce28773eebd3dffd19900ea797975b31311f962e810f65af860` (PR #64 head)  
**Test branch:** `test/production-readiness-suite`

## 1. Purpose

This plan defines the evidence required before NexBridge can receive a Production GO decision. It is a test contract, not a statement that the current implementation satisfies it.

The current code contains useful unit and component tests for Project Store, workspace descriptors, approvals, process lifecycle, Broker RPC and Landlock. The active runtime integration, durable recovery, atomic publication and real-host isolation still require proof. Existing tests must be audited and mapped before new tests are duplicated.

## 2. Non-goals

This testing effort does not:
- implement or redesign product/runtime features;
- merge PRs #53–#64;
- deploy Cloudflare or change production resources;
- provision Linux users, groups, ACLs, mounts, services, or credentials;
- weaken a test to match current implementation;
- claim host security from a GitHub-hosted runner;
- change the accepted Golden Baseline or staging architecture.

A test that exposes missing behavior is an expected outcome and becomes a bounded implementation issue.

## 3. Result vocabulary

Every test case and every CI job must use exactly one state:

- **PASS** — executed against the stated commit and all assertions passed.
- **FAIL** — executed and one or more assertions failed.
- **BLOCKED** — could not execute because a prerequisite or supported environment is unavailable.
- **NOT RUN** — no execution evidence exists.

A skipped test is not PASS. A test that only checks source text is not proof of runtime behavior. Build success is not integration success.

Each evidence record includes test ID, commit SHA, workflow/run URL or host report, environment, command, actual result, and timestamp. The CI evidence-ledger job aggregates JUnit artifacts and host acceptance evidence into a commit-bound JSON ledger. A test must explicitly include its stable Test ID in the JUnit testcase name or classname; untagged tests remain NOT RUN. HOST-* results require a separate evidence file whose candidate SHA exactly matches the ledger candidate.

## 4. Readiness gates

### Gate A — Existing baseline and regression
- Preserve the accepted Dashboard/Relay/Agent architecture and approved local execution path.
- Run the existing repository QA command and all existing Agent tests.
- Verify lint has zero warnings, type/build checks pass, and no dependency/security audit failures remain.
- Preserve current project discovery, command approval, process controls, Git Manager and LAN development behavior where affected.

### Gate B — Broker / Project Store / Executor runtime integration
- Exercise the actual production entrypoints and Unix sockets, not only isolated handler classes.
- Verify Broker obtains immutable snapshot metadata and asks Project Store to create/open/release a workspace.
- Verify the workspace directory FD is transferred to the active Executor handler and bound to the authenticated workspace identity.
- Verify package-script start/read/list/stop all route through the workspace runtime.
- Verify one-shot operations cannot fall back to the legacy path-based executor.
- Verify malformed, extra, missing, replayed and cross-boundary RPC fields fail closed.

### Gate C — Filesystem and OS isolation
- Executor receives only the intended workspace directory FD; it receives no source-project FD or source path.
- Workspace content is copied to distinct inodes; hardlinks to source are not possible.
- Symlinks, traversal, special files, oversized trees/files, path normalization collisions and mount crossings are rejected.
- Landlock is applied after privilege drop and before child execution.
- Dedicated Agent, Broker, Project Store and Executor identities and socket permissions are enforced.
- Negative tests must attempt reads and writes outside the workspace, including through inherited descriptors and child processes.

### Gate D — Approval and authorization
- Grants bind the exact operation, argv, request/process identity, project, snapshot, digest, source generation, workspace and Executor identity as applicable.
- Altering any bound field invalidates the grant.
- Grants are one-time, replay-resistant, expiry-aware and cross-project/workspace/process resistant.
- Agent cannot read, mint, forward or reuse Executor grants.
- Approval denial, timeout, unavailable approval service, invalid signatures and audit failures fail closed.

### Gate E — Process lifecycle
- Start/read/list/stop are workspace-scoped and correctly correlated.
- Stop terminates the complete process group and descendants, not only the leader.
- Final output and exit state remain readable after stop.
- One-shot terminal/Bash/Git requests are not persisted as managed package processes.
- Duplicate IDs, cross-project reads/stops, stale IDs and request replay are rejected.

### Gate F — Publication and source consistency
- Publication is performed only by the trusted Project Store.
- Publication is permitted only for eligible terminal execution states and matching source generation.
- Source mutation, including ABA mutation, invalidates publication.
- Conflicts and failures produce no partial source writes.
- Publication transaction and workspace are retained for safe recovery after interruption.
- Execution status and publication status are distinct.

### Gate G — Durability and recovery
- Durable process and publication state survives Broker/Executor restart.
- Recovery is idempotent and does not duplicate publication or process actions.
- Crashes at each transaction boundary preserve enough state to recover or safely abandon.
- Cleanup occurs only after terminal state and publication/recovery decisions are durable.
- Concurrency tests cover start/stop/read/publish/release races and lock ordering.

### Gate H — Host acceptance
- On the target Ubuntu host, verify real UID separation, peer credentials, socket ownership/modes, descriptor transfer, FD closure, Landlock ABI/rules, mount behavior, child process inheritance and process-group cleanup.
- Host tests run only in a disposable test fixture with no user project mutation.
- Host provisioning and service changes require separate Product Owner authorization.
- A GitHub-hosted Ubuntu runner may provide Linux CI evidence, but does not replace target-host evidence.

## 5. Test layers and execution locations

| Layer | Runs in GitHub Actions | Requires target Ubuntu |
|---|---:|---:|
| Unit / contract tests | Yes | No |
| Broker–Project Store–Executor IPC integration | Yes | Host-specific confirmation |
| Snapshot/workspace filesystem adversarial tests | Yes | Mount/host behavior confirmation |
| Approval/grant/replay tests | Yes | No |
| Process lifecycle and process-group tests | Yes | Host service-manager confirmation |
| Publication/conflict/atomicity tests | Yes | Filesystem durability confirmation |
| Crash/restart/recovery simulation | Yes | Service-manager confirmation |
| Concurrency/race tests | Yes | No |
| Lint, type/build, warnings, dependency audit | Yes | No |
| Real UID/ACL/socket permission tests | Linux runner + target host | Yes |
| Target kernel Landlock and mount namespace behavior | Linux runner + target host | Yes |
| Production staging E2E / deployment | Not by default | Separate authorization |

## 6. CI requirements

The Production Readiness workflow must:
- run on pushes to active feature/security/test branches and on pull requests;
- use read-only repository permissions;
- never push lockfile or generated changes;
- run Python tests with warnings treated as errors where compatible;
- run Python compile checks with warnings treated as errors;
- run the existing Node/Worker/Agent QA command;
- publish test reports/log evidence without secrets;
- fail on warnings where lint tooling reports warnings;
- pin runtime versions to supported project versions and use bounded job timeouts.

CI green means only the checks actually present in that workflow passed. It does not automatically mean Production GO.

## 7. Test-first workflow for every implementation PR

1. Identify failing or missing Test IDs.
2. Write/extend the test contract before changing runtime behavior.
3. Ensure the test fails for the intended reason on the current implementation (or mark BLOCKED with a concrete prerequisite).
4. Define a bounded implementation scope tied to those IDs.
5. Implement only that scope.
6. Run focused tests, full regression suite, compile/lint/build and security checks.
7. Review whether any existing test was weakened or removed.
8. Record commit-specific evidence and remaining gaps.

## 8. GO decision rules

Production GO requires:
- every Critical and High test in the matrix to be PASS;
- all required CI jobs PASS on the exact candidate commit;
- zero unresolved lint warnings and zero unreviewed dependency vulnerabilities;
- no unresolved critical/high security findings;
- all target-Ubuntu host tests PASS;
- recovery, publication, and active runtime integration proven end-to-end;
- explicit review of all BLOCKED/NOT RUN items, with none remaining in a mandatory gate;
- Product Owner acceptance.

Any failed mandatory test, missing evidence, bypassable legacy execution route, unproven host boundary, or unresolved critical/high issue means **NO-GO**.

## 9. Current known blockers at plan creation

These are known from the repository state and PR #64 description; they are not test results:
- Active Executor runtime still uses the legacy path-bearing handler; workspace handler is not yet wired into it.
- PR #64 Broker process-to-workspace registry is volatile/in-memory.
- Executor process table/history is in-memory.
- Durable publication/recovery is not complete.
- Production host identities/services/ACLs have not been provisioned or validated.
- Project Store documentation explicitly states that publication, durable transaction journal and service boundary are still required.
- PR #64 fixes were pushed after a failing local run; no post-fix full-suite result is recorded here.
- Existing `qa.yml` only triggers for PRs targeting `main`; the new workflow covers feature-branch pushes independently.

These blockers must be converted into executable tests and implementation scopes. Do not mark them PASS based on documentation or source inspection.

## 10. Evidence ledger

Use `docs/PRODUCTION_READINESS_TEST_MATRIX.md` as the canonical Test ID inventory. `scripts/build-readiness-ledger.mjs` creates one status row for every ID from the actual JUnit artifacts and optional target-host evidence. It never infers PASS from a related filename, source inspection, green job, skipped test or stale host report. Record actual executions in the PR and CI run, not by pre-filling PASS in this plan.

# NexBridge Production Readiness Test Matrix

This is the canonical inventory of required tests for a Production GO decision. "Existing coverage" means a related test file exists; it does not mean the entire requirement is proven. Every case must eventually have an executable assertion and commit-specific evidence.

**Architecture note:** this matrix is a requirements inventory, not a test-result dashboard. Test implementation and mapping are not execution evidence. Each ID must be tied to a runnable suite or an explicit target-host procedure; any unimplemented harness remains a documented gap.

## A. Baseline, build and regression

| Test ID | Priority | Requirement / expected result | Existing coverage / target |
|---|---|---|---|
| BASE-001 | Critical | Accepted Dashboard → Relay → Agent route remains functional | Existing bridge/worker tests + authorized staging E2E |
| BASE-002 | Critical | Agent outbound WSS and correct device routing remain intact | Worker tests + host/staging E2E |
| BASE-003 | High | Existing local approval cannot be bypassed | `test_approval*.py`, Agent integration |
| BASE-004 | High | Project discovery and explicit project allowlist remain enforced | Agent tests |
| BASE-005 | High | Package scripts, output, stop and restart behavior remain compatible | Agent/process tests |
| BASE-006 | High | Git Manager fixed-argv and approval behavior remains intact | Existing Agent tests |
| BASE-007 | High | LAN startup and host selection do not regress | bridge/LAN tests |
| BASE-008 | Critical | Full repository QA passes on candidate SHA | `npm run qa:local` |
| BASE-009 | High | Python compile emits no warning/error under `-W error` | compileall CI step |
| BASE-010 | High | Lint reports zero warnings | ESLint CI step |

## B. Active runtime integration

| Test ID | Priority | Requirement / expected result | Existing coverage / target |
|---|---|---|---|
| RUN-001 | Critical | Production entrypoint starts Broker, Project Store and Executor with expected socket identities | `test_service_runtime.py`, integration fixture |
| RUN-002 | Critical | Broker workspace start obtains snapshot and creates workspace through Project Store | `test_broker_workspace_runtime.py` partial |
| RUN-003 | Critical | Project Store opens workspace FD for the exact workspace identity | `test_project_store_service.py`, `test_unix_ipc.py` |
| RUN-004 | Critical | FD transfer reaches active Executor runtime via SCM_RIGHTS | `agent/tests/test_full_service_graph_e2e.py::test_run_004_executor_consumes_project_store_descriptor_in_active_runtime` executes a package script through real Broker/Project Store/Executor Unix sockets, reads the bound workspace manifest, writes a marker in the workspace, verifies the same marker is published back to source, and checks returned output/status. |
| RUN-005 | Critical | Active Executor dispatches workspace RPC handler, not legacy handler | `test_active_runtime_architecture_contract.py` asserts that `run_executor()` wires `WorkspaceExecutorRequestHandler` and `WorkspacePackageScriptController` and excludes the legacy command/terminal handler stack. The RUN-005 adapter executes this exact source-level entrypoint contract; Python Agent CI provides the commit-bound result. |
| RUN-006 | Critical | start/read/list/stop operate only on the same workspace identity | `test_executor_process_rpc.py`, `test_broker_process_rpc.py` partial |
| RUN-007 | Critical | No path-bearing fields (`project_path`, `cwd`, granted source root) cross Broker→Executor workspace RPC | Existing Broker workspace tests; expand |
| RUN-008 | Critical | Legacy path-based process routes are unreachable or fail closed | `test_production_entrypoint_guard.py` partial |
| RUN-009 | High | Unknown, extra, missing, mistyped and oversized RPC fields fail closed | `test_readiness_requirement_mappings.py::test_run_009_executor_rpc_rejects_invalid_schema_matrix` executes unknown, missing, mistyped, and extra-field rejection plus oversized Unix IPC frame rejection; real-socket legacy-path rejection remains separately covered. |
| RUN-010 | High | RPC request IDs are correlated and replay-protected across all actions | Existing approval/RPC tests; expand |

## C. Workspace filesystem isolation

| Test ID | Priority | Requirement / expected result | Existing coverage / target |
|---|---|---|---|
| ISO-001 | Critical | Workspace is created from the selected immutable snapshot | `test_project_store.py` |
| ISO-002 | Critical | Workspace files have distinct inodes from source and immutable snapshot files | `test_snapshot_and_workspace_files_use_distinct_inodes`; `test_workspace_is_distinct_and_writable` (both executed by the ISO-002 adapter in Python Agent CI). |
| ISO-003 | Critical | Hardlinked source files are rejected before snapshot | `test_project_store.py` expand |
| ISO-004 | Critical | Symlink files and directories are rejected without following targets | `test_rejects_symlink_and_hardlink_inputs`; `test_rejects_symlinked_directory_without_scanning_its_target` (both executed by the ISO-004 adapter in Python Agent CI). |
| ISO-005 | Critical | FIFO, socket, device and other special files are rejected | `test_rejects_special_files`; `test_rejects_socket_files_as_special_entries` (both executed by the ISO-005 adapter in Python Agent CI). |
| ISO-006 | Critical | Traversal, absolute paths and normalized path collisions are rejected | `test_rejects_invalid_project_and_snapshot_identifiers`; `test_rejects_non_normalized_unicode_path_names` (both executed by the ISO-006 adapter in Python Agent CI). |
| ISO-007 | Critical | Same-device bind mount / mount crossing is detected | Linux mount fixture + host test |
| ISO-008 | High | File count, file size, total bytes, depth and path byte limits are enforced | `test_project_store.py` |
| ISO-009 | Critical | Source mutation during snapshot is detected (TOCTOU) | `test_project_store.py` expand |
| ISO-010 | Critical | Executor cannot read or write source project by path | Linux multi-UID integration |
| ISO-011 | Critical | Executor cannot access another workspace | Linux multi-workspace integration |
| ISO-012 | Critical | Executor cannot access Project Store internals or grant/replay state | Linux multi-UID integration |
| ISO-013 | Critical | No source FD is inherited by Executor or child process | FD inheritance integration |
| ISO-014 | High | Workspace FD is CLOEXEC/closed at the intended boundary and cannot be reused | `test_unix_ipc.py`; `test_unix_ipc_adversarial.py` covers CLOEXEC behavior, multi-FD rejection and FD cleanup on malformed payload/frame; the ISO-014 adapter executes both assertions in Python Agent CI. |
| ISO-015 | High | Workspace release cannot remove a workspace with active process/transaction | lifecycle integration |

## D. Linux identity, IPC and sandbox

| Test ID | Priority | Requirement / expected result | Existing coverage / target |
|---|---|---|---|
| OS-001 | Critical | Agent, Broker, Project Store and Executor identities are distinct as designed | Host identity acceptance |
| OS-002 | Critical | Unix socket peer credentials enforce the expected UID | `test_readiness_requirement_mappings.py::test_os_002_peer_credentials_are_kernel_derived` verifies kernel-derived credentials and uses a real Executor Unix socket to reject a connection whose kernel UID differs from the configured Broker UID. |
| OS-003 | Critical | Socket owner, group and mode reject unauthorized peers | IPC tests + host |
| OS-004 | Critical | Executor privilege drop occurs before untrusted child execution | launcher integration |
| OS-005 | Critical | Landlock rules are applied before child exec and failure is fail-closed | `test_landlock.py` + runtime integration |
| OS-006 | Critical | Landlock allows required workspace/cache operations only | `test_landlock.py` + host |
| OS-007 | Critical | Child process cannot escape restrictions or regain privileges | host adversarial process test |
| OS-008 | High | Unsupported Landlock ABI or missing kernel support blocks production startup | Landlock tests |
| OS-009 | High | system-manager scope properties and workspace-FD bind mount match the supported host configuration | target-host helper preflight |
| OS-010 | High | Active workspace execution fails closed when system-manager scope or Landlock enforcement is unavailable | workspace helper preflight + target host |

## E. Approval, grants, audit and replay resistance

| Test ID | Priority | Requirement / expected result | Existing coverage / target |
|---|---|---|---|
| AUTH-001 | Critical | Grant binds operation and exact argv | `test_approval_protocol.py` |
| AUTH-002 | Critical | Grant binds project, snapshot ID and snapshot digest | approval/workspace tests |
| AUTH-003 | Critical | Grant binds source generation and workspace ID | workspace grant tests |
| AUTH-004 | Critical | Grant binds process ID for stop and cannot stop another process | `test_workspace_process_stop_approval.py` |
| AUTH-005 | Critical | Any altered grant field invalidates signature | `test_approval_protocol.py` expand |
| AUTH-006 | Critical | One-time grant cannot be replayed after success or failure | approval/replay tests |
| AUTH-007 | Critical | Expired, malformed, wrong-UID and wrong-socket grants are rejected | approval/IPC tests |
| AUTH-008 | Critical | Agent never receives signing key or raw grant | broker boundary integration |
| AUTH-009 | High | Approval denial and timeout do not leak workspace/process resources | Broker lifecycle tests |
| AUTH-010 | Critical | Audit persistence failure blocks protected execution | audit fail-closed test |
| AUTH-011 | High | Audit records contain identity and outcome but no command secrets | `test_agent_audit.py`, audit tests |
| AUTH-012 | High | Request ID replay is prevented across restart using durable state | durable replay integration |

## F. Process lifecycle and concurrency

| Test ID | Priority | Requirement / expected result | Existing coverage / target |
|---|---|---|---|
| PROC-001 | Critical | Start returns unique process ID bound to workspace | `test_workspace_process_table.py`, controller tests |
| PROC-002 | Critical | Read returns only output for authorized workspace/process | process RPC tests |
| PROC-003 | Critical | List cannot disclose processes from another project/workspace | process RPC tests |
| PROC-004 | Critical | Stop requires one-time workspace/process-bound approval | stop approval tests |
| PROC-005 | Critical | Stop terminates entire process group and descendants | `test_workspace_process_launcher.py` expand |
| PROC-006 | High | Final stdout/stderr and exit status remain readable after termination | lifecycle tests |
| PROC-007 | High | Output size and sequence cursor limits are enforced | process table tests |
| PROC-008 | High | One-shot terminal/Bash/Git operations do not enter managed process history | Agent/Broker integration |
| PROC-009 | High | Duplicate process IDs and malformed status records fail closed | process table tests |
| PROC-010 | Critical | Concurrent start/stop/read/list cannot corrupt lifecycle state | race tests |
| PROC-011 | High | Broker list request correlation is unambiguous across multiple workspaces | Broker RPC tests |
| PROC-012 | High | Repeated stop is idempotent or returns a defined safe terminal result | lifecycle tests |

## G. Publication and source consistency

| Test ID | Priority | Requirement / expected result | Existing coverage / target |
|---|---|---|---|
| PUB-001 | Critical | Only Project Store can publish workspace changes | Project Store publisher integration |
| PUB-002 | Critical | Publication requires eligible process terminal state | lifecycle/publication integration |
| PUB-003 | Critical | Source generation is checked immediately before publication | generation tests |
| PUB-004 | Critical | ABA source mutation changes generation and rejects stale publication | generation tests |
| PUB-005 | Critical | Conflict rejects publication without partial source writes | atomic publication tests |
| PUB-006 | Critical | Interrupted publication is recoverable and idempotent | transaction journal tests |
| PUB-007 | High | Workspace remains available after conflict/failure for owner recovery | lifecycle tests |
| PUB-008 | High | Execution and publication statuses are independently observable | API contract tests |
| PUB-009 | High | Publication rejects unsafe output entries and metadata changes | filesystem adversarial tests |
| PUB-010 | High | Successful publication preserves expected modes and content digest | publisher tests |

## H. Durability, crash recovery and cleanup

| Test ID | Priority | Requirement / expected result | Existing coverage / target |
|---|---|---|---|
| REC-001 | Critical | Broker restart restores process-to-workspace mappings | durable Broker registry test |
| REC-002 | Critical | Executor restart restores process state/output or marks recovery-required safely | durable Executor state test |
| REC-003 | Critical | Crash before process start leaves no leaked workspace | failure injection |
| REC-004 | Critical | Crash after workspace creation but before approval is recoverable/cleanable | failure injection |
| REC-005 | Critical | Crash after approval but before Executor start cannot reuse stale grant | failure injection |
| REC-006 | Critical | Crash during process execution preserves workspace and recovery state | failure injection |
| REC-007 | Critical | Crash during publication yields atomic recoverable transaction | failure injection |
| REC-008 | High | Crash after publication but before acknowledgement does not publish twice | idempotency test |
| REC-009 | High | Approval rejection/timeout cleans up only safe unstarted workspace | Broker tests |
| REC-010 | High | Cleanup never deletes workspace with active process or pending transaction | lifecycle tests |
| REC-011 | High | Disk-full, permission and journal corruption fail closed | storage fault injection |
| REC-012 | High | Recovery and cleanup are safe under concurrent restart/retry | race tests |
| REC-016 | Critical | Invalid publication journal paths fail closed before filesystem mutation | `test_rec_016_invalid_journal_paths_fail_closed_without_filesystem_changes` verifies traversal, absolute, empty and mismatched identities are rejected while source, stage and workspace contents remain unchanged. |
| REC-017 | Critical | Workspace open and release are serialized across descriptor handoff | `test_rec_017_open_and_release_are_serialized` verifies release cannot complete while the workspace-open ownership transition is in flight. |
| REC-018 | Critical | Recursive cleanup does not delete a child moved outside its expected parent | `test_rec_018_recursive_cleanup_does_not_delete_renamed_child` verifies moved directory content remains intact when parent identity changes. |
| REC-019 | Critical | Recovery rejects a symlink at the retained-generation path | `test_rec_019_recovery_rejects_symlink_retained_generation` verifies recovery does not follow or replace a symlink retained-generation entry. |
| REC-020 | Critical | Publication journal reads remain pinned to one trusted file descriptor | `test_rec_020_journal_reader_uses_one_pinned_file_descriptor` verifies a journal path replacement cannot substitute data after open. |
| REC-021 | Critical | Snapshot manifest reads remain pinned to one trusted file descriptor | `test_rec_021_snapshot_manifest_reader_uses_one_pinned_file_descriptor` verifies a manifest path replacement cannot substitute metadata after open. |
| REC-022 | Critical | Workspace release uses the pinned ownership-record identity | `test_rec_022_release_reads_pinned_ownership_record` verifies release acts on the record opened before a path replacement, not a symlink target. |
| REC-023 | Critical | Startup recovery uses the pinned ownership-record identity | `test_rec_023_startup_recovery_reads_pinned_ownership_record` verifies recovery reads the record inode opened before a path replacement. |
| REC-025 | Critical | Recovery rejects a replaced swapped staging generation | `test_rec_025_recovery_rejects_replaced_swapped_stage_generation` verifies recovery preserves both the original generation and untrusted replacement when inode identity mismatches. |

## I. Quality, supply chain and delivery controls

| Test ID | Priority | Requirement / expected result | Existing coverage / target |
|---|---|---|---|
| QUAL-001 | Critical | Existing full QA suite passes on exact candidate SHA | Production Readiness CI |
| QUAL-002 | High | All Python tests pass with warnings treated as errors | pytest CI |
| QUAL-003 | High | Python compileall passes with warnings treated as errors | compileall CI |
| QUAL-004 | High | ESLint has zero warnings | ESLint CI |
| QUAL-005 | High | TypeScript and production build pass | existing QA |
| QUAL-006 | High | npm audit has no unresolved moderate/high/critical vulnerabilities | dependency audit |
| QUAL-007 | High | No secrets appear in test artifacts or logs | secret-safe CI review |
| QUAL-008 | High | CI is triggered on feature branch pushes and pull requests | workflow trigger test |
| QUAL-009 | High | Workflow dispatch write permission is isolated to the owner-only main job; PR and host-verification jobs remain read-only | scoped workflow permission contract |
| QUAL-010 | High | Test evidence is attached to exact commit and reproducible | CI evidence review |
| QUAL-011 | High | Trusted-host Agent acceptance uses the system Python runtime and preserves the host/Agent runtime boundary | `tests/quality-contract.test.mjs` verifies the isolated system-runtime Agent test environment and unprivileged ISO-007 regression contract. |

## J. Target Ubuntu host acceptance

| Test ID | Priority | Requirement / expected result | Existing coverage / target |
|---|---|---|---|
| HOST-001 | Critical | Dedicated service identities exist with correct UID/GID and no interactive login | target Ubuntu |
| HOST-002 | Critical | Agent cannot access Executor socket/key/store; Executor can access only approved IPC | target Ubuntu |
| HOST-003 | Critical | SCM_RIGHTS workspace FD transfer works with real peer credentials | target Ubuntu |
| HOST-004 | Critical | Source descriptors are absent from Executor and descendants | target Ubuntu |
| HOST-005 | Critical | Landlock kernel ABI and actual enforcement are verified | target Ubuntu |
| HOST-006 | Critical | Source read/write attempts fail while workspace operations succeed | target Ubuntu |
| HOST-007 | Critical | Mount/bind-mount crossing behavior is verified on target kernel | target Ubuntu |
| HOST-008 | Critical | Process group stop/reap works with real child trees | target Ubuntu |
| HOST-009 | High | Broker/Executor service restart and recovery work under systemd | target Ubuntu |
| HOST-010 | High | Root helper rejects invalid workspace-FD/record bindings and system-manager property failures without fallback | target Ubuntu |

## Test inventory rules

1. Keep IDs stable; never reuse an ID for a different requirement.
2. Add new cases rather than silently changing expected behavior.
3. Link each executable test to one or more IDs in its docstring or test parameter ID.
4. If a requirement cannot yet be tested, record the missing prerequisite and mark BLOCKED; do not omit it.
5. A passing unit test cannot close a runtime, host, recovery, or end-to-end requirement by itself.
6. The GO report must list all Critical/High IDs and their latest evidence.


## Latest baseline evidence (2026-12-20)

- Workflow: [Production Readiness run #7](https://github.com/WildaniDanialNafis/nexbridge/actions/runs/50583475339)
- Tested revision: `961d0eaca06d21bb80b3788fa0c79a9d574cb422f733991060ff839e11ca0615`
- Python Agent pytest: **276 PASS / 3 FAIL** (279 collected).
- The same three architecture contract tests fail in the repository QA Agent regression stage; the failure is reproduced in two independent workflow jobs.
- Confirmed failures: active Executor still uses legacy handler/controller/sandbox; Executor entrypoint still reads source project configuration; Broker socket handler still calls legacy project validation and approval/execution methods.
- ESLint with `--max-warnings=0`: PASS.
- `npm audit --audit-level=moderate`: PASS, zero reported vulnerabilities.
- Node production build and TypeScript compilation completed successfully before Agent regression failed.
- Landlock system-runtime tests execute successfully with Ubuntu system Python; the earlier hosted-toolcache interpreter issue is avoided by this CI configuration.
- Newly added Project Store inode, symlink-directory, socket-entry and Unicode-normalization tests were committed after this run and remain **NOT RUN** until a subsequent CI run.
- Overall result: **FAIL / NO-GO**. Do not interpret the green substeps as a GO decision.


## Expanded test execution evidence (2026-12-20)

- Workflow: [Production Readiness run #13](https://github.com/WildaniDanialNafis/nexbridge/actions/runs/50583770551)
- Tested revision: `f3339c231ee2fbee7fcf8220955104d7cb7eba34d6265cf2421f1da26f33c6f5`
- Python Agent pytest: **280 PASS / 3 FAIL** (283 collected).
- Python unittest discovery: **280 PASS / 3 FAIL** (283 collected).
- Python compileall with `-W error`: **PASS**.
- The same three architecture contract tests fail in both pytest and unittest; no other Agent test failed.
- Project Store filesystem tests added in this branch all executed and passed: distinct inodes across source/snapshot/workspace; symlinked directory rejection; Unix socket special-file rejection; non-NFC Unicode path rejection.
- Existing repository QA: dependency verification PASS; ESLint PASS; Next production build and TypeScript compilation PASS; Bridge tests **12/12 PASS**; Worker tests **5/5 PASS**; Wrangler TOML parse PASS; Agent suite fails on the same three architecture contracts.
- `npm audit --audit-level=moderate`: PASS, zero reported vulnerabilities.
- `npx eslint . --max-warnings=0`: PASS, zero ESLint warnings.
- Next.js reports an informational `No build cache found` warning on the clean runner; it does not fail the build. It remains a CI performance advisory, not an application test failure.
- Overall readiness CI gate: **FAIL / NO-GO**, correctly blocked by the three active-runtime architecture failures.

The compile step is configured with `if: always()` after dependency installation so syntax/compile evidence is still collected when pytest fails. A failing test suite must not prevent independent checks from running.

## K. Dashboard and browser behavior

| Test ID | Priority | Requirement / expected result | Existing coverage / target |
|---|---|---|---|
| UI-001 | Critical | Dashboard renders in configured and unconfigured states without runtime errors | `tests/dashboard/dashboard.spec.ts` (browser UI baseline) and `tests/e2e/dashboard-relay.spec.ts` (authenticated Dashboard → local Worker → simulated Agent online state) |
| UI-002 | High | Connection state transitions correctly across connecting, online and offline | `tests/dashboard/dashboard.spec.ts` (controlled WebSocket) + `tests/e2e/dashboard-relay.spec.ts` (real local Worker) |
| UI-003 | Critical | Dashboard validates WebSocket messages and ignores malformed payloads safely | Dashboard protocol tests |
| UI-004 | High | Project, folder and process lists render empty, populated and error states | Component tests |
| UI-005 | High | Start, stop and restart actions send correctly correlated requests and update state only from valid responses | Component/contract tests |
| UI-006 | Critical | Script and shell execution require explicit user confirmation; denial sends no execution request | Browser interaction tests |
| UI-007 | High | Git mutations require confirmation and validate required branch/commit fields | Browser interaction tests |
| UI-008 | High | Long output, large lists and repeated events remain bounded and do not corrupt UI state | Component stress tests |
| UI-009 | High | Reconnect and component unmount clean up timers and sockets without duplicate connections | Browser lifecycle tests |
| UI-010 | High | Keyboard navigation, accessible names, focus and error/status announcements work | `tests/e2e/dashboard-ui-contract.spec.ts::UI-010` verifies named refresh/navigation controls, keyboard focus, Enter activation, and the `role=status` error announcement in Playwright. Full assistive-technology review remains outside this automated assertion. |

## L. Worker, Relay and bridge contracts

| Test ID | Priority | Requirement / expected result | Existing coverage / target |
|---|---|---|---|
| RELAY-001 | Critical | Only authenticated, authorized roles can establish the supported WebSocket connection | `tests/worker-runtime.test.mjs` (invalid token + authenticated roles); `tests/e2e/dashboard-relay.spec.ts` (real Dashboard/Worker/Agent session) |
| RELAY-002 | Critical | Device identity and role are bound to the connection and cannot be spoofed by later messages | Worker integration tests |
| RELAY-003 | Critical | Dashboard messages route only to the intended Agent/device | `tests/worker-runtime.test.mjs::RELAY-003` connects two Agent/device rooms and two Dashboards, routes a request to device A, and asserts no matching request reaches device B. |
| RELAY-004 | Critical | Agent messages route only to the authorized Dashboard/device | Multi-client Worker tests |
| RELAY-005 | Critical | Unauthorized cross-device and cross-role message attempts are rejected | Negative protocol tests |
| RELAY-006 | High | Malformed JSON, unknown message types and invalid fields fail safely without crashing the Worker | Worker contract tests |
| RELAY-007 | High | Oversized messages and excessive connection/message rates are bounded | Worker runtime abuse tests |
| RELAY-008 | High | Disconnect, reconnect and duplicate connection behavior leave no stale routing entry | `tests/worker-runtime.test.mjs::RELAY-008` verifies stale Agent replacement, close code 1012, no false offline transition, routing to the replacement session, and offline status after its final disconnect. |
| RELAY-009 | High | One disconnected client cannot interrupt unrelated devices or sessions | Multi-device integration tests |
| RELAY-010 | High | Bridge URL resolution, request ID generation and LAN address selection handle boundary inputs | Existing bridge unit tests; expand where needed |
| RELAY-011 | Critical | Agent authentication accepts the configured bearer token over the WebSocket upgrade without exposing it in the URL | `tests/worker-runtime.test.mjs::RELAY-011` verifies a valid Agent bearer token receives HTTP 101. |
| RELAY-012 | High | Agent authentication rejects an invalid bearer token during the WebSocket upgrade | `tests/worker-runtime.test.mjs::RELAY-012` verifies an invalid Agent bearer token receives HTTP 401. |

## M. Cross-component end-to-end workflows

| Test ID | Priority | Requirement / expected result | Existing coverage / target |
|---|---|---|---|
| E2E-001 | Critical | Dashboard establishes an authenticated session through Relay and observes the correct Agent status | `tests/e2e/dashboard-relay.spec.ts` (local Worker + real Dashboard; simulated Agent protocol peer) |
| E2E-002 | Critical | Dashboard refresh loads folders, projects and processes from the intended Agent | Disposable local system E2E |
| E2E-003 | Critical | Approved package script runs through Agent → Broker → Project Store → Executor and returns status/output to Dashboard | `agent/tests/test_full_service_graph_e2e.py::E2E-003` executes a real approved npm script through Broker/Project Store/Executor Unix sockets and verifies terminal status/output; `tests/e2e/dashboard-relay.spec.ts::E2E-003` verifies the authenticated Agent-to-Relay-to-Dashboard process-start, output, and terminal-status delivery contract. Both mappings must pass on the same candidate SHA. |
| E2E-004 | Critical | Approval denial or timeout prevents Executor launch and is observable by Dashboard | Full local integration E2E |
| E2E-005 | Critical | Stop targets only the authorized process/workspace and final output/exit status return correctly | Full local integration E2E |
| E2E-006 | High | Agent or Relay reconnect restores status and refreshes without duplicate process events | `tests/e2e/dashboard-relay.spec.ts::E2E-006` uses the real local Worker and Dashboard browser, verifies process event deduplication, Agent disconnect/reconnect, restored online status, and exactly one process refresh on the replacement Agent. |
| E2E-007 | High | Two devices remain isolated during concurrent requests and reconnects | `agent/tests/test_full_service_graph_e2e.py::test_e2e_007_two_device_brokers_isolate_concurrent_requests_and_reconnects` starts two device requests concurrently, restarts one Broker, verifies restored process state, and rejects cross-device reads. |
| E2E-008 | High | Git status and approved Git mutation traverse the intended route and return accurate results | Disposable repository E2E |
| E2E-009 | High | Malformed, stale and replayed requests fail closed across component boundaries | `agent/tests/test_full_service_graph_e2e.py::test_e2e_009_malformed_and_replayed_requests_fail_closed_across_services` verifies replay, malformed path fields, unknown fields, missing fields, and mistyped cursor values are rejected through the real Broker service graph. |
| E2E-010 | Critical | Crash/restart at supported transaction boundaries recovers safely without duplicate execution/publication or leaked workspace | `agent/tests/test_full_service_graph_e2e.py::test_e2e_010_executor_restart_recovers_active_process_history_without_duplicate_execution` verifies one execution side effect and one recovered process after Executor restart; `test_project_store_publication.py` recovery cases verify execution-crash workspace retention, atomic publication recovery, and lost-ack idempotency. |


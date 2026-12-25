# NexBridge Production Readiness Test Architecture

**Purpose:** Define the minimum coherent testing architecture required to make an evidence-backed Production GO / NO-GO decision for the complete NexBridge application.

**Scope:** Dashboard, Cloudflare Worker/Relay, bridge utilities, Python Agent, Broker, Project Store, Executor, their cross-component protocols, and the supported Ubuntu host boundary.

**Non-goal:** This document does not authorize product/runtime implementation changes, deployment, host provisioning, or weakening existing assertions. A discovered product defect is recorded as a blocker and handled in a separately scoped implementation change.

## 1. Decision model

Production GO is a release decision, not a CI badge. The candidate must be evaluated at one exact commit SHA. Every mandatory requirement has one of four states:

- **PASS:** executed against the candidate SHA and all assertions passed.
- **FAIL:** executed and an assertion failed.
- **BLOCKED:** execution is prevented by a concrete missing prerequisite or unavailable environment.
- **NOT RUN:** no execution evidence exists.

A mandatory FAIL, BLOCKED, or NOT RUN means NO-GO until resolved. No test may be silently skipped, downgraded, or marked PASS from source inspection, compilation, mocks, or documentation alone.

## 2. Application surface inventory

| Surface | Responsibilities | Required test evidence |
|---|---|---|
| Dashboard (app/) | User workflows, state, forms, process/Git/folder views, WebSocket client | Component/interaction tests, accessibility checks, browser E2E |
| Bridge utilities (lib/, scripts/) | URL, request ID, LAN address and local startup helpers | Unit tests, boundary/input tests |
| Cloudflare Worker/Relay (worker/) | WebSocket admission, role/device routing, message relay, lifecycle | Unit/contract tests, Worker runtime integration, negative protocol tests |
| Python Agent (agent/) | Device connection, message handling, approval, process and Git orchestration | Unit tests, protocol contracts, Agent integration |
| Broker | Authorization, approval/grant enforcement, orchestration and process RPC | Unit tests, real IPC integration, replay and failure tests |
| Project Store | Snapshot/workspace lifecycle, descriptor transfer, publication boundary | Filesystem tests, IPC integration, consistency and recovery tests |
| Executor | Workspace-bound execution, process lifecycle, sandbox and output | Runtime integration, adversarial filesystem/process tests, host acceptance |
| Cross-component system | Dashboard → Relay → Agent → Broker → Project Store/Executor → response | End-to-end scenarios and fault/reconnect/recovery evidence |
| Delivery/configuration | Next build, Worker configuration, dependency and workflow integrity | Build/config validation, security/dependency checks, CI policy checks |

## 3. Test layers

### L0 — Static and configuration validation
Run deterministic checks for syntax, types, lint with zero warnings, production build, Python compilation with warnings treated as errors, dependency audit, Worker/Wrangler configuration parsing, and workflow policy. These checks detect structural defects but do not prove runtime behavior.

### L1 — Unit tests
Test pure functions and isolated domain logic in each application surface: Dashboard helpers/state transformations, bridge utilities, Worker message/routing logic, Agent handlers, Broker authorization, Project Store path/snapshot logic, and Executor process/sandbox logic. Use deterministic fixtures and avoid external services.

### L2 — Component and protocol contract tests
Test each component at its public boundary. Validate message schemas, required/extra/mistyped/oversized fields, request correlation, role and device identity, error responses, compatibility, and fail-closed behavior. Contract tests must be shared or cross-checked by producers and consumers; duplicating hand-written assumptions is insufficient.

### L3 — Integration tests
Run real component combinations with temporary state and real local sockets where relevant:
- Dashboard client against a controlled WebSocket server.
- Worker in its supported local runtime with multiple simulated device/role clients.
- Agent against Worker/Relay protocol fixtures.
- Broker ↔ Project Store ↔ Executor over real Unix sockets and descriptor passing.
- Process lifecycle, approval, audit, snapshot/workspace and publication interactions.

Mocks may isolate unrelated dependencies, but may not replace the boundary whose behavior the test claims to prove.

### L4 — End-to-end system tests
Exercise user-visible workflows through the actual application boundaries, using disposable projects and test credentials:
- Dashboard connects and reports Agent online/offline correctly.
- Project/folder/process state is loaded and refreshed.
- Approved script execution returns process status and bounded output.
- Approval denial and timeout prevent execution.
- Stop/restart and reconnect preserve correct state.
- Git read operations and approved mutations return accurate results.
- Relay disconnect/reconnect and Agent restart recover without duplicate or cross-device messages.

Production-like E2E is not permitted to deploy or mutate production resources by default. Staging use requires separate authorization.

### L5 — Security, resilience and adversarial tests
Cross-cutting mandatory tests cover authentication/authorization, role/device isolation, malformed messages, replay, secrets in logs, path traversal, symlink/hardlink/special files, source/workspace separation, UID and peer credential enforcement, descriptor inheritance, Landlock enforcement, process-tree termination, concurrency races, resource limits, audit failure, disk/permission errors, crashes and idempotent recovery.

A mock or source-text assertion cannot close an OS-enforcement requirement.

### L6 — Target-host acceptance
Run the explicitly host-dependent tests on the supported Ubuntu environment using only a disposable fixture. Verify real service identities, socket ownership/modes, peer credentials, SCM_RIGHTS, descriptor closure/inheritance, kernel Landlock behavior, mount behavior, systemd properties, process groups, and restart/recovery. GitHub-hosted Linux evidence is supporting evidence, not a substitute for the target host.

## 4. CI job architecture

Keep the workflow small and understandable. Use separate jobs where isolation, runtime, or reporting requirements differ:

1. **Repository quality:** locked install, lint, production build, dependency audit and configuration checks (`application-qa`).
2. **Dashboard browser:** Playwright Chromium on desktop and mobile profiles, controlled WebSocket boundary, navigation, state rendering, focus and JUnit artifact (`dashboard-browser`). The browser runner is pinned in CI; application dependencies remain installed from the lockfile.
3. **Dashboard-to-Relay E2E:** Playwright starts the local Wrangler Worker and Next.js Dashboard, then connects a protocol-conforming simulated Agent. This verifies the actual browser → Worker Durable Object → Agent WebSocket route and response path (`tests/e2e/dashboard-relay.spec.ts`). It does not claim to exercise Python Agent/Broker/Project Store/Executor.
4. **Worker/Relay runtime:** Wrangler local runtime with Durable Objects, authenticated WebSocket clients, role validation, same-device routing and cross-device isolation (`worker-runtime`).
5. **Python Agent + Broker/Store/Executor:** full pytest suite, unittest discovery, warning-strict compile and JUnit report on Linux (`python-agent`). Existing tests exercise Agent, Broker, Project Store, Executor, IPC, workspace, approval and process boundaries.
6. **Bridge and repository regression:** existing bridge/Worker helper suites, lint/build and dependency checks (`application-qa`).
7. **Full service-graph E2E:** a dedicated harness that runs the real Python Agent → Broker → Project Store → Executor path together with Dashboard/Relay remains required. Current Dashboard-to-Relay E2E uses a simulated Agent and must not be represented as proving the production execution chain.
8. **Evidence ledger:** the always-run `evidence-ledger` job downloads machine-readable reports and runs `scripts/build-readiness-ledger.mjs`. It emits one record for every matrix Test ID, binds the report to `github.sha`, and records PASS / FAIL / BLOCKED / NOT RUN. A JUnit case counts only when its testcase contains exactly one explicit `test_id` property matching the canonical Test ID. The property is attached from the test declaration's `TEST-ID` docstring; IDs are never inferred from names or registry mappings. Missing or skipped cases never count as PASS. HOST-* cases remain BLOCKED unless a host evidence file names the exact same candidate SHA and supplies per-case evidence, timestamp and environment.
9. **Readiness gate:** always-run aggregation includes all automated jobs and the evidence-ledger job, downloads the generated ledger, and fails closed unless the ledger decision is GO and every required CI job succeeds. The ledger's GO decision requires every Critical and High ID to be PASS; a successful CI job alone does not override a NO-GO ledger.

### Collection-to-execution evidence

Each mapped job must publish a discovery report and a SHA-bound collection manifest alongside its JUnit report and provenance manifest. `scripts/build-test-collection-manifest.mjs` binds a registry mapping only when its canonical test path and selector occur together on one discovery-output line and its declared command exactly matches the owning job's execution command. The manifest records the discovery report digest and exact workflow/run/attempt/job identity. The evidence ledger independently verifies the manifest digest, discovery-report digest, mapping identity, and command before a mapping can PASS. Missing collection evidence for a job that owns automated mappings is an integrity failure; a selector absent from discovery remains NOT RUN.

Current CI discovery adapters are intentionally conservative: Python uses pytest collection output, Dashboard uses Playwright's `--list` output, and Worker runtime retains its test-runner output as discovery evidence. Canonical mappings are declared for the requirements that already have dedicated adapters; each mapping is included only when its exact selector is found in discovery output. An unmapped requirement or absent selector remains NOT RUN. Framework-specific selector adapters must be kept aligned with the exact output format before adding mappings.

Do not duplicate the same suite in multiple jobs without a stated compatibility or independent-runner reason. Upload machine-readable test reports even when tests fail. Missing mandatory reports must fail the corresponding job. Preserve logs/artifacts without secrets and bind evidence to the exact commit SHA. The Dashboard browser, Dashboard-to-Relay E2E, and Worker runtime suites are wired into the fail-closed readiness gate. Their presence does not close the separate full service-graph E2E or target-host acceptance requirements.

## 5. Host-only and external prerequisites

The test matrix must explicitly distinguish what GitHub Actions can prove from what requires the target host or separately authorized staging. Host-only requirements remain BLOCKED until executed; do not replace them with a generic Ubuntu runner result. Staging/deployment checks are not run unless separately authorized.

## 6. Test inventory and traceability

`scripts/validate-test-architecture.mjs` and `scripts/build-readiness-ledger.test.mjs` are run as part of `qa:local`. The validator checks that the matrix contains unique IDs across every required application domain, all L0–L6 layers are documented, all required CI jobs are present and wired into the fail-closed gate, all HOST-001…HOST-010 cases exist in the host runbook, and the declared baseline harness paths exist. The ledger contract tests verify candidate-SHA binding, workflow-run and attempt identity, runner/job provenance, report SHA-256 integrity, missing-evidence behavior, failure handling and stale host-evidence rejection. Each report manifest binds repository, workflow definition SHA, run ID, run attempt, producing job, runner environment and the exact report bytes; the ledger rejects cross-run artifacts and post-manifest report mutation. The inventory validator remains an architecture consistency check; neither check certifies the full service-graph E2E gap as closed.



Every production requirement must map to:
1. A stable Test ID in PRODUCTION_READINESS_TEST_MATRIX.md.
2. One or more executable tests or a documented host/staging procedure.
3. The layer and environment where it runs.
4. The CI job or evidence location.
5. The exact candidate SHA and observed status. The evidence ledger is the machine-readable index for this mapping; only explicitly tagged JUnit cases or validated host evidence can produce PASS.

Keep the inventory focused on production risks and user-visible critical workflows. Do not add tests solely to increase counts. Prefer a small number of meaningful boundary and end-to-end scenarios over many redundant mocks.

## 7. Production GO criteria

Production GO requires all of the following on the same candidate SHA:

- All mandatory Critical and High Test IDs PASS.
- All required CI jobs and readiness aggregation PASS; required reports are present.
- Dashboard, Worker/Relay, Agent, Broker, Project Store and Executor have meaningful unit and boundary coverage.
- Required cross-component integration and end-to-end workflows PASS.
- Security, isolation, concurrency, failure and recovery requirements PASS.
- All mandatory target-host acceptance tests PASS.
- No unresolved critical/high security finding, test gap, or unexplained BLOCKED/NOT RUN item.
- Product Owner accepts the evidence and release scope.

A green CI workflow alone is never sufficient for Production GO.


## 13. Normative GO contract and executable registry

The binding decision rules are defined in [PRODUCTION_READINESS_GO_CONTRACT.md](./PRODUCTION_READINESS_GO_CONTRACT.md). The machine-readable mapping contract is defined by [PRODUCTION_READINESS_TEST_REGISTRY.schema.json](./PRODUCTION_READINESS_TEST_REGISTRY.schema.json), and the current per-requirement registry is [PRODUCTION_READINESS_TEST_REGISTRY.json](./PRODUCTION_READINESS_TEST_REGISTRY.json).

The registry is bound to the exact Git blob identity of the canonical matrix. `scripts/validate-test-registry.mjs` checks matrix/registry parity, duplicate and unknown IDs, priority/requirement drift, mandatory mapping presence, stable selectors, assertion identity, layer, environment, CI job, evidence format, and host-procedure declaration. CI runs this validator as an independent architecture-validation step.

The initial registry deliberately records all 141 requirements as `not_implemented` with no mappings. This is an honest baseline, not fabricated coverage. Consequently, registry validation is expected to fail until every mandatory requirement is mapped to a verified executable test or controlled host procedure. The failure is intentional and fail-closed; it must not be bypassed to obtain a green workflow.


## CI outcome separation and unmapped execution inventory

The architecture-validation job has two distinct blocking contracts. Registry schema/integrity validation rejects malformed or drifting canonical data. Architecture and coverage validation also blocks when required harnesses, service-graph coverage, target-host fixture wiring, or mandatory requirement mappings are incomplete. These failures are not softened into warnings: a green architecture-validation job means the declared architecture completeness checks actually passed. Diagnostic output is still uploaded with an `if: always()` artifact step so failures remain inspectable. The evidence ledger remains a separate commit-bound execution decision; architecture completeness does not itself prove tests passed, and a passing ledger cannot override an architecture-validation failure.

The evidence ledger also preserves every JUnit testcase that lacks an explicit canonical Test ID under `unmapped_testcases`, including report, suite, testcase name and observed outcome. These executions are useful for coverage triage but never count toward any Test ID, never become PASS by inference, and keep the production decision NO-GO until a verified mapping is added.

CI execution health is recorded separately under `ci_job_summary`. Each required job's GitHub Actions conclusion (`success`, `failure`, `cancelled`, or `skipped`) and published outputs remain visible even when no canonical Test ID mapping exists. This summary is diagnostic and does not promote an unmapped testcase to a requirement-level PASS or assign a requirement-level FAIL without an exact mapping. The readiness gate still requires explicit PASS for every mandatory Test ID; job health and requirement coverage must be read together.

## 14. Local execution entrypoint

The supported local regression entrypoint is `npm run test:readiness:local`. Its preparation steps, suite order, exit codes, host-only limitations and required result bundle are documented in [LOCAL_READINESS_TESTING.md](./LOCAL_READINESS_TESTING.md). The runner deliberately reports missing full-service-graph and target-host harnesses as BLOCKED; it does not convert those gaps into a pass or claim Production GO.

## 7. Independent component GO gates

Runner, Agent and Executor must each produce an independent PASS/FAIL/BLOCKED/NOT RUN result. The system integration result is a fourth mandatory gate. See [Component GO Acceptance](COMPONENT_GO_ACCEPTANCE.md).

- Runner GO is target-host-only: the owner-gated trusted workflow verifies the self-hosted runner service, live process UID, service account, runner identity and exact candidate checkout.
- Agent GO requires the complete Python Agent suite to pass on the trusted Ubuntu host with zero skipped tests, plus HOST-001 and HOST-002.
- Executor GO requires HOST-003 through HOST-010 to pass using the pinned root-owned host acceptance controller.
- Integration GO requires the complete target-host host suite and Agent test report to pass for the same candidate SHA.

The trusted workflow uploads a separate `component-go-evidence.json` report. The Production Readiness evidence-ledger job validates its schema, candidate SHA, referenced file digests and component statuses. The owner-gated main candidate path requires all four gates to PASS. PR and non-owner events remain BLOCKED for target-host component GO and never execute checked-out code on the self-hosted runner.

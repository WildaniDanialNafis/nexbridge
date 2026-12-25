# Test GO Decision Contract

**Status:** Normative acceptance contract for test-run decisions and production-readiness decisions.  
**Scope:** Testing architecture, execution, traceability, evidence, and decision gates only. This document does not authorize application/runtime changes, deployment, or host provisioning.

## 1. Two different decisions

Never use the word **GO** without naming its decision scope.

- **TEST-RUN GO** means a named test scope was completely and successfully executed against one immutable candidate SHA in its declared environment, and every required test case has valid passing evidence.
- **PRODUCTION GO** means every mandatory production-readiness requirement (Critical and High) has TEST-RUN GO evidence, including target-host-only requirements, and every release gate is satisfied.

A green CI workflow, successful build, passing subset, source inspection, or existence of test files is never sufficient for either decision.

## 2. Per-test status vocabulary

Every requirement-to-test mapping and every execution attempt has exactly one status:

| Status | Meaning | Counts as passing? |
|---|---|---|
| PASS | Test actually executed; all assertions passed; evidence is valid and bound to candidate SHA | Yes |
| FAIL | Test executed and an assertion, setup invariant, or required contract failed | No |
| BLOCKED | Required environment, permission, dependency, host capability, or safe fixture is unavailable | No |
| NOT RUN | No valid execution evidence exists, including skipped, cancelled, missing, or uncollected tests | No |
| INVALID | Evidence is malformed, stale, ambiguous, duplicated, untrusted, or cannot be correlated to a declared test | No |

A retry does not erase a prior failure. A flaky test remains FAIL until the cause is resolved and a new candidate SHA is tested. Quarantined, skipped, expected-failure, or allow-failure tests cannot satisfy mandatory coverage.

## 3. Immutable decision identity

A decision is identified by the tuple:

`(repository, candidate_sha, scope_id, environment_id, workflow_run_id)`

Requirements:

1. Use the full Git commit SHA (40 or 64 hex characters); never a branch name or moving tag.
2. Every report, manifest, test mapping, and host attestation must identify that exact SHA.
3. The run must record workflow/run/attempt IDs, job, runner image/OS/architecture, toolchain versions, test command, start/end timestamps, and environment identity.
4. A report from another SHA, workflow attempt, repository, or environment is INVALID.
5. Reruns create a new attempt. The decision must identify the exact attempt whose artifacts were evaluated; evidence from different attempts must not be silently combined.

## 4. Canonical traceability registry

The Markdown test matrix remains the human-readable requirement inventory. A machine-readable registry is the authoritative executable mapping. Every matrix Test ID must have one registry record; duplicate or unknown IDs are errors.

Each record must include:

- `test_id`, `priority`, and requirement text matching the canonical matrix;
- `required_for_test_go` and `required_for_production_go`;
- one or more explicit test mappings for automated requirements, or a controlled host procedure for host-only requirements;
- stable test selector (framework node ID / fully qualified test name), repository path, test command, and assertion identifier;
- layer (L0-L6), environment, owning CI job, and expected report format;
- evidence policy, including whether real services, OS capabilities, or target-host execution are required;
- lifecycle state: `implemented`, `blocked`, or `not_implemented`, with reason and owner.

A mapping is not valid merely because an ID appears in a comment, source string, test title fragment, documentation, fixture, or validator. The selector must resolve to exactly one discovered test node at collection time. A test may cover multiple requirements only when each mapping names the assertion(s) that prove that requirement. Each Critical/High requirement must have at least one valid mapping.

Registry completeness is evaluated before tests run. Missing/duplicate/stale mappings make architecture validation FAIL; they are not silently represented as successful test results.

## 5. Execution and evidence contract

Each test job must:

1. Check out the exact candidate SHA and verify `HEAD == candidate_sha`.
2. Discover tests and emit a collection manifest containing every selected test's stable selector and mapped Test IDs.
3. Execute the selected suite without suppressing failures. Capture exit code, duration, skip/xfail/quarantine state, and assertion result.
4. Emit a machine-readable report (JUnit or an explicitly versioned equivalent) even when tests fail or setup fails. A missing report is a job failure and produces NOT RUN/INVALID evidence, never PASS.
5. Emit a provenance manifest containing candidate SHA, repository, workflow/run/attempt, job, environment, command, toolchain, report paths and report digests.
6. Upload reports, collection manifest, provenance manifest, and safe diagnostic logs as immutable run artifacts.
7. Fail on duplicate test selectors, unknown Test IDs, untagged mandatory tests, unregistered IDs, malformed reports, report/test-count mismatch, and tests not discovered or not executed.

A job-level success is necessary but never sufficient. PASS is calculated from individual test results correlated with the canonical registry and report provenance.

## 6. Aggregation rules

For each Test ID:

- PASS only when every required mapped assertion executed and passed in the same candidate decision context.
- FAIL if any required mapped assertion failed.
- BLOCKED if execution was prevented by a documented prerequisite or environment limitation.
- NOT RUN if any required mapping has no execution record, was skipped/cancelled, or its report is missing.
- INVALID if evidence is malformed, duplicated, stale, ambiguous, or cannot be bound to the declared test selector.

When mappings run in different jobs, all required job artifacts must be present and independently validated. A passing mapping cannot mask a failed, blocked, not-run, or invalid required mapping.

The aggregator must validate:
- exact equality between matrix IDs and registry IDs;
- registry IDs and collected test IDs;
- collected test IDs and executed report testcases;
- unique mapping and testcase identities;
- no unregistered or untagged mandatory testcases;
- report digests and provenance manifests;
- job result success and expected job inventory;
- exact candidate SHA and workflow attempt;
- no mandatory skipped, cancelled, quarantined, xfailed, or missing test;
- valid host evidence for host-only requirements.

The generated ledger must contain every matrix ID, including IDs with no test mapping or no report. No ID may disappear from the denominator.

## 7. TEST-RUN GO formula

A named test scope receives TEST-RUN GO only when all of these are true:

1. The scope's required inventory is frozen and identified.
2. Architecture/registry validation passes.
3. Every required Test ID in that scope has complete, valid mapping.
4. Every required test was discovered and executed on the same candidate SHA and declared environment.
5. Every required assertion is PASS; there are zero FAIL, BLOCKED, NOT RUN, or INVALID records.
6. All required jobs and evidence uploads succeeded.
7. The aggregator and independent fail-closed gate both pass.
8. No test was silently excluded, skipped, quarantined, downgraded, or waived.

Otherwise the decision is NO-GO, with per-ID status and reason. The decision output must state scope, SHA, environment, run/attempt, totals by status, and links/digests for evidence.

## 8. PRODUCTION GO formula

Production GO is stricter than TEST-RUN GO. It requires all Critical and High IDs in the complete production matrix to be PASS, including:

- actual Dashboard → Worker/Relay → Python Agent → Broker → Project Store → Executor end-to-end execution;
- real Unix socket and descriptor-transfer boundaries where claimed;
- security/isolation and adversarial filesystem/process cases;
- crash, restart, concurrency, durability, and recovery cases;
- supported target-Ubuntu host acceptance for every HOST-* requirement;
- quality, build, dependency, and workflow controls;
- no unresolved Critical/High findings and no mandatory waiver.

GitHub-hosted Linux tests are supporting CI evidence; they do not substitute for target-Ubuntu evidence where the requirement explicitly says target host. A host-dependent case without valid target-host evidence remains BLOCKED and forces Production NO-GO.

## 9. Required test architecture

The minimum CI graph is:

1. **Architecture validation:** matrix/registry parity, mapping resolution, policy and workflow graph validation.
2. **Unit and component contracts:** deterministic tests for each component and protocol.
3. **Worker runtime integration:** real local Worker/Durable Object runtime; simulated peers only for the specific peer boundary under test.
4. **Dashboard browser and Relay E2E:** real browser and Worker/Relay; clearly labelled simulated Agent boundary.
5. **Python Agent integration:** real Agent process and protocol connections.
6. **Broker–Project Store–Executor integration:** real processes, Unix sockets, peer credentials and SCM_RIGHTS where claimed; no in-process fake replacing the boundary under test.
7. **Full service-graph E2E:** actual Dashboard/Relay and actual Python Agent, Broker, Project Store and Executor with disposable synthetic projects. Include success, denial, timeout, process lifecycle, reconnect, fault and cleanup scenarios.
8. **Linux host contract:** controlled disposable fixture with explicit preflight, setup, test, evidence, teardown, and refusal to touch non-fixture paths. Tests requiring target-host kernel/systemd/UID behavior must be run on that target.
9. **Evidence aggregation:** validates all artifacts and emits a complete per-ID ledger.
10. **Readiness gate:** depends on every required job, runs even when dependencies fail, and independently verifies the ledger and job results.

Each job has a timeout, deterministic cleanup, least-privilege permissions, no production credentials, and artifact upload guarded with `if: always()`. Failure to upload required evidence fails closed.

## 10. Gate self-tests (negative controls)

The decision system itself must be tested with fixtures proving that it rejects:

- one missing Critical/High mapping;
- duplicate or unknown Test IDs;
- an ID mentioned only in a comment or fixture;
- a selector that resolves to zero or multiple test nodes;
- a missing report or missing testcase;
- a skipped, xfailed, quarantined, cancelled, or flaky required test;
- a failure hidden by a successful job or a later retry;
- stale SHA, wrong repository, wrong workflow attempt, or altered report digest;
- malformed XML/JSON, duplicate testcase IDs, unsafe artifact paths;
- absent/failed full-graph or host-contract jobs;
- host evidence missing a required field or copied from another SHA;
- a tampered ledger, incomplete denominator, or inconsistent status counts.

The gate must also have a positive fixture where all required cases pass and only then returns GO. These tests validate the gate, not the product.

## 11. Decision artifact

Every run produces a versioned decision document and machine-readable ledger containing:

- decision type (`TEST-RUN` or `PRODUCTION`) and GO/NO-GO;
- candidate SHA, scope, repository, workflow/run/attempt;
- registry version/digest and matrix digest;
- environment/toolchain identity;
- per-ID status, reason, mapped selector(s), job(s), report references and digests;
- counts for PASS, FAIL, BLOCKED, NOT RUN, INVALID;
- missing/extra/duplicate mapping and test details;
- gate self-test result;
- explicit limitations and host acceptance references.

A human-readable summary must never override the machine decision.

## 12. Current-state honesty

The contract defines what is sufficient; it does not assert that the current repository already meets it. Until registry, real service-graph harness, host fixture, complete CI jobs, negative gate tests, and passing exact-SHA evidence exist, the current decision remains NO-GO.


## 13. Executable TEST-RUN evaluator

`scripts/evaluate-test-run.mjs` implements the TEST-RUN decision contract for a named scope. It accepts a versioned decision bundle, validates the exact required Test ID inventory, checks duplicate/missing/extra results, verifies the provenance manifest identity against repository/SHA/scope/workflow run/attempt/environment, and recomputes SHA-256 digests for every referenced report. Every required Test ID must have a stable selector, owning job, at least one named assertion, and PASS status for the test and all assertions. Missing, skipped, blocked, failed, stale, unsafe-path, or digest-invalid evidence cannot produce GO.

Run it with:

```sh
node scripts/evaluate-test-run.mjs path/to/test-run-decision.json
```

The command prints a machine-readable decision and exits non-zero unless TEST-RUN GO is proven. Its negative controls are in `scripts/evaluate-test-run.test.mjs` and run in the architecture-validation CI job. This evaluator is a scope-level decision primitive; it does not replace the full production ledger or target-host acceptance gate.



## 14. Canonical mapping cardinality and report identity

A Test ID may be proven by multiple independent mappings. The decision bundle must contain exactly one Test ID result and exactly one execution record for every mapping declared by that registry entry; missing, extra, or duplicate mapping executions are INVALID. Every automated mapping binds its stable selector, source path, assertion ID, layer, CI job, environment, JUnit report path, and report testcase identity. The evaluator verifies the report digest and requires exactly one testcase carrying the Test ID and declared report identity. A missing testcase is NOT RUN; duplicate matching testcases are invalid. The Test ID status is the strict aggregation of all mapped executions: INVALID, FAIL, BLOCKED, or NOT RUN cannot be masked by another passing mapping.


## 15. Canonical test scopes

A TEST-RUN caller may not invent or narrow its own required Test ID list. Every scope_id must exist in PRODUCTION_READINESS_TEST_REGISTRY.json, and the decision bundle's required_test_ids must exactly equal that scope's ordered required_test_ids. Every selected Test ID must explicitly set required_for_test_go: true. The registry currently declares one scope per matrix domain (domain:BASE, domain:AUTH, etc.) plus full-production-readiness and full-test-inventory. full-production-readiness contains exactly the Critical/High mandatory IDs and is the only scope marked required_for_production_go; full-test-inventory contains all 141 matrix IDs but does not by itself define Production GO. Adding or changing a scope is a reviewed registry change and is bound by the registry digest and matrix blob identity.

TEST-RUN GO is therefore scoped and meaningful: a fully mapped, passing domain can receive TEST-RUN GO without claiming that the complete product is production-ready. Missing mappings in other domains do not contaminate that domain's run. They still prevent the full-production-readiness scope and Production GO.


## 16. Test discovery and execution provenance

A passing JUnit testcase is not sufficient proof that the canonical selector was actually selected by the runner. Every mapped CI job must publish a SHA-bound collection manifest before execution. The manifest identifies repository, candidate SHA, workflow run and attempt, environment, job, and the exact collected tuple (Test ID, mapping ID, source path, stable selector, command). The decision bundle references each manifest by relative path and SHA-256 digest. The evaluator rejects stale or duplicate manifests, selectors that differ from the registry, unknown Test IDs, mappings collected by the wrong job, and extra unregistered collection entries. A canonical selector absent from collection is NOT RUN. JUnit then independently proves the corresponding collected testcase actually completed and passed.


## 17. Controlled target-host procedure evidence

Host-only mappings use kind host_procedure and evidence_format host-attestation. They identify a controlled procedure, require_target_host=true, target environment, and a stable mapping ID. The result references an attestation JSON by relative path and SHA-256 digest. The attestation binds repository, candidate SHA, canonical scope, workflow run/attempt, environment, Test ID, mapping ID, procedure, status, target-host hostname/OS/architecture, and start/completion timestamps. PASS and FAIL attestations must include one or more separately digest-verified evidence files. BLOCKED and NOT RUN require an explicit reason. Missing, stale, malformed, or mismatched attestation/evidence is INVALID; a valid BLOCKED or NOT RUN remains NO-GO. Host mappings do not pretend to be GitHub-hosted CI jobs and cannot be satisfied by a simulated runner.


## 15. Independent Runner, Agent and Executor GO

Production GO now additionally requires four independently evidenced component outcomes: Runner, Agent, Executor and their target-host integration. The target-host report is produced only by the owner-gated trusted workflow on protected `main`.

Runner GO proves the self-hosted runner service is active and that its service account, live process UID, runner identity and exact candidate checkout agree. Agent GO requires the complete Python Agent suite on the target Ubuntu host with zero skipped tests, plus HOST-001/HOST-002. Executor GO requires HOST-003 through HOST-010 from the pinned root-owned host acceptance controller. Integration GO requires all ten host cases and the target-host Agent suite to pass together.

The separate `component-go-evidence.json` is SHA-bound and contains evidence digests. The Production Readiness ledger validates the report and requires all four component results to be PASS for an owner-gated main candidate. PR and non-owner runs remain BLOCKED; GitHub-hosted test success cannot be substituted for target-host component GO.

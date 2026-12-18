# Executor Process Lifecycle RPC — Implementation Plan

Design: `docs/superpowers/specs/2026-12-18-executor-process-lifecycle-rpc-design.md`

## Constraints

- Work only on `security/executor-process-lifecycle-rpc`, based on the fail-closed Agent branch.
- Never modify or merge `main`; do not deploy or install host services.
- Preserve the existing production direct-execution guard.
- Never return a signed grant to the Agent.
- Keep process mutations unavailable unless the Executor consumes the exact grant.
- Do not claim Agent migration, immutable snapshots, UID isolation, or production GO in this PR.

## Task 1 — Add failing controller and RPC tests first

- Fix the controller's package-script digest verification so it includes the same operation context used by `ApprovalRequest.create`.
- Add Executor RPC tests for start/read/list/stop, missing grants, mismatched grants, replay, invalid schemas, invalid cursors/IDs, project escape, and wrong peer UID.
- Add Broker RPC integration tests proving that start/stop require owner approval, read/list do not prompt, grants never appear in Agent responses, request replay is rejected, and projects outside the allowlist are rejected.
- Ensure all successful process mutations pass through `HMACGrantAuthority.consume` inside the executor-local process controller before process-table mutation.

## Task 2 — Implement strict Executor dispatch

- Add an optional executor-local process controller to `ExecutorRequestHandler`; lifecycle RPCs fail closed if it is not configured.
- Validate the authenticated Broker UID before reading the frame.
- Parse exact action-specific schemas; reject unknown fields and invalid values.
- For start/stop, reconstruct the request and pass the signed grant to the executor-local controller, which consumes it before touching the process table.
- For read/list, reject any grant field and require project-bound controller access.
- Keep the existing one-shot execution envelope backward compatible.

## Task 3 — Implement Broker RPC and Agent-facing client primitives

- Extend the broker listener with strict lifecycle action schemas.
- Enforce the explicit project allowlist for every lifecycle request and request-ID replay protection for start/stop mutations. Read/list remain idempotent and must not exhaust the bounded mutation replay cache.
- Prompt the owner for start/stop only; bind stop approval to the exact process ID.
- Forward signed grants only broker-to-executor.
- Add bounded client helpers for process start/read/list/stop with no grant parameter or return value.

## Task 4 — Update security documentation

- Document the new RPC transport and the exact remaining Agent migration gap.
- Keep the NO-GO conditions explicit: Agent not migrated, snapshot/TOCTOU unresolved, no real UID separation, no Ubuntu host proof.

## Task 5 — Verification

- Run the complete Agent unittest suite and `npm run qa:local` in GitHub Actions.
- Inspect all changed files, strict schema branches, grant consumption, project confinement, and the final diff.
- Report CI as PASS only from an actual completed workflow run. If the PR base branch does not trigger CI, state that limitation and do not substitute static inspection for execution.
- Keep the PR draft and unmerged pending owner review.
# Agent Process Lifecycle Migration — Implementation Plan

Design: `docs/superpowers/specs/2026-12-18-agent-process-lifecycle-migration-design.md`

## Constraints

- Work only on `security/agent-process-lifecycle-migration`, based on the executor RPC milestone.
- Do not modify or merge `main`; do not deploy or install host services.
- Preserve direct Agent subprocess execution only in existing development mode.
- Never expose HMAC grants to the Agent or browser.
- Keep terminal/Bash/Git production execution fail-closed until separately migrated.
- Production remains NO-GO.

## Task 1 — Agent lifecycle adapter

- Add an Agent-facing Broker client configuration with explicit socket name, Broker UID, and project discovery allowlist.
- Route package-script start through Broker `start`.
- Route process list and output/status polling through Broker `list` / `read`.
- Route stop through Broker `stop`.
- Implement restart as separately approved stop and start with distinct request IDs.
- Preserve the existing dashboard WebSocket event names and payload shape.

## Task 2 — Fail-closed legacy paths

- Ensure terminal and Bash handlers reject production mode before local approval or subprocess setup.
- Keep Git status/action handlers fail-closed.
- Do not silently fall back to Agent subprocesses when Broker configuration or connectivity is missing.

## Task 3 — Tests and documentation

- Add Agent tests for Broker-backed start/read, stop/start restart sequencing, grant non-disclosure, and fail-closed legacy paths.
- Document the exact migrated scope and remaining blockers.

## Task 4 — Verification

- Run Agent tests and the complete `npm run qa:local` workflow in GitHub Actions.
- Inspect the changed code and final diff for request-ID replay correctness, RPC project binding, polling cleanup, and no direct-execution fallback.
- Keep the PR draft and unmerged.

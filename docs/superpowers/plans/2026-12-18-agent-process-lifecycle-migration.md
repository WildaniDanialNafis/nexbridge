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
- Route plain terminal commands through bounded `command_console` one-shot requests; package-manager run scripts use managed process RPC.
- Route pasted Bash through bounded `bash_script` one-shot requests.
- Route Git status/read views through owner-approved `command_console` and Git mutations through strict `git_*` operations.
- Preserve the existing dashboard WebSocket event names and payload shape.

## Task 2 — One-shot execution and Git operation binding

- Route terminal and Bash operations through Broker one-shot APIs; preserve the bounded Executor timeout/output behavior.
- Keep package-manager run commands on the managed process lifecycle RPC.
- Route Git status/read views through the Broker and map Git mutations to their dedicated operation names.
- Enforce exact Git argv shapes in the shared ApprovalRequest validation used by both Broker and Executor.
- Do not silently fall back to Agent subprocesses when Broker configuration or connectivity is missing.

## Task 3 — Tests and documentation

- Add Agent tests for Broker-backed package-script lifecycle, terminal/Bash one-shot execution, Git status/mutations, restart sequencing, grant non-disclosure, and fail-closed behavior.
- Add protocol tests for operation-to-Git-argv binding.
- Document the exact migrated scope and remaining blockers.

## Task 4 — Verification

- Run Agent tests and the complete `npm run qa:local` workflow in GitHub Actions.
- Inspect the changed code and final diff for request-ID replay correctness, RPC project binding, polling cleanup, and no direct-execution fallback.
- Keep the PR draft and unmerged.

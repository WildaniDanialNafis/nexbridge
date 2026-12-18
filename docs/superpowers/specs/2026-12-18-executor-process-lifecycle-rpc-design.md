# Executor Process Lifecycle RPC — Design

Date: 2026-12-18
Status: Proposed implementation on top of the fail-closed Agent branch

## Problem

The repository already has an executor-local `ExecutorProcessTable` and an `ExecutorProcessController`, but neither is reachable through `ExecutorRequestHandler` or the owner broker protocol. The relay-facing Agent is deliberately fail-closed in production, so it cannot manage long-running processes through the isolated boundary yet.

## Goal

Add a strict, bounded Broker → Executor RPC surface for process lifecycle operations:

- `start`: requires owner approval and a one-time HMAC grant bound to request ID, canonical project, `package_script` operation, argv, cwd, and the exact package manifest bytes shown to the owner. Command/script text is JSON-escaped in the TTY prompt to prevent terminal-control injection.
- `stop`: requires owner approval and a one-time grant bound to the exact opaque process ID and project.
- `read`: read-only, broker-UID authenticated, and bound to the granted project and process ID.
- `list`: read-only, broker-UID authenticated, and restricted to one explicitly granted project.

The Agent-facing broker client must never receive or transmit the signed grant token. The Executor must authenticate the Broker with `SO_PEERCRED` before parsing or acting on a request.

## Protocol

The Agent-to-Broker envelope is a strict JSON object with an action discriminator:

- Start: `{action, request_id, project, argv, operator_email}`
- Stop: `{action, request_id, project, process_id, operator_email}`
- Read: `{action, request_id, project, process_id, after_sequence}`
- List: `{action, request_id, project}`

The Broker validates exact keys and field types and validates that the project is explicitly granted. It applies replay protection to mutating start/stop requests; read/list are idempotent, format-check their request IDs, and do not consume the bounded mutation replay cache. For start/stop it obtains owner approval, creates the immutable `ApprovalRequest`, and forwards a signed grant directly to the Executor. For read/list it forwards a grant-free request to the Executor.

The Executor accepts a strict envelope containing the RPC payload and an optional grant. The grant is mandatory only for start/stop. The Executor independently reconstructs the `ApprovalRequest`; the executor-local process controller consumes the signed grant exactly once before it mutates the process table. Read/list never mutate process state and still require the authenticated Broker UID and canonical project confinement.

## Security invariants

1. No Agent-controlled boolean or caller-supplied `ApprovalRequest` can authorize a mutation.
2. The Executor consumes the signed grant itself before invoking start/stop.
3. Start/stop grants are bound to exact project, operation, argv/process ID, cwd, request ID, and the manifest digest for package scripts.
4. A grant is never returned to the Agent or browser.
5. Read/list cannot address a process outside the explicitly granted project.
6. Unknown actions, extra/missing keys, wrong types, invalid cursors, malformed process IDs, replayed requests/grants, wrong peer UIDs, and Broker/Executor failures fail closed.
7. The process table keeps its existing active/history/output/runtime bounds and process-group cleanup.
8. The existing direct-execution guard remains enabled by default. This RPC layer is not an Agent migration and must not enable a production execution fallback.
9. The legacy one-shot endpoint rejects `package_script`, `stop_process`, and `restart_process`; these operations cannot bypass the process lifecycle RPC.

## Explicit non-goals for this milestone

- Migrating Agent package scripts, Bash/terminal commands, Git operations, and WebSocket process messages to the new RPC.
- Immutable project snapshots or eliminating filesystem TOCTOU around package-manager reads.
- Dedicated Linux service UIDs, systemd units, credential provisioning, ACL/grant management, or host deployment.
- Claiming production readiness or changing the remote-access release gate.

## Known follow-up blockers

- Agent → Broker migration for every execution path and process event.
- Immutable executor-owned snapshots of project content and package-manager inputs.
- Separate non-login Agent/Broker/Executor identities and real multi-UID Ubuntu tests.
- Filesystem race hardening, secure key provisioning, persistent audit integration, and independent host review.

Until those are complete and verified on Ubuntu, production remains **NO-GO**.
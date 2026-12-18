# Broker and Executor Runtime Entry Points — Implementation Plan

Design: `docs/superpowers/specs/2026-12-18-broker-executor-service-entrypoints-design.md`

## Constraints

- Work only on `security/broker-executor-service-entrypoints`, based on the Agent→Broker→Executor migration.
- Do not modify or merge `main`; do not install host services or change host permissions.
- Keep production execution fail-closed unless all runtime identities, grants, and project permissions are explicitly configured.
- Never expose, print, log, or return the HMAC grant key or signed grants to the Agent.
- Broker must retain a real owner-controlled TTY for each approval; do not create a detached/headless Broker service.
- Production remains NO-GO.

## Task 1 — Add failing runtime configuration tests

- Strictly parse a root-owned environment file without shell evaluation, expansion, duplicate keys, or unknown fields.
- Validate distinct non-root Agent/Broker/Executor UIDs and explicit shared group membership.
- Load the HMAC key through O_NOFOLLOW and fstat; require root ownership, exact 0640 mode, expected group, regular file, one hard link, and bounded key length.
- Validate explicit project roots and per-project permissions for Agent/Broker read-only and Executor read/write.
- Require a controlling TTY for the foreground Broker.

## Task 2 — Implement shared runtime config and entry points

- Add a shared runtime module for secure config parsing, UID/group validation, key loading, and project grant checks.
- Add `python -m nexbridge_agent.executor_main` and `python -m nexbridge_agent.broker_main`.
- Wire ExecutorRequestHandler, ExecutorProcessController, ExecutorUnixServer, OwnerBrokerServer, OwnerApprovalBroker, HMACGrantAuthority, and LocalApprovalGate.
- Fail closed before binding sockets if any check fails.

## Task 3 — Agent project root

- Support an explicit `NEXBRIDGE_PROJECT_ROOT` for production service deployments.
- Keep `~/Downloads` as the development default.
- Require read-only Agent access to the configured project root and each project in production.
- Keep the project allowlist as a client-side discovery filter only.

## Task 4 — systemd templates and docs

- Add hardened Agent and Executor service templates. Do not provide a detached Broker service because owner approval requires a TTY.
- Document the foreground Broker launch command and the manual prerequisites that are not automated.
- Update security docs and Ubuntu guide with the new partial runtime state and unchanged NO-GO status.

## Task 5 — Verification

- Run all Python Agent tests and `npm run qa:local` through GitHub Actions.
- Inspect systemd directives, permission assumptions, startup ordering, and fail-closed behavior.
- Keep the PR draft and unmerged; do not deploy or install host changes.

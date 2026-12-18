# Broker and Executor Runtime Entry Points — Implementation Plan

Design: `docs/superpowers/specs/2026-12-18-broker-executor-service-entrypoints-design.md`

## Constraints

- Work only on `security/broker-executor-service-entrypoints`, based on the Agent→Broker→Executor migration.
- Do not modify or merge `main`; do not install host services or change host permissions.
- Keep production execution fail-closed unless all runtime identities, grants, and project permissions are explicitly configured.
- Never expose, print, log, or return the Ed25519 private key or signed grants to the Agent or Executor child processes.
- Broker must retain a real owner-controlled TTY for each approval; do not create a detached/headless Broker service.
- Production remains NO-GO.

## Task 1 — Add failing runtime configuration tests

- Strictly parse a root-owned environment file without shell evaluation, expansion, duplicate keys, or unknown fields.
- Validate distinct non-root Agent/Broker/Executor UIDs and explicit shared group membership.
- Load a Broker-owned Ed25519 private key through O_NOFOLLOW/fstat; require Broker ownership, mode 0400, regular file, one hard link, root-owned non-writable parents, and exactly 32 bytes. Load the root-owned public key as mode 0644. Keep runtime config root-owned/shared-group-readable mode 0640.
- Validate explicit project roots and per-project permissions for Agent/Broker read-only and Executor read/write.
- Require a controlling TTY for the foreground Broker.

## Task 2 — Implement shared runtime config and entry points

- Add a shared runtime module for secure config parsing, UID/group validation, asymmetric key loading, systemd cgroup checks, and project grant checks.
- Add `python -m nexbridge_agent.executor_main` and `python -m nexbridge_agent.broker_main`.
- Wire ExecutorRequestHandler, ExecutorProcessController, ExecutorUnixServer, OwnerBrokerServer, OwnerApprovalBroker, Ed25519GrantAuthority, authenticated Executor instance-ID handshake, and LocalApprovalGate.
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
- Inspect systemd directives, permission assumptions, startup ordering, key separation from child processes, handshake behavior, and fail-closed behavior.
- Keep the PR draft and unmerged; do not deploy or install host changes.
## Explicit remaining security blockers

- The Executor UID still has access to the entire configured project tree; a script in one project can access other granted projects. Per-project OS isolation is not implemented.
- Immutable Executor-owned snapshots and TOCTOU closure are not implemented.
- Both IPC endpoints still use fixed abstract socket names. SO_PEERCRED prevents peer spoofing, but local pre-binding can cause startup denial of service.
- No root installer provisions accounts, groups, ACLs, keys, or unit files. No adversarial multi-UID Ubuntu host tests or independent review have been completed.

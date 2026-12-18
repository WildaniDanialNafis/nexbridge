# Runtime Service Isolation Foundation — Implementation Plan

Design: docs/superpowers/specs/2026-12-18-runtime-service-isolation-foundation-design.md

## Constraints

- Work only on security/runtime-service-isolation-foundation, based on Agent→Broker→Executor migration.
- Do not modify or merge main; do not install/start services or change host users, groups, ACLs, ownership, or permissions.
- Preserve production fail-closed behavior when any service prerequisite is missing.
- Never expose grant key material or signed grants to Agent/command subprocesses.
- Keep production NO-GO.

## Task 1 — Tests first

- Add service configuration tests for UID separation, non-root identity, strict project names, absolute non-symlink paths, protected key file ownership/mode, TTY requirement, and group/socket configuration.
- Add replay persistence tests proving consumed HMAC grant nonces remain rejected after authority reconstruction.
- Add sandbox command tests proving key/state/socket paths are inaccessible and only project/cache paths are writable.
- Add Agent project-root tests for explicit production root and read-only semantics.

## Task 2 — Runtime entrypoints

- Add a service module with strict executor and interactive broker entrypoints.
- Verify effective UID/GID and supplementary group membership before binding sockets.
- Load the grant key through O_NOFOLLOW and verify root ownership, approval-group ownership, regular-file type, and restrictive mode.
- Configure the Executor with persistent replay storage and an executor-local process controller.
- Allow the Broker to connect to a validated filesystem Executor socket while keeping the Agent-facing socket abstract.
- Require owner TTY before Broker starts.
- Require an explicit production project root and skip development-only sandbox preflight in the Agent service.

## Task 3 — Executor child sandbox

- Add a separate Executor command sandbox builder and startup preflight.
- Require systemd user manager and private-user namespace support.
- Hide grant key, replay DB, runtime socket, and service config from child processes.
- Apply ProtectHome, ProtectSystem, NoNewPrivileges, private temp/devices, kernel hardening, and explicit ReadWritePaths for project/cache only.
- Route one-shot and managed process execution through the sandbox builder in service mode; tests may inject a deterministic builder.

## Task 4 — Service templates and documentation

- Add hardened systemd units for Agent and Executor. Do not create a background Broker unit.
- Document manual prerequisite provisioning and the exact UID/group/path model.
- Do not provide a broad root helper or automatic recursive ACL/chown/chmod script.
- Update security/readiness evidence to record what is implemented and what remains NO-GO.

## Task 5 — Verification

- Run focused Python tests and complete npm run qa:local in GitHub Actions.
- Inspect the final diff for no root execution, no key leakage, no Agent→Executor socket access, no direct-execution fallback, and no accidental host/deployment actions.
- Keep the PR draft and unmerged. Host-level multi-UID Ubuntu tests remain a separate required gate.
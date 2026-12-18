# Runtime Service Isolation Foundation — Design

Date: 2026-12-18
Status: implementation in progress; production remains NO-GO

## Goal

Add explicit, fail-closed runtime entrypoints and systemd service templates for the existing Agent → owner Broker → Executor protocol. This milestone must not install services, create Linux users/groups, change project ownership/ACLs, or enable production deployment.

## Trust boundaries

- Agent: dedicated non-login UID; outbound relay only; read-only project discovery root; connects only to the Broker's abstract Unix socket. It is not a member of the approval-key group.
- Owner Broker: runs in the logged-in owner's terminal, requires a controlling TTY, verifies the Agent peer UID, reads the root-managed approval key, prompts the owner, and forwards grants only to the Executor.
- Executor: dedicated non-login UID; accepts requests only from the configured Broker UID; reads the same root-managed approval key; owns process state and replay persistence.
- Managed command subprocesses: execute inside an Executor-owned systemd user-scope sandbox with PrivateUsers, NoNewPrivileges, read/write access limited to the explicitly granted project and per-project cache, and explicit inaccessibility of approval key, replay database, service runtime directory, and service configuration.

The Executor service authority and replay state must not be exposed to the command subprocess filesystem view. systemd-run --user availability and the private-user namespace must be verified before the service accepts execution.

## Configuration

All services require explicit absolute paths and distinct non-root UIDs. Agent/Executor/Broker project lists are non-empty, strict comma-separated project names. The project root is explicit and outside the owner's home. Broker and Executor share a root-managed grant key file and a fixed executor instance identifier; the Agent cannot read either.

The Executor uses a persistent, executor-owned replay database so consumed grant nonces remain rejected across process restarts. The database is private to the Executor service and inaccessible from command sandboxes.

## Runtime

- python -m nexbridge_agent.service executor starts the Executor Unix socket server with strict peer UID checks, grant authority, process controller, replay persistence, and sandbox preflight.
- python -m nexbridge_agent.service broker starts the owner Broker only from an interactive owner terminal; it requires stdin/stdout TTYs and an accessible /dev/tty.
- The existing Agent entrypoint remains python -m nexbridge_agent.agent, with NEXBRIDGE_PROJECT_ROOT required in production and the root treated as read-only.
- The Broker's Agent-facing socket remains an abstract socket (@nexbridge-agent-broker) and is protected by kernel peer-UID checks. The Executor uses a filesystem socket under a systemd-managed runtime directory with group access restricted to the approval group and SO_PEERCRED enforcement.

## Systemd templates

Provide hardened service templates for Agent and Executor only. The owner Broker is deliberately not a background service because the owner approval prompt must be attached to an interactive terminal. Unit files must run under configured dedicated non-login identities; set ProtectHome, ProtectSystem=strict, NoNewPrivileges, PrivateTmp, PrivateDevices, kernel hardening, strict umask, and explicit project/cache/state paths; keep the Agent project root read-only; keep Executor service state and grant key outside command sandbox paths; avoid root helpers, sudo rules, recursive chown/chmod, and automatic ACL changes.

## Security invariants

1. No service runs as root; Broker, Agent, and Executor UIDs are distinct.
2. The owner Broker cannot start without a TTY.
3. Agent and Executor peer UIDs are independently checked on every socket connection.
4. The Agent never receives the grant key, grant token, or Executor socket access.
5. The command subprocess cannot read the grant key, replay database, or service socket/config paths.
6. The Executor rejects consumed grant nonces across restart when persistent replay storage is enabled.
7. Missing config, wrong UID/GID, missing project grants, insecure key/database permissions, missing systemd user manager, or failed sandbox preflight prevents service startup or command execution.
8. No existing project ownership or permissions are modified automatically.
9. No service is installed or started by CI or this change.

## Non-goals

- Immutable project snapshots and source-tree TOCTOU closure.
- Automated project grant/revoke/ACL provisioning.
- Secure Git remote credential provisioning and binding .git/config to approval.
- Real multi-UID Ubuntu host acceptance, independent review, or production GO.
- Changing the Cloudflare production deployment gate.

## Remaining release blockers

Immutable Executor-owned snapshots, safe project handoff, explicit project grant/revoke workflow, host-level UID/ACL/socket/sandbox adversarial tests, service credential rotation, tamper-evident audit, independent review, and operator deployment/rollback evidence remain mandatory. Production remains NO-GO.
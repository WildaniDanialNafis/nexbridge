# ADR-001: Dedicated Agent Isolation and Owner-Terminal Approval

- Status: Proposed for implementation
- Date: 2026-12-18
- Scope: NexBridge Ubuntu Agent and managed project execution
- Supersedes: the assumption that a systemd user-scope sandbox is sufficient for remote-access readiness

## Context

The current Python Agent runs as the interactive Ubuntu account. It reads projects from `~/Downloads`, stores its relay credentials and local audit log under that account, opens `/dev/tty` for per-operation approval, and starts commands through a transient systemd **user service**.

The current sandbox is useful defense in depth (`NoNewPrivileges`, `PrivateUsers`, `ProtectSystem=strict`, and project/cache write paths), but it does not create a separate host identity. A compromised Agent still has the same UID as the desktop user and can read other files available to that account. Moving the existing process directly to a system service account is not a safe one-line change: that account will not inherit the owner's controlling terminal, and broadening permissions on all of `~/Downloads` would expose unrelated projects and files.

The current TTY prompt is an important out-of-band operational safeguard, but it must not be described as a kernel-enforced boundary against a compromised Agent. A process that owns command execution can potentially bypass its own approval code.

## Decision

Do not switch the existing Agent directly to another UID and do not recursively chown/chmod the user's Downloads directory.

Implement isolation in explicit stages:

1. **Separate control plane from execution.** The relay-facing Agent service runs as a dedicated, non-login `nexbridge-agent` account. It must not receive the owner's home directory, SSH agent, desktop session, browser profile, or general-purpose credentials.
2. **Use explicit project grants.** Projects are exposed one at a time through an owner-managed allowlist. A grant identifies a canonical project path, read/write mode, and expiry. No wildcard access to `~/Downloads`; reject symlinks, path traversal, and paths outside granted roots. Do not change ownership or permissions of existing projects automatically.
3. **Keep the owner approval surface outside the Agent.** An owner-session approval broker owns the interactive TTY and displays the exact project, operation, operator identity, and command/script digest before approval. It uses a local Unix-domain socket with restrictive filesystem permissions and peer-credential checks. It must reject malformed, stale, replayed, oversized, or duplicate requests and fail closed when the owner session or TTY is unavailable.
4. **Bind approval to execution.** Approval is a one-time grant bound to request ID, canonical project grant, operation, exact command/script digest, and a short expiry. The execution component must verify and consume that grant before launching the matching process. A boolean supplied by the dashboard or Agent is never sufficient. Do not implement a design in which the Agent can mint its own approval token or alter the command after approval.
5. **Constrain the executor at the OS boundary.** The execution component runs with a dedicated unprivileged identity and only the explicitly granted project/cache mounts. It must have no access to the owner's home, SSH keys, browser data, or unrelated projects. Retain `NoNewPrivileges`, private temporary storage, read-only system paths, syscall/device restrictions where compatible, and resource/time limits. Network access must be explicitly documented and controlled; package installation and development servers may require outbound access.
6. **Preserve audit separation.** The owner broker records approval/denial locally in an owner-only log. The relay Durable Object remains the remote audit sink. Store bounded metadata and command digests, never raw secrets. A command must not execute if the required approval grant or audit precondition fails.

The implementation may use a rootless container runtime or a narrowly scoped system service, but the chosen mechanism must be demonstrated on the supported Ubuntu environment. Do not introduce a broadly privileged helper, unrestricted Docker socket access, or a generic root command endpoint. If a privileged launcher is unavoidable, its interface must be fixed-purpose, narrowly allowlisted, independently tested, and unavailable to arbitrary command strings.

## Security properties and limitations

- A compromised relay-facing Agent must not gain the owner's UID or read the owner's unrelated files.
- A compromised Agent must not be able to fabricate owner approval or change an approved command without invalidating the grant.
- Project access is limited to explicitly granted roots; existing project ownership and unrelated files remain unchanged.
- Failure of the broker, socket, audit sink, grant verification, or sandbox preflight denies execution.
- The design does not claim protection against compromise of the owner account, kernel, root, container runtime, or Cloudflare account administrators.
- Network egress is a separate control. Filesystem isolation alone does not prevent exfiltration of data that is intentionally mounted into a process with network access.
- Approval is an operational human gate, not a substitute for least privilege or OS-enforced isolation.

## Migration and compatibility

- Keep the current LAN workflow available only as a clearly labelled development mode until the isolated executor passes its acceptance tests.
- Provide an explicit owner command to grant/revoke a project; never silently migrate every directory under `~/Downloads`.
- Existing `agent/.env` credentials must be migrated to an owner-controlled provisioning flow and then made readable only by the dedicated service identity.
- Keep the current transient systemd user-service sandbox as a temporary fallback for local development only. Production readiness must remain blocked while fallback mode is active.
- Preserve the current dashboard protocol where possible; add request/grant identifiers rather than weakening authorization checks.

## Acceptance criteria

- [ ] Agent runs under a dedicated non-login UID/GID distinct from the desktop user.
- [ ] Agent cannot read sentinel files placed in the owner's home, SSH directory, browser profile, or an ungranted project.
- [ ] Agent can read/write only a specifically granted test project and its dedicated cache.
- [ ] Revoking a project grant prevents subsequent reads/writes and terminates or safely blocks its managed processes.
- [ ] No broad recursive ownership or permission changes are made to `~/Downloads`.
- [ ] Approval broker works from the owner's terminal while the Agent runs as a separate service identity.
- [ ] Wrong, expired, replayed, duplicated, or command-mismatched approval grants are rejected.
- [ ] Agent cannot bypass approval by directly invoking the executor or by setting a dashboard payload flag.
- [ ] Broker/TTY/socket/executor/audit failure is fail-closed and covered by tests.
- [ ] Existing process lifecycle, logs, stop/restart, Git, and project workflows have regression coverage.
- [ ] Ubuntu integration tests prove actual UID separation, mount/path isolation, and process cleanup; unit tests alone are insufficient.
- [ ] Documentation clearly states remaining network, kernel, root, owner-account, and Cloudflare-admin trust assumptions.

## Rollout rule

Do not set `NEXBRIDGE_REMOTE_ACCESS_SECURITY_READY=true`, deploy public access, or remove the release blocker until all acceptance criteria are checked with reproducible evidence on the target Ubuntu host. A design document or passing mocked tests do not count as proof of OS isolation.

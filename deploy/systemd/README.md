# Ubuntu Isolated Services — Runtime Templates

Status: **reviewed runtime templates; production remains NO-GO until installed and functionally verified on the target production host**. The owner reports the 151/151 ledger and HOST-001–HOST-010 acceptance for the PR #99 baseline, including PrivateUsers scope validation. That evidence does not establish that production is installed, configured, or operational. Follow the production installation runbook; do not infer GO from CI or host-fixture acceptance alone.

## Identity bootstrap helper

Review the helper and its scope in [Linux identity provisioning](../../docs/LINUX_IDENTITY_PROVISIONING.md). The old helper is check-only. The replacement Project Store identity bootstrap uses a read-only check by default:

```bash
bash scripts/provision-project-store-identities.sh --check --owner <owner-login>
```

Only after reviewing the script and confirming the owner login may the operator apply the limited account/group bootstrap:

```bash
sudo bash scripts/provision-project-store-identities.sh --apply --owner <owner-login>
bash scripts/provision-project-store-identities.sh --check --owner <owner-login>
```

The identity bootstrap creates only the missing Project Store service account and narrow workspace/RPC groups, corrects Agent/Executor memberships, and grants the owner Broker RPC membership. It does not grant any real project path, populate the metadata mirror, generate keys, create environment files, or install/enable/start a NexBridge unit. The owner must start a fresh login session after membership changes. A successful bootstrap is not a production readiness result.

## Intended identities

| Identity | Purpose | Must be in approval group? | Project access |
|---|---|---:|---|
| Owner login | Interactive Broker and human approval | Yes | Full owner access to explicitly granted projects |
| nexbridge-agent | Relay-facing Agent | No | Metadata mirror only; no access to real project ACL groups |
| nexbridge-project-store | Trusted source snapshot and publication service | Yes | Explicitly allowlisted source projects, private snapshots, and workspace lifecycle |
| nexbridge-executor | Executor service and user manager | No | Read/write access only to its unique execution workspace and cache; no source-project access |

The Executor system service uses its private primary group `nexbridge-executor`; it is not a member of `nexbridge-approval` or either legacy project ACL group. The dedicated `nexbridge-executor-rpc` group grants only Broker-to-Executor socket traversal and connection. The owner Broker and Executor may join this RPC group; the Agent and Project Store must not. The separate `nexbridge-workspace` group grants access to execution workspaces only. The Executor receives no grant-signing secret. The old direct-source access model is retired.

The Agent must never be a member of nexbridge-approval, nexbridge-project-read, or nexbridge-project-write. The owner login must be in `nexbridge-approval` for Broker-only approval material and in `nexbridge-executor-rpc` to connect to the Executor socket. Executor belongs to `nexbridge-executor-rpc` and `nexbridge-workspace`, but not `nexbridge-approval`. Group membership changes require a fresh login session.

## Paths and permissions

- Project root: /srv/nexbridge/projects, outside all home directories.
- Agent: systemd bind-mounts a separate root-owned metadata mirror over /srv/nexbridge/projects inside the Agent namespace. The real project tree is not exposed through that path. The mirror contains only project names, package.json, lockfile presence markers, and an optional node_modules presence marker; source, .env, .git, and dependency contents are absent.
- Executor: no ACL on owner-managed source projects; access only to its isolated execution workspace and dedicated cache.
- Owner Broker: runs under the owner login and obtains the script body through the authenticated Project Store snapshot API; the Broker no longer reads source package.json content to construct the approval prompt.
- Broker Ed25519 private key: `/etc/nexbridge/grant-ed25519-private.key`, root-owned, group `nexbridge-approval`, mode `0640`; parent directory mode `0750`. Executor must not be able to read it.
- Executor Ed25519 public key: `/usr/share/nexbridge/grant-ed25519-public.key`, root-owned, root-group, mode `0644`; parent directory mode `0755`. It contains exactly 32 raw public-key bytes.
- Executor replay database: /var/lib/nexbridge-executor/grant-replay.sqlite3, Executor-owned mode 0600 inside a mode-0700 state directory. The Executor keeps consumed grant nonces across service restarts.
- Executor process history database: /var/lib/nexbridge-executor/process-history.sqlite3, Executor-owned mode 0600 in the same private state directory. It stores managed process metadata and the bounded output tail, separately from approval replay state. Interrupted active records are recovered as failed after restart. One-shot terminal/Bash/Git requests are not retained in this table.
- Executor socket: `/run/nexbridge-executor/executor.sock`, mode `0660`, group `nexbridge-executor-rpc`, in a `0750` RuntimeDirectory owned by Executor and grouped to `nexbridge-executor-rpc`.
- Agent-facing Broker socket: Linux abstract socket @nexbridge-agent-broker; every connection is authenticated with SO_PEERCRED and the exact Agent UID.

The service templates assume NexBridge code and its virtual environment are installed read-only under /opt/nexbridge. A first-install root helper installer exists at agent/packaging/install-executor-sandbox.sh; it requires a reviewed root-owned policy file first. There is no end-to-end installer.

## Per-project grant model

The Agent must not receive a filesystem view of the real project tree. Keep the Agent out of the real-project ACL groups. Populate a separate metadata mirror at /var/lib/nexbridge-project-metadata and let the Agent systemd unit bind that mirror read-only over /srv/nexbridge/projects. Each mirror project directory is non-listable (execute-only to the Agent); package.json is readable; lockfiles and node_modules are represented by empty presence markers only. The Broker and trusted Project Store may access owner-managed source according to their separate trust boundaries. Executor must never see the mutable source project root.

The real project grant remains separate:
- Agent: sees only the metadata mirror; no source, .env, Git metadata, dependency contents, or real project files.
- Executor: no source-project access; only a unique writable workspace created from an approved immutable snapshot.
- Owner: existing owner access.

Apply the Project Store UID read/search ACL only to each explicitly allowlisted project, and set the dedicated project-write group on the source root as documented in docs/PRODUCTION-INSTALLATION-RUNBOOK.md. Back up ACLs with getfacl first and restore with setfacl --restore if uninstalling before source generations change. Never grant source ACLs to Agent or Executor or recursively change a home/Downloads tree. No grant/revoke automation is included.

Project names in NEXBRIDGE_PROJECTS must be unique, comma-separated, and match [A-Za-z0-9._-]{1,64}. The exact same project set and project root must be configured in Agent, Broker, and Executor.

## Approval key and instance identifier

Broker signs grants with Ed25519 using the private key at `/etc/nexbridge/grant-ed25519-private.key`; Executor verifies them using only the public key at `/usr/share/nexbridge/grant-ed25519-public.key`. The private key is root-owned and readable only by the approval group. The public key is root-published and read-only. Executor stores consumed nonces in its private replay database. No private signing key may be readable by Executor, Agent, or command processes. Key generation and rotation are not automated by this PR; the host provisioning plan must supply a separately reviewed method before activation. Command sandboxes explicitly hide /etc/nexbridge, /var/lib/nexbridge-executor, and /run/nexbridge-executor.

The Agent receives only the Broker socket name and Broker UID. It never receives the Executor socket path, key path, instance identifier, or signed grants.

## Real project permissions

The owner retains normal access to the source project root. The legacy `nexbridge-project-read` and `nexbridge-project-write` groups are retired for Executor access and must not be used to grant it source permissions.

- /srv/nexbridge/projects: owner-controlled source storage; not mounted or accessible inside the Executor service namespace.
- Project Store: the only service permitted to read source projects and manage immutable snapshots / published generations.
- Executor: receives only a unique workspace created from the approved snapshot, plus its dedicated cache.
- Owner Broker: uses the owner's normal owner permissions.
- Agent: sees only the separate read-only metadata mirror.

Do not recursively chown or chmod a user's home or Downloads directory. Do not create source-project ACLs for Executor. The current manual Project Store ACL grant and backup/restore procedure is documented in docs/PRODUCTION-INSTALLATION-RUNBOOK.md; no automated grant/revoke command exists.

## Agent metadata mirror

The Agent unit contains:

```ini
ReadOnlyPaths=/var/lib/nexbridge-project-metadata /srv/nexbridge/projects
BindReadOnlyPaths=/var/lib/nexbridge-project-metadata:/srv/nexbridge/projects
```

The metadata mirror must be created before starting the unit and must be root-owned and read-only to nexbridge-agent. Its root is mode 0550 and group-readable/traversable by nexbridge-agent; each project directory is mode 0510 (non-listable to the Agent); package.json is mode 0440; lockfile markers may be mode 000; an empty node_modules directory may be included to report dependency presence. The directory names must exactly match NEXBRIDGE_PROJECTS. The real project root remains visible to Broker/Executor outside the Agent mount namespace.

The metadata mirror may become stale after package.json or lockfile changes. That can make the Agent UI metadata stale, but it cannot authorize execution: Broker and Executor validate the real manifest, and the owner approval prompt displays the actual script body. No metadata synchronization command is included; the runbook documents the current manual creation/verification procedure and requires a rebuild when package.json changes.

## Runtime model

- Executor is a system service running under nexbridge-executor with a dedicated systemd user manager. The unit requires user@UID.service so systemd-run --user scopes are available.
- Every one-shot and managed project command is intended to run through a transient Executor-owned systemd scope. The replacement scope must use PrivateUsers, NoNewPrivileges, ProtectSystem=strict, ProtectHome, PrivateTmp/Devices, kernel hardening, and ReadWritePaths limited to the unique workspace and its dedicated cache. The Executor unit requires `nexbridge-project-store.service` and the readiness marker published only after both authenticated Project Store sockets are listening. It hides the mutable source root and makes the key, replay database, service config, and Executor socket inaccessible to command processes.
- The Executor performs a startup sandbox preflight. If systemd-run, the user manager, private user namespaces, or protected-path isolation do not work, it must refuse to start.
- The owner Broker is a **systemd-managed transient service attached to the owner's interactive PTY**. Start it with `bash scripts/start-owner-broker-systemd.sh` from the foreground owner terminal. The launcher uses the owner systemd user manager with `--pty`, `Restart=on-failure`, `KillMode=control-group`, `NoNewPrivileges`, and a restrictive umask. The PTY is deliberate: `LocalApprovalGate` continues to display the complete approval challenge on `/dev/tty` and verifies the foreground process group. The Broker refuses to start without an interactive terminal; it is not detached into an unattended daemon. Broker durable replay state survives a service restart, and a restart never replays an old approval or execution request.
- The Agent runs as nexbridge-agent, has ProtectHome, cannot write to the project root, and cannot access the Executor socket or approval-key directory.

## Required configuration

See the adjacent *.env.example files and systemd unit templates. The Agent environment contains its relay token and its Agent/Broker/Executor UIDs. Broker and Executor environments share the executor instance identifier, project root, project list, and socket paths, but must use separate signing and verification key paths. Broker also requires `NEXBRIDGE_EXECUTOR_RPC_GID`; Executor requires the same value to validate its socket group membership. Keep all environment files root-owned and mode 0640 with narrowly scoped groups; the Agent environment file may be root:root mode 0600 because systemd reads it before the Agent process starts.

Start the owner Broker from a real foreground terminal with:

```bash
bash scripts/start-owner-broker-systemd.sh
```

The launcher passes the protected `/etc/nexbridge/broker.env` to a transient systemd **service** and attaches the process to a pseudo-terminal. Keep this terminal open while owner approval is available. Use `systemctl --user status nexbridge-owner-broker.service` in another terminal to inspect its lifecycle. Loss of the controlling TTY causes approval to fail closed. Do not use `systemd-run --pipe` or detach the Broker because those modes do not provide the required controlling terminal.


## What remains unproven

The owner reports the PR #99 baseline passed the 151/151 readiness ledger and HOST-001–HOST-010 host acceptance, including PrivateUsers scope validation. Those fixture results do not prove the production host has been provisioned with source ACLs, metadata mirror, policy, helper, keys, env files, and systemd units, or that end-to-end production workflows have passed. The Executor command scope is not a container/VM and retains network access. Production installation, functional checks, failure-path verification, monitoring, and an uninstall rehearsal remain mandatory.

**Production remains NO-GO until the target host has been installed and the functional installation gate in docs/PRODUCTION-INSTALLATION-RUNBOOK.md has passed. Passing CI or HOST acceptance alone is not production GO.**


## Superseded Executor source access model

The previous template and provisioning helper intentionally granted `nexbridge-executor` membership in `nexbridge-project-read` and `nexbridge-project-write`, and mounted `/srv/nexbridge/projects` as writable in the Executor unit. That design is **superseded and unsafe for the approved production boundary**. Do not run the legacy provisioning helper with `--apply` or use the superseded Executor source-group permissions. The current Project Store source ACL procedure is documented in the production installation runbook.

The separately isolated Project Store / Snapshot Publisher implementation is present: only Project Store reads the allowlisted source projects and publishes generations; Executor receives a distinct workspace derived from an approved immutable snapshot and no source-project path or source ACL. Production remains NO-GO until the host installation and end-to-end functional verification are complete.


## Project Store runtime entrypoint

The repository includes a dedicated `project-store` runtime entrypoint and the following systemd runtime template:

- `nexbridge-project-store.service`
- `project-store.env.example`

The Project Store unit intentionally has no `[Install]` section and is started explicitly as an Executor dependency. Host provisioning is operator-controlled; this document does not assert that the production host has been configured.

The entrypoint validates a dedicated non-root Project Store UID distinct from Agent, Broker, and Executor, verifies the Project Store's explicit source/workspace groups and the Broker's approval membership, and requires an explicit project allowlist plus separate existing source/storage roots. The Project Store implementation enforces service ownership and mode 0700 on its storage root; its two socket endpoints use separate service-owned, ACL-free mode-0710 parents and mode-0660 sockets.

The service enables snapshot creation/script inspection, workspace create/open/release/abort, publication, and publication-status operations with peer-UID authorization. It recovers publication journals at startup. It publishes `/run/nexbridge-project-store/project-store-ready` only after both Broker and Executor sockets are ready, and removes that marker during shutdown. The Executor unit requires the Project Store unit and this marker. Executor still receives no source path or source-group membership. The owner reports HOST-001–HOST-010 acceptance on the PR #99 baseline. This fixture evidence does not replace installation and functional verification on the production host. The Broker and Executor require both configured Project Store socket paths.

The Project Store source root must be group-writable only through the dedicated `nexbridge-project-write` group and explicit allowlist; Executor must not belong to that group. The identity bootstrap creates group membership only and does not grant any real source path. Use docs/PRODUCTION-INSTALLATION-RUNBOOK.md for the manual host prerequisites and activation gate. The existence of these runtime files does not authorize production activation.

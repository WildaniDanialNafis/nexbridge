# NexBridge Production Installation and Operations Runbook

Status: **operator procedure; not an installer. Production remains NO-GO until target-host installation and functional verification are complete. Sections 13–17 below supersede conflicting earlier instructions.**

Target baseline: `main` at `f00c37ba4dfe2c33d11809b3740bdd462b6dd8fd01ed9240e05a245baf514935`.
Historical evidence note: the earlier 151/151 ledger, HOST-001..HOST-010 results, and host `PrivateUsers=yes` scope test were collected against the PR #99 baseline. They are not acceptance evidence for `f00c37ba` or this change, and they did not verify the installed sudo-rs command path.

This runbook describes the existing Agent, Owner Broker, Project Store, Executor, identity bootstrap, and systemd templates. It deliberately identifies missing provisioning pieces. It does not create host state, generate secrets in CI, or authorize activation by itself.

## 1. Important implementation boundaries

Existing repository artifacts:

- `scripts/provision-project-store-identities.sh`: `--check` is read-only; `--apply` changes only service accounts/groups and owner memberships.
- `scripts/start-owner-broker-systemd.sh`: starts the Broker in the owner's foreground TTY; keep that terminal open for approvals.
- `deploy/systemd/nexbridge-agent.service`, `nexbridge-executor.service`, and `nexbridge-project-store.service`.
- `deploy/systemd/*.env.example`: configuration templates, not ready-to-use secrets.
- `agent/requirements.txt`: `websockets>=14.2,<17` and `cryptography>=44,<47`.
- Executor child scopes request `PrivateUsers=yes`, `NoNewPrivileges=yes`, `ProtectSystem=strict`, `ProtectHome=yes`, private tmp/devices, and workspace/cache-only writable paths. The Executor *service process itself* must remain in the host user namespace and must not inherit `NoNewPrivileges=yes`; it uses the root-owned helper/sudo boundary to create those hardened child scopes.

Not supplied as a complete operator workflow in this repository:

- No end-to-end installer that stages code, validates every config, creates the metadata mirror, prepares per-project source ACLs, installs the root helper/policy/sudoers, and installs/starts all units.
- No tracked Project Store grant/revoke command or automated per-project ACL provisioner.
- No metadata-mirror generation/synchronization command.
- No host-side key generation/rotation utility. Key material must be generated on the Ubuntu host by the operator.
- The Project Store unit intentionally has no `[Install]` section. It is started as an Executor dependency; do not invent an enablement target for it.
- No automated rollback, backup/restore, disk quota, or workspace-retention cleanup command.

The root helper, policy example, sudoers template, and first-install installer are present under `agent/packaging/`. The installer is `agent/packaging/install-executor-sandbox.sh`; it installs the helper and sudoers file but deliberately requires the operator to create and validate `/etc/nexbridge/executor-sandbox.json` first. Follow §15; do not use a guessed `scripts/` installer path.

## 2. Values the operator must supply

Record these locally; do not commit the completed files or values.

| Value | Used by |
|---|---|
| Owner login and UID | Broker, identity bootstrap |
| Agent UID and GID | Agent unit and Agent environment |
| Project Store UID and private primary GID | Project Store unit/config |
| Executor UID and private primary GID | Executor unit/config |
| `nexbridge-approval`, `nexbridge-project-read`, `nexbridge-project-write`, `nexbridge-workspace`, `nexbridge-executor-rpc` GIDs | All service configs and source permissions |
| Exact project IDs (1–32; comma-separated, unique, regex `[A-Za-z0-9._-]{1,64}`) | Agent, Broker, Project Store |
| Source root | `NEXBRIDGE_PROJECT_ROOT`; currently documented as `/srv/nexbridge/projects` |
| Private Project Store storage root | `NEXBRIDGE_PROJECT_STORE_ROOT`; separate from and not nested in source root |
| Relay WSS URL, device ID, Agent token | Agent environment |
| Cloudflare Access service-token client ID and secret | Agent environment |
| One random URL-safe Executor instance ID (32–128 chars) | Broker and Executor; identical value |
| Ed25519 grant private/public key files | Broker and Executor |
| Backup destination, disk capacity/alert thresholds, maintenance window | Operations |

UIDs/GIDs must be read from the target host after identity provisioning; do not copy numeric IDs from another machine. The project allowlist and source root must match across Agent, Broker, and Project Store. The Broker and Executor must share the same instance ID.

## 3. Preflight and identity provisioning

Run these from the intended Ubuntu host using the checked-out candidate. First confirm the checkout SHA:

```bash
git -C /opt/nexbridge rev-parse HEAD
```

It must be the reviewed release SHA. Do not install a moving branch.

Read-only identity check:

```bash
bash scripts/provision-project-store-identities.sh --check --owner <OWNER_LOGIN>
```

Only if that check reports a specific missing/incorrect account or membership, review the script and then run its narrowly scoped apply mode:

```bash
sudo bash scripts/provision-project-store-identities.sh --apply --owner <OWNER_LOGIN>
bash scripts/provision-project-store-identities.sh --check --owner <OWNER_LOGIN>
```

Start a fresh owner login session after group changes. Verify with `id`, `getent passwd`, and `getent group`. Expected membership contract:

- Owner: `nexbridge-approval` and `nexbridge-executor-rpc`.
- Agent: private primary group only; no approval/source/workspace/Executor RPC groups.
- Project Store: approval, project-read, project-write, workspace; not Executor RPC.
- Executor: workspace and Executor RPC; no approval/project-read/project-write.

Enable a persistent user manager for the non-login Executor account because the Executor unit requires `user@%U.service`:

```bash
sudo loginctl enable-linger nexbridge-executor
loginctl show-user nexbridge-executor -p Linger
```

Expected: `Linger=yes`. This is a host change and must be reviewed before running it.

## 4. Code and Python environment

The units expect the application at `/opt/nexbridge/agent` and its virtual environment at `/opt/nexbridge/agent/.venv`. Install a reviewed, immutable checkout there; keep code and the virtual environment readable but not writable by service identities.

Example staging outline (not an installer; adapt the source transport and ownership to the host):

```bash
sudo install -d -o root -g root -m 0755 /opt/nexbridge
# Place the exact reviewed checkout under /opt/nexbridge; do not use a moving branch.
sudo chown -R root:root /opt/nexbridge
sudo chmod -R go-w /opt/nexbridge
sudo python3 -m venv /opt/nexbridge/agent/.venv
sudo /opt/nexbridge/agent/.venv/bin/pip install --requirement /opt/nexbridge/agent/requirements.txt
```

Do not run the recursive ownership commands against source projects or user home directories. The above ownership applies only to the application installation tree.

## 5. Required directories and ownership

The following are the contracts enforced by the existing runtime/templates. Confirm every parent directory and ACL, not just the leaf file.

| Path | Owner/group and mode | Purpose / creation |
|---|---|---|
| `/opt/nexbridge` | root:root, directories 0755; code not service-writable | Immutable application checkout |
| `/etc/nexbridge` | root:nexbridge-approval, 0750 | Protected env and Broker signing key directory; Agent cannot access it |
| `/etc/nexbridge/agent.env` | root:root, 0600 | Agent config; systemd reads it before service start |
| `/etc/nexbridge/broker.env` | root:nexbridge-approval, 0640 | Owner Broker config |
| `/etc/nexbridge/project-store.env` | root:root, 0600 | Project Store config read by system manager |
| `/etc/nexbridge/executor.env` | root:root, 0600 | Executor config read by system manager |
| `/usr/share/nexbridge` | root:root, 0755 | Executor public key |
| `/srv/nexbridge/projects` | owner-managed; group `nexbridge-project-write`; setgid and group write/search required | Real source root; not mounted into Executor |
| `/var/lib/nexbridge-project-store` | Project Store-owned, 0700 | Created by systemd `StateDirectory`; snapshots/workspaces/journals |
| `/var/lib/nexbridge-project-metadata` | root:nexbridge-agent, 0550 | Read-only metadata mirror consumed by Agent |
| `/var/lib/nexbridge-executor` | Executor-owned, 0700 | Replay DB and process state; systemd `StateDirectory` |
| `/var/cache/nexbridge-executor` | Executor-owned, 0700 | Executor cache; systemd `CacheDirectory` |
| `/run/nexbridge-project-store*`, `/run/nexbridge-executor` | Created by unit RuntimeDirectory settings; service adjusts socket-parent group/mode | Runtime sockets and readiness marker |

The Project Store validates that source and storage roots are existing, separate, non-overlapping directories. Its source root must have the dedicated project-write GID plus setgid/group-write/group-search bits. Its private storage root and internal subdirectories must be service-owned mode 0700. The Project Store unit's `StateDirectory=nexbridge-project-store` creates the latter.

### Source ACL and Agent metadata mirror procedures

The exact code-derived access requirements, manual commands, backup/restore procedure, and stop conditions are in §§13–14 below. Follow those sections exactly; this older overview does not authorize broad recursive permission changes.

## 6. Host keys and configuration

Generate the Ed25519 pair on the Ubuntu host only. The runtime expects raw key bytes (private key 32–128 bytes; public key exactly 32 bytes), not PEM. Private key: root:approval mode 0640; parent: root:approval mode 0750. Public key: root:root mode 0644. Use the failure-safe staged creation procedure in §17; do not use older snippets or generate keys in CI.

Create a random shared Executor instance ID on the host, for example `openssl rand -hex 32`; place the same value in Broker and Executor env files. Populate the four env files from the matching `deploy/systemd/*.env.example` templates. Replace every placeholder and validate consistency of UIDs/GIDs, project allowlist, root paths, socket paths, and shared instance ID. Do not paste completed env files or secrets into GitHub.

## 7. Root helper and systemd units

Use the policy creation, ownership/mode/ACL validation, and first-install helper installation procedure in §15. The helper and installer are located in `agent/packaging/`; do not use a guessed `scripts/` path. The Executor service must retain `NoNewPrivs: 0` for the current sudo boundary; the sudoers rule and NNP design are intentionally unchanged. Child command scopes retain `NoNewPrivileges=yes`, `PrivateUsers=yes`, and `ProtectSystem=strict`.

Install and validate the three unit files only after §§13–15 and the key/environment checks pass:

```bash
sudo install -o root -g root -m 0644 deploy/systemd/nexbridge-project-store.service /etc/systemd/system/
sudo install -o root -g root -m 0644 deploy/systemd/nexbridge-executor.service /etc/systemd/system/
sudo install -o root -g root -m 0644 deploy/systemd/nexbridge-agent.service /etc/systemd/system/
sudo systemd-analyze verify \
  /etc/systemd/system/nexbridge-project-store.service \
  /etc/systemd/system/nexbridge-executor.service \
  /etc/systemd/system/nexbridge-agent.service
sudo systemctl daemon-reload
```

Project Store intentionally has no `[Install]` section and is started explicitly as an Executor dependency. Production remains NO-GO until the actual target host has passed the functional checks in §9.

## 8. Activation order

Do not start services until sections 3–7 are complete.

1. Start Project Store and verify both authenticated sockets plus the readiness marker:

   ```bash
   sudo systemctl start nexbridge-project-store.service
   sudo systemctl status nexbridge-project-store.service --no-pager
   sudo test -S /run/nexbridge-project-store/broker.sock
   sudo test -S /run/nexbridge-project-store-executor/executor.sock
   sudo test -f /run/nexbridge-project-store/project-store-ready
   ```

2. Enable lingering and start Executor. Confirm the system service and user manager are active; inspect logs for successful helper validation and scope reconciliation:

   ```bash
   sudo systemctl enable --now nexbridge-executor.service
   sudo systemctl status nexbridge-executor.service --no-pager
   sudo journalctl -u nexbridge-executor.service -b --no-pager
   ```

3. Start Agent:

   ```bash
   sudo systemctl enable --now nexbridge-agent.service
   sudo systemctl status nexbridge-agent.service --no-pager
   sudo journalctl -u nexbridge-agent.service -b --no-pager
   ```

4. Start the Owner Broker from the owner's real foreground terminal and keep it open:

   ```bash
   bash scripts/start-owner-broker-systemd.sh
   ```

Do not start Agent/Executor if Project Store readiness is absent, if any service reports UID/GID or ACL errors, or if sandbox preflight fails. Never add a direct Agent subprocess fallback.

## 9. Functional verification

Use one explicitly allowlisted, backed-up test project. Verify in this order:

1. `systemctl is-active` reports Project Store, Executor, and Agent active; Project Store readiness marker and both sockets exist.
2. Agent dashboard reports the configured device online; relay authentication succeeds.
3. Owner Broker has an interactive TTY and displays the exact approval challenge. Reject one request and confirm no process/workspace mutation occurs.
4. Approve one harmless, known package script. Confirm snapshot identity/digest is bound to the request, execution occurs only in the workspace, and publication status is observable.
5. Verify the resulting source generation and retained previous generation; confirm Executor still cannot read `/srv/nexbridge/projects`.
6. Verify process start/read/stop and that stopping terminates the complete systemd scope/process group.
7. Reboot only in a separately approved maintenance window; confirm Executor's lingering user manager and Project Store dependency recover before Agent is exposed.

A passing `systemctl` status alone is not a functional acceptance result. Record the SHA, host identity IDs, unit versions, test project, logs, and observed publication result without recording secrets.

## 10. Issue #100: workspace retention and disk monitoring

Issue [#100](https://github.com/WildaniDanialNafis/nexbridge/issues/100) tracks a trusted, root-verified systemd scope-empty attestation. Until it is implemented and accepted, Project Store must retain workspaces whose ownership record is `opened`; it cannot safely infer that the Executor and every descendant have exited. Do not manually delete these workspaces or pending markers.

Operational impact:

- Opened workspaces can accumulate under `/var/lib/nexbridge-project-store/workspaces`.
- Snapshots and publication journals/records also consume the Project Store state volume.
- Published prior generations are retained under `/srv/nexbridge/projects/.nexbridge-retained`; no automatic retention/pruning policy is supplied here.
- Disk use can grow over time. There is no automatic quota, alert, or safe garbage collector in this change. Do not solve pressure by deleting workspace directories or journal files.

Read-only monitoring commands:

```bash
df -h /var/lib/nexbridge-project-store /srv/nexbridge/projects
sudo du -xhd1 /var/lib/nexbridge-project-store
sudo du -xhd1 /var/lib/nexbridge-project-store/workspaces /var/lib/nexbridge-project-store/snapshots /var/lib/nexbridge-project-store/staging
sudo du -sh /srv/nexbridge/projects/.nexbridge-retained
find /var/lib/nexbridge-project-store/workspaces -mindepth 1 -maxdepth 1 -type d | wc -l
sudo journalctl -u nexbridge-project-store.service --since "24 hours ago" --no-pager
```

Monitor filesystem free space and growth trend; choose warning/critical thresholds based on actual volume size and expected project/snapshot sizes. When growth threatens capacity, stop accepting new execution through the normal operational control, preserve all state, and investigate. Do not prune until Issue #100's attestation and a separately reviewed retention policy exist.

## 11. First-install uninstall

This is an installation-first deployment, not an application/database downgrade. Use the stop, scope reconciliation, service/helper removal, and ACL restore procedure in §16. Data, keys, environment files, workspace/snapshot/journal/replay state, and source generations are preserved by default. Do not use the obsolete generic rollback steps.

## 12. Activation gate

Installation is blocked until all of these are explicitly verified on the target host:

- Exact reviewed code SHA is installed; identity contract and linger are correct.
- Source root/project ACLs and metadata mirror are correctly prepared for the explicit allowlist.
- Host-only key pair and all four protected env files are valid and correctly permissioned.
- Root helper, policy, sudoers, and non-interactive fixed-helper authorization are present and trusted.
- Executor service has `NoNewPrivs: 0`; its child scopes demonstrably use `PrivateUsers=yes` and `NoNewPrivileges=yes`.
- All three unit files pass `systemd-analyze verify`; Project Store sockets/readiness and service startup work.
- Functional test and rollback backup are complete.
- Disk monitoring is in place and an operator has accepted the Issue #100 retention limitation.

This runbook does not close Issue #100 and does not authorize deployment or production exposure.

## 12.1 Executor service, sudo, and command-path verification

The Executor service has exactly four bounding capabilities and no ambient capabilities:

- `CAP_SETUID`: sudo-rs enters root identity and restores the saved caller identity.
- `CAP_SETGID`: sudo-rs performs its group identity setup/restoration.
- `CAP_SYS_PTRACE`: the fixed helper inspects the Executor's `/proc/<pid>/fd/<n>`, `/proc/<pid>/stat`, and launcher process metadata while `ProtectProc=invisible` is active.
- `CAP_DAC_READ_SEARCH`: required by the observed host permissions. Project Store owns `/var/lib/nexbridge-project-store` and its `workspaces` and `workspace-records` directories as mode `0700`. The root helper must traverse those directories and read the immutable workspace ownership record. The host reproduced read denial with the first three capabilities and successful read/search after adding this capability.

**Capability risks:** `CAP_SYS_PTRACE` is broader than the helper's immediate use: in the service PID namespace it can permit inspection (and, subject to kernel/LSM checks, manipulation) of other processes. The helper uses it only to validate the Executor's `/proc/<pid>/fd/<n>` and process metadata; a compromised helper would have a much wider process-inspection boundary. `CAP_DAC_READ_SEARCH` bypasses discretionary file-read and directory-read/search checks and also authorizes `open_by_handle_at(2)` when a valid mount FD and file handle are available. A compromised helper could therefore read/traverse additional DAC-protected objects on visible mounts. It does not grant file writes, permission changes, or ownership changes; it does not override read-only mounts, `InaccessiblePaths`, systemd mount namespaces, or other LSM policy. These are accepted, narrowly bounded risks of the fixed root helper, not claims that the capabilities are path-scoped by the kernel. The helper must continue to use fixed paths, strict ownership/mode/ACL checks, no-follow opens, bounded records, and the explicit project allowlist. Do not add `CAP_DAC_OVERRIDE`, `CAP_CHOWN`, `CAP_FOWNER`, `CAP_SYS_ADMIN`, or ambient capabilities.

The Executor service deliberately keeps `NoNewPrivileges` unset so the root-owned setuid sudo-rs executable can cross the fixed helper boundary. The command scope, not the Executor service, applies `NoNewPrivileges=yes` and `PrivateUsers=yes`. Agent remains separate: `NoNewPrivileges=yes`, empty capability bounding set, and no sudo/helper path.

### Root-helper operation and permission audit

Reviewed line-by-line against `agent/packaging/nexbridge-executor-sandbox` at this PR head. Capability names below refer to the Executor service bounding set inherited by sudo-rs and the root helper. No operation in this helper requires a DAC-bypass write capability.

| Helper code / operation | Filesystem, `/proc`, or systemd access | Required capability and path contract |
|---|---|---|
| `_read_root_policy` (87–138) | `/etc/nexbridge` metadata/ACL; opens and reads `/etc/nexbridge/executor-sandbox.json` | No added capability: root:root parent directory, not group/world writable; policy root:root `0600`, single link, no extended ACL. Read-only. |
| `_canonical_directory` (140–152) | Resolves and stats configured workspace and records directories | `CAP_DAC_READ_SEARCH` for Project-Store-owned `0700` ancestors/directories. Store root, workspace root, and records root must be canonical real directories, Project-Store UID, mode `0700`, no extended ACL. |
| `_read_workspace_record` (154–193) | `lstat`, ACL xattrs, open/read/fstat immutable JSON under `workspace-records/<workspace-id>.json` | `CAP_DAC_READ_SEARCH` to traverse `/var/lib/nexbridge-project-store` and `workspace-records` mode `0700`; record itself Project-Store-owned regular file, mode `0400`, one link, max 4096 bytes, no extended ACL. No write. |
| `_pin_workspace` (195–268) | NSS account/group lookup; `stat/readlink/open` on `/proc/<Executor PID>/fd/<n>`; stats Project Store roots and workspace; opens pinned FD | `CAP_SYS_PTRACE` for cross-UID Executor proc-FD inspection under `ProtectProc=invisible`; `CAP_DAC_READ_SEARCH` for Project Store `0700` path traversal and metadata reads. Workspace must be Project-Store-owned, `nexbridge-workspace`-group-owned, mode `0770`, no extended ACL. Pinned FD is passed onward; no path write. |
| `_trusted_executable` (270–288) | Resolves/stats/checks execute permission for Python, systemd-run, systemctl, and requested command | No added capability: executable must be root-owned, non-group/world-writable regular file beneath the fixed trusted system directories and executable by root. Paths must remain visible/readable/executable under `ProtectSystem`/`ProtectHome`. |
| `_build_scope` (290–338) | Validates argv/package root; constructs `/proc/<helper-pid>/fd/<n>` bind source; invokes `/usr/bin/systemd-run --system --wait --pipe` with fixed properties | `CAP_SYS_PTRACE` supports the proc-FD inspection boundary. transient service creation is performed by the system manager over the system bus; no `CAP_SYS_ADMIN` or direct cgroup write is required. Package root must be canonical root-owned non-writable directory. `/proc` must expose the helper's own FD; `AF_UNIX` remains allowed. |
| `_registry_directory` / `_registry_path` (340–359) | `lstat` and ACL check on `/var/lib/nexbridge/executor-sandbox-scopes` | No DAC capability: registry must be pre-created root:root `0700`, no extended ACL. Unit must retain the exact `ReadWritePaths=/var/lib/nexbridge/executor-sandbox-scopes` exception beneath `ProtectSystem=strict`. |
| `_process_start_time` / `_launcher_is_pending` (361–399) | Reads `/proc/<pid>/stat`, stats launcher PID and compares start time | `CAP_SYS_PTRACE` for proc metadata not visible under `ProtectProc=invisible`; proc must remain mounted with `ProcSubset=pid`. A vanished PID is treated as finished; unreadable live metadata fails closed. |
| `_register_scope` (402–440) | Creates/writes/fsyncs a root-owned JSON registration and fsyncs registry directory | No DAC capability: helper EUID 0 owns registry; `ReadWritePaths` must make registry writable despite `ProtectSystem=strict`. Directory `0700`; new file `0600`; exclusive/no-follow creation. |
| `_read_scope_registration` / `_read_registered_scope` (443–531) | Reads registration file, validates inode/owner/mode/link count/content | No DAC capability: root-owned registry `0700`, records root-owned `0600`, no symlink, one link, bounded size. |
| `_scope_properties` (533–564) | Runs `systemctl show` to query unit load state and properties over system manager IPC | No Linux capability beyond retained root execution. `systemctl` must be root-owned/executable; system bus AF_UNIX access must remain available. System manager performs privileged unit inspection. |
| `_verify_scope_cgroup` / `_scope_is_empty` (566–597) | Reads `/sys/fs/cgroup/system.slice/.../cgroup.events` and validates cgroup path components | No added capability: root may read the cgroup hierarchy. `ProtectControlGroups=yes` may keep it read-only; helper only reads. Keep `/sys/fs/cgroup` visible. No direct cgroup writes. |
| `_remove_scope_registration` (600–610) | Unlinks registration and fsyncs registry directory | No DAC-bypass write capability: root owns registry; exact registry path must be writable via `ReadWritePaths`. Parent `0700`, file root-owned. |
| `_systemctl_action` (613–628) | Calls `systemctl kill/stop` through system manager | No `CAP_KILL` or `CAP_SYS_ADMIN`: systemd PID 1 performs signal delivery and unit stop. Root helper only requests the operation over system manager IPC. |
| `_scope_populated`, `_verify_registered_scope_properties` (630–660) | Combines systemctl metadata with cgroup read-only checks and NSS group lookup | No added capability; same system-bus and read-only cgroup requirements above. |
| `_stop_registered_scope` / `_stop_scope` (662–758) | Queries scope; checks launcher `/proc`; reads cgroup events; requests TERM/KILL/stop via systemctl; removes registration | `CAP_SYS_PTRACE` only for pending launcher proc metadata. Registry removal requires the explicit writable registry path. Systemd manager performs signals and stop; no `CAP_KILL`, `CAP_SYS_ADMIN`, or DAC write bypass. |
| `_reconcile_scopes` (760–787) | Enumerates registry; reads each JSON registration; may inspect launcher `/proc`, query/stop scopes, remove stale records | No Project Store DAC capability is needed on this branch: it does not open workspace or ownership-record paths. `CAP_SYS_PTRACE` is needed for recorded launcher `/proc/<pid>/stat`; root-owned `0700` registry must be readable and writable through the unit's registry exception. systemd manager handles scope actions. |
| `main` dispatch (790–884) | `--workspace`: pin + ownership record + registry write + systemd-run/exec; `--stop`: pin without ownership-record read + registry/cgroup/systemd stop; `--reconcile`: registry scan + proc/systemd cleanup; `--verify`: creates a marker in Executor-private `/tmp` and runs a disposable scope | `--workspace` requires all listed workspace, record, proc, registry, systemd and package paths. `--stop` still stats Project Store roots and inspects the live Executor FD, so retains `CAP_DAC_READ_SEARCH` and `CAP_SYS_PTRACE`; it skips reading the ownership-record file. `--reconcile` needs registry/proc/systemd only, not Project Store access. `--verify` needs writable Executor-private `/tmp`, plus the child scope's `/workspace` and private `/tmp` writable paths. |

The table distinguishes Linux capabilities from path permissions and system-manager authority. `CAP_DAC_READ_SEARCH` does not repair a missing mount or a systemd read-only/inaccessible path. `ReadWritePaths` is needed for registry writes; `CAP_DAC_READ_SEARCH` is needed for Project Store's `0700` read/search checks. `CAP_SYS_PTRACE` does not grant ordinary filesystem DAC access. The host reproduction directly established the first distinction for `workspace-records`; the remaining path/namespace combination still requires the exact-host functional test.

The helper inherits the Executor service's mount and proc restrictions. Keep `ProtectSystem=strict`, `ProtectHome=yes`, `PrivateTmp=yes`, `PrivateDevices=yes`, `ProtectControlGroups=yes`, `InaccessiblePaths=/srv/nexbridge/projects`, `ProtectProc=invisible`, and `ProcSubset=pid`. The helper does not need source-tree access. Its only persistent write is the scope registry, which must be explicitly writable through `ReadWritePaths`. Do not widen that path to all of `/var/lib`.

### Read-only host inspection

Run on the target host after installation; these commands do not edit service configuration:

```bash
sudo systemd-analyze verify \
  /etc/systemd/system/nexbridge-agent.service \
  /etc/systemd/system/nexbridge-executor.service \
  /etc/systemd/system/nexbridge-project-store.service

sudo systemctl show nexbridge-executor.service \
  -p User -p Group -p SupplementaryGroups \
  -p CapabilityBoundingSet -p AmbientCapabilities -p NoNewPrivileges \
  -p ProtectSystem -p ProtectProc -p ProcSubset \
  -p InaccessiblePaths -p ReadWritePaths

sudo stat -c '%n uid=%u gid=%g mode=%a' \
  /run/nexbridge-executor \
  /var/lib/nexbridge-project-store \
  /var/lib/nexbridge-project-store/workspaces \
  /var/lib/nexbridge-project-store/workspace-records \
  /var/lib/nexbridge/executor-sandbox-scopes
sudo getfacl -cp \
  /run/nexbridge-executor \
  /var/lib/nexbridge-project-store \
  /var/lib/nexbridge-project-store/workspaces \
  /var/lib/nexbridge-project-store/workspace-records \
  /var/lib/nexbridge/executor-sandbox-scopes

sudo journalctl -u nexbridge-executor.service -b --no-pager
```

Expected: Executor runtime directory is service-owned, group `nexbridge-executor-rpc`, mode `0750`; Project Store root/workspaces/workspace-records are Project-Store-owned mode `0700`; scope registry is root-owned mode `0700`; unit reports exactly the four capabilities above, empty ambient capabilities, `ProtectSystem=strict`, `ProtectProc=invisible`, and `ProcSubset=pid`. `RuntimeDirectoryGroup=` must not appear.

### Functional host acceptance (operator-triggered)

Static checks and `systemd-analyze verify` do not prove sudo-rs can execute under the actual service capability bounding set, nor that the helper can write its registry and inspect a live Executor FD. After reviewing this PR and during an approved host test window:

1. Start/restart the installed Executor through the normal service procedure. Confirm startup and the fixed-helper sudo policy preflight succeed in the Executor journal.
2. Through the normal Owner Broker approval flow, run one harmless package script in an already allowlisted project and keep it running briefly.
3. While it is running, inspect the new registration and scope:

```bash
sudo find /var/lib/nexbridge/executor-sandbox-scopes \
  -maxdepth 1 -type f -name '*.json' -printf '%f\n'
PROCESS_ID='<process-id>'
sudo systemctl show "nexbridge-workspace-$PROCESS_ID.service" \
  -p LoadState -p ActiveState -p ControlGroup -p User -p Group -p KillMode
sudo journalctl -u nexbridge-executor.service -b --no-pager
```

4. Stop the approved process through the normal Broker flow. Confirm the scope becomes inactive/not-found and its registration file is removed:

```bash
test ! -e "/var/lib/nexbridge/executor-sandbox-scopes/$PROCESS_ID.json"
sudo systemctl show "nexbridge-workspace-$PROCESS_ID.service" \
  -p LoadState -p ActiveState -p ControlGroup
```

A successful real command start demonstrates sudo-rs crossed the unit's capability boundary, the helper accessed the live Executor `/proc` descriptor, read the Project Store ownership record despite its `0700` directory, and wrote the scope registry. A successful stop demonstrates proc/cgroup verification, system-manager termination, and registry cleanup. `--reconcile` must be reviewed as an operational cleanup action; do not invoke it as a diagnostic because it may stop registered scopes.

### Why CI and previous host acceptance did not catch this

- Unit tests checked the Executor socket's mode/GID when binding an already-created temporary directory; they did not create the systemd `RuntimeDirectory` or validate the installed unit's directive support.
- CI did not run the installed `nexbridge-executor.service` under sudo-rs 0.2.13 with its exact `CapabilityBoundingSet=` or the Project Store's actual `0700` workspace-records directory.
- The trusted host fixture launches disposable workers with test-specific systemd properties. Its fail-closed case explicitly substitutes fixture `sudo`, `systemd-run`, and helper executables; it does not invoke the installed production helper.
- HOST-010 verifies fail-closed propagation when the sandbox probe is rejected, not successful production command execution. The existing host cases cover identities, IPC, descriptors, Landlock, process lifecycle, and restart recovery, but not the complete installed service → sudo-rs → root helper → DAC-protected Project Store record → registry write → `/proc` FD pin → system-manager transient service path.

Consequently, a green CI/host-acceptance ledger is not evidence that this particular installed command path works. The exact-host functional test above remains mandatory.

## 13. Source ACL: code-derived contract and manual grant

Code reviewed: `ProjectStore.__init__`, source traversal, and publication in `agent/nexbridge_agent/project_store.py`, plus `validate_project_root` in `service_runtime.py`.

- The Project Store must belong to the configured `nexbridge-project-write` group.
- Source root must be a real directory, group-owned by `nexbridge-project-write`, setgid, group-writable and group-searchable. Publication creates staging entries and atomically exchanges project directories in this root.
- For each allowlisted project, Project Store needs read/search on directories and read on regular files. It does not need write access inside the existing project tree.
- Snapshot traversal rejects symlinks, mount crossings, and non-regular/non-directory entries. Agent and Executor must not receive source ACLs.

This can be done manually **only if** the existing project ACL/mode state meets the strict preconditions below. No script is added. If the preconditions fail, stop and ask before designing automation.

### 13.1 Back up ACLs first

Run as root. Keep this backup outside the source root and preserve it until installation acceptance:

```bash
sudo -i
umask 077
ACL_BACKUP="/root/nexbridge-acl-backup-$(date -u +%Y%m%dT%H%M%SZ)"
install -d -o root -g root -m 0700 "$ACL_BACKUP"
SOURCE_ROOT=/srv/nexbridge/projects
getfacl -p -- "$SOURCE_ROOT" > "$ACL_BACKUP/source-root.acl"
getfacl -R -p -- "$SOURCE_ROOT/PROJECT_ID" > "$ACL_BACKUP/PROJECT_ID.acl"
chmod 0600 "$ACL_BACKUP"/*.acl
test -s "$ACL_BACKUP/source-root.acl" && test -s "$ACL_BACKUP/PROJECT_ID.acl"
printf 'Record backup directory: %s\n' "$ACL_BACKUP"
```

Repeat the project backup for every exact allowlisted project. Inspect `namei -l`, `findmnt -T`, `stat`, and `getfacl -R -p` for the root and each project. Preconditions:
- The source root is a real directory, outside home directories, on the expected filesystem.
- `nexbridge-project-write` is dedicated and its membership is reviewed; Project Store is a member.
- Every existing project directory already has group `r-x`; every regular file already has group `r--` or better.
- The tree has no pre-existing named-user/named-group ACL entries or default ACLs. If it does, or if the existing group ACL mask/mode is insufficient, **STOP**. Do not guess at mask recalculation or broaden another group's rights.
- No symlink, mount crossing, or special file exists in the traversed tree.

Set the source root group and required mode only after backup and membership review:

```bash
chgrp nexbridge-project-write /srv/nexbridge/projects
chmod 2770 /srv/nexbridge/projects
stat -c '%n uid=%u gid=%g mode=%a' /srv/nexbridge/projects
```

Expected: group `nexbridge-project-write`, mode `2770`. This changes the root directory's group and group/other access; stop if that conflicts with the owner's access model.

For each explicitly granted project, add a named-user ACL for the Project Store UID. `-n` prevents automatic ACL-mask recalculation; the preconditions above are mandatory:

```bash
PROJECT_STORE_UID="$(id -u nexbridge-project-store)"
PROJECT=/srv/nexbridge/projects/PROJECT_ID
find -P "$PROJECT" -type d -exec setfacl -n -m "u:$PROJECT_STORE_UID:r-x" -- {} +
find -P "$PROJECT" -type f -exec setfacl -n -m "u:$PROJECT_STORE_UID:r--" -- {} +
getfacl -R -e -p -- "$PROJECT"
```

No default ACL is installed. When the owner later adds files to an existing project, repeat the backup and grant for that project before its next snapshot. Project Store-created published generations are created by Project Store under the project-write group; inspect their effective permissions after first publication.

Verify as the real service identity:

```bash
sudo -u nexbridge-project-store python3 - /srv/nexbridge/projects/PROJECT_ID <<'PY'
import os, stat, sys
def fail(error): raise error
root = sys.argv[1]
for current, dirs, files in os.walk(root, topdown=True, followlinks=False, onerror=fail):
    if not os.access(current, os.R_OK | os.X_OK):
        raise SystemExit("BLOCKED directory: " + current)
    for name in dirs:
        path = os.path.join(current, name)
        if os.path.islink(path) or not os.access(path, os.R_OK | os.X_OK):
            raise SystemExit("BLOCKED directory: " + path)
    for name in files:
        path = os.path.join(current, name)
        if not stat.S_ISREG(os.lstat(path).st_mode) or not os.access(path, os.R_OK):
            raise SystemExit("BLOCKED file: " + path)
print("PASS: Project Store can traverse directories and read regular files.")
PY
sudo -u nexbridge-project-store test -w /srv/nexbridge/projects
sudo -u nexbridge-project-store test -x /srv/nexbridge/projects
```

Any failure blocks activation. Never add Agent or Executor to source groups. Restore from the matching backup only using §16, and only if the source tree has not changed since backup.

## 14. Agent metadata mirror: exact contract and manual build

Code reviewed: `validate_agent_project_root` and `validate_agent_metadata_mount` in `agent/nexbridge_agent/service_runtime.py`, plus project listing and package-manager detection in `agent/nexbridge_agent/agent.py`.

Runtime requires:
- Mirror root root-owned, group `nexbridge-agent`, mode 0550, no extended ACL.
- Each allowlisted project directory root-owned, Agent group, mode 0510, no extended ACL.
- Each `package.json` regular/non-symlink, root-owned, Agent group, mode 0440, no extended ACL.
- Directory names exactly match the configured project allowlist (1–32 IDs).
- Agent checks `node_modules` presence. Package-manager detection checks `bun.lockb`, `bun.lock`, `pnpm-lock.yaml`, and `yarn.lock`. These are empty presence markers only; no source, lockfile contents, .env, .git, or dependency contents are copied.

No generator or synchronizer exists. Build while Agent is stopped. Repeat for every allowlisted project:

```bash
SOURCE=/srv/nexbridge/projects
MIRROR=/var/lib/nexbridge-project-metadata
AGENT_GID="$(getent group nexbridge-agent | cut -d: -f3)"
PROJECT=PROJECT_ID
test -d "$SOURCE/$PROJECT" && test ! -L "$SOURCE/$PROJECT"
test -f "$SOURCE/$PROJECT/package.json" && test ! -L "$SOURCE/$PROJECT/package.json"
install -d -o root -g "$AGENT_GID" -m 0700 "$MIRROR"
install -d -o root -g "$AGENT_GID" -m 0700 "$MIRROR/$PROJECT"
install -o root -g "$AGENT_GID" -m 0440 "$SOURCE/$PROJECT/package.json" "$MIRROR/$PROJECT/package.json"
for marker in bun.lockb bun.lock pnpm-lock.yaml yarn.lock; do
  if test -e "$SOURCE/$PROJECT/$marker"; then
    test -f "$SOURCE/$PROJECT/$marker" && test ! -L "$SOURCE/$PROJECT/$marker"
    install -o root -g "$AGENT_GID" -m 000 /dev/null "$MIRROR/$PROJECT/$marker"
  fi
done
if test -d "$SOURCE/$PROJECT/node_modules" && test ! -L "$SOURCE/$PROJECT/node_modules"; then
  install -d -o root -g "$AGENT_GID" -m 000 "$MIRROR/$PROJECT/node_modules"
fi
chmod 0510 "$MIRROR/$PROJECT"
chmod 0550 "$MIRROR"
```

Create all project entries before finalizing the mirror root mode. Do not copy source files other than `package.json`. If `package.json` or marker presence changes, rebuild the relevant entry with Agent stopped; there is no automatic sync.

**Git feature limitation:** the metadata mirror intentionally contains no `.git` directory, Git index, refs, objects, or project source files. Consequently, Agent Git Status and Git Manager actions (status, diff, log, branch/remote listing, fetch, pull, push, stage, commit, and checkout) are unavailable for projects represented only by this mirror. The current Agent Git Status path reports that the folder is not a local Git repository; production Git operations must not be redirected to the metadata mirror or silently treated as successful. This is a documented limitation, not a request to add mirror synchronization or Git functionality.

Verify owner/group/mode and no extended ACL:

```bash
stat -c '%n uid=%u gid=%g mode=%a' "$MIRROR" "$MIRROR/PROJECT_ID" "$MIRROR/PROJECT_ID/package.json"
getfacl -cp "$MIRROR" "$MIRROR/PROJECT_ID" "$MIRROR/PROJECT_ID/package.json"
sudo -u nexbridge-agent test -r "$MIRROR/PROJECT_ID/package.json"
sudo -u nexbridge-agent test -x "$MIRROR/PROJECT_ID"
sudo -u nexbridge-agent test ! -r "$MIRROR/PROJECT_ID"
find "$MIRROR" -mindepth 1 -maxdepth 1 -type d -printf '%f\n' | sort
```

Compare the names with the exact allowlist. The final test confirms Agent cannot list a project directory. Any mismatch blocks Agent startup. Keep the mirror on uninstall unless separately authorized for removal.

## 15. Root policy creation and helper installation

The policy example is `agent/packaging/nexbridge-executor-sandbox.json.example`. The helper accepts exactly these keys and no extras: `executor_user`, `executor_group`, `project_store_uid`, `workspace_group`, `workspace_gid`, `projects`, `workspace_root`, `workspace_records_root`, and `inaccessible_paths`.

1. Confirm `/etc/nexbridge` is a real root-owned directory, group `nexbridge-approval`, mode 0750, with no extended ACL. Policy must be root:root mode 0600, regular, single-link, no extended ACL, and at most 16 KiB.
2. Copy the example, edit values for the actual host, and remove all sample IDs/names:
   - `executor_user`: `nexbridge-executor`; `executor_group`: its private primary group.
   - `project_store_uid`: `id -u nexbridge-project-store`.
   - `workspace_group` and `workspace_gid`: actual `nexbridge-workspace` name/GID.
   - `projects`: exact unique allowlist, 1–32 IDs matching `[A-Za-z0-9._-]{1,64}`.
   - `workspace_root`: normally `/var/lib/nexbridge-project-store/workspaces`.
   - `workspace_records_root`: normally `/var/lib/nexbridge-project-store/workspace-records`.
   - `inaccessible_paths`: use the example's protected paths only when each exists as a canonical real directory; helper rejects missing/noncanonical paths.
3. Install, edit, and validate:

```bash
sudo install -o root -g root -m 0600 agent/packaging/nexbridge-executor-sandbox.json.example /etc/nexbridge/executor-sandbox.json
sudoedit /etc/nexbridge/executor-sandbox.json
sudo chown root:root /etc/nexbridge/executor-sandbox.json
sudo chmod 0600 /etc/nexbridge/executor-sandbox.json
sudo python3 -m json.tool /etc/nexbridge/executor-sandbox.json >/dev/null
sudo stat -c '%n uid=%u gid=%g mode=%a' /etc/nexbridge /etc/nexbridge/executor-sandbox.json
sudo getfacl -cp /etc/nexbridge /etc/nexbridge/executor-sandbox.json
```

Expected policy UID 0/mode 600; parent UID 0/mode 750; no extended ACL. Compare every value against host identities, environment files, allowlist, and real workspace paths. The helper validates exact schema, IDs, canonical protected paths, workspace identity, and ownership records at invocation time. Stop on any mismatch.

Install the existing first-install-only helper at its actual path; it refuses to overwrite existing helper or sudoers targets:

```bash
sudo bash agent/packaging/install-executor-sandbox.sh
sudo visudo -cf /etc/sudoers.d/nexbridge-executor-sandbox
sudo stat -c '%n uid=%u gid=%g mode=%a' /usr/local/libexec/nexbridge-executor-sandbox /etc/sudoers.d/nexbridge-executor-sandbox /var/lib/nexbridge/executor-sandbox-scopes
sudo -u nexbridge-executor sudo -n -l /usr/local/libexec/nexbridge-executor-sandbox
```

Expected helper root:root 0755, sudoers root:root 0440, scope registry root:root 0700. Sudoers and Executor NNP are intentionally unchanged. The sudoers rule does not constrain individual arguments; helper validation constrains caller UID, workspace PID/FD, Project Store record, allowlist, executable, and scope registration. A compromised Executor can request allowed scope creation/stop/reconciliation and cause denial of service; it does not thereby receive a general root shell. Child scopes enforce `NoNewPrivileges=yes`, `PrivateUsers=yes`, and `ProtectSystem=strict`.

## 16. First-install uninstall and ACL restoration

This is an installation-first deployment, so rollback means removing the service integration, not downgrading application databases or source generations. Run only in an approved maintenance window.

1. Stop Owner Broker with Ctrl-C in its foreground terminal. Stop and disable Agent/Executor; then stop Project Store:

```bash
sudo systemctl disable --now nexbridge-agent.service nexbridge-executor.service
sudo systemctl stop nexbridge-project-store.service
sudo systemctl is-active nexbridge-agent.service nexbridge-executor.service nexbridge-project-store.service
```

All three should be inactive. Before removing helper authorization, reconcile registered scopes:

```bash
sudo -u nexbridge-executor sudo -n /usr/local/libexec/nexbridge-executor-sandbox --reconcile
systemctl list-units --all 'nexbridge-workspace-*.service' --no-legend
```

Do not continue if any workspace scope remains active or state is ambiguous. Preserve `/var/lib/nexbridge/executor-sandbox-scopes`.

2. Remove only the unit files and fixed helper/sudoers integration:

```bash
sudo rm -f /etc/systemd/system/nexbridge-agent.service
sudo rm -f /etc/systemd/system/nexbridge-executor.service
sudo rm -f /etc/systemd/system/nexbridge-project-store.service
sudo rm -f /etc/sudoers.d/nexbridge-executor-sandbox
sudo rm -f /usr/local/libexec/nexbridge-executor-sandbox
sudo systemctl daemon-reload
sudo visudo -c
```

Keep policy, env files, Ed25519 keys, application checkout, scope registry, Project Store/Executor state, snapshots, workspaces, journals, replay databases, source generations, ACL backups, and metadata mirror. Do not remove service accounts/groups or disable linger automatically; they may be shared. Data and keys are never deleted by this procedure.

3. Restore the source root and every changed project from the exact §13 backups **only if the source tree has not changed since backup**. If publication or owner edits happened after backup, stop and reconcile current generations before restoring.

```bash
sudo setfacl --restore=/root/nexbridge-acl-backup-TIMESTAMP/source-root.acl
sudo setfacl --restore=/root/nexbridge-acl-backup-TIMESTAMP/PROJECT_ID.acl
```

Repeat for every project. `setfacl --restore` restores recorded owner/group/mode and access/default ACL entries. Compare `stat` and `getfacl -R -p` with the backups. Do not blindly restore old ACLs over changed projects.

4. Verify units inactive/not-found, no workspace scopes active, sudoers parses, and source root/project ownership, modes, and ACLs match backups. This is an uninstall procedure, not a tested data-restore procedure.


## 17. Failure-safe host-only Ed25519 key creation

This procedure creates both complete raw key files in temporary files in their respective destination directories, verifies the public key derived from the private key, and publishes them without overwriting existing destinations. Ordinary errors clean up temporary files and any final link created by this invocation. A sudden power loss between the two final links can leave a complete orphan public key (never a partial key); inspect both destinations before retrying. The private key is never printed.

```bash
sudo /opt/nexbridge/agent/.venv/bin/python - <<'PY'
import grp, os, secrets
from pathlib import Path
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

private_path = Path("/etc/nexbridge/grant-ed25519-private.key")
public_path = Path("/usr/share/nexbridge/grant-ed25519-public.key")
approval_gid = grp.getgrnam("nexbridge-approval").gr_gid

for path in (private_path, public_path):
    if path.exists() or path.is_symlink():
        raise SystemExit(f"BLOCKED: destination already exists: {path}")
private_parent = private_path.parent.lstat()
public_parent = public_path.parent.lstat()
if (private_parent.st_uid, private_parent.st_gid, private_parent.st_mode & 0o777) != (0, approval_gid, 0o750):
    raise SystemExit("BLOCKED: /etc/nexbridge must be root:approval mode 0750.")
if public_parent.st_uid != 0 or (public_parent.st_mode & 0o777) != 0o755:
    raise SystemExit("BLOCKED: /usr/share/nexbridge must be root-owned mode 0755.")

key = Ed25519PrivateKey.generate()
private_bytes = key.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
public_bytes = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
if len(private_bytes) != 32 or len(public_bytes) != 32:
    raise SystemExit("BLOCKED: unexpected Ed25519 key length.")
if Ed25519PrivateKey.from_private_bytes(private_bytes).public_key().public_bytes(
    serialization.Encoding.Raw, serialization.PublicFormat.Raw
) != public_bytes:
    raise SystemExit("BLOCKED: key-pair verification failed.")

temporary = []
published = []
def stage(destination, payload, mode, gid):
    temp = destination.with_name(f".{destination.name}.{os.getpid()}.{secrets.token_hex(8)}.tmp")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
    temporary.append(temp)
    try:
        os.fchown(fd, 0, gid)
        os.fchmod(fd, mode)
        remaining = memoryview(payload)
        while remaining:
            count = os.write(fd, remaining)
            if count <= 0:
                raise OSError("short key write")
            remaining = remaining[count:]
        os.fsync(fd)
    finally:
        os.close(fd)
    return temp

try:
    public_temp = stage(public_path, public_bytes, 0o644, 0)
    private_temp = stage(private_path, private_bytes, 0o640, approval_gid)
    for temp, destination in ((public_temp, public_path), (private_temp, private_path)):
        os.link(temp, destination, follow_symlinks=False)
        published.append(destination)
    for directory in {private_path.parent, public_path.parent}:
        fd = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
except BaseException:
    for destination in reversed(published):
        destination.unlink(missing_ok=True)
    raise
finally:
    for temp in temporary:
        temp.unlink(missing_ok=True)

print("PASS: Ed25519 pair created and verified; key material was not displayed.")
PY
```

After creation, verify only metadata and lengths (never display contents): `stat -c '%n %u:%g %a' /etc/nexbridge/grant-ed25519-private.key /usr/share/nexbridge/grant-ed25519-public.key` and `wc -c` should show 32 raw bytes for each. If only one final path exists after an interruption, do not reuse it; quarantine/remove it manually after confirming it is the orphan from this attempt, then rerun.



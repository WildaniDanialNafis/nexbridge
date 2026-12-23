# NexBridge Production Installation and Operations Runbook

Status: **operator procedure; not an installer and not a production GO declaration**.

Target baseline: PR #99 merge commit `27bd2422fea29981628876088cf8efbce1f908c44456e3d52db6a834a4327bf8`.
The owner reports the 151/151 evidence ledger, HOST-001..HOST-010, and a successful host `PrivateUsers=yes` scope test for this baseline. Re-run neither acceptance nor deployment as part of reviewing this document.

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

The expected root helper path is `/usr/local/libexec/nexbridge-executor-sandbox`, with policy at `/etc/nexbridge/executor-sandbox.json` and a sudoers rule under `/etc/sudoers.d/`. The runtime validates these paths, but a complete tracked installer for them is not part of the inspected deployment templates. Treat their host installation as a separate, manually verified prerequisite.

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

### Per-project source access (manual prerequisite)

The identity bootstrap does **not** grant source access. The Project Store is the only service identity that may read/write the allowlisted source projects; Executor must never be added to source groups. The Project Store needs read/search access to each granted project and group write/search access to the source root for atomic publication.

There is no supported grant/revoke or ACL provisioning command in this change. Do not apply recursive `chown`/`chmod` to Downloads or the whole source tree, and do not grant source groups to Executor. Before activation, an operator must review and apply narrowly scoped permissions for each explicit project, verify effective access as `nexbridge-project-store`, and record the exact paths. If this cannot be done safely and reproducibly, stop: this is an installation blocker, not a reason to weaken isolation.

### Agent metadata mirror (manual prerequisite)

The Agent unit bind-mounts `/var/lib/nexbridge-project-metadata` read-only over `/srv/nexbridge/projects`. For every allowlisted project the runtime expects:

- Mirror root: root:`nexbridge-agent`, mode 0550.
- Project directory: root:`nexbridge-agent`, mode 0510 (non-listable).
- `package.json`: root:`nexbridge-agent`, mode 0440.
- Optional lockfile/dependency-presence markers contain no source/dependency contents.

No mirror generator or synchronizer is supplied. Do not copy source files, `.env`, `.git`, or dependency contents into the mirror. A stale or missing mirror causes Agent startup/metadata validation to fail; manual ad-hoc copying is not a durable synchronization workflow.

## 6. Host keys and configuration

Generate the Ed25519 pair on the Ubuntu host only, after the venv dependencies are installed. The runtime expects raw key bytes (private key 32–128 bytes; Ed25519 public key exactly 32 bytes), not PEM. The private key is root-owned, approval-group-owned, mode 0640; its parent is root:approval mode 0750. The public key is root:root mode 0644.

The following host-side Python snippet creates the raw pair without printing either key and refuses to overwrite existing files:

```bash
sudo /opt/nexbridge/agent/.venv/bin/python - <<'PY'
import grp, os
from pathlib import Path
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

approval_gid = grp.getgrnam("nexbridge-approval").gr_gid
private_path = Path("/etc/nexbridge/grant-ed25519-private.key")
public_path = Path("/usr/share/nexbridge/grant-ed25519-public.key")
private = Ed25519PrivateKey.generate()
private_bytes = private.private_bytes(
    serialization.Encoding.Raw,
    serialization.PrivateFormat.Raw,
    serialization.NoEncryption(),
)
public_bytes = private.public_key().public_bytes(
    serialization.Encoding.Raw,
    serialization.PublicFormat.Raw,
)

def create(path, data, mode, gid):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        os.fchown(fd, 0, gid)
        os.fchmod(fd, mode)
        if os.write(fd, data) != len(data):
            raise OSError("short key write")
        os.fsync(fd)
    finally:
        os.close(fd)

create(private_path, private_bytes, 0o640, approval_gid)
create(public_path, public_bytes, 0o644, 0)
PY
```

Before running it, create/verify `/etc/nexbridge` as root:approval 0750 and `/usr/share/nexbridge` as root:root 0755. Back up the private key securely. Never put either key, completed env file, Agent token, or Cloudflare service-token secret in GitHub, CI artifacts, issue comments, or chat.

Create a random shared Executor instance ID on the host, for example `openssl rand -hex 32`; place the same value in Broker and Executor env files. Do not reuse an instance ID after replacing the key pair or resetting replay state without an explicit rotation/recovery plan.

Populate the four env files from the matching `deploy/systemd/*.env.example` templates. Replace every placeholder. Important fields:

- Agent: production execution mode, relay WSS URL, device ID, Agent token, Cloudflare Access required flag/client ID/client secret, Agent/Broker/Executor UIDs, approval GID, source root, abstract Broker socket, exact project allowlist.
- Broker: Agent/Broker/Executor/Project Store UIDs, approval/workspace/Executor RPC GIDs, Project Store socket GID, source root and exact allowlist, shared instance ID, private key path, abstract Agent-facing socket, Executor socket, Project Store Broker socket.
- Project Store: all four service UIDs, approval socket GID, workspace GID, project-write GID, exact allowlist, source root, private storage root, both distinct socket paths, readiness-marker path.
- Executor: Agent/Broker/Executor/Project Store UIDs, workspace and Executor RPC GIDs, shared instance ID, Project Store Broker and Executor socket paths, public key path, Executor socket, replay DB, cache root, and process-history DB.

Use the existing example files as the authoritative variable names. Keep values identical where the same setting appears in multiple files. Do not paste completed files into GitHub.

## 7. Root helper and systemd units

Before installing the units, verify the root helper is already installed from a separately reviewed host procedure:

- `/usr/local/libexec/nexbridge-executor-sandbox`: root-owned executable, not group/other writable.
- `/etc/nexbridge/executor-sandbox.json`: root-owned, mode 0600, valid policy.
- `/etc/sudoers.d/nexbridge-executor-sandbox`: exact fixed-helper authorization; validate with `visudo -cf`.
- Executor's `sudo -n -l /usr/local/libexec/nexbridge-executor-sandbox` must succeed without interactive authentication.

The runtime checks the helper, systemd-run, sudo trust chain, host user namespace, and that the Executor service has `NoNewPrivs: 0`. Child command scopes then set `NoNewPrivileges=yes` and `PrivateUsers=yes`. Do not set `NoNewPrivileges=yes` on the Executor service unit itself.

When inspecting a process from inside a `PrivateUsers=yes` scope, host supplementary GIDs that are not mapped into that user namespace may be rendered as the overflow group (`nogroup`). That namespace-local display alone does not prove the host account lost its memberships. Verify the Executor's actual supplementary groups from the host (`id -nG nexbridge-executor`) and inspect the scope's UID/GID maps separately; do not add broader host group memberships merely to change the in-scope name.

Install the three reviewed unit files under `/etc/systemd/system/` and validate them:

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

The Project Store unit intentionally has no `[Install]` section. Start it explicitly; Executor has `Requires=nexbridge-project-store.service` and the readiness-marker condition. Enable Executor and Agent for boot only after all manual prerequisites and checks pass.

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

## 11. Rollback

Rollback is a controlled maintenance action, not an automated script:

1. Stop Agent and Executor; stop Project Store after Executor is fully stopped. Stop the Broker from its foreground terminal (Ctrl-C) or its owner user service.
2. Preserve `/var/lib/nexbridge-project-store`, `/var/lib/nexbridge-executor`, `/var/cache/nexbridge-executor`, `/srv/nexbridge/projects`, the private key, env files, and the exact unit files. Take a protected backup before changing code.
3. Restore the previously reviewed application checkout and matching unit files. Do not overwrite current state databases with older copies unless a separately reviewed recovery plan explicitly permits it; in particular, do not roll back the Executor replay database and thereby re-enable consumed grants.
4. Run `systemd-analyze verify`, `systemctl daemon-reload`, then start Project Store → Executor → Agent in that order. Start Broker in the owner TTY.
5. Verify source-generation integrity, Project Store journal state, replay DB presence, readiness marker, service logs, and dashboard connectivity before reopening execution.

No automated backup/restore, schema downgrade, workspace cleanup, or one-command rollback is included. If rollback requires guessing a journal state or deleting a workspace, stop and preserve the evidence.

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

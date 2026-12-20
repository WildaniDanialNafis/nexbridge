# Linux service identity bootstrap

This bootstrap prepares the OS identities used by the isolated runtime templates in `deploy/systemd/`.

## Identity model

| Identity | Role | Required groups |
|---|---|---|
| Existing owner login | Interactive Broker; owns project data and approves commands through the controlling TTY | `nexbridge-approval` |
| `nexbridge-agent` | Relay-facing Agent; sees only the root-owned metadata mirror | Private primary group only |
| `nexbridge-executor` | Executor service and its dedicated systemd user manager | `nexbridge-workspace`; must not belong to `nexbridge-approval`, `nexbridge-project-read`, or `nexbridge-project-write` |
| `nexbridge-approval` | Protects the grant key and Executor service socket | Owner login; used as the Executor system service's primary group |
| `nexbridge-project-read` / `nexbridge-project-write` | Source-project access groups; Executor must not join either | Project Store source-read identity uses read only |\n| `nexbridge-workspace` | Dedicated access to copied workspaces only | Project Store and Executor |

The owner login is the Broker identity; the script does not create a separate Broker user. The Agent must not receive real project ACL-group membership or approval-key access. The Executor account must not belong to the approval group or either source-project group. The Executor system service receives the approval group only as its primary service group for the existing grant protocol, and `nexbridge-workspace` as a supplementary group for copied workspace I/O. The Project Store service receives `nexbridge-project-read` and `nexbridge-workspace` as supplementary groups; only its trusted process can traverse the private workspace parent and open an approved workspace FD.

## Review and check

From the repository checkout:

```bash
sed -n '1,280p' scripts/provision-linux-identities.sh
bash scripts/provision-linux-identities.sh --check --owner nafis
```

Replace `nafis` with the actual interactive Ubuntu login that will own the Broker and approve commands. `--check` is read-only. It verifies the exact service users/groups, group memberships, Executor linger state, and directory metadata.

## Apply

After reviewing the script and confirming the owner account:

```bash
sudo bash scripts/provision-linux-identities.sh --apply --owner nafis
bash scripts/provision-linux-identities.sh --check --owner nafis
```

The `--apply` mode may:

- Create the system groups `nexbridge-approval`, `nexbridge-project-read`, `nexbridge-project-write`, and `nexbridge-workspace`.
- Create non-login system users `nexbridge-agent` and `nexbridge-executor`, each with `/nonexistent` home and `/usr/sbin/nologin`.
- Add the owner login to `nexbridge-approval`.
- Add Executor only to `nexbridge-workspace`; reject membership in `nexbridge-approval`, `nexbridge-project-read`, and `nexbridge-project-write`.
- Enable systemd user-manager linger for `nexbridge-executor`, which is required by the Executor service template.
- Create or normalize only `/etc/nexbridge`, `/srv/nexbridge`, `/srv/nexbridge/projects`, and `/var/lib/nexbridge-project-metadata` with the ownership/modes expected by the runtime design.
- Print the numeric UIDs/GIDs needed by the environment files.

The script rejects unexpected account shells, home directories, primary groups, extra service-account groups, and symlinked target paths. It does not recursively change ownership or permissions.

**Important:** adding the owner to `nexbridge-approval` requires a fresh login session before the owner Broker can use that group. Enabling Executor linger starts/keeps the Executor user's systemd manager available; it does not install or start NexBridge's own service unit.

## Explicitly not performed

This bootstrap does **not**:

- Copy or move project source from `~/Downloads` or any other owner directory.
- Apply real-project ACLs or create the metadata mirror's per-project entries.
- Generate the grant key or create `agent.env`, `broker.env`, or `executor.env`.
- Install, enable, start, stop, or restart NexBridge systemd units.
- Change Cloudflare, GitHub, network, firewall, or SSH configuration.

Project source remains on the Ubuntu computer under the explicit local project root `/srv/nexbridge/projects`; populating it and granting each project is a separate reviewed operation. The Agent sees only the metadata mirror mounted by its systemd unit. Never grant the Agent access to the real project groups or recursively expose all of `~/Downloads`.

## Validation boundary

A successful identity preflight does not prove project ACLs, metadata mirror correctness, Broker/Executor IPC, systemd sandboxing, snapshot ownership, or multi-UID behavior. It is only the OS account/group bootstrap. Keep production NO-GO until the remaining host setup and adversarial Ubuntu tests have passed.

# Linux service identity bootstrap

This bootstrap prepares the OS identities used by the isolated runtime templates in `deploy/systemd/`.

## Identity model

| Identity | Role | Required groups |
|---|---|---|
| Existing owner login | Interactive Broker; owns project data and approves commands through the controlling TTY | `nexbridge-approval` |
| `nexbridge-agent` | Relay-facing Agent; sees only the root-owned metadata mirror | Private primary group only |
| `nexbridge-executor` | Executor service and its dedicated systemd user manager | `nexbridge-workspace`; must not belong to `nexbridge-approval`, `nexbridge-project-read`, or `nexbridge-project-write` |
| `nexbridge-approval` | Protects the grant key and Executor service socket | Owner login; used as the Executor system service's primary group |
| `nexbridge-project-read` / `nexbridge-project-write` | Source-project access groups; Executor must not join either | Project Store source-read identity uses read only | 
| `nexbridge-workspace` | Dedicated access to copied workspaces only | Project Store and Executor |

The owner login is the Broker identity; the script does not create a separate Broker user. The Agent must not receive real project ACL-group membership or approval-key access. The Executor account must not belong to the approval group or either source-project group. The Executor system service receives the approval group only as its primary service group for the existing grant protocol, and `nexbridge-workspace` as a supplementary group for copied workspace I/O. The Project Store service receives `nexbridge-project-read` and `nexbridge-workspace` as supplementary groups; only its trusted process can traverse the private workspace parent and open an approved workspace FD.

## Review and check

From the repository checkout:

```bash
sed -n '1,280p' scripts/provision-linux-identities.sh
bash scripts/provision-linux-identities.sh --check --owner nafis
```

Replace `nafis` with the actual interactive Ubuntu login that will own the Broker and approve commands. `--check` is read-only. It verifies the exact service users/groups, group memberships, Executor linger state, and directory metadata.

## Apply

The existing `--apply` mode is intentionally disabled because its previous account model granted Executor direct source-project access. Do not run it with sudo. The script currently supports read-only `--check` only. A replacement provisioning change must be separately reviewed and approved before any host account/group membership is modified.

The required workspace group is `nexbridge-workspace`. Before production activation, the Project Store service identity must be a member of `nexbridge-project-read` and `nexbridge-workspace`; the Executor identity must be a member of `nexbridge-workspace` only (apart from its private primary group). The Executor must not belong to either source-project group or the approval group.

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

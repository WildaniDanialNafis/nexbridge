# Linux service identity bootstrap

This bootstrap prepares the three non-login Linux identities used by the isolated runtime:

| Identity | Purpose | Group membership |
|---|---|---|
| `nexbridge-agent` | Relay-facing Agent | Private primary group only; **never** `nexbridge-shared` |
| `nexbridge-broker` | Owner approval Broker | Private primary group + `nexbridge-shared` |
| `nexbridge-executor` | Command Executor | Private primary group + `nexbridge-shared` |
| `nexbridge-shared` | Broker/Executor access to protected runtime configuration and IPC | Broker and Executor only |

The script chooses unused system UIDs/GIDs through the host account database. It does not hard-code numeric IDs, reuse the interactive owner UID, or add the Agent to the Broker/Executor credential group.

## Review before applying

From the NexBridge checkout, inspect:

```bash
sed -n '1,260p' scripts/provision-linux-identities.sh
bash scripts/provision-linux-identities.sh --check
```

The default is `--check`. It is read-only and reports whether the expected identities and directories already exist.

## Apply the identity bootstrap

Only after reviewing the script, run:

```bash
sudo bash scripts/provision-linux-identities.sh --apply
bash scripts/provision-linux-identities.sh --check
```

The `--apply` operation is deliberately narrow and idempotent. It may:

- Create the `nexbridge-shared` system group.
- Create the three system users with `/nonexistent` homes and `/usr/sbin/nologin` shells.
- Add only Broker and Executor to `nexbridge-shared`.
- Create or normalize these exact directories: `/etc/nexbridge`, `/var/lib/nexbridge`, `/var/lib/nexbridge/projects`, and `/var/lib/nexbridge/cache`.
- Print the resulting numeric UIDs and shared GID for later configuration.

It rejects existing accounts with unexpected shells, homes, primary groups, or supplementary groups. It rejects symlinked directory paths and refuses to take ownership of existing non-root directories.

## Explicitly not performed

This script does **not**:

- Copy, move, chown, or modify any directory under the owner's home or `~/Downloads`.
- Create project ACLs or grant the Executor access to any project.
- Generate or rotate Ed25519 keys.
- Create `runtime.env` or `agent.env`, or write any token/secret.
- Install, enable, start, stop, or restart systemd units.
- Change Cloudflare, GitHub, network, firewall, or SSH configuration.

The project directory remains local on the Ubuntu computer. A separate, reviewed project-import/grant step must explicitly select projects and apply least-privilege permissions before any service can use them. Do not recursively grant access to all of `~/Downloads`.

## Validation boundary

The script only bootstraps identities and empty runtime directories. A successful `--check` is not proof that project ACLs, Broker/Executor IPC, Landlock, systemd sandboxing, snapshot ownership, or multi-UID behavior work on the host. Keep production NO-GO until those controls have dedicated tests and real Ubuntu adversarial validation.

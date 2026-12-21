# Linux service identity bootstrap

This bootstrap prepares only the OS accounts and supplementary groups required by the immutable Project Store runtime. It does not install or activate production services.

## Identity contract

| Identity | Required membership | Must not belong to |
|---|---|---|
| Owner login / Broker | `nexbridge-approval`, `nexbridge-executor-rpc` | — |
| `nexbridge-agent` | Private primary group only | approval, project-read, project-write, workspace, Executor RPC |
| `nexbridge-project-store` | approval, project-read, project-write, workspace | Executor RPC |
| `nexbridge-executor` | Private primary group, workspace, Executor RPC | approval, project-read, project-write |

The Project Store is the only service identity allowed into the source-project read/write groups. It reads granted source projects to create immutable snapshots and publishes validated workspaces. The Executor receives only its assigned workspace and Broker RPC access; it must never retain source-project group membership. The Agent receives neither source access nor workspace/Executor access.

## Read-only check

From the repository checkout:

```bash
bash scripts/provision-project-store-identities.sh --check --owner nafis
```

Replace `nafis` with the interactive Ubuntu login that runs the owner Broker. Check mode does not modify the host and can run without root. It fails if any required account, group, or membership is missing or unsafe.

## Apply the identity correction

The prior `scripts/provision-linux-identities.sh --apply` is permanently disabled because its old model gave Executor direct access to source projects. Do not use it.

The replacement is deliberately narrow:

```bash
sudo bash scripts/provision-project-store-identities.sh --apply --owner nafis
```

It creates the missing `nexbridge-project-store`, `nexbridge-workspace`, and `nexbridge-executor-rpc` identities if absent; adds the required supplementary memberships; and removes Agent/Executor from forbidden groups. It does **not** change any project directory, project ACL, source file, key, environment file, systemd unit, service state, firewall, network, SSH, or Cloudflare configuration. It does not grant the Project Store access to any real project path. The script is idempotent and verifies the final NSS membership contract.

Because this modifies OS accounts and group memberships, run it only on the intended NexBridge Ubuntu host. Existing service processes must be restarted separately to adopt the new supplementary groups; this script intentionally does not restart them.

## Explicitly not performed

This bootstrap does **not**:

- Copy or move project source from `~/Downloads` or another owner directory.
- Create or change `/srv/nexbridge/projects`, project ACLs, or the metadata mirror.
- Generate grant keys or environment files.
- Install, enable, start, stop, or restart NexBridge services.
- Change network, firewall, SSH, or Cloudflare configuration.

The Project Store runtime still requires an explicit project allowlist, a dedicated source root with the configured project-write group, a separate private storage root, service socket directories, and reviewed systemd service configuration. None of those production resources are created by the identity bootstrap.

## Validation boundary

A successful identity check proves only account/group configuration. It does not prove source-path permissions, snapshot publication, SCM_RIGHTS descriptor transfer, Landlock enforcement, process cleanup, systemd restart recovery, or fail-closed behavior. Production remains NO-GO until every HOST acceptance case has actual target-host evidence tied to the exact candidate commit.

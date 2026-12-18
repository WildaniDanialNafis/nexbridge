# Ubuntu Isolated Services — Runtime Templates

Status: **review-only templates**. These files do not provision users/groups, grant projects, change ACLs, install units, start services, or make NexBridge production-ready. Do not install or activate them while the release gate is NO-GO.

## Intended identities

| Identity | Purpose | Must be in approval group? | Project access |
|---|---|---:|---|
| Owner login | Interactive Broker and human approval | Yes | Full owner access to explicitly granted projects |
| nexbridge-agent | Relay-facing Agent | No | Read-only metadata: project directory traversal and package.json only |
| nexbridge-executor | Executor service and user manager | No account-level membership | Read/write only to explicitly granted project roots and its cache |

The Executor system service uses primary group nexbridge-approval so the service process can read the grant key and create a group-accessible socket. The Executor login account must not be added to nexbridge-approval: its systemd user manager launches project commands, and those commands must not inherit approval-key group access. The Executor account must be in nexbridge-project-read and nexbridge-project-write so its user manager can access explicitly granted projects. The systemd service unit itself uses Group=nexbridge-approval.

The Agent must never be a member of nexbridge-approval or nexbridge-project-write. The owner login must be in nexbridge-approval so the interactive Broker can read the key and connect to the Executor socket. Group membership changes require a fresh login session.

## Paths and permissions

- Project root: /srv/nexbridge/projects, outside all home directories.
- Agent: read-only view of the project root. Give it directory traversal and read access to package.json only; it does not need source, .env, .git, or node_modules contents to build the dashboard project metadata.
- Executor: read/write ACLs only on each explicitly granted project and /var/cache/nexbridge-executor.
- Owner Broker: runs under the owner login and reads the project manifest to show the exact script body.
- Grant key: /etc/nexbridge/grant.key, root-owned, group nexbridge-approval, mode 0640. Parent directory must be root-owned and not group/world writable.
- Executor replay database: /var/lib/nexbridge-executor/grant-replay.sqlite3, Executor-owned mode 0600 inside a mode-0700 state directory. The Executor keeps consumed grant nonces across service restarts.
- Executor socket: /run/nexbridge-executor/executor.sock, mode 0660, group nexbridge-approval, in a 0750 RuntimeDirectory.
- Agent-facing Broker socket: Linux abstract socket @nexbridge-agent-broker; every connection is authenticated with SO_PEERCRED and the exact Agent UID.

The service templates assume NexBridge code and its virtual environment are installed read-only under /opt/nexbridge. They do not include an installer or root helper.

## Per-project grant model

The Agent only needs to list the granted project names, stat project directories/lockfiles, and read package.json. It does not need read access to the rest of the project. A project grant should therefore expose only:
- Agent: execute/traverse on the project directory and read on package.json; no read permission on source files, .env files, Git metadata, or dependency contents.
- Executor: read/write/execute as needed within that one project.
- Owner: existing owner access.

Use a dedicated bind-mounted grant directory under /srv/nexbridge/projects and apply ACLs only to the one project the owner explicitly grants. Never recursively change ownership or permissions of the user's entire Downloads directory. This repository does not yet include a grant/revoke command or automated ACL provisioning. Review each ACL and mount manually before testing.

Project names in NEXBRIDGE_PROJECTS must be unique, comma-separated, and match [A-Za-z0-9._-]{1,64}. The exact same project set and project root must be configured in Agent, Broker, and Executor.

## Approval key and instance identifier

The Broker and Executor must use the same random 32–128-byte key and the same random URL-safe executor instance identifier. The key must never be placed in an Agent environment file or exposed to command processes. The Executor service reads the key from /etc/nexbridge/grant.key and stores consumed nonces in its private replay database. Command sandboxes explicitly hide /etc/nexbridge, /var/lib/nexbridge-executor, and /run/nexbridge-executor.

The Agent receives only the Broker socket name and Broker UID. It never receives the Executor socket path, key path, instance identifier, or signed grants.

## Runtime model

- Executor is a system service running under nexbridge-executor with a dedicated systemd user manager. The unit requires user@UID.service so systemd-run --user scopes are available.
- Every one-shot and managed project command is launched through a transient Executor-owned systemd scope. The scope uses PrivateUsers, NoNewPrivileges, ProtectSystem=strict, ProtectHome, PrivateTmp/Devices, kernel hardening, and ReadWritePaths limited to the selected project and its per-project cache. It makes the key, replay database, service config, and Executor socket inaccessible.
- The Executor performs a startup sandbox preflight. If systemd-run, the user manager, private user namespaces, or protected-path isolation do not work, it must refuse to start.
- The owner Broker is deliberately not a background systemd service. Start it from the owner's interactive terminal with the broker environment loaded. It refuses to start without stdin/stdout TTYs and /dev/tty.
- The Agent runs as nexbridge-agent, has ProtectHome, cannot write to the project root, and cannot access the Executor socket or approval-key directory.

## Required configuration

See the adjacent *.env.example files and systemd unit templates. The Agent environment contains its relay token and its Agent/Broker/Executor UIDs. Broker and Executor environments share the key path, executor instance identifier, project root, project list, and socket paths. Keep all environment files root-owned and mode 0640 with narrowly scoped groups; the Agent environment file may be root:root mode 0600 because systemd reads it before the Agent process starts.

The owner Broker command is:

```bash
set -a
. /etc/nexbridge/broker.env
set +a
/opt/nexbridge/agent/.venv/bin/python -u -m nexbridge_agent.service broker
```

This command is documented for a future controlled host test; do not run it until the project grants, ACLs, service accounts, and independent test plan are ready.

## What remains unproven

The templates and entrypoints are repository code, not host evidence. No real Linux accounts, groups, ACLs, mounts, units, keys, or service processes have been created by this change. Immutable project snapshots and source-tree TOCTOU closure are still missing. The Executor command scope is not a container/VM and retains network access. Adversarial multi-UID Ubuntu tests, failure injection, credential rotation, tamper-evident audit, independent security review, and rollback evidence remain mandatory.

**Production remains NO-GO. Do not install, enable, start, deploy, or expose remote execution based only on these templates or passing CI.**

# Broker and Executor Runtime Entry Points — Design

Date: 2026-12-18
Status: proposed; production remains NO-GO

## Goal

Turn the existing Broker and Executor protocol classes into explicit, fail-closed Linux runtime processes without silently enabling production execution or changing a host.

This milestone adds:
- Strict configuration parsing and protected credential-file loading.
- A standalone Executor entry point suitable for a hardened systemd system service.
- A foreground Broker entry point that requires a controlling TTY for owner approval. The Broker runs as its own non-login service UID but remains attached to the owner's terminal; a headless systemd Broker is intentionally not provided because it cannot safely satisfy the existing interactive owner-approval contract.
- Systemd unit templates for the non-interactive Executor and relay-facing Agent.
- Explicit Agent project-root configuration so the Agent can discover only a separately provisioned, read-only project tree.

## Trust boundaries

- Agent, Broker, and Executor must have three distinct, non-root UIDs.
- Agent must not belong to the Broker/Executor credential group.
- Broker and Executor share only the root-owned, group-readable HMAC key. The key must be a regular file, one hard link, root-owned, exact mode 0640, and owned by the explicitly configured shared group. It is opened with O_NOFOLLOW and checked again with fstat.
- Broker accepts Agent connections only from the configured Agent UID.
- Executor accepts RPC only from the configured Broker UID.
- Executor generates a fresh 256-bit instance ID at every process start and atomically publishes it in `/run/nexbridge/executor.instance`, owned by Executor and readable only by the shared Broker/Executor group. Broker reads this live ID before starting; restarting Executor invalidates old grants and requires Broker restart before further approvals.
- Project roots must be real, non-symlink directories. Each granted project must be an immediate child with a regular non-symlink package.json. Agent and Broker require project traversal plus package-manifest read access; Executor requires read/write access.
- The current Executor unit grants its one service UID write access to the entire configured project root. This is not per-project isolation: an approved script in one project can access other granted projects. Mutually untrusted projects must not share this Executor identity until a per-project worker/sandbox boundary exists.
- The Executor derives a fresh filesystem Unix socket path under `/run/nexbridge` from its per-start 256-bit instance ID. The socket is mode 0660 and owned by the shared Broker/Executor group; its parent directory is mode 0750. Every connection is also authenticated with SO_PEERCRED and accepted only from the exact Broker UID. The random name prevents predictable pre-binding; directory/socket DAC prevents unprivileged local users from connecting. The shared group also protects the root-owned HMAC key and Executor-owned instance-ID file.
- The Agent-to-Broker socket remains an abstract Unix socket with peer UID authentication.

## Runtime behavior

- Executor starts only when its UID, Broker UID, shared group, project root, allowlist, socket path, key file, and instance ID are explicit and valid. It refuses root, UID overlap, empty project grants, unsafe key files, writable project roots, or project files it cannot safely validate.
- Broker starts only when its UID, Agent UID, Executor UID, shared group, project root, allowlist, socket names, key file, and instance ID are explicit and valid. It refuses root, UID overlap, missing controlling TTY, writable project grants, and unsafe key files.
- Agent production startup can use NEXBRIDGE_PROJECT_ROOT instead of the service account's home Downloads folder. It must verify that the root and granted projects are readable but not writable by the Agent. Development mode retains ~/Downloads behavior.
- The Broker is intentionally run in a foreground owner terminal under the dedicated Broker UID (for example, sudo -u nexbridge-broker ...). This preserves the out-of-band TTY challenge; it is not a detached systemd service.
- Systemd unit templates are examples for review/install only. This code does not install users, groups, ACLs, keys, files, or units.

## Non-goals

- Creating system users/groups, copying the application into /opt, ACL provisioning, secret generation/rotation, or installing/enabling systemd units.
- Immutable snapshots, closing TOCTOU, Git remote binding, tamper-evident audit, and independent security review.
- Claiming production readiness or enabling production execution.

## Failure behavior

Any missing, malformed, unsafe, inconsistent, or inaccessible setting causes startup failure before binding a socket or accepting requests. No default UID, path, key, project grant, or execution-mode fallback is permitted.

## Acceptance criteria

1. Unit tests cover strict env parsing, UID separation, root rejection, key file symlink/mode/owner/group/type/link-count/size checks, project root and grant permissions, and TTY requirements.
2. Executor and Broker entry points construct the existing protocol classes with one shared configuration and never print or log the grant key.
3. Systemd templates use dedicated UIDs, no privilege escalation, strict filesystem protections, and explicit read/write paths.
4. Agent project-root configuration preserves development behavior and enforces read-only production access.
5. Full GitHub Actions QA passes on the latest PR head.
6. Documentation explicitly lists what is not installed or proven on a real Ubuntu host. Production remains NO-GO.

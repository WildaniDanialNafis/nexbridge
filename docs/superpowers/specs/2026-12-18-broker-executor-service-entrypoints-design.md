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
- Agent must not belong to the Broker/Executor runtime-config group.
- Runtime configuration is root-owned, shared-group-readable mode 0640, strict-parsed without shell evaluation, and opened with O_NOFOLLOW/fstat. It contains no signing secret.
- Broker alone can read the Ed25519 private key: the file is owned by the dedicated Broker UID, mode 0400, one hard link, and protected by root-owned non-writable parent directories. Executor and its child processes can read only the root-owned public key, mode 0644.
- Broker signs short-lived request-bound grants with Ed25519. Executor verifies them with the public key; no symmetric signing secret is available to the Executor UID or package-script children.
- Broker accepts Agent connections only from the configured Agent UID.
- Executor accepts RPC and the instance-ID handshake only from the configured Broker UID.
- Executor generates a fresh 256-bit instance ID in memory at every process start. Broker retrieves it over an authenticated Executor-UID handshake; restarting Executor invalidates old grants and requires Broker restart before further approvals. No instance-ID file or writable IPC directory is shared with child processes.
- Project roots must be real, non-symlink directories. Each granted project must be an immediate child with a regular non-symlink package.json. Agent and Broker require project traversal plus package-manifest read access; Executor requires read/write access.
- The current Executor unit grants its one service UID write access to the entire configured project root. This is not per-project isolation: an approved script in one project can access other granted projects. Mutually untrusted projects must not share this Executor identity until a per-project worker/sandbox boundary exists.
- Executor IPC uses a protected filesystem socket at `/run/nexbridge/executor.sock`, created inside a systemd-managed 0750 runtime directory owned by the Executor UID and shared Broker/Executor GID. The socket is 0660 and every connection checks the exact Broker UID with SO_PEERCRED. Broker validates directory/socket owner, group, type, mode, and link count before the startup handshake. Broker-to-Agent IPC still uses a fixed abstract socket and remains vulnerable to pre-bind denial of service until it is moved to a protected filesystem socket.

## Runtime behavior

- Executor starts only when its UID, Broker UID, shared config group, project root, allowlist, protected `/run/nexbridge/executor.sock` runtime path, public key file, and systemd cgroup are explicit and valid. It refuses root, UID overlap, empty project grants, unsafe public-key files, writable project roots, or project files it cannot safely validate.
- Broker starts only when its UID, Agent UID, Executor UID, shared config group, project root, allowlist, socket names, private key file, authenticated Executor handshake, and controlling TTY are valid. It refuses root, UID overlap, missing TTY, writable project grants, and unsafe private-key files.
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

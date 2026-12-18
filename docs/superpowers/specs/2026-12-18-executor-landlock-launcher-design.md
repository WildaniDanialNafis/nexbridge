# Executor Landlock Launcher Integration — Design

Date: 2026-12-18
Status: Implemented in draft PR #28; host validation pending

## Problem

The repository has a Landlock policy function, but production package-process and one-shot Executor paths must invoke it before executing user-controlled commands. A policy library that is not on every production execution path is not an execution boundary.

## Goals

1. Start every production user-controlled command through a fresh, single-threaded launcher with `close_fds=True`.
2. Apply Landlock and `PR_SET_NO_NEW_PRIVS` before executing the approved argv.
3. Apply a seccomp filter that prevents `setpgid` and `setsid` so descendants remain in the process group supervised by the Executor.
4. Keep package-process execution separate from the source project: race-scan and publish a content-addressed snapshot, verify the approved package manifest bytes, copy to a per-process writable workspace, and execute from that workspace.
5. Run one-shot Bash/terminal/Git commands with the selected project as the writable Landlock workspace, while denying access to sibling projects and other non-allowlisted paths.
6. Preserve bounded process output, timeout handling, process-group termination, and cleanup.
7. Fail closed if the launcher, ABI, architecture, paths, filesystem rights, or seccomp policy cannot be installed.

## Trust and path model

- Package-process snapshot: read/execute-only Landlock path.
- Package-process workspace: per-process writable copy; package-manager cache and temporary files stay inside it.
- One-shot snapshot sentinel: private empty directory used to establish a separate read-only path rule.
- One-shot workspace: the exact selected project directory. Executor write/traverse access is required; project ownership may differ when ACLs grant the service UID access.
- Runtime directories: explicit read/execute-only roots for the system interpreter, package manager/command executable, libraries, and runtime configuration.
- All other handled filesystem access is denied.
- Seccomp denies process-group/session escape; systemd `RestrictNamespaces=yes` prevents namespace creation.

## Security invariants

1. The Agent never receives a grant token or connects directly to the Executor socket.
2. The Executor validates the signed grant before preparing a launcher.
3. The launcher receives exact argv and explicit paths only; it never invokes a shell to construct the command.
4. The launcher changes into the intended workspace before applying Landlock.
5. No target command is executed unless both Landlock and seccomp setup succeed.
6. Source project content is not accessible to package-process children; only the copied workspace is writable.
7. One-shot commands can access only the selected project workspace and explicit runtime directories.
8. Child processes inherit Landlock and seccomp; process-group escape syscalls are denied.
9. Output is drained continuously and retained only up to the configured byte bound.
10. A missing process controller or missing launcher configuration fails closed.

## Known limitations

- The package-process snapshot digest is not yet included in the signed owner grant; the grant currently binds argv and exact package manifest bytes.
- Landlock does not restrict metadata operations. The snapshot and child currently share the Executor UID, so chmod and related metadata changes can cause denial of service or digest invalidation.
- One-shot commands intentionally write directly to the selected project; they are not run against a copied snapshot.
- Package-process writes occur in the temporary workspace and are not automatically written back to the original project. Later source edits are not live-mounted into an already-running process.
- Projects exceeding current snapshot size/entry limits fail closed.
- No per-project execution UID, read-only mount, network isolation, credential provisioning, storage quota, or independent production host review is included.
- CI tests do not substitute for adversarial multi-UID Ubuntu validation.

Production remains **NO-GO** until these limitations are resolved and validated on a real Ubuntu host.

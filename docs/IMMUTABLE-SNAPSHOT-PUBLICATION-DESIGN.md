# Immutable Project Snapshot and Publication Design

**Status:** Partial repository implementation in PR #46; Product Owner decision recorded; service boundary, Broker/Executor integration, publication, recovery and host validation are not complete.
**Release impact:** Production remains NO-GO until every invariant and acceptance test below is implemented and evidenced.

## 1. Context and observed constraints

The current approval fingerprint binds the command, project path/cwd, and (for `package_script`) exact `package.json` bytes. It does not bind the complete project tree.

The current Executor service template grants write access to `/srv/nexbridge/projects`; the Executor account is also provisioned in the project-write group. The transient command sandbox exposes the selected original project as writable. Therefore, adding a snapshot copy without removing these paths would not establish an immutable execution boundary.

The target host reports that `/srv/nexbridge/projects` resides on `/dev/nvme0n1p5`, filesystem ext4, mounted as `rw,relatime`. The design must not assume reflink or copy-on-write support. Same-filesystem rename may be used for atomic publication only after its preconditions and crash behavior are tested.

## 2. Security invariants

1. Agent and Executor cannot write owner-managed source project storage.
2. Agent cannot read project source; it receives only the existing restricted metadata view.
3. The trusted project-storage/publisher component is the only service allowed to mutate source project generations and publish committed snapshots.
4. Snapshot content is immutable for the lifetime of an approval and execution. Executor cannot modify, replace, or delete it.
5. Each approval binds an opaque project ID, snapshot ID, canonical snapshot manifest digest, operation, argv, cwd-relative context, and expiry/instance claims.
6. Executor runs only from a distinct writable workspace materialized from the approved snapshot. The original project and other grants are not visible in the execution sandbox.
7. A publish operation is constrained to the originating project and snapshot generation. It is all-or-nothing; conflicts never silently overwrite owner changes.
8. Failure of the trusted service, IPC, audit, storage, validation, or cleanup path fails closed. There is no Agent-side execution or direct-write fallback.
9. Snapshot/workspace quotas, bounded file counts/bytes, lifecycle cleanup, crash recovery, and audit are mandatory.

## 3. Trust boundaries and components

### Owner/session Broker
- Requests a snapshot for one explicitly granted project through an authenticated, narrowly scoped local IPC protocol.
- Receives an opaque snapshot ID, digest, bounded summary, and source-generation token.
- Displays project identity, operation, argv/script detail, snapshot digest, and summary to the owner before approval.
- Issues the signed grant only after approval; the grant binds snapshot identity and digest, not merely the mutable project path.

### Trusted Project Store / Snapshot Publisher
- Runs under a dedicated non-login identity or a carefully constrained privileged helper. The final privilege model must be least-privilege and independently reviewed.
- Owns source project storage, immutable snapshot storage, and publication staging.
- Accepts only opaque project/snapshot/workspace IDs and typed operations; never accepts arbitrary paths, shell commands, or caller-selected ownership/mode.
- Resolves paths relative to pre-opened directory descriptors and uses race-resistant Linux APIs (prefer `openat2` with restrictive resolution flags where available; otherwise a reviewed component-by-component `openat(O_NOFOLLOW)` implementation).
- Rejects symlinks by default for snapshot inputs, plus device nodes, sockets, FIFOs, hard-link surprises, mount crossings, and unsupported file types. Any future symlink support requires an explicit policy and dedicated adversarial tests.
- Enforces maximum file count, total bytes, individual file size, path length/depth, and wall-clock limits before and during traversal.
- Creates snapshots in private staging, hashes a canonical manifest, fsyncs file contents and relevant directories, then atomically publishes a root-owned, Executor-readable/non-writable snapshot.
- Records source-generation identity and snapshot lifecycle in a durable transactional metadata store.
- Performs publication only after validating the full workspace manifest and conflict conditions. It stages a complete new source generation, fsyncs it, and performs a same-filesystem atomic generation switch; old generations remain recoverable until commit confirmation and retention expiry.

### Executor
- Has read-only access to exactly the approved snapshot and read/write access only to its unique workspace and dedicated cache.
- Does not belong to a group with write access to source project storage.
- Cannot access the publisher's source paths, metadata DB, signing key, or arbitrary snapshot IDs.
- Verifies the signed grant, snapshot ID/digest, operation, argv, expiry, instance, and one-time nonce before starting a process.
- Runs the command with the snapshot-derived workspace as cwd. The original source tree is hidden from the transient sandbox.
- Requests publication through a constrained authenticated protocol; it never writes source storage directly.

### Agent
- Retains only the restricted metadata view and Broker IPC access.
- Cannot call the publisher directly, access snapshots/workspaces by filesystem path, or obtain grant secrets.

## 4. End-to-end workflow

1. **Grant check:** Broker requests a snapshot for a project with an explicit owner grant. The store verifies project identity and grant generation.
2. **Snapshot stage:** Store walks the source through race-resistant directory handles, copies only allowed regular files/directories, computes the canonical manifest digest, and records the source generation.
3. **Atomic snapshot commit:** Store fsyncs and publishes the completed snapshot. No incomplete snapshot can be referenced by a grant.
4. **Owner approval:** Broker displays the exact command context and snapshot digest/summary. Approval request includes snapshot ID, digest, project ID, and source-generation token.
5. **Signed grant:** Broker signs a short-lived grant binding the snapshot claims. Executor verifies the signature and durable one-time nonce, then independently verifies the snapshot metadata/digest before execution.
6. **Workspace creation:** Store materializes a unique writable workspace from the immutable snapshot. Executor can write only this workspace and its cache.
7. **Execution:** Executor launches the command in the workspace under the existing systemd sandbox controls. Snapshot remains read-only and source project remains inaccessible.
8. **Publication validation:** On an eligible completion boundary, Executor asks the store to publish the workspace. Store verifies workspace ownership/identity, allowed path types, quotas, and manifest; it then compares the current source generation with the snapshot's source-generation token.
9. **Commit or conflict:** If the source generation is unchanged, store atomically switches to the staged new generation. If changed, publication is rejected without partial writes; the workspace is retained in a bounded recoverable-conflict area and audited.
10. **Cleanup/recovery:** Store applies retention/quota policy, recovers interrupted staging/commits deterministically, and never deletes the last recoverable copy before durable commit state is recorded.

## 5. Canonical manifest

The manifest must use a versioned, deterministic encoding and include at least:
- normalized relative path bytes and entry type;
- sanitized executable/mode bits (never arbitrary owner/group IDs);
- regular-file size and cryptographic digest of exact file bytes;
- directory entries;
- explicit policy version and relevant metadata affecting execution.

Entries must be sorted by normalized path bytes. Reject ambiguous Unicode/path normalization, duplicate normalized paths, NUL, absolute paths, dot/dot-dot components, and paths exceeding configured limits. The root manifest digest must cover the manifest version and policy version. Timestamps, inode numbers, and host-specific ownership should not be trusted as content identity.

## 6. Atomic publication and conflict behavior

- Source, staging, and generation directories must be on the same verified filesystem before relying on rename semantics.
- The publisher must use directory-descriptor-relative operations, reject symlinks/mount crossings, and verify inode/device identities while opening and committing.
- It must never recursively copy into the live source tree as the commit mechanism.
- Publication builds a complete new generation first, fsyncs content and parent directories, verifies the expected current generation, then performs a tested atomic generation switch.
- The previous generation remains available for rollback/recovery until the transaction is durably finalized.
- A changed source generation, invalid workspace entry, quota breach, or storage failure is a conflict/failure, not a best-effort merge. Preserve the workspace for owner recovery under a bounded retention policy.

## 7. Long-running process lifecycle — Product Owner decision: accepted

The Product Owner approved this contract: **publish once after the managed process exits or is stopped**, with source-generation conflict detection.

- While a process is running, it operates only in its isolated workspace. No live synchronization or automatic publication occurs.
- After any normal process exit (including a non-zero exit code), or after an owner-requested stop has fully terminated the managed process group, the publisher validates the complete workspace and attempts one publication transaction against the source-generation token captured for the approved snapshot. Execution exit status and publication result remain separate.
- If the source generation is unchanged, publish the complete result atomically and retain the previous generation until the commit is durably finalized.
- If the source generation changed, reject publication without partial writes. Retain the workspace as a bounded, recoverable conflict and expose a clear owner-visible outcome; never overwrite concurrent owner edits.
- If the process or its managed process group is force-killed unexpectedly, the Executor crashes/restarts before it can establish termination, or the publisher is unavailable, do not assume publication is safe. Preserve the workspace and transaction state for recovery; no best-effort copy-back.
- Process history must distinguish execution success/failure from publication success/conflict/failure. A successful process exit must not be reported as a successfully published project until the publication transaction commits.

This decision preserves a single, predictable publication point and avoids syncing files while a running process may still mutate them.

## 8. Required adversarial acceptance tests

- Source file/directory replaced, renamed, or modified during snapshot creation; symlink and magic-link traversal; hardlinks; mount crossing; special files; path normalization collisions.
- File-count/size/depth/path limits, disk exhaustion, quota races, interrupted copy, fsync/rename failures, and service restart at every transaction boundary.
- Executor cannot read/write original project, snapshot store metadata, publisher credentials, other projects, or another execution's workspace.
- Agent cannot access source bytes, snapshots, workspaces, publisher IPC, or grant secrets.
- Tampered snapshot bytes, metadata, manifest, grant claims, wrong snapshot/project, expired/replayed/revoked grant, and service unavailability all fail closed.
- Concurrent owner edits during execution cause publication conflict with no partial overwrite and a recoverable workspace.
- Successful publication is atomic and recoverable across crash/restart; old generation retained until durable commit.
- Real distinct Linux UIDs, actual systemd user manager/transient scopes, SO_PEERCRED, mount/ACL behavior, and file permissions on supported Ubuntu hosts.

## 9. Release gates and non-goals

This design does not authorize host provisioning, service installation, project migration, merge, or deployment. It does not assume root privilege for the Broker or Agent. It does not permit Executor direct access to original project storage. It does not change Cloudflare workflows, dashboard design, or the golden baseline.

Production remains NO-GO until implementation, unit/adversarial tests, real Ubuntu multi-UID integration, operational recovery, independent security review, and deployment/rollback evidence all pass.


## 10. Repository implementation progress — partial, not production-ready

agent/nexbridge_agent/project_store.py now provides a bounded snapshot/workspace primitive:
- Project IDs and snapshot IDs are validated; source and store roots must be separate, and the store root/internal directories must be private and owned by the running service identity.
- Traversal uses directory file descriptors and no-follow opens for entries. Symlinks, hardlinks, special files, cross-device entries, non-NFC names, invalid UTF-8 paths, excessive depth/path length, excessive file count and byte limits are rejected. Same-device bind mounts are not yet detected.
- Snapshot capture hashes a canonical versioned manifest, copies to private staging, re-scans both source and copied content, rejects mismatches, fsyncs, and renames the completed snapshot into the snapshot store.
- Snapshot tree files/directories are made read-only. Workspace creation verifies the stored content digest and materializes a separate writable copy.
- Unit tests cover ordinary snapshot/workspace behavior, symlink/hardlink/special-file rejection, limits, source mutation during capture, snapshot tampering and identifier/path validation.

This is deliberately only a filesystem primitive. It does not yet establish a production Project Store:
- It is not running as a dedicated OS identity or separate service; no authenticated typed IPC exists.
- Broker approval grants do not bind project ID, snapshot ID, digest or source-generation token; Executor still consumes original project paths.
- No per-workspace disk quota or durable transaction journal exists. Workspace ownership/group handoff to a distinct Executor UID is also not implemented; the current workspace copy is only a same-identity test primitive.
- No atomic source-generation publication, conflict retention, publication status or crash recovery exists.
- The repeated pre/post manifest checks detect observed changes but are not a kernel point-in-time snapshot or a substitute for source-generation locking. A hostile ABA mutation cannot be ruled out by this mechanism alone.
- openat2 resolution policy, mount-ID/bind-mount detection, mount namespace enforcement, distinct Executor workspace ownership and real multi-UID tests remain outstanding.

Therefore this progress is PARTIAL only. The new module must not be wired into production execution or used to enable the Executor service until the remaining boundaries and acceptance tests are complete.

# Project Store service boundary

Status: current implementation contract; not a production-readiness claim.

## Security objective

The Project Store is the only service allowed to read or modify owner source
projects. The Executor receives a disposable writable workspace derived from
an immutable snapshot. It must not receive the owner source root, source project
paths, or source-project group membership.

This contract is intentionally limited to the Broker–Project Store–Executor
boundary. It does not introduce a general filesystem permission framework.

## Service identities and filesystem authority

- **Owner Broker**: interactive owner approval authority. It may request a
  snapshot and workspace for an explicitly granted project, but it does not
  copy files or publish changes itself.
- **Project Store**: dedicated non-login service identity. It alone opens the
  configured owner source root, creates immutable snapshots, creates and
  retires workspaces, and publishes completed workspaces.
- **Executor**: dedicated non-login service identity. It has no membership in
  source-project read/write groups and receives no source-root configuration.
  It may access only a workspace explicitly handed to it by the Project Store.
- **Agent**: relay-facing identity. It does not connect directly to the
  Executor or Project Store privileged endpoints.

The Project Store's source root and storage root are separate, non-overlapping
directories. The Executor's fixed workspace access root is not the source
root. Workspace identifiers are random opaque identifiers; clients never
supply filesystem paths to privileged services.

## Authenticated typed IPC

Use a dedicated Unix-domain socket and authenticate every connection with
Linux peer credentials (SO_PEERCRED). Authorization is operation-specific:
the Broker may request snapshots and create or abort unopened workspaces for
owner-granted projects; the Executor may open and use only its assigned
workspace, release it, and request publication. Unknown peer UIDs, operations, fields,
versions, and malformed or oversized messages fail closed.

Requests use a versioned envelope with a bounded request ID and an operation
name. The operation payload is a strict schema; it is not a command, shell
fragment, arbitrary path, or generic key/value RPC. Responses echo the request
ID and carry a typed result or a bounded error code. The protocol must reject
unknown fields rather than silently ignore them.

Initial operation set:

| Operation | Authorized caller | Required identity |
|---|---|---|
| snapshot.create | Broker | project_id |
| snapshot.inspect_script | Broker | project_id, snapshot_id, digest, source_generation, script_name |
| workspace.create | Broker | project_id, snapshot_id, digest, source_generation, Executor UID |
| workspace.abort | Broker | workspace_id (created but not yet opened) |
| workspace.open | Executor | workspace_id, project_id, snapshot_id, digest, source_generation, Executor UID |
| workspace.release | Executor | workspace_id |
| publication.publish | Executor | workspace_id, approved snapshot identity |
| publication.status | Broker / Executor (scoped) | transaction_id |

The service implements the complete operation matrix over two bounded,
length-prefixed Unix sockets: the Broker endpoint handles snapshot creation
and script inspection, workspace creation, and abort of unopened workspaces;
the Executor endpoint handles workspace FD opening/release, publication, and
publication status. Each connection is authenticated with kernel SO_PEERCRED
and checked against the operation-to-UID matrix and explicit project allowlist.
The Broker and Executor sockets have separate service-owned, ACL-free 0710
parents with their respective approval and workspace groups, and 0660 sockets
with the matching group ownership. Responses are request-correlated typed
success or bounded error-code messages.

Workspace creation is Broker-only and requires the exact
project/snapshot/digest/source-generation tuple plus the configured Executor
UID; the Broker cannot select another UID. Workspace descriptor opening is
Executor-only: the Project Store verifies the complete identity tuple against
its private ownership record and passes exactly one directory FD with
SCM_RIGHTS. The Broker cannot open or receive an Executor workspace FD. The
Project Store persists a private, read-only ownership record and returns only
the opaque workspace ID to the Broker. Broker abort is limited to an allowlisted
workspace still in the `created` state. Executor release verifies the
authenticated UID, but an `opened` workspace is retained because this service
does not yet receive a trusted root-owned systemd-scope-empty attestation.
Missing records are idempotent only for explicit release/abort requests; during
startup recovery, a missing record or missing workspace path is ambiguous and
stops startup without deleting either side.


The Owner Broker now uses a dedicated Project Store client. The client verifies
the connected peer UID, request/response correlation, exact response schemas,
and the snapshot identity echoed by `snapshot.inspect_script`. For each
`package_script` approval, Broker requests a fresh snapshot and retrieves only
the requested script from that immutable snapshot. The approval prompt displays
the script body, snapshot ID, content digest, source-generation fingerprint,
package.json SHA-256, and approval fingerprint. The signed grant's existing
command fingerprint is calculated using the snapshot's package.json SHA-256,
not by reading the mutable source manifest for its contents.

The workspace approval grant binds the owner-granted project ID, workspace
ID, snapshot ID, snapshot content digest, source-generation fingerprint,
package-manifest digest, exact request ID, operation, command fingerprint,
Executor instance, and expiry. The Owner Broker signs the grant with Ed25519;
the Executor verifies it with the configured public key and consumes it
through its durable replay guard. The managed-process RPC carries the same
workspace and snapshot identity tuple. The Executor reconstructs the exact
approval request from the path-free RPC and the opened workspace manifest
before consuming the one-time grant. A grant for another workspace, snapshot,
source generation, or package manifest cannot authorize this request.

This closes the snapshot-identity substitution gap at the approval/RPC boundary.
The Broker creates a fresh workspace from the approved immutable snapshot,
then sends only the opaque workspace identity and signed grant to the
Executor. The Executor obtains the directory through the authenticated
Project Store endpoint using SCM_RIGHTS; no source path, working-directory
path, or arbitrary destination crosses the process RPC boundary.

The path-free workspace Executor is wired into the production service
entrypoint. It verifies the installed root-owned sandbox helper and reconciles
managed systemd scopes before opening its RPC socket. Workspace process start,
read, list, stop, Git status, and approved Git mutation are scoped to the
persisted workspace identity. Terminal process results are published only
after the process controller reports a terminal state.

No process RPC accepts project_path, cwd, source_root, or an arbitrary
destination path. The older one-shot Executor request handler remains a
separate compatibility surface and is not used by the production Executor
service entrypoint.

## Snapshot and approval identity

A snapshot is identified by the tuple:

- project_id: stable owner-granted project identity;
- snapshot_id: unique immutable capture identity;
- digest: SHA-256 of the canonical snapshot manifest and content;
- source_generation: a source-generation fingerprint derived independently from
  content digest using the source root and each entry's device/inode, mode,
  ownership, size, mtime_ns, and ctime_ns.

The source-generation fingerprint must not be an alias for the content digest.
The current snapshot primitive derives it from filesystem identity metadata,
including ctime_ns, so an unprivileged ABA edit that restores identical bytes
still changes the generation while an unchanged source remains stable. Capture
compares the fingerprint before and after copying and rejects a changed source.
This is a generation detector, not a source write lock: owner writes remain
possible after capture. Publication must compare the current fingerprint with
the approved base fingerprint immediately before applying changes. Host tests
must confirm ctime_ns behavior on the supported filesystem; privileged
metadata manipulation and mount-topology attacks remain separate threat cases.

The owner approval grant must bind all four values, plus the exact operation,
argv fingerprint, request ID, Executor identity, and expiry/nonce. A grant for
one snapshot or generation must not authorize another.

## Workspace lifecycle

1. Broker requests a snapshot for a granted project.
2. Project Store captures and seals it, returning the snapshot identity tuple.
3. Owner approves the exact operation against that tuple.
4. Broker requests a workspace for that approved snapshot and target Executor
   UID.
5. Project Store creates a unique writable workspace and returns only its
   opaque workspace_id. It enforces ownership and access so the Executor
   cannot enumerate or access unrelated workspaces.
6. Process start/read/stop/list requests are scoped to workspace_id; no
   source path crosses the Broker–Executor RPC boundary.
7. Once the managed process group is fully terminated, the Executor requests
   publication. Project Store verifies the approved snapshot and source
   generation before publishing.
8. A committed publication retains the workspace. Opened workspace
   cleanup is blocked until a trusted root-owned scope-empty attestation is
   integrated. Failed/conflicted/interrupted publication retains the workspace
   and transaction evidence for recovery.

The Project Store resolves opaque workspace IDs only beneath its fixed,
service-owned workspace root. It validates the persisted ownership record,
the exact project/snapshot/digest/generation/Executor tuple, and directory
owner/group/mode before opening the workspace with no-follow semantics.
The Executor receives the opened directory descriptor over its dedicated
authenticated socket; it does not enumerate the private workspace root.
Randomness is an identifier property, not an authorization boundary.

## Publication and recovery invariants

- Publication is all-or-nothing from the owner's perspective; no partial
  copy-back is allowed.
- Compare the current authoritative source-generation token with the approved
  base generation immediately before publication.
- A generation conflict rejects publication and preserves the workspace.
- Persist a transaction journal before any source mutation. Recovery must
  distinguish prepared, applying, committed, conflicted, and failed states.
- A crash or publisher failure must not trigger best-effort copy-back.
- Execution status and publication status are separate state machines.
- Do not claim atomic directory replacement until the chosen filesystem
  primitive and crash behavior are verified on the supported Ubuntu/ext4 host.
  Versioned generations or a tested exchange primitive may be required.
- Bound workspace count, retained conflict data, total bytes, file count,
  depth, path length, and transaction lifetime. Exhaustion fails closed.

## Required verification before enabling the service

- Unit tests for every schema, unknown-field rejection, peer-UID matrix,
  request/response correlation, size limits, replay, and malformed messages.
- The authenticated Broker and Executor socket servers must prove
  socket-parent/socket ownership, collision-safe cleanup, allowlist
  enforcement, bounded errors, and that unimplemented operations remain
  disabled.
- Snapshot adversarial tests for symlink/hardlink/special files, bind mounts
  (including same-device mounts), path races, concurrent writes, and ABA
  source mutation.
- Multi-UID Ubuntu integration proving the Executor cannot read or write the
  source tree and cannot access another workspace.
- HOST-010 is currently a negative-control test: it injects a simulated
  `PrivateUsers unavailable` result and verifies fail-closed behavior. It does
  not prove that the target system manager positively supports and enforces
  `PrivateUsers`. A separate positive preflight with the installed helper and
  real system manager is required before production enablement.
- Publication fault injection at every journal/rename/fsync boundary, full
  disk/quota behavior, source-generation conflicts, and restart recovery.
- Process lifecycle tests proving publication happens only after the complete
  process group terminates and that unexpected termination retains recoverable
  state.
- Independent security review and operational rollback evidence.

Until these gates pass, the Executor systemd readiness condition remains
fail-closed and production status remains **NO-GO**.


## Dedicated runtime entrypoint and host deployment state

The repository now provides `python -m nexbridge_agent.service project-store`.
Its configuration requires a dedicated non-root Project Store UID distinct from
Agent, Broker, and Executor; distinct approval, workspace, and project-write
GIDs; an explicit project allowlist; separate existing source and storage
roots; two absolute socket paths outside those roots; and a readiness-marker
path. Startup verifies the process UID and named groups. The Project Store
account must belong to `nexbridge-approval`, `nexbridge-project-read`,
`nexbridge-project-write`, and `nexbridge-workspace`, and must not belong to
`nexbridge-executor-rpc`. The Broker requires approval and Executor-RPC
membership. The Executor requires workspace and Executor-RPC membership and
is forbidden from approval, project-read, and project-write groups.

The entrypoint constructs the Project Store and both authenticated Unix
socket servers, then handles SIGTERM/SIGINT through the server stop mechanism.
The storage root remains private, service-owned, and mode 0700. The Broker
socket parent is traversable only by the approval group; the Executor socket
parent is traversable only by the workspace group. Both parents are
service-owned, ACL-free, and mode 0710. A service-owned readiness marker is
created only after both sockets are accepting connections and is removed by
inode identity during shutdown.

A future-only systemd template and placeholder environment example are
documented under `deploy/systemd/`. They are explicitly not installable or
enableable in this phase. The Project Store account, source grants, directories,
unit files, and service process have not been provisioned on the host.

The service exposes two authenticated sockets. The Broker endpoint enables
`snapshot.create`, `snapshot.inspect_script`, `workspace.create`, and
`workspace.abort`. The Executor endpoint enables `workspace.open`,
`workspace.release`, `publication.publish`, and `publication.status`.
The Project Store creates a readiness marker only after both sockets are
accepting connections and removes only the marker inode it created during
shutdown.

Workspace ownership records bind the project, immutable snapshot identity,
and configured Executor UID. The Executor receives a descriptor rather than
a filesystem path. Publication compares the authoritative source generation,
writes and fsyncs a transaction journal before mutation, exchanges the project
directory with Linux `renameat2(RENAME_EXCHANGE)`, retains the prior
generation, and reconciles interrupted transactions at startup. Conflicts
retain the workspace and transaction evidence. Startup never deletes a
workspace whose ownership record is missing, malformed, unreadable, or
unsupported, nor a record whose workspace directory is missing. Interrupted
`copying` transactions retain their opened workspace and pending marker because
Project Store cannot prove the Executor scope is empty. Safe staging cleanup
uses descriptor-relative traversal and rejects symlinks, hard links, special
files, mount crossings, and paths outside configured roots. A committed
publication may clear its matching pending marker, but retains the workspace.
Ambiguous or malformed state fails closed.

The systemd unit and environment file remain future-only templates. They are
not installed or activated on the current host, and the Project Store account,
source grants, storage directories, service configuration, and process have
not been provisioned there. The current host's source-root ownership/mode also
does not yet satisfy the Project Store runtime contract. Do not create or
chmod those paths manually as a substitute for the reviewed provisioning
workflow.

Production remains **NO-GO** until the target Ubuntu host has the complete
Project Store configuration and service, the installed Executor helper/policy,
a supported and verified systemd sandbox (including mandatory
`PrivateUsers`), multi-UID source/workspace isolation evidence, publication
crash/fault-injection evidence on the supported filesystem, and the full
host-acceptance suite. A green GitHub Actions run alone is not production
acceptance.

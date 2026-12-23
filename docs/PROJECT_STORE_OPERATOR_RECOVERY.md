# Project Store Operator Recovery

**Status:** Conservative manual incident procedure.
**Scope:** Diagnosis, evidence preservation, and escalation only.
**Not an authorization:** This document does not authorize service activation,
host provisioning, filesystem repair, journal editing, publication retry,
or production deployment.

## 1. Safety rules

The Project Store owns durable workspace and publication state. Recovery can
involve source generations, staging directories, retained generations,
workspace ownership records, pending-transaction markers, and publication
journals.

When state is ambiguous or untrusted:

- Stop initiating new workspace or publication operations through the normal
  owner-approved operational procedure.
- Preserve the current state and collect evidence before any recovery attempt.
- Escalate to the Project Store maintainer and incident owner.
- Do not repeatedly restart services to see whether the condition disappears.
- Do not activate the Project Store systemd template as an incident workaround.
- Do not run ad hoc filesystem cleanup or repair commands.

The repository's `deploy/systemd/nexbridge-project-store.service` is explicitly
a future template and has no `[Install]` section pending target-host acceptance.
Its presence in the repository is not evidence that it is installed, enabled,
or approved for activation.

If a separately approved deployment already runs a Project Store service,
service stop/start decisions belong to the incident commander and the applicable
host operations procedure. Stopping Project Store can interrupt Broker and
Executor operations. The Executor unit is configured to require and follow
Project Store readiness; do not assume that stopping one unit is isolated.
This document does not prescribe a `systemctl stop`, restart, or enable command.

## 2. Preserve incident identity and evidence

Record the following before attempting any state-changing action:

- Repository and full candidate commit SHA.
- PR, workflow run ID, workflow attempt, and relevant CI artifact references.
- Hostname, OS release, kernel release, architecture, and UTC timestamp.
- Project ID, workspace ID, transaction ID, and process ID, when already
  available from trusted application output.
- The exact operation being performed and the last known execution status.
- Redacted service logs and relevant exit codes.
- Whether the incident occurred during normal publication, process stop,
  service shutdown, startup recovery, or a host restart.

Do not guess identifiers from directory names or construct transaction IDs.
Do not include credentials, private keys, complete process environments,
`/proc/*/environ`, or unredacted command payloads in the evidence bundle.

Do not copy or archive live service-private storage using an improvised
recursive copy while the service may be mutating it. A filesystem-consistent
backup or snapshot must follow an independently approved host backup
procedure. If no such procedure exists, preserve logs and metadata without
touching the private store and escalate.

## 3. Supported status visibility

The Project Store has an internal `publication_status(transaction_id=...)`
method and a `publication.status` IPC operation.

The IPC operation is authorized for the configured Broker and Executor peer
UIDs. It is not an unauthenticated operator endpoint or a general-purpose
shell command. The repository does not currently provide a dedicated
operator-facing publication-status CLI.

The current `ProjectStoreClient.publication_status()` validation accepts only
`published`, `committed`, and `conflict`. It does not provide a supported
operator diagnostic interface for every internal recovery state, including
`copying`, `prepared`, `swapped`, `failed`, or `needs_review`.

Therefore:

- Use only status already returned through an existing authorized application
  workflow and preserve its original transaction ID.
- Do not bypass peer authentication or call private service internals from an
  ad hoc script.
- Do not interpret a missing status response as proof that no transaction or
  pending marker exists.
- If a transaction's complete state cannot be obtained through an existing
  authorized workflow, record that limitation and escalate. Do not invent a
  read-only CLI or inspect private state through an unreviewed tool.

## 4. Conditions requiring escalation

Escalate without attempting manual repair when any of the following occurs:

- Startup recovery reports an invalid, corrupt, unavailable, or untrusted
  publication journal.
- A journal contains an unknown transaction state or is changed to
  `needs_review`.
- Recovery reports `directory-identities-ambiguous`.
- The previous generation is missing or its type, owner, or inode does not
  match the journal.
- A retained-generation destination already exists unexpectedly.
- A pending-transaction marker is untrusted or refers to a different
  transaction.
- A workspace ownership record is missing, malformed, untrusted, or
  inconsistent with the transaction.
- A staging, source, or retained directory is a symlink or has an unexpected
  identity.
- The service cannot complete startup recovery or does not publish its
  readiness marker.
- The operator cannot establish the exact transaction identity or determine
  whether publication committed.

A `failed`, `conflict`, or `needs_review` state is not permission to delete
artifacts. Preserve the transaction's evidence and obtain a reviewed recovery
decision.

## 5. Interpretation boundaries

The current implementation has several distinct recovery outcomes:

| State / recovery result | Operator interpretation |
|---|---|
| `committed` | Publication journal records a durable commit. Do not repeat publication manually. |
| `conflict` | Source-generation conflict was recorded. Do not overwrite the source or discard retained evidence. |
| `failed` | The transaction did not reach a committed publication state. Inspect the recorded recovery reason through an authorized workflow; preserve workspace and marker evidence. |
| `needs_review` | Recovery could not establish a safe identity/state. Stop and escalate; do not attempt filesystem repair. |
| `not_found` | No journal was returned for that transaction ID. This alone does not prove that no workspace, marker, or related evidence exists. |
| `copying`, `prepared`, `swapped` | Non-terminal transaction states. Startup recovery may reconcile some cases, but an operator must not reproduce those mutations manually. |

Recovery may record reasons such as:

- `discarded-incomplete-stage`
- `unknown-transaction-state`
- `exchange-not-performed`
- `directory-identities-ambiguous`
- `previous-generation-missing`
- `completed-after-restart`

These values are diagnostic evidence, not operator commands.

## 6. Prohibited manual actions

Unless a separately reviewed and explicitly approved recovery procedure is
provided, never:

- Delete, truncate, rename, replace, or edit a publication journal.
- Delete or recreate a pending-transaction marker.
- Remove a workspace ownership record or workspace directory.
- Delete, rename, or replace a staging directory.
- Delete or rename an entry under `.nexbridge-retained`.
- Rename a source project directory to imitate an interrupted exchange.
- Change ownership, mode, ACL, or inode relationships to make validation pass.
- Invoke private recovery methods from an ad hoc Python script.
- Retry publication with a newly generated transaction ID to bypass an
  unresolved transaction.
- Run recursive cleanup against Project Store or source-project paths.
- Treat a service restart as a repair procedure.

These actions can destroy the evidence used to determine whether publication
committed and can make an ambiguous state unrecoverable.

## 7. Recovery authorization and closure

Manual diagnosis ends when the incident evidence is preserved and the
transaction is either understood through a supported authorized interface or
escalated with its state explicitly unresolved.

Any corrective action must have:

1. A reviewed root cause tied to the exact transaction and candidate SHA.
2. A recovery procedure or code change reviewed for filesystem identity,
   descriptor, journal, marker, and process-lifecycle safety.
3. A disposable fixture reproducing the relevant failure and proving the
   proposed recovery behavior.
4. An explicit Product Owner approval for any host or production mutation.
5. New test evidence bound to the exact candidate SHA and workflow attempt.

An automated operator recovery tool is outside this document's scope and must
be developed and reviewed separately. This guide does not establish TEST-RUN
GO or PRODUCTION GO. Target-host acceptance and the canonical readiness
contract remain mandatory.

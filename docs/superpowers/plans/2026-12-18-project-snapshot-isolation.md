# Per-project Snapshot Isolation — Implementation Plan

**Status:** Draft; do not implement the workspace/writeback semantics without confirming the documented default  
**Parent:** PR #22  
**Design:** docs/superpowers/specs/2026-12-18-project-snapshot-isolation-design.md

## Hard constraints

- No production execution may fall back to Agent-side or unsandboxed Executor subprocesses.
- All user-controlled execution paths must use the same snapshot and sandbox boundary.
- Broker computes the approved snapshot digest; Agent cannot supply it.
- Executor independently copies and verifies the snapshot after grant consumption.
- Snapshot mismatch, unsupported Landlock ABI, or any setup failure is fail-closed.
- Source project paths are read-only to Executor at the systemd layer.
- Do not add CAP_SYS_ADMIN, CAP_SYS_PTRACE, a setuid helper, or a privileged mount helper.
- The default workspace behavior is per-execution writable copy with no automatic writeback to source. If this is not acceptable product behavior, stop before integration and design a persistent canonical workspace/import-sync model instead.

## Task 1 — Snapshot contract and failing tests

- Add a versioned snapshot digest type and canonical manifest format.
- Define limits for total bytes, file count, per-file bytes, path length, and depth.
- Write tests before implementation for deterministic ordering, mode normalization, regular files/directories, internal relative symlinks, and hardlink de-duplication by copying content.
- Add rejection tests for absolute/escaping symlinks, special files, traversal names, invalid names, oversized files/trees, and excessive depth.
- Add race tests for file replacement, content mutation during read, directory entry addition/removal, and partial publication.
- Add tests proving the final digest is computed from the exact bytes copied into the snapshot.

## Task 2 — Safe snapshot scanner and publisher

- Implement descriptor-relative traversal using open directory descriptors, O_NOFOLLOW, O_DIRECTORY, and fstat.
- Do not follow untrusted symlinks while traversing.
- Copy regular-file bytes into an Executor-owned temporary snapshot; do not preserve source hardlinks.
- Before any untrusted command starts, publish the verified snapshot under a trusted snapshot-owner UID distinct from the execution UID, with read/traverse-only DAC permissions, or expose it through a genuinely read-only mount. Landlock does not restrict chmod/chown/utime and cannot make a same-UID snapshot fully immutable.
- Normalize modes and reject special files.
- Revalidate file and directory state before/after reads.
- Compute a versioned SHA-256 digest over canonical paths, types, normalized modes, sizes, symlink targets, and copied bytes.
- Compare with the Broker-approved digest before atomic publication.
- Publish under a content-addressed path; never expose partial snapshots.
- Add bounded cleanup and disk quota/retention controls.

## Task 3 — Landlock launcher

- Add a dedicated launcher module that queries Landlock ABI using the kernel version query flag.
- Require ABI v3 or later; reject unsupported systems without fallback.
- Create minimal path-beneath rules for read-only snapshot, writable workspace, and exact runtime dependencies.
- Run untrusted commands under a dedicated per-project execution UID distinct from the snapshot owner; do not assume Landlock alone prevents snapshot metadata changes.
- Include REFER and TRUNCATE in handled rights; do not grant REFER on the snapshot.
- Set no_new_privs, restrict the launcher thread, close setup descriptors, and exec argv directly.
- Do not use subprocess preexec_fn.
- Add tests for ABI negotiation, syscall failures, rights masks, path rule construction, and child inheritance.
- Add Linux integration tests that prove sibling project content cannot be read/written and the snapshot cannot be modified.

## Task 4 — Bind snapshot identity to owner approval

- Extend ApprovalRequest, signed grant claims, and canonical request serialization with a versioned snapshot SHA-256.
- Broker computes the digest from the selected project before the owner prompt.
- Display the full digest in the owner prompt for every execution operation.
- Include the digest in the signed request fingerprint.
- Agent must not be able to override or choose the digest.
- Executor verifies the grant and independently creates a snapshot whose digest must exactly match.
- Keep stop/read/list operations bound to the existing process record; they do not need a new project snapshot.
- Add tests for digest tampering, stale content, source mutation between approval and copy, replay, restart, and old grant rejection.

## Task 5 — Integrate managed package processes

- Update ExecutorProcessController.start/restart to create verified snapshots and workspaces.
- Launch only through the Landlock launcher.
- Store snapshot digest, snapshot ID, workspace ID, and workspace path in the Executor process record.
- Ensure read/list/stop remain bound to the correct project/workspace.
- Ensure cleanup runs after stop/exit and after Executor restart.
- Preserve output polling, cursor bounds, replay protection, and process-group shutdown.
- Add tests for process start/read/stop/restart, snapshot mismatch, workspace isolation, cleanup, and crash recovery.

## Task 6 — Integrate one-shot execution

- Replace direct user-command subprocess execution in ExecutorRequestHandler with the same snapshot/workspace/launcher API.
- Cover command_console, bash_script, and every git_* operation.
- Preserve 120-second timeout and 48 KiB output bounds.
- Ensure no Git or Bash code path bypasses the launcher.
- Preserve disabled Git hooks, fsmonitor, system config, and credential helpers.
- Add static tests that reject any direct user-controlled Popen/run outside the launcher.
- Add end-to-end adversarial payload tests through every operation type.

## Task 7 — Tighten systemd filesystem boundaries

- Change Executor service source project root to ReadOnlyPaths.
- Provision the trusted snapshot owner and per-project execution identities/ACLs using a separate reviewed root provisioning workflow; do not grant CAP_SYS_ADMIN or CAP_LINUX_IMMUTABLE to Executor.
- Add only snapshot/workspace roots to ReadWritePaths.
- Remove broad writable cache paths if they are not per-run/per-project.
- Keep ProtectSystem=strict, ProtectHome, PrivateTmp, PrivateDevices, ProtectProc, ProcSubset, NoNewPrivileges, ProtectControlGroups, and empty capability sets.
- Ensure snapshot/workspace roots are on the same filesystem if atomic rename is required.
- Document required Ubuntu kernel Landlock ABI and fail-closed startup behavior.

## Task 8 — Ubuntu adversarial verification

- Build an isolated multi-UID Ubuntu test fixture with Agent, Broker, Executor, and two project trees.
- Verify each project execution can read/write only its workspace and cannot read sibling project contents.
- Attempt symlink, hardlink, rename, truncate, chmod, /proc/self/fd, path traversal, and child/grandchild escape attacks.
- Mutate the source project concurrently between digest, copy, and launch; verify no unapproved bytes execute.
- Verify all one-shot and managed paths use the same launcher.
- Verify unsupported kernel/ABI and permission failures stop execution.
- Inspect real systemd cgroups and filesystem mounts.
- Record exact Ubuntu release, kernel, Landlock ABI, test commands, and results.

## Task 9 — Documentation and evidence

- Document workspace behavior and the fact that source files are not automatically changed.
- Document how users can inspect/export workspace results; do not claim export exists until implemented.
- Update SECURITY.md, OWNER-APPROVAL-BROKER-IPC.md, MULAI_DI_UBUNTU.md, and the release evidence matrix.
- Attach CI and Ubuntu host evidence to the PR and Linear WIL-9.
- Keep production NO-GO until independent security review and all other blockers are complete.

## Completion criteria

- CI passes on the exact PR head.
- Snapshot, Landlock, and all execution-path tests pass.
- No direct subprocess bypass remains.
- Real Ubuntu multi-UID adversarial tests pass on the supported kernel ABI.
- Workspace behavior is documented and accepted.
- No deployment, host provisioning, merge, or production GO declaration occurs as part of this implementation PR.

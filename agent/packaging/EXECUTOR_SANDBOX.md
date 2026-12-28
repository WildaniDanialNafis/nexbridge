# NexBridge Executor system-manager sandbox

## Active execution path

Production runs `python -m nexbridge_agent.service executor`. Its active path is:

`WorkspacePackageScriptController` / Git operations → `WorkspaceProcessTable` or one-shot Git launcher → `workspace_process_launcher` → root-owned `nexbridge-executor-sandbox` → systemd system-manager transient service → `workspace_exec` → Landlock → approved executable.

The helper receives only the Executor PID and an already-open Project Store workspace FD number. It does not accept a project path or caller-supplied systemd properties. It pins the directory through `/proc/<Executor PID>/fd/<N>`, verifies that it is a direct child of the configured Project Store workspace root, checks the read-only `workspace-records/<workspace-id>.json` binding, and confirms that the workspace is assigned to the configured Executor UID and an allowlisted project.

The helper bind-mounts that pinned FD at `/workspace` in a system-manager transient service. The command runs as the non-root Executor UID with the workspace group as its primary group. The scope applies:

- `NoNewPrivileges=yes`, `PrivateUsers=yes`, and `ProtectSystem=strict`
- `BindPaths=<pinned workspace FD>:/workspace` and `ReadWritePaths=/workspace`
- `ProtectHome=yes`, `PrivateTmp=yes`, and `PrivateDevices=yes`
- kernel, procfs, namespace, SUID/SGID, realtime, full-cgroup termination, and umask restrictions
- root-policy `InaccessiblePaths` for NexBridge service state and Project Store paths
- a fixed environment with package-manager caches inside the scope's private `/tmp`

The trusted `workspace_exec` launcher opens the fixed `/workspace` working directory and checks the effective scope before adding Landlock: `NoNewPrivileges` must already be active, the process must be in a private user namespace, the root mount must be read-only, `/workspace` and private `/tmp` must be writable mounts, and every protected host directory must be non-traversable. The fixed preflight additionally plants a host-`/tmp` marker and proves it is invisible inside `PrivateTmp`. Only after these checks does the launcher apply Landlock and replace itself with the requested executable. Landlock remains active across `exec`; it permits workspace writes and the scope-private `/tmp`, plus read-only system runtime directories. No shell is introduced by the helper.

Both long-running package scripts and one-shot workspace Git operations use this launcher. The long-running path waits for an acknowledgement emitted by `workspace_exec` from inside the newly created system-manager transient service, after scope restrictions are verified and Landlock is applied. The root helper does not acknowledge before `systemd-run`; therefore a failed scope creation or sandbox validation cannot be mistaken for a successful launch. The parent consumes this exact bounded marker before handing the remaining output stream to the process reader. A failed helper, invalid workspace record, rejected systemd property, or failed preflight aborts execution; there is no `systemd-run --user` or direct-execution fallback.

The helper always hides the Executor and Project Store socket directories, in addition to the policy paths.

## Scope boundary

This system-manager helper is for the production path-free Workspace Executor only. The development Agent path selected by `NEXBRIDGE_EXECUTION_MODE=development` retains its separate user-manager sandbox preflight. This change does not bypass or weaken that development preflight; on hosts where the user manager rejects its required properties, development Agent execution continues to fail closed until that separate development-mode adapter is addressed.

## Root-owned policy

Install the helper at `/usr/local/libexec/nexbridge-executor-sandbox` (root:root 0755), the policy at `/etc/nexbridge/executor-sandbox.json` (root:root 0600), and the sudoers rule at `/etc/sudoers.d/nexbridge-executor-sandbox` (root:root 0440). Run `install-executor-sandbox.sh` as root, then replace the example numeric IDs and paths with the actual dedicated service identities and Project Store paths.

The installer is intentionally first-install-only: it refuses to replace an existing helper or sudoers file. After a reviewed helper change, use the separate `upgrade-executor-sandbox.sh` procedure from a root-owned, non-group/world-writable checkout. First run `--check`, then `--apply`, both with the SHA-256 digest of the reviewed `nexbridge-executor-sandbox` source. The upgrade procedure validates the existing policy and sudoers metadata, refuses to replace the helper while any `nexbridge-workspace-*.service` unit exists, atomically replaces only the helper executable, and verifies the installed digest. It does not change the policy, sudoers rule, or service state. After upgrading, reconcile any pre-existing root registry entries by invoking the new helper as the dedicated Executor identity: `sudo -u nexbridge-executor sudo -n /usr/local/libexec/nexbridge-executor-sandbox --reconcile`. Verify that no workspace scopes or registry entries remain before rerunning trusted-host acceptance. Never use the first-install installer as an upgrade mechanism.

The installer also provisions /var/lib/nexbridge/executor-sandbox-scopes as a root-owned mode-0700 registry. Before invoking systemd-run, the helper creates a root-owned mode-0600 record binding the random process ID, workspace ID, Executor UID, workspace device/inode, and exact transient scope unit. Registry records are not sourced from the Executor SQLite database.

The Executor keeps a duplicate of the authenticated workspace directory FD for the lifetime of each managed process. Stop requests use that same FD and process ID. The root helper checks the registry binding, queries the exact system-manager unit, verifies its UID/GID and KillMode=control-group, checks that its ControlGroup is the expected /system.slice/nexbridge-workspace-<id>.service, and sends SIGTERM to every process in that exact unit. After the bounded grace period it escalates to SIGKILL for the entire control group when needed, then finalizes the unit with systemctl stop. It waits for the unit to become inactive/unloaded and for cgroup.events to report populated 0 before deleting the root registry entry. The Executor publishes a terminal process state only after this helper returns success. A failed or timed-out stop leaves the process record nonterminal.

On Executor startup, --reconcile authenticates SUDO_UID against the configured dedicated Executor account, enumerates only root-owned registry entries, and stops/verifies each registered scope before the SQLite process history is loaded. Only after reconciliation succeeds are persisted running/stopping records restored as interrupted. If reconciliation fails, the Executor fails closed rather than serving requests while old workspace scopes may remain active. This reconciles scopes registered by this helper version; pre-upgrade scopes that were created before root registry support require a separately reviewed host upgrade/cleanup procedure.
The policy binds:

- the dedicated Executor user and primary group
- the Project Store service UID and workspace group/GID
- an explicit project allowlist
- the canonical Project Store `workspaces` and `workspace-records` directories
- protected host paths that must be inaccessible inside the scope

The helper accepts only the fixed `--verify`, authenticated `--stop`, or Executor-authenticated `--reconcile` operation, or a workspace launch with the exact ordered PID/FD/interpreter/package-root arguments, followed by a required validated `--process-id` and the command separator. The launcher supplies a fresh process ID for every launch; the helper rejects requests that omit it before deriving the systemd unit name. It requires `SUDO_UID` to match the configured Executor UID, validates the opened workspace FD and read-only Project Store record, and only executes root-owned trusted system executables. The actual requested command is always launched as the non-root Executor inside the mandatory scope.

The Executor validates that the helper and sudo binaries are root-owned, non-writable executables before exposing its IPC server. The Executor service itself must remain in the host user namespace and must not inherit `NoNewPrivileges=yes`, because it must invoke the narrowly scoped sudo helper. Do not grant the Executor service ambient capabilities or general root commands; `NoNewPrivileges=yes` is applied to every child scope instead. The first package-script or Git operation runs the fixed system-manager preflight against its authenticated workspace before consuming an approval grant. If preflight fails, the grant remains unconsumed and no command is started.

## Acceptance boundary

GitHub CI can validate source contracts, unit tests, and controlled fixtures. It cannot prove that the target Ubuntu system manager accepts and enforces the `BindPaths=/proc/<pid>/fd/<N>:/workspace` mount, all mandatory properties, private tmp, or process-group termination behavior on the actual host.

Production remains **NO-GO** until the installed helper/policy, dedicated account and group membership, system-manager transient service behavior, Landlock behavior, and process stop/cleanup are exercised on the exact target Ubuntu host with commit-bound evidence. CI cannot prove the target systemd version returns the expected transient-unit properties, that systemctl stop empties every descendant cgroup, or that the persistent registry and startup reconciliation behave correctly across real host crashes. Existing installations also need a separately reviewed helper upgrade because the installer is intentionally first-install-only. Until those checks pass, this code remains **NO-GO** for production. No host provisioning, merge, or deployment is included in this code change.

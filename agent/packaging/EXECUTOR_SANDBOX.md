# NexBridge Executor system-manager sandbox

## Active execution path

Production runs `python -m nexbridge_agent.service executor`. Its active path is:

`WorkspacePackageScriptController` / Git operations → `WorkspaceProcessTable` or one-shot Git launcher → `workspace_process_launcher` → root-owned `nexbridge-executor-sandbox` → systemd system-manager scope → `workspace_exec` → Landlock → approved executable.

The helper receives only the Executor PID and an already-open Project Store workspace FD number. It does not accept a project path or caller-supplied systemd properties. It pins the directory through `/proc/<Executor PID>/fd/<N>`, verifies that it is a direct child of the configured Project Store workspace root, checks the read-only `workspace-records/<workspace-id>.json` binding, and confirms that the workspace is assigned to the configured Executor UID and an allowlisted project.

The helper bind-mounts that pinned FD at `/workspace` in a system-manager scope. The command runs as the non-root Executor UID with the workspace group as its primary group. The scope applies:

- `NoNewPrivileges=yes`, `PrivateUsers=yes`, and `ProtectSystem=strict`
- `BindPaths=<pinned workspace FD>:/workspace` and `ReadWritePaths=/workspace`
- `ProtectHome=yes`, `PrivateTmp=yes`, and `PrivateDevices=yes`
- kernel, procfs, namespace, SUID/SGID, realtime, full-cgroup termination, and umask restrictions
- root-policy `InaccessiblePaths` for NexBridge service state and Project Store paths
- a fixed environment with package-manager caches inside the scope's private `/tmp`

The trusted `workspace_exec` launcher opens the fixed `/workspace` working directory and checks the effective scope before adding Landlock: `NoNewPrivileges` must already be active, the process must be in a private user namespace, the root mount must be read-only, `/workspace` and private `/tmp` must be writable mounts, and every protected host directory must be non-traversable. The fixed preflight additionally plants a host-`/tmp` marker and proves it is invisible inside `PrivateTmp`. Only after these checks does the launcher apply Landlock and replace itself with the requested executable. Landlock remains active across `exec`; it permits workspace writes and the scope-private `/tmp`, plus read-only system runtime directories. No shell is introduced by the helper.

Both long-running package scripts and one-shot workspace Git operations use this launcher. The long-running path allocates a cryptographically random process ID before launch. The helper maps that ID to a fixed `nexbridge-workspace-<process-id>.scope` unit name and matching description, then acknowledges the pinned workspace FD before the Project Store FD may be closed. Stop, timeout, normal leader exit, Executor shutdown, and restart recovery signal the complete systemd control group through the same root-owned helper; POSIX process-group signalling is retained only for unmanaged test/development processes. A failed helper, invalid workspace record, rejected systemd property, or failed preflight aborts execution; there is no `systemd-run --user` or direct-execution fallback.

## Scope boundary

This system-manager helper is for the production path-free Workspace Executor only. The development Agent path selected by `NEXBRIDGE_EXECUTION_MODE=development` retains its separate user-manager sandbox preflight. This change does not bypass or weaken that development preflight; on hosts where the user manager rejects its required properties, development Agent execution continues to fail closed until that separate development-mode adapter is addressed.

## Root-owned policy

Install the helper at `/usr/local/libexec/nexbridge-executor-sandbox` (root:root 0755), the policy at `/etc/nexbridge/executor-sandbox.json` (root:root 0600), and the sudoers rule at `/etc/sudoers.d/nexbridge-executor-sandbox` (root:root 0440). Run `install-executor-sandbox.sh` as root, then replace the example numeric IDs and paths with the actual dedicated service identities and Project Store paths.

The policy binds:

- the dedicated Executor user and primary group
- the Project Store service UID and workspace group/GID
- an explicit project allowlist
- the canonical Project Store `workspaces` and `workspace-records` directories
- protected host paths that must be inaccessible inside the scope

The helper accepts only the fixed `--verify` operation, a workspace launch with the exact ordered PID/FD/interpreter/package-root/process-ID arguments, or a bounded `--signal` operation restricted to `TERM` and `KILL`. Signal requests validate the dedicated Executor caller, derive the unit name from the validated process ID, verify the unit description, and use `systemctl kill --kill-whom=all`; no direct `systemctl` sudoers permission is granted. It requires `SUDO_UID` to match the configured Executor UID, validates the opened workspace FD and read-only Project Store record, and only executes root-owned trusted system executables. The actual requested command is always launched as the non-root Executor inside the mandatory scope.

The Executor validates that the helper and sudo binaries are root-owned, non-writable executables before exposing its IPC server. The Executor service itself must remain in the host user namespace and must not inherit `NoNewPrivileges=yes`, because it must invoke the narrowly scoped sudo helper. Do not grant the Executor service ambient capabilities or general root commands; `NoNewPrivileges=yes` is applied to every child scope instead. The first package-script or Git operation runs the fixed system-manager preflight against its authenticated workspace before consuming an approval grant. If preflight fails, the grant remains unconsumed and no command is started.

## Acceptance boundary

GitHub CI can validate source contracts, unit tests, and controlled fixtures. It cannot prove that the target Ubuntu system manager accepts and enforces the `BindPaths=/proc/<pid>/fd/<N>:/workspace` mount, all mandatory properties, private tmp, or process-group termination behavior on the actual host.

Existing active history rows created before deterministic scope identity was introduced have no verifiable scope mapping. Startup fails closed rather than guessing a unit name or signalling a possibly reused PID; those rows require operator reconciliation before upgrading. The Executor history database adds a `scope_managed` column in place. Before invoking the privileged launcher, the Agent durably writes a `starting` reservation containing the random process ID; a crash during launcher startup is therefore recoverable without guessing a PID. A `starting` row with PID zero is a deliberate reservation sentinel, not a live PID. Existing terminal rows remain readable, while legacy active rows without a verifiable scope identity are deliberately not auto-signalled. Production remains **NO-GO** until the installed helper/policy, dedicated account and group membership, deterministic system-manager scope creation, TERM/KILL of all cgroup members (including descendants that create new sessions), restart recovery, Landlock behavior, and process stop/cleanup are exercised on the exact target Ubuntu host with commit-bound evidence. No host provisioning, merge, or deployment is included in this code change.

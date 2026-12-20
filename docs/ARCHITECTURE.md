# Architecture — NexBridge v0.3.4

## Components

1. **Next.js App Router** renders the responsive Project Manager, Git Manager, Bash Paste Console, Process Manager, and folder interface.
2. **Cloudflare Worker** validates separate dashboard/Agent bearer tokens and routes typed messages to a device Durable Object.
3. **Durable Object** maintains the Agent WebSocket and one or more dashboard WebSockets. Dashboard requests are forwarded to the Agent; Agent responses and process output are broadcast to dashboards.
4. **Python Agent** maintains an outbound WebSocket from Ubuntu and discovers non-symlink Node projects directly inside `~/Downloads`.
5. **Project discovery** requires an immediate child folder with a regular `package.json`; it reads scripts and detects framework/package manager.
6. **ProcessManager** runs package scripts, legacy constrained commands, and approved Bash scripts as process groups. It captures stdout/stderr, tracks PID/status/exit code, and supports Stop/Restart.
7. **Git Manager** invokes a bounded set of Git argument arrays for status, fetch, fast-forward pull, stage, commit, push, and branch switching.

## Message protocol

Dashboard → Worker / Agent:

- `get_status` (dijawab langsung oleh Durable Object; tidak diteruskan ke Agent)
- `list_folders`, `create_folder`
- `list_projects`, `list_processes`
- `run_script`, `run_terminal_command`, `run_shell_script`
- `stop_process`, `restart_process`
- `git_status`, `git_action`

Agent → Dashboard:

- `folder_list`, `folder_created`, `projects_list`, `processes_list`
- `process_started`, `process_log`, `process_exit`, `process_stopped`
- `git_status`, `git_result`, `error`

## Bash paste execution

`run_shell_script` carries the pasted script and an approval flag. The Agent normalizes optional Markdown fences/copied shell prompts, checks the 16,000-character limit, resolves the selected project, and requires `approved=true`. It starts `/bin/bash --noprofile --norc -c <script>` using the selected project as the initial working directory. The process uses the standard ProcessManager output stream and lifecycle. Worker WebSocket request messages are limited to 48 KB.

Bash runs as the Ubuntu Agent account. This is not a sandbox: the script may change directories and access any resource permitted to that account. The process is non-interactive; stdin is closed and no PTY is allocated.

## Project and Git boundaries

A selected project must be a non-symlink immediate child of `~/Downloads`, contain a regular `package.json`, and have a Git top-level directory equal to that project before Git Manager operations are accepted. Git actions use fixed argument arrays, fast-forward-only pull, validated branch/message values, and explicit approval for mutation.

## Process lifecycle

Each managed process has a random process ID, PID, project, command kind, command label, working directory, start time, status, and exit code. Processes are created in a new session/process group. Stop sends SIGTERM, waits up to five seconds, then escalates to SIGKILL. Normal Agent shutdown terminates managed process groups. In loopback development, a bounded output tail and process history are kept in Agent memory. In isolated Executor mode, process metadata and the bounded output tail are persisted in a dedicated Executor-owned SQLite database, separate from the approval-grant replay database. Interrupted active records are recovered as failed after an Executor restart. One-shot terminal, Bash, and Git operations remain request-scoped and are not part of the durable managed-process table. Maximum active processes: eight; history: forty records.

## LAN startup lifecycle

`npm run setup:lan` creates separate random tokens and owner-only local configuration files. `npm run start:lan` starts the local Worker/Durable Object relay, Python Agent, and Next.js dashboard, then tails their logs. The browser hostname determines the LAN WebSocket host.

## v0.3.3 connection recovery

Dashboard sends an explicit `get_status` request after the WebSocket opens and polls status every three seconds while connected. DeviceRoom answers from its current Agent socket set. A new authenticated Agent session supersedes a stale Agent WebSocket so stale room state cannot reject reconnection indefinitely. Authentication failures are logged with role and device ID only; secrets are never logged.


## v0.3.4 physical LAN address detection

The launcher no longer trusts only `ip route get 1.1.1.1`, because a VPN, Docker bridge, or other virtual interface can own the default route while the phone reaches the laptop through Wi-Fi. `scripts/detect-lan-address.mjs` enumerates global IPv4 addresses, reads interface state/carrier and sysfs physical/wireless markers, deprioritizes common virtual interfaces, and prefers connected physical Wi-Fi for mobile access, followed by the physical default-route NIC and other physical Ethernet interfaces. It exports all usable physical addresses to Next.js `allowedDevOrigins`, prints each dashboard URL, and supports `NEXBRIDGE_LAN_IP_OVERRIDE` for a specific active interface address. The dashboard continues to derive its WebSocket host from the URL used by the browser, so a phone opening `http://192.168.x.x:3001` connects to `ws://192.168.x.x:8787`.


## Isolated production service boundary (repository templates only)

The production Agent routes user execution through an owner-session Broker and a dedicated Executor. The Agent connects only to the Broker abstract Unix socket; the Broker verifies the Agent UID, prompts through the owner's controlling TTY, and coordinates owner approval. The replacement architecture also requires a separately isolated trusted Project Store / Snapshot Publisher: it alone may read/mutate owner-managed source generations and create immutable snapshots/workspaces. The Broker and Executor communicate with the store through narrowly scoped authenticated IPC using opaque identifiers and typed operations; the Executor never receives arbitrary source paths.

The production Agent receives a root-owned metadata-only mirror bind-mounted over the real project root in its systemd mount namespace. It sees only project names, package.json, lockfile presence markers, and an optional node_modules presence marker; the real project source tree is not mounted into the Agent view. The Executor runs under a separate non-login identity and launches commands only in a unique writable workspace materialized from the owner-approved immutable snapshot. The original source project and immutable snapshot are not writable by Executor; its transient systemd scope exposes only that workspace and its dedicated cache.

Legacy templates are in `deploy/systemd`; they have not been installed and are now explicitly retired because they grant Executor direct source-project access. The legacy provisioning helper's `--apply` mode is disabled. The replacement Project Store service, immutable snapshot capture, snapshot-bound approval, isolated workspaces, atomic publish-after-exit with source-generation conflict detection, grant/revoke lifecycle, and adversarial multi-UID Ubuntu proof remain release blockers. The Product Owner approved that publication occurs once after normal process exit or an owner-requested stop; conflicts retain the workspace without partial writes, while unexpected termination or publisher failure preserves state for recovery. Production remains NO-GO.

# Project Manager & Script Explorer — NexBridge v0.3.2

## Project root

The default root is the current Ubuntu user's `~/Downloads`. Project discovery is non-recursive: only immediate subdirectories are inspected. A discoverable project must contain a regular `package.json` file. Symbolic-link project directories and symbolic-link package manifests are ignored/rejected.

## Metadata shown in the dashboard

- Directory name and package name.
- Framework (best-effort detection from `dependencies` and `devDependencies`).
- Package manager (lockfile first; `packageManager` field next; npm fallback).
- Whether `node_modules/` exists.
- Script name and the corresponding script text from `package.json`.

Framework detection is informational only. It does not change or rewrite the project's scripts.

## Package manager selection

1. `bun.lock` or `bun.lockb` → Bun.
2. `pnpm-lock.yaml` → pnpm.
3. `yarn.lock` → Yarn.
4. Recognized `packageManager` value (`npm`, `pnpm`, `yarn`, `bun`) → declared manager.
5. Otherwise → npm.

The chosen executable must be available in the Agent's PATH. NexBridge does not automatically install missing package managers or project dependencies.

## Running scripts

The dashboard sends only `{ project, script }`. The Agent reopens `package.json` and verifies that the selected script name exists. It then starts the matching package manager with argument arrays equivalent to:

```bash
npm run dev
pnpm run dev
yarn run dev
bun run dev
```

No raw command string is accepted from the dashboard. Before the request is sent, the dashboard displays a confirmation with project name, working directory, command, and a warning that package scripts can execute arbitrary code.

## Process controls

- Start: starts the selected script as a managed process group.
- Stop: sends SIGTERM to the process group and escalates to SIGKILL after five seconds if necessary.
- Restart: stops the selected process and starts the same project's same script again.
- Output: combined stdout/stderr is streamed to the dashboard.
- Status: running, stopping, stopped, completed, failed.
- Limits: eight active processes, forty in-memory history records, one hundred stored output lines per process.

The dashboard can reconnect and re-fetch process state. The Agent sends the last twenty buffered lines for active processes. Process metadata and buffered logs are not persisted to disk and are lost when the Agent restarts.

## Dependency state

The project card reports whether `node_modules/` exists. It is a hint, not a guarantee that the correct dependencies are installed. NexBridge does not install project dependencies automatically during discovery. You may run an approved `npm install` (or package-manager equivalent) from Command Console for a trusted project.


## Related modules in v0.3.2

- Git operations and remote synchronization: [`GIT_MANAGER.md`](GIT_MANAGER.md).
- Project-scoped pasted commands: [`COMMAND_CONSOLE.md`](COMMAND_CONSOLE.md).

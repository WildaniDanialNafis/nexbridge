# NexBridge v0.3.0 — Git Manager & Command Console

## Highlights

- Adds local Git repository status and controlled GitHub synchronization operations.
- Adds project-scoped Command Console for one-command execution with live managed-process output.
- Extends process metadata with execution kind and restart information.
- Maintains v0.2.0 Project Discovery, Script Explorer, folder operations, and Process Manager.

## Git Manager

Displays branch/upstream, ahead/behind counts, working-tree changes, remotes, and recent commits. Includes Fetch, fast-forward-only Pull, Stage all, Commit, Push, and Switch branch. Mutating actions require confirmation.

## Command Console

Accepts one supported command per execution. It is not a fully interactive shell/PTY. No shell chaining, pipes, redirects, expansions, absolute paths, parent traversal or `sudo`. Commands are launched with `shell=False` from the selected project root. Long-running commands are managed by the same process supervisor.

## Validation

- ESLint: PASS
- Next.js production build and TypeScript: PASS
- Bridge tests: 6/6 PASS
- Python Agent tests: 23/23 PASS
- Real-device and GitHub integration: pending manual acceptance on the target laptop/phone.

## Upgrade notes

This is a full archive intended for clean installation. Back up any existing `nexbridge` folder and preserve local secrets if you need to roll back. The setup step generates fresh local tokens; do not copy secret files into a shared archive.

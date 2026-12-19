# AI Agent Rules — NexBridge

These rules apply to ChatGPT, Codex, Claude, automated coding agents, and human contributors using AI assistance.

## Authority

- The user is the Product Owner and final authority on product scope and behavior.
- Agents may inspect, analyze, plan, implement, and test only within the explicitly authorized task.
- Do not interpret a request to investigate or fix one issue as permission for unrelated refactoring or feature redesign.
- No commit, push, PR creation, merge, production deployment, deletion, secret rotation, or scope expansion without separate explicit authorization.

## Mandatory reading

Before changing code, read:
1. Root `GOLDEN_BASELINE.md`.
2. `docs/BASELINE_PROTECTION.md`.
3. `docs/CHANGE_CONTROL.md`.
4. `docs/FEATURE_COMPATIBILITY.md`.
5. `docs/REGRESSION_TEST_PLAN.md`.
6. Relevant architecture, security, and feature documentation.

For Next.js work, also follow the Next.js agent guidance in root `AGENTS.md` and the installed version's local documentation.

## Safe working method

1. Inspect branch, commit, worktree, and uncommitted changes before editing.
2. Preserve all existing local changes; never reset, clean, stash, overwrite, or discard user work without permission.
3. Confirm the task's scope and identify protected surfaces.
4. Make the smallest isolated patch.
5. Review the diff for unintended behavior, API, protocol, UI, configuration, and dependency changes.
6. Run the required tests and report observed evidence.
7. Stop if a regression appears; do not mask it by weakening tests or changing expected behavior without approval.

## Reporting

Use exact statuses: **PASS**, **FAIL**, **BLOCKED**, **NOT RUN**. Distinguish build success, unit tests, integration tests, and manual acceptance. State the commit SHA tested. List warnings and known limitations; do not call a release production-ready without the applicable production security and operational evidence.

## Prohibited shortcuts

- Do not silently alter the Personal architecture or move execution/project data to the cloud.
- Do not weaken authentication, authorization, approval, validation, or audit behavior to make a demo pass.
- Do not expose secrets or claim a token is safe because the repository is private.
- Do not assume that a successful deployment proves application-level functionality.
- Do not update the Golden Baseline reference without explicit Product Owner acceptance.

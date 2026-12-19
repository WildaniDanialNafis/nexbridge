# Change Control

Every code change must have a bounded scope and preserve the Golden Baseline unless the Product Owner explicitly approves a behavior change.

## Required change record

Before implementation, record:
- **Goal:** the specific problem or user outcome.
- **Scope:** exact areas/files expected to change.
- **Protected surfaces:** features, protocols, workflows, and deployment paths that may be affected.
- **Non-goals:** what must not change.
- **Compatibility:** how existing users, stored data, local Agent, and staging deployment continue to work.
- **Tests:** automated and manual checks required.
- **Rollback:** how to return to the last known-good version.

For small changes, these fields may be written in the PR description. Do not create process overhead unrelated to the risk.

## Approval levels

| Change type | Approval required |
|---|---|
| Documentation-only, no behavior change | Normal task authorization |
| Internal refactor with proven identical behavior | Product Owner task scope; regression proof |
| New additive feature isolated from existing flows | Product Owner approval of scope |
| Change to protected UX, protocol, auth, approval, Agent lifecycle, project execution, or deployment model | Explicit Product Owner approval before implementation |
| Remove/replace a working feature or introduce a breaking migration | Explicit approval and migration/rollback plan |
| Merge, production deployment, secret rotation, destructive action | Separate explicit authorization |

Approval to investigate or prepare a proposal is not approval to implement, merge, or deploy.

## Implementation rules

- Prefer the smallest isolated change.
- Preserve existing API/message shapes unless a versioned compatibility plan is approved.
- Do not mix unrelated refactors, dependency upgrades, formatting sweeps, and feature work.
- Do not use placeholder full-file replacements.
- Do not remove tests because they fail after a change; investigate the regression.
- Keep credentials out of source, fixtures, screenshots, and logs.
- Do not change Cloudflare production resources or deploy production as part of staging work.

## Pull request requirements

Every PR must state:
1. What changed and why.
2. Which protected features were inspected.
3. Evidence for each required test (PASS / FAIL / BLOCKED / NOT RUN).
4. Any known limitations or tests not run.
5. Rollback procedure.
6. Whether the change is documentation-only, code, configuration, or infrastructure.

No claim of PASS without an actual result. No claim of end-to-end validation based only on compilation or unit tests.

## Completion

A change is not complete merely because it builds. It is complete when scope, regression evidence, review, and the separately authorized delivery step are all satisfied.

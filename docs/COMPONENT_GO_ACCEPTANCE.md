# NexBridge Component GO Acceptance

## Decision model

Runner, Agent, and Executor each have an independent component result. The system integration result is separate. Production GO requires all four results to be PASS for the exact same 64-character candidate SHA. BLOCKED, FAIL, NOT RUN, missing evidence, or SHA mismatch means NO-GO.

## Runner GO

Executed only by the owner-gated trusted workflow on the protected `main` branch and self-hosted Linux runner. It verifies:
- GitHub reports `RUNNER_ENVIRONMENT=self-hosted` and the expected runner name.
- The expected repository runner systemd service is active.
- The service user, live process UID, and current job UID agree.
- The job checkout SHA equals the dispatched candidate SHA.

A GitHub-hosted runner cannot satisfy Runner GO.

## Agent GO

Executed on the trusted Ubuntu host using the candidate checkout:
- The complete Python Agent test suite runs with warnings treated as errors.
- JUnit must contain at least one test and zero failures, errors, or skipped tests.
- HOST-001 and HOST-002 must PASS, proving the provisioned Agent identity and host access boundary.

This is target-host execution evidence, not merely the GitHub-hosted Python job.

## Executor GO

Requires HOST-003 through HOST-010 to PASS from the pinned root-owned host acceptance controller. These exercise real descriptor transfer, descriptor boundaries, Landlock, source/workspace isolation, filesystem crossing, process-tree termination, systemd recovery, and fail-closed behavior on the target host.

No direct execution fallback, reduced sandbox, or source-text assertion can substitute for these cases.

## Integration GO

Requires all ten HOST cases and the target-host Agent suite to PASS. The existing GitHub-hosted full service-graph E2E remains an additional candidate-bound regression gate; it does not replace target-host evidence.

## Evidence contract

`component-go-evidence.json` records:
- schema version, repository, exact candidate SHA, UTC timestamp;
- independent Runner, Agent, Executor, and integration statuses;
- evidence paths/digests and the HOST Test IDs used by each component.

`scripts/validate-component-go-evidence.mjs` validates schema and provenance. The `--require-go` mode rejects any component that is not PASS. The trusted-host workflow creates the report only after all component checks succeed and uploads it beside the host acceptance report. Production Readiness imports and validates this report; PR events remain BLOCKED for target-host component GO.

## Safety boundary

This acceptance runs only through the owner-gated workflow on `main`. It does not provision identities, install or restart production services, modify the root-owned controller, or deploy. The Runner service is inspected read-only. Agent tests use the existing disposable test fixtures. Executor checks remain confined to the existing root-controller fixture.

# Regression Test Plan

## Rule

A change must run the relevant automated checks and manual acceptance checks for every affected protected surface. If a required check cannot run, report **BLOCKED** or **NOT RUN**; do not infer success.

## Test layers

### 1. Static and build checks

Run the repository's current supported QA command (currently documented as `npm run qa:local`) and capture:
- dependency/install preflight;
- lint, including warning count;
- TypeScript/production build;
- bridge and URL/configuration tests;
- Worker/Relay tests and configuration validation;
- Python Agent tests;
- shell syntax checks for touched scripts.

If the command's contents or scripts have changed, inspect `package.json` first and report exactly what ran.

### 2. Cloud staging integration

When a change touches Dashboard, Worker, Relay, deployment workflows, or authentication:
- validate staging configuration and secret presence without printing secret values;
- deploy only to staging, and only when separately authorized;
- verify Dashboard responds at the configured staging URL;
- verify Relay accepts the expected Agent and Dashboard roles;
- verify the Ubuntu Agent establishes outbound WSS;
- verify the Dashboard shows the correct device as online;
- inspect logs for errors while confirming that no credentials are logged.

A successful build or workflow job alone is not end-to-end proof.

### 3. Functional smoke tests

When the corresponding feature is affected, verify:
- device online/offline status and reconnect;
- project/folder listing and project selection;
- script execution and realtime stdout/stderr;
- process status, stop, restart, and exit code;
- Git status and explicitly approved Git actions;
- command approval and rejection paths;
- error handling for malformed, oversized, unauthorized, and stale requests;
- existing LAN development startup and browser-to-Relay host selection when LAN code is touched.

Do not run destructive commands against real user projects as a smoke test.

## Accepted evidence record — 2026-12-19

| Check | Result | Evidence / scope |
|---|---|---|
| Original Cloudflare staging deployment | PASS | [Workflow run #6](https://github.com/WildaniDanialNafis/nexbridge/actions/runs/50462092369); Dashboard and Relay deployment succeeded. |
| Dashboard availability | PASS | Product Owner confirmed staging Dashboard is visible. |
| Agent device presence | PASS | Product Owner confirmed `ubuntu-main` shows ONLINE. |
| Agent outbound WSS | PASS | Running Agent process environment used the staging WSS URL and its TCP/TLS connection to Cloudflare was observed; Dashboard ONLINE and E2E acceptance provide the stronger application-level evidence. |
| Dashboard-to-Agent command execution | PASS | Product Owner confirmed `npm run dev` successfully ran for the local Birthday Card project through NexBridge. Local approval remained in place. |
| Local automated QA | PASS | `npm run qa:local` on source commit `013c4b6328c5498e206d60b3215c5b878c00a68e7a3850b818d23414b87e7816`: 46/46 automated tests; lint without warnings; TypeScript and production build passed. |
| GitHub main QA | PASS | [Workflow run #17](https://github.com/WildaniDanialNafis/nexbridge/actions/runs/50464904015). |
| Full reconnect and failure-path matrix | NOT RUN | Not part of the confirmed smoke test. |
| Production security / sandboxed execution | BLOCKED | Agent was observed in DEVELOPMENT (unsandboxed) mode; production security is not established. |
| Cloudflare redeployment from source commit `013c4b6` | NOT RUN | No deployment after original workflow run #6 is claimed here. |

## Required result format

| Check | Result | Evidence |
|---|---|---|
| Check name | PASS / FAIL / BLOCKED / NOT RUN | Command, workflow URL, log excerpt, or manual observation |

Every result must be based on an observed execution. Record environment, commit SHA, and date. Separate automated test evidence from manual acceptance.

## Baseline reference

The original immutable staging anchor is commit `50022e193b2e8728b5ee8f045b4c949c056700ecbd195b1d61d370a2248e73e4`; the accepted application source/QA revision is `013c4b6328c5498e206d60b3215c5b878c00a68e7a3850b818d23414b87e7816`. See [GOLDEN_BASELINE.md](../GOLDEN_BASELINE.md) for provenance and limitations. Do not backdate later test results into the original staging deployment record.

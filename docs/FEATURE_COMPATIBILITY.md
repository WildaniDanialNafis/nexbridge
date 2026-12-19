# Feature Compatibility Contract

This document defines behavior that future changes must preserve. If implementation details differ from this contract, stop and reconcile the discrepancy against the Golden Baseline before changing code.

## Deployment and connectivity

- Canonical Personal model: Dashboard and Relay run in Cloudflare; Agent and project files remain on the user's Ubuntu machine.
- The Agent opens an outbound secure WebSocket connection to the configured Relay.
- The Dashboard connects to the configured Relay and identifies the intended device.
- A connected Agent must be reflected in Dashboard device/connection status.
- Reconnect and replacement of stale Agent sessions must not leave the Dashboard falsely offline.
- Staging and production configuration must remain distinct. Never point a staging workflow at production resources by default.
- Local LAN startup remains a development workflow and must not be silently conflated with cloud staging.

## Local project and execution ownership

- The Agent discovers and operates on local projects; cloud services do not become the owner of local project files.
- Existing project path restrictions, Git repository checks, process lifecycle controls, and explicit approval gates must not be weakened.
- A Dashboard request must not cause an unapproved local command to execute.
- Process output, stop/restart behavior, and exit status must remain coherent for the initiating project and process.
- The accepted smoke-test path includes Dashboard command delivery to the local Agent and successful, locally approved execution of `npm run dev` in the Birthday Card project (2026-12-19). Preserve this path.

## Protocol compatibility

- Treat message names, required fields, request identifiers, device routing, response correlation, and authentication roles as public internal contracts.
- Do not rename or repurpose message types or fields without a compatibility strategy.
- Unknown or malformed messages must fail safely; they must not trigger arbitrary execution.
- Keep request-size and validation boundaries intact unless an explicitly reviewed change establishes safe replacements.
- A protocol change must include tests for old and new clients during the transition, or a documented coordinated upgrade when dual compatibility is impossible.

## Authentication and approval

- Dashboard and Agent credentials have separate purposes and must remain distinct.
- Never place raw secrets in logs, URLs, committed files, browser-visible diagnostics, or test snapshots.
- Do not bypass local approval, one-time grants, request binding, or existing validation.
- Do not mark remote access as production-ready by toggling a configuration flag without completing the required security design and review.

## User experience

- Preserve the established Dashboard workflows and their connection/status feedback.
- Keep actions, loading states, errors, process logs, and completion status consistent with actual Agent/Worker results.
- Avoid changing labels, navigation, interaction order, or defaults as incidental cleanup.
- Additive UI must not hide, disable, or intercept existing controls.

## Evidence status

The 2026-12-19 acceptance confirms Dashboard visibility of `ubuntu-main` as ONLINE, outbound WSS connectivity, and one successful approved Dashboard-to-Agent command execution (`npm run dev` in Birthday Card). It does not establish all process-control, reconnect, malformed-request, failure-path, or production-security scenarios. Mark unverified behavior as NOT RUN or BLOCKED until tested.

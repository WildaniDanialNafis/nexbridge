# NexBridge CI and Cloudflare Deployment — Implementation Plan

Spec: `docs/superpowers/specs/2026-12-18-nexbridge-ci-cloudflare-deployment-design.md`

## Global constraints

- Work only on `ci/cloudflare-testing-deployment`; never write to `main`.
- Preserve application behavior and existing local QA scripts.
- No production credentials in source or CI pull-request jobs.
- No production deploy during implementation.
- Dashboard deployment must remain blocked until hostname-based Cloudflare Access is configured.
- Do not set or claim `NEXBRIDGE_DASHBOARD_ACCESS_READY` on the user's behalf.

## Task 1 — Add CI workflow

Files:
- Create `.github/workflows/ci.yml`.

Steps:
1. Trigger on pull requests targeting `main` and pushes to `main`.
2. Pin the runner toolchain to Node.js 24 and Python 3.12.
3. Run `npm ci`, `npm run qa:local`, and `npx opennextjs-cloudflare build`.
4. Run Wrangler dry-run validation for `wrangler.jsonc` and `worker/wrangler.toml`.
5. Keep this job credential-free and read-only against Cloudflare.

Expected:
- The workflow is valid YAML and uses supported GitHub Actions.
- The workflow has no production secrets.
- All existing QA and Cloudflare build checks run in one job.

## Task 2 — Add gated deployment workflow

Files:
- Create `.github/workflows/deploy-cloudflare.yml`.

Steps:
1. Trigger only via `workflow_dispatch`.
2. Download the selected commit archive via the GitHub API instead of `actions/checkout` (SHA-256 repository compatibility).
3. Offer `relay`, `dashboard`, or `both` as the target.
4. Require an explicit production confirmation and reject dispatches from any ref other than `main`.
5. Put deploy jobs behind the GitHub `production` Environment, restrict dispatch to `main`, and require `NEXBRIDGE_REMOTE_ACCESS_SECURITY_READY=true` for both Workers.
6. Deploy relay using Wrangler and set `AGENT_TOKEN` and `DASHBOARD_TOKEN` as Worker secrets.
7. Add a dashboard readiness gate that fails unless `NEXBRIDGE_DASHBOARD_ACCESS_READY=true`.
8. Build/deploy the dashboard with the required public build variables sourced from Environment secrets.
9. Keep all credentials out of logs and source.

Expected:
- No push or pull-request event can deploy production.
- Dashboard target cannot deploy unless Access readiness is explicitly configured.
- Relay and dashboard can be selected independently.

## Task 3 — Disable the dashboard workers.dev endpoint

Files:
- Update `wrangler.jsonc`.

Steps:
1. Set `workers_dev` to `true` so the dashboard has a workers.dev hostname that can be protected by hostname-based Cloudflare Access.
2. Preserve the existing Worker name, entrypoint, compatibility date, flags, and asset binding.
3. Require a hostname-based Cloudflare Access application for the dashboard hostname before public dashboard traffic is available. A custom domain is optional.

Expected:
- The dashboard workers.dev hostname is published only after the hostname-based Cloudflare Access application is configured and the readiness gate is enabled.
- Wrangler dry-run still validates the configuration.

## Task 4 — Document Cloudflare setup and release verification

Files:
- Create `docs/CLOUDFLARE_DEPLOYMENT.md`.

Steps:
1. Document GitHub Environment secrets and variables.
2. Document relay Worker secrets and endpoint configuration.
3. Document hostname-based Cloudflare Access setup for dashboard workers.dev (custom domain optional).
4. Explain the readiness flag and why it must only be enabled after Access protection is tested.
5. Document deployment selection and non-destructive smoke tests.
6. Clearly state that CI/dry-run does not deploy production.

Expected:
- A project owner can configure the Cloudflare and GitHub prerequisites without exposing secrets.
- The instructions do not imply that a successful Worker deployment automatically secures the dashboard.

## Task 5 — Verify through GitHub Actions

Steps:
1. Open a pull request from this branch to `main`.
2. Confirm the CI workflow starts.
3. Inspect every job and fix failures without bypassing checks.
4. Re-run CI after fixes.
5. Review the final diff and workflow run evidence.

Expected:
- The PR CI run is green.
- No production deployment has occurred.
- The PR remains unmerged pending owner review and Cloudflare account configuration.

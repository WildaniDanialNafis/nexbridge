# NexBridge Golden Baseline

> **Current Golden Baseline — accepted 2026-12-21**
>
> - Repository: `WildaniDanialNafis/nexbridge`
> - Canonical branch: `main` (protected)
> - Immutable baseline commit: `642bc3225d8f2ebc0d180da5b04e716fc565448850a242c04cf2d42a742174c3`
> - Establishing change: [PR #72](https://github.com/WildaniDanialNafis/nexbridge/pull/72), merged
> - Branch inventory after cleanup: `main` only; no other remote branches
> - Production deployment: **not performed**
>
> This commit is the accepted comparison point for future development. Do not amend, reset, rebase over, force-push, or otherwise rewrite it. Do not silently replace this baseline. Any future baseline change requires explicit Product Owner acceptance after evidence-based validation.

## Current engineering and readiness evidence (2026-12-21)

The accepted baseline is the consolidated result of PR #72. The recorded final validation evidence for that consolidation is:

- GitHub PR readiness: [workflow run](https://github.com/WildaniDanialNafis/nexbridge/actions/runs/50767195504) — 24/24 check runs passed, zero annotations.
- Production Readiness: 11/11 jobs passed.
- Readiness ledger: 141/141 PASS, 0 FAIL, 0 BLOCKED, 0 NOT RUN.
- Test suite: 538 testcases, 0 failures, 0 errors, 0 skipped.
- ESLint: 0 warnings.
- Local QA suite: passed.
- Dependency audit: no unresolved moderate-or-higher vulnerabilities.

These results support the engineering/readiness baseline represented by the pinned commit. They do not mean the application has been deployed to production or that a production deployment has been approved.

## Baseline invariants and change control

1. Treat the pinned commit above as the immutable regression-comparison point.
2. Keep `main` as the canonical integration branch. It is currently marked protected by GitHub.
3. Deliver subsequent code changes through pull requests; do not push routine implementation directly to `main`.
4. Require relevant CI, security, regression, and readiness checks to pass before merge. A skipped, blocked, missing, or warning-producing required check is not a PASS.
5. Compare behavior and test outcomes against this baseline. Any regression must be explained and resolved or explicitly accepted by the Product Owner.
6. Do not rewrite history, force-push, reset, or silently replace the baseline.
7. A new Golden Baseline requires explicit Product Owner acceptance after review of complete validation evidence.
8. Staging and production deployment are separate from this source baseline. No production deployment is authorized by this record.

Follow the repository's detailed controls:
- [Baseline protection](docs/BASELINE_PROTECTION.md)
- [Change control](docs/CHANGE_CONTROL.md)
- [Feature compatibility contract](docs/FEATURE_COMPATIBILITY.md)
- [Regression test plan](docs/REGRESSION_TEST_PLAN.md)
- [AI agent rules](docs/AI_AGENT_RULES.md)

---

## Historical operational staging baseline (2026-12-19)

The following record is retained as historical evidence and is not replaced by the newer engineering baseline.

**Status:** Accepted operational Golden Baseline  
**Accepted:** 2026-12-19  
**Repository:** `WildaniDanialNafis/nexbridge`  
**Application source commit:** `013c4b6328c5498e206d60b3215c5b878c00a68e7a3850b818d23414b87e7816`  
**Original immutable staging anchor:** `50022e193b2e8728b5ee8f045b4c949c056700ecbd195b1d61d370a2248e73e4`  
**Baseline PR:** [#36](https://github.com/WildaniDanialNafis/nexbridge/pull/36)  
**Original staging deployment workflow:** [run #6](https://github.com/WildaniDanialNafis/nexbridge/actions/runs/50462092369)  
**Latest main QA workflow:** [run #17](https://github.com/WildaniDanialNafis/nexbridge/actions/runs/50464904015)

## Accepted operational state (2026-12-19)

The Product Owner confirmed the following live acceptance checks:

- Cloudflare staging Dashboard is reachable and displays device `ubuntu-main` as **ONLINE**.
- The local Ubuntu Agent connects to the staging Relay using outbound WSS.
- Dashboard-to-Agent command delivery works.
- The Product Owner successfully ran `npm run dev` for the local Birthday Card project through NexBridge, with the existing local approval flow.
- Local NexBridge `npm run qa:local` passed on application source commit `013c4b6`: 46/46 automated tests, lint without warnings, TypeScript and production build passed.
- Local Git working tree was clean after QA-generated `next-env.d.ts` output was restored.

These checks establish an accepted **operational staging baseline**, including a real end-to-end local command execution smoke test. They do not establish every process-control, reconnect, failure-path, or production-security scenario.

## Source and deployment provenance

Keep these revisions distinct:

- **Current application source / local Agent / QA:** `013c4b6328c5498e206d60b3215c5b878c00a68e7a3850b818d23414b87e7816` (`main`, PR #38).
- **Last confirmed Cloudflare staging deployment:** workflow run #6, associated with original anchor `50022e193b2e8728b5ee8f045b4c949c056700ecbd195b1d61d370a2248e73e4`.
- No later Cloudflare deployment is claimed by this record. The successful local E2E smoke test does not prove that Cloudflare services were redeployed from `013c4b6`.

The original `50022e1` commit remains an immutable historical comparison point. The accepted operational baseline now additionally records the verified application source revision `013c4b6` and the Product Owner's subsequent live acceptance.

## Canonical Personal architecture

- Cloudflare hosts the Dashboard and Relay.
- The Python Agent and user projects remain on the user's Ubuntu computer.
- The Agent initiates an outbound WSS connection to the Relay; inbound port forwarding is not required.
- Device ID: `ubuntu-main`.
- Staging Dashboard: [nexbridge-dashboard-staging.wildani25520010.workers.dev](https://nexbridge-dashboard-staging.wildani25520010.workers.dev)
- Staging Relay: `wss://nexbridge-relay-staging.wildani25520010.workers.dev`.

Secrets and tokens are never documented here. Keep them in designated secret stores or local protected files; never paste them into Git, issues, logs, or chat.

## Security status and explicit limitations

- **Development execution mode remains a known limitation:** the Agent was observed reporting `DEVELOPMENT (unsandboxed)`, meaning commands run as the Linux user without the systemd filesystem sandbox.
- Local terminal approval remains required; do not bypass it.
- Production security and production readiness are **NOT ESTABLISHED** by this baseline.
- Do not set `NEXBRIDGE_REMOTE_ACCESS_SECURITY_READY=true` as a substitute for completing and validating the security design.
- Do not infer current WebSocket health solely from a TCP socket; use Dashboard status and a real approved command smoke test.

## Baseline protection

The original anchor commit is immutable: do not rewrite, amend, reset, or force-push it. Preserve the accepted operational behavior and provenance above.

All future work must follow:
1. [Baseline protection](docs/BASELINE_PROTECTION.md)
2. [Change control](docs/CHANGE_CONTROL.md)
3. [Feature compatibility contract](docs/FEATURE_COMPATIBILITY.md)
4. [Regression test plan](docs/REGRESSION_TEST_PLAN.md)
5. [AI agent rules](docs/AI_AGENT_RULES.md)

A documentation-only change does not authorize application changes, merge, or deployment. The Product Owner retains final approval.

# NexBridge Local Readiness Testing

**Purpose:** Run the repository's automated regression suites on the supported local Linux host and preserve an honest distinction between local test results and Production GO.

## 1. Prepare the checkout

Use the exact branch/commit under review. The working tree must be clean before testing so the recorded candidate SHA is unambiguous.

```bash
git status --short
git rev-parse HEAD
npm ci --strict-allow-scripts
```

The repository currently keeps Playwright outside the application dependency manifest. Install the pinned browser runner without changing package.json or package-lock.json:

```bash
npm install --no-save --package-lock=false @playwright/test@1.57.0
npx playwright install chromium
```

For Python Agent tests, use the project's existing Agent virtual environment when available. Otherwise install the dependencies declared in `agent/requirements.txt` in `agent/.venv`; do not install packages globally merely to make the test command pass.

## 2. Run the complete local automated suite

```bash
npm run test:readiness:local
```

The runner executes, in order:

1. Repository installation verification.
2. TEST-RUN architecture contract validation.
3. Canonical registry schema validation.
4. Decision engine, registry, collection-manifest and evidence-ledger contract tests.
5. ESLint with `--max-warnings=0`.
6. Next.js production build and TypeScript validation.
7. Bridge regression tests.
8. Worker unit and Wrangler configuration tests.
9. Python Agent pytest discovery, full pytest suite, warning-strict compilation and unittest compatibility tests.
10. Worker integration tests against the local Wrangler runtime.
11. Dashboard browser, accessibility and Dashboard-to-Relay E2E tests, when Playwright is installed.

The runner does not stop at the first failing suite. It prints each suite's PASS/FAIL/BLOCKED result and a final summary.

Exit codes:
- `0`: every automated suite in the declared local scope passed.
- `1`: one or more executed suites failed.
- `2`: no executed suite failed, but one or more required capabilities/harnesses remain blocked or unavailable.

A blocked result is not a pass. Preserve the full terminal output when reporting results.

## 3. Target-host acceptance

After the automated suite, follow [PRODUCTION_READINESS_HOST_TESTS.md](./PRODUCTION_READINESS_HOST_TESTS.md) on the actual supported Ubuntu host. Record the exact candidate SHA, hostname/OS/architecture, start/end timestamps, commands, exit codes and raw supporting evidence for each HOST-* case. Keep secrets, access tokens and private project contents out of the evidence bundle.

Do not substitute a GitHub-hosted Ubuntu runner for target-host evidence. Do not run destructive, deployment, or production-resource tests as part of this procedure.

## 4. Interpreting the decision

- TEST-RUN contract tests validate the evaluator and its negative controls. They do not prove that the 141 production requirements have been executed.
- The current canonical registry intentionally has no verified requirement mappings. Unmapped requirements remain NOT RUN / NO-GO; do not add IDs to test names merely to satisfy a validator.
- Dashboard-to-Relay E2E uses a simulated Agent. It does not prove the complete Agent → Broker → Project Store → Executor service graph.
- The controlled target-host acceptance fixture and full service-graph E2E harness are still separate production-readiness gaps. The local runner reports these as BLOCKED while they remain absent.
- A green local suite is evidence for the executed local scope only. Production GO requires complete Critical/High requirement mappings and evidence, the full service graph, target-host acceptance, and the independent release decision.

## 5. Report results

When sharing results, include:

- Candidate SHA and `git status --short`.
- Full output from `npm run test:readiness:local`.
- Any failed test's complete assertion/traceback, not only the summary line.
- For HOST-* cases, the corresponding raw evidence and attestation metadata.

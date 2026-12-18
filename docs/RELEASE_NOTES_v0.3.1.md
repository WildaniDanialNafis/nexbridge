# NexBridge v0.3.1 — Installation & QA Reliability Fix

## Changes

- Corrects the ESLint command to lint the project explicitly with `eslint .`.
- Adds installation preflight checks that detect incomplete `node_modules` and print recovery instructions instead of failing later with `next: not found`. LAN startup additionally checks Wrangler.
- Applies the preflight before local QA and LAN startup.
- Makes Python Agent tests prefer the Agent virtual environment while accepting a compatible system `websockets` package when available.
- Adds Worker JavaScript syntax and Wrangler TOML parsing to the local QA sequence.
- Updates Ubuntu setup instructions to explain npm install-script approval and to wait for `npm install` to finish.

## Preserved functionality

All v0.3.0 functionality remains: project discovery, package script explorer, managed dev processes, Git Manager, and the restricted project-scoped Command Console.

## QA results in the build environment

- Dependency-independent ESLint: PASS.
- Next.js production build and TypeScript: PASS.
- Bridge tests: 6/6 PASS.
- Python Agent tests: 23/23 PASS.
- Worker JavaScript syntax: PASS.
- Wrangler TOML syntax: PASS.
- Combined `npm run qa:local`: PASS.

A clean dependency installation, Wrangler runtime startup, mobile LAN session, and real GitHub authentication must still be verified on the target Ubuntu laptop. The build environment did not have registry network access, so it could not reproduce a fresh install of Wrangler/OpenNext dependencies.

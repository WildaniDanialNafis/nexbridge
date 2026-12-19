# Baseline Protection Policy

## Purpose

Prevent a future feature, refactor, dependency update, agent-generated patch, or deployment change from silently breaking behavior that already works in NexBridge.

## Protected references

Two references are deliberately distinguished:

- **Original immutable staging anchor:** `50022e193b2e8728b5ee8f045b4c949c056700ecbd195b1d61d370a2248e73e4`. This records the initial successful Cloudflare staging deployment and must never be rewritten.
- **Accepted operational application source:** `013c4b6328c5498e206d60b3215c5b878c00a68e7a3850b818d23414b87e7816` on `main`, accepted 2026-12-19 after local QA and Product Owner-confirmed Dashboard-to-Agent execution of Birthday Card's `npm run dev`. See [Golden Baseline](../GOLDEN_BASELINE.md).

Do not move either reference merely because newer code exists. A future baseline revision requires explicit Product Owner acceptance after evidence-based validation, with source and deployment provenance recorded separately.

## Protected architecture and behavior

1. **Personal deployment model:** cloud Dashboard + cloud Relay; local Ubuntu Agent + local project files.
2. **Connection direction:** Agent initiates outbound WSS to Relay. No inbound port forwarding is a prerequisite.
3. **Identity and routing:** device identity and Dashboard/Agent roles remain distinct; messages must reach the intended device/session.
4. **Connection lifecycle:** successful Agent connection, Dashboard status visibility, reconnect behavior, and stale-session handling must not regress.
5. **Local ownership:** projects and execution remain on the user's computer; do not silently move project files or execution into Cloudflare.
6. **Approval boundary:** local terminal approval and existing authorization checks must not be bypassed, weakened, or made implicit.
7. **Existing workflows:** project discovery, script/process controls, Git Manager, and the existing LAN development workflow must remain compatible when a change touches them.
8. **Secrets:** never expose, log, commit, or copy tokens and credentials into documentation or client-visible output.

The repository's existing LAN development workflow is a development capability. It is not a replacement for the selected Personal cloud staging architecture.

## Freeze rule

Treat protected behavior as frozen by default. Do not change, remove, rename, reorder, weaken, or reinterpret it as incidental cleanup.

A change to protected behavior requires:
- a written reason and user-visible impact;
- explicit Product Owner approval before implementation;
- a compatibility plan and regression tests;
- a rollback plan;
- fresh evidence after implementation.

A bug fix that restores the documented baseline is allowed within the approved task scope, but it must not become an excuse for unrelated redesign.

## Stop conditions

Stop and report **BLOCKED** instead of guessing if:
- the current behavior cannot be established;
- a requested change conflicts with this policy;
- a protocol or data migration is not backward-compatible;
- a required regression test is missing or cannot run;
- a deployment could replace a known-good staging version without approval.

Do not claim that Markdown alone technically prevents code changes. This policy is a mandatory engineering and review gate; enforce it with branch protection, required CI checks, and code-owner review where repository settings permit.

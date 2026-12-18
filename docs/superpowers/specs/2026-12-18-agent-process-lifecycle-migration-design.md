# Agent Process Lifecycle Migration — Design

Date: 2026-12-18
Status: partial implementation; production remains NO-GO

## Problem

The Agent previously had a production direct-subprocess guard, but its process lifecycle messages were not connected to the Broker process RPC added in the preceding milestone. Production package-script execution therefore failed closed without a usable isolated process path.

## Goal

Migrate package-script lifecycle messages to the existing Agent → Broker → Executor RPC:

- `run_script` calls Broker `start`; owner approval and one-time grant handling remain entirely inside Broker → Executor.
- `list_processes` calls Broker `list` for the Agent's explicitly configured project discovery set.
- A bounded Agent polling task calls Broker `read` using monotonically advancing output sequence cursors and emits existing `process_log` / `process_exit` WebSocket events.
- `stop_process` calls Broker `stop`; owner approval is required at the Broker.
- `restart_process` is two independent Broker operations, stop then start, with distinct replay-protected request IDs.
- Production startup requires explicit `NEXBRIDGE_BROKER_SOCKET`, `NEXBRIDGE_BROKER_UID`, and comma-separated `NEXBRIDGE_BROKER_PROJECTS`. The project list is only a client-side discovery filter; Broker and Executor allowlists are authoritative.

## Security invariants

1. The Agent never creates, reads, stores, receives, or forwards an HMAC grant.
2. The Agent connects only to the Broker socket and verifies its peer UID through the existing client transport.
3. Start/stop owner approval and grant consumption remain at Broker/Executor.
4. Process IDs and output cursors are opaque/validated by the Executor boundary; read is project-bound.
5. Restart cannot reuse one request ID for both mutations and cannot bypass either approval.
6. Missing Broker configuration, Broker outage, invalid response, or rejected RPC fails closed.
7. Terminal, Bash, and Git operations remain blocked in production until their own explicit migration is implemented. No direct Agent subprocess fallback is permitted.
8. Development mode retains its existing local subprocess behavior.

## Deliberate non-goals

- Migrating terminal, Bash, and Git execution paths in this milestone.
- Broker/Executor systemd service entrypoints or credential provisioning.
- Separate Linux service UIDs and filesystem ACL provisioning.
- Immutable project snapshots or closing package-manager filesystem TOCTOU.
- Production readiness or changing release gates.

## Remaining acceptance criteria

- Complete the terminal/Bash/Git Broker→Executor migration without changing the existing dashboard message contract.
- Add hardened runtime service entrypoints and separate non-login service identities.
- Use immutable Executor-owned snapshots and race-safe project handoff.
- Run adversarial multi-UID Ubuntu integration tests, independent review, and host deployment validation.

Until all criteria are implemented and evidenced, production remains **NO-GO**.

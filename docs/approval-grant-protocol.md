# Approval Grant Protocol — Stage 1

Status: protocol primitives only; not connected to the Agent, broker, or executor.

## Purpose

Define a validated description of an operation and a short-lived, one-time grant primitive before introducing any IPC or service boundary. This stage is intentionally additive and does not change current NexBridge runtime behavior.

## Request binding

An `ApprovalRequest` binds:

- a validated request ID;
- a canonical project directory that is an immediate child of an explicit grant root;
- an allowlisted operation;
- a SHA-256 digest of the exact executable argument vector and canonical working directory.

The digest is over structured JSON, not a shell-rendered command string. The request model does not store raw command text or secrets.

## One-time grant primitive

`OneTimeGrantRegistry` is an in-memory executor-side primitive. It creates an opaque random handle, binds it to the request fingerprint, limits lifetime to at most 30 seconds, and removes the handle on the first consume attempt. A mismatch, expiry, or replay fails closed.

## Security boundary — important

This module is not yet a security boundary:

- The registry is process-local and has no durable or cross-process transport.
- It is not integrated with the owner TTY broker or a dedicated executor.
- The existing Agent still owns its current approval and process-launch flow.
- No service UID separation, Unix socket peer-credential check, or OS project mount isolation is implemented by this stage.
- Do not expose grant handles to the relay-facing Agent or dashboard when wiring the future executor.

The next stage must keep the registry inside the executor trust boundary and add broker/executor IPC with peer credential checks. The broker must approve the displayed request fingerprint; the executor must independently consume a matching grant before it launches the exact argv and working directory.

## Validation

Unit tests cover project-root confinement, symlink rejection, operation/request validation, exact argv and working-directory binding, expiry, mismatch, and one-time consumption. These tests are protocol tests only; Ubuntu integration tests remain mandatory before any remote-access readiness decision.

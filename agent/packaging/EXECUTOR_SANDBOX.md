# Dedicated Executor system-manager sandbox

This package introduces the narrow privileged launcher needed when the
Executor's user systemd manager cannot apply the required namespace and
capability restrictions. The production `ExecutorRuntime` now selects this backend through
`SystemManagerExecutorSandbox`; it does not fall back to the user manager.

## Security boundary

- The Executor remains a dedicated, non-root account.
- Only members of the dedicated `nexbridge-executor` group can invoke the
  root-owned launcher through the single sudoers command.
- The launcher accepts only an explicitly allowlisted project, its private
  Executor-owned cache, and an absolute executable from trusted root-owned
  system executable directories. All command arguments remain separate argv
  entries; no shell is introduced by the launcher.
- The root-owned policy is read from
  `/etc/nexbridge/executor-sandbox.json`, must be a regular file owned by root,
  mode `0600`, and is opened with `O_NOFOLLOW`.
- The launcher uses `systemd-run --system --scope` with the dedicated
  Executor UID/GID and the full mandatory restriction set. It never invokes a shell itself and never accepts caller-supplied systemd
  properties. Arbitrary approved project commands execute only as the dedicated
  non-root Executor identity inside the same mandatory systemd scope.
- Any invalid identity, path, policy, command, or systemd invocation fails
  closed. Do not remove a property to make startup succeed.

## Provisioning prerequisites

The host administrator must provision:

1. A non-root `nexbridge-executor` account and matching primary group.
2. A root-owned project root at the configured path, mode `0750`, group
   `nexbridge-executor`; each granted project directory must be owned by the
   Executor account.
3. A private cache root owned by the Executor account/group, mode `0700`.
4. The exact inaccessible paths for Broker, Project Store, approval material,
   and service runtime state.
5. A root-owned policy file at
   `/etc/nexbridge/executor-sandbox.json`, mode `0600`, with a reviewed,
   explicit project allowlist.

Run `install-executor-sandbox.sh` as root to install the launcher and sudoers
entry. The installer creates the example policy only when no policy exists;
it does not overwrite an existing policy. Review and configure the policy
before enabling the service. Validate the sudoers file with `visudo`.

## Runtime integration

The production Executor composition uses `SystemManagerExecutorSandbox` for
both one-shot requests and long-running package-script processes. The runtime
runs the helper's fixed `--verify` operation before constructing and exposing
the IPC server. The helper verifies the real system-manager sandbox under the
dedicated UID/GID; a missing helper, rejected property, bad policy, or failed
probe aborts startup. There is no `systemd-run --user` or direct-execution
fallback in this production composition.

The helper validates the command executable as an absolute, root-owned,
non-group/world-writable regular file under trusted system executable roots.
The command itself runs as the dedicated non-root Executor, never as root.
Caller-controlled environment variables and systemd properties are not passed
across the privileged boundary. The helper also hides all other granted
projects and their private caches from the selected project.

Target-host acceptance must then run as the actual dedicated Executor account
and prove:
- the process UID/GID is the configured non-root Executor identity;
- writes succeed only in the selected project and its private cache;
- protected service state is inaccessible;
- each required systemd restriction is active;
- invalid project paths, scripts, symlinks, and policy changes fail closed.

A GitHub Actions test or successful helper installation is not a substitute
for this target-host evidence. Until runtime wiring and target-host acceptance
are complete, production readiness remains **NO-GO**.

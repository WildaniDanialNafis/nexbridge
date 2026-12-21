# Dedicated Executor system-manager sandbox

This package introduces the narrow privileged launcher needed when the
Executor's user systemd manager cannot apply the required namespace and
capability restrictions. It is deliberately separate from the current
`ExecutorCommandSandbox` user-manager backend; adding these files does **not**
by itself switch production execution to this backend.

## Security boundary

- The Executor remains a dedicated, non-root account.
- Only members of the dedicated `nexbridge-executor` group can invoke the
  root-owned launcher through the single sudoers command.
- The launcher accepts only an explicitly allowlisted project, its private
  Executor-owned cache, and one exact package-manager `run <script>` argv.
- The root-owned policy is read from
  `/etc/nexbridge/executor-sandbox.json`, must be a regular file owned by root,
  mode `0600`, and is opened with `O_NOFOLLOW`.
- The launcher uses `systemd-run --system --scope` with the dedicated
  Executor UID/GID and the full mandatory restriction set. It never invokes a
  shell and never accepts caller-supplied systemd properties.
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

## Integration and acceptance status

This launcher is a prerequisite, not proof of an integrated production
runtime. The production Executor entrypoint must still select this backend,
run its sandbox preflight before binding the IPC socket, and use the same
command builder for one-shot and process-lifecycle execution. That wiring must
be accompanied by tests proving that the Executor cannot invoke arbitrary
root commands or change the configured policy.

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

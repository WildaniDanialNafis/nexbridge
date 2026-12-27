# NexBridge Agent — local Staging quick start

This guide runs the Ubuntu Agent locally against the isolated NexBridge Staging Relay. It does not install or start the Production Broker, Executor, or Project Store systemd services.

## 1. Update the checkout

From the NexBridge repository:

```bash
git pull --ff-only
cd agent
```

If this work is still on its feature branch, check out the reviewed integration branch before pulling it:

```bash
git pull --ff-only
cd agent
```

## 2. Bootstrap the private environment file

Run the launcher once:

```bash
./run.sh
```

If `agent/.env` does not exist, the launcher creates it from `.env.example` with owner-only permissions and exits before starting the Agent. Edit the new `.env` and set `NEXBRIDGE_AGENT_TOKEN` to the Staging Agent token configured on the Staging Relay. Do not use the Dashboard token. Do not paste the token into chat, commit it, or add it to a ticket.

The example already selects:

- `NEXBRIDGE_EXECUTION_MODE=staging`
- The NexBridge Staging Relay URL and exact allowlisted hostname
- `NEXBRIDGE_DEVICE_ID=ubuntu-main`
- Cloudflare Access service authentication disabled for the local-token Staging configuration

If Cloudflare Access service authentication is required in the environment, set `NEXBRIDGE_ACCESS_REQUIRED=true` and populate both service-token fields.

## 3. Start the Agent

```bash
./run.sh
```

On the first run, the script creates `.env` and exits so the token can be entered. On the next run it rejects symlinked or non-regular environment files, validates the Staging-only URL/mode, checks Python/Node/npm, prevents a duplicate local or systemd Agent session for the same device, creates the virtual environment, installs the Agent dependencies when needed, and starts the Agent.

The Staging Agent connects directly to the Relay and uses the local Agent execution path. It does not run the Production Broker/Executor checks or the Landlock preflight.

## 4. Verify operation

Expected startup output includes:

```text
NexBridge Staging Agent starting. Device: ubuntu-main
Connected to NexBridge relay. Waiting for project and process actions…
```

Open the Staging Dashboard:

https://nexbridge-dashboard-staging.wildani25520010.workers.dev/

Select a direct child project of `~/Downloads` containing a regular `package.json`. Approve the requested operation when prompted. Start the `dev` package script and verify that process status and logs appear in the Dashboard.

Stop the Agent with `Ctrl+C`. The Agent shuts down managed project process groups.

## Execution and service boundaries

- Staging uses direct local subprocess execution under the Linux account running the Agent. Landlock is intentionally not applied in this connectivity-first staging path; commands therefore inherit that account's filesystem permissions. Keep the Agent in a trusted, single-user staging environment.
- The Staging Agent does **not** depend on `nexbridge-project-store.service`, `nexbridge-executor.service`, or the Production Broker. Do not start those services to make Staging work.
- Do not run both the local `./run.sh` Agent and `nexbridge-agent-staging.service` with the same device ID. The launcher refuses to start when the systemd Staging Agent is active and locks against a second local instance.
- This local launcher is intentionally Staging-only. Production must continue to use its separately provisioned Broker/Executor architecture and installation runbook.
- Keep `agent/.env` private. It is ignored by Git; verify with `git status --short` before committing.

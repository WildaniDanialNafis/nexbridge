# Trusted Ubuntu host acceptance setup

The `HOST-001` through `HOST-010` checks exercise Linux identity boundaries, Unix peer credentials and `SCM_RIGHTS`, descriptor inheritance, Landlock, Project Store filesystem guards, process-tree teardown, and systemd restart/fail-closed behavior. These checks must execute on the trusted Ubuntu host; a read-only preflight or GitHub-hosted runner cannot satisfy them.

## One-time host bootstrap

The trusted target is the Ubuntu machine running the self-hosted GitHub Actions runner as `nafis`. The runner checkout is expected at:

```text
/home/nafis/actions-runner/_work/nexbridge/nexbridge
```

After this bootstrap change is reviewed and merged into `test/go-decision-contract`, let the runner check out that candidate. Then run the following once from the checkout:

```bash
cd ~/Downloads/nexbridge
git fetch origin test/go-decision-contract
git switch test/go-decision-contract
git pull --ff-only origin test/go-decision-contract
sudo bash scripts/provision-host-acceptance.sh --apply --owner nafis
```

The provisioner is intentionally fail-closed. Before changing anything, it verifies the exact runner checkout, SHA-256 Git object format, repository origin, owner account, system systemd manager, and the hardened transient-service properties required by the controller. If any required kernel/systemd capability is unavailable, it exits before creating accounts or installing files.

The bootstrap changes are limited to:

- Dedicated non-login service accounts: `nexbridge-agent`, `nexbridge-executor`, and `nexbridge-project-store`.
- Their private primary groups and the approval, project-read, project-write, workspace, and Executor-RPC groups.
- Exact supplementary-group boundaries: Agent has no supplementary NexBridge access; Executor receives only workspace and Executor-RPC; Project Store receives approval, project-read, project-write, and workspace. The interactive `nafis` Broker login receives approval and Executor-RPC membership.
- A root-owned, non-group/world-writable controller at `/usr/local/libexec/nexbridge-host-acceptance`.
- One sudoers entry allowing `nafis` to invoke only that controller without a password.

The controller validates the exact candidate SHA, checkout path, repository origin, and its own installed source hash. It runs candidate worker code only under dedicated non-root identities and uses disposable fixtures. The provisioner does **not** create project directories or ACLs, install keys or environment files, install/enable/start/restart NexBridge production services, or deploy anything.

## Verify bootstrap

After the one-time apply, run:

```bash
sudo bash scripts/provision-host-acceptance.sh --check --owner nafis
sudo -n /usr/local/libexec/nexbridge-host-acceptance
```

The second command is intentionally expected to reject the incomplete argument list; it only checks that the scoped sudoers rule resolves to the root-owned helper. The actual workflow invokes the helper with its exact workspace, candidate SHA, and disposable test interpreter.

Then open **Actions → NexBridge Production Readiness → Run workflow**, select `test/go-decision-contract`, and start the workflow. The trusted workflow-dispatch path executes the isolated host acceptance suite.

## Expected evidence

The workflow uploads `host-acceptance-evidence.json`, with one actual status for each HOST Test ID. Missing prerequisites remain BLOCKED; failed assertions remain FAIL. Neither is converted to PASS. Production readiness remains NO-GO until every mandatory Test ID has exact-SHA PASS evidence and every required CI job succeeds.

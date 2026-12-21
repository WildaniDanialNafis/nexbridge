# Trusted Ubuntu host acceptance setup

The `HOST-001` through `HOST-010` checks exercise Linux identity boundaries, Unix peer credentials and `SCM_RIGHTS`, descriptor inheritance, Landlock, Project Store filesystem guards, process-tree teardown, and systemd restart/fail-closed behavior. These checks cannot be truthfully marked PASS by a hosted runner or by the read-only preflight.

## Why a narrow local permission is required

The GitHub self-hosted runner runs as `nafis` and does not have non-interactive access to the system systemd manager. The host fixture therefore needs a root-owned controller to create disposable transient system units and a private mount namespace. The controller:

- validates the exact NexBridge checkout path, full SHA-256 candidate commit, and its own installed source hash;
- creates all test files under one unique `/run/nexbridge-host-acceptance.*` directory;
- copies the candidate worker and Agent package into that disposable fixture as read-only root-owned files;
- runs candidate Python code only as the dedicated non-root Agent, Executor, Project Store, or owner identity, inside hardened transient systemd units;
- restricts worker network address families to `AF_UNIX` and hides the owner session/system service sockets;
- uses a private mount namespace for bind-mount tests; and
- removes the disposable fixture after evidence has been written.

The controller does **not** run repository-controlled Python as root, change persistent service accounts/groups/ACLs, install or enable NexBridge services, or deploy anything. The sudoers entry grants no general shell or wildcard command access.

## One-time installation on the NexBridge runner host

Run these commands in the local NexBridge checkout after the branch has the reviewed host-acceptance controller:

```bash
set -euo pipefail
cd ~/Downloads/nexbridge
git fetch origin test/go-decision-contract
git show FETCH_HEAD:scripts/nexbridge-host-acceptance-root.py > /tmp/nexbridge-host-acceptance-root.py

sudo install -o root -g root -m 0755 \
  /tmp/nexbridge-host-acceptance-root.py \
  /usr/local/libexec/nexbridge-host-acceptance

printf '%s\n' \
  'nafis ALL=(root) NOPASSWD: /usr/local/libexec/nexbridge-host-acceptance' \
  | sudo tee /etc/sudoers.d/nexbridge-host-acceptance >/dev/null

sudo chmod 0440 /etc/sudoers.d/nexbridge-host-acceptance
sudo visudo -cf /etc/sudoers.d/nexbridge-host-acceptance
rm -f /tmp/nexbridge-host-acceptance-root.py
```

The sudoers rule is intentionally limited to the root-owned helper at the exact path shown. The helper rejects any workspace other than the registered runner checkout, requires the candidate SHA to equal the checked-out `HEAD`, and requires the installed helper bytes to match the helper source in that candidate. It accepts only the workflow-created interpreter at `/tmp/nexbridge-host-venv/bin/python`.

After installation, open **Actions → NexBridge Production Readiness → Run workflow**, select branch `test/go-decision-contract`, and start the run. The trusted workflow-dispatch path invokes the helper with `sudo -n`. If the helper source changes in a later commit, repeat the fetch/show/install portion before expecting host evidence from that new candidate.

## Expected result

The workflow uploads `host-acceptance-evidence.json`, with one real status for each HOST Test ID. A missing helper produces `BLOCKED` evidence; a failed assertion produces `FAIL` evidence. Neither is converted to PASS. The overall readiness gate remains NO-GO until all mandatory IDs have exact-SHA PASS evidence.

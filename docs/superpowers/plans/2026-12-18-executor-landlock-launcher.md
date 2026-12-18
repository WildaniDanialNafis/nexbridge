# Executor Landlock Launcher Integration — Plan

Date: 2026-12-18

## Implementation checklist

- [x] Add a single-threaded launcher that applies Landlock and then execs exact argv.
- [x] Install an architecture-checked seccomp filter denying `setpgid` and `setsid`.
- [x] Require the isolated launcher in the managed process table.
- [x] Publish and verify a content-addressed snapshot before package-process launch.
- [x] Copy the snapshot into a private writable per-process workspace.
- [x] Restrict package-process filesystem access to snapshot, workspace, and explicit runtime roots.
- [x] Restrict one-shot command_console, bash_script, and git_* operations to the selected project workspace and runtime roots.
- [x] Replace unbounded one-shot tempfile output with continuously drained, bounded pipe output.
- [x] Kill remaining process-group members before workspace/sentinel cleanup.
- [x] Provision a private Executor state directory through the systemd unit.
- [x] Add tests for source/sibling denial, snapshot write denial, workspace writes, seccomp inheritance, and one-shot project confinement.
- [x] Document limitations and retain production NO-GO.
- [ ] Run the complete GitHub Actions QA on the final PR head.
- [ ] Run adversarial tests on the user's Ubuntu host with distinct Agent/Broker/Executor UIDs.
- [ ] Verify systemd StateDirectory and ACL behavior on the target Ubuntu version.
- [ ] Bind the complete snapshot digest into the signed owner grant.
- [ ] Design and validate per-project execution/snapshot identity or read-only mount isolation.
- [ ] Add storage quotas and explicit workspace artifact writeback/export behavior.
- [ ] Design network and credential isolation; test Git remote operations under the policy.

## Validation gate

A passing CI run validates repository-level behavior only. Production remains NO-GO until the unchecked host/security items have concrete evidence and an independent review.

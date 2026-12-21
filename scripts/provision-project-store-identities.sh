#!/usr/bin/env bash
set -euo pipefail

MODE="check"
OWNER_USER="${SUDO_USER:-}"
while (($#)); do
  case "$1" in
    --check) MODE="check"; shift ;;
    --apply) MODE="apply"; shift ;;
    --owner)
      (($# >= 2)) || { echo "--owner requires a username." >&2; exit 2; }
      OWNER_USER="$2"; shift 2 ;;
    *)
      echo "Usage: $0 [--check|--apply] [--owner USER]" >&2
      exit 2 ;;
  esac
done

fail() { echo "BLOCKED: $*" >&2; exit 1; }
info() { printf '%s\n' "$*"; }

[[ "$MODE" != "apply" || "$EUID" -eq 0 ]] || fail "Run --apply with sudo/root; --check is read-only."
[[ -n "$OWNER_USER" ]] || fail "Cannot infer the owner Broker account; pass --owner USER."
[[ "$OWNER_USER" != root ]] || fail "The Broker must use the non-root owner login."
getent passwd "$OWNER_USER" >/dev/null || fail "Owner Broker account does not exist."

if [[ "$MODE" == "apply" ]]; then
  info "Applying only NexBridge service-account/group membership changes."
  info "No project directories, ACLs, keys, environment files, systemd units, or services will be modified."
fi

require_existing_group() {
  getent group "$1" >/dev/null || fail "Required existing group $1 is missing; this script will not recreate legacy source groups."
}
for group in nexbridge-approval nexbridge-project-read nexbridge-project-write; do
  require_existing_group "$group"
done

ensure_group() {
  local name="$1"
  if getent group "$name" >/dev/null; then
    return
  fi
  [[ "$MODE" == "apply" ]] || fail "Group $name is missing; rerun with --apply."
  groupadd --system "$name"
  getent group "$name" >/dev/null || fail "Could not create group $name."
  info "Created system group $name."
}

ensure_group nexbridge-workspace
ensure_group nexbridge-executor-rpc
ensure_group nexbridge-project-store

require_service_user() {
  local name="$1" expected_primary_group="$2"
  getent passwd "$name" >/dev/null || fail "Required service account $name is missing."
  local shell primary_group
  shell="$(getent passwd "$name" | cut -d: -f7)"
  primary_group="$(id -gn "$name")"
  [[ "$shell" == /usr/sbin/nologin || "$shell" == /sbin/nologin || "$shell" == /bin/false ]] || fail "$name must have a non-login shell."
  [[ "$primary_group" == "$expected_primary_group" ]] || fail "$name must use its private primary group $expected_primary_group."
}

getent group nexbridge-agent >/dev/null || fail "Private primary group nexbridge-agent is missing."
getent group nexbridge-executor >/dev/null || fail "Private primary group nexbridge-executor is missing."
require_service_user nexbridge-agent nexbridge-agent
require_service_user nexbridge-executor nexbridge-executor

if ! getent passwd nexbridge-project-store >/dev/null; then
  [[ "$MODE" == "apply" ]] || fail "Account nexbridge-project-store is missing; rerun with --apply."
  useradd --system --no-create-home --home-dir /nonexistent \
    --shell /usr/sbin/nologin --gid nexbridge-project-store nexbridge-project-store
  info "Created non-login service account nexbridge-project-store."
fi
require_service_user nexbridge-project-store nexbridge-project-store

ensure_member() {
  local user="$1" group="$2"
  if id -nG "$user" | tr ' ' '\n' | grep -Fxq "$group"; then
    return
  fi
  [[ "$MODE" == "apply" ]] || fail "$user is not a member of $group; rerun with --apply."
  usermod -a -G "$group" "$user"
}

remove_member() {
  local user="$1" group="$2"
  local primary_gid group_gid
  primary_gid="$(id -g "$user")"
  group_gid="$(getent group "$group" | cut -d: -f3)"
  [[ "$primary_gid" != "$group_gid" ]] || fail "$user uses forbidden group $group as its primary group; manual review is required."
  if id -nG "$user" | tr ' ' '\n' | grep -Fxq "$group"; then
    [[ "$MODE" == "apply" ]] || fail "$user still belongs to forbidden group $group; rerun with --apply."
    gpasswd -d "$user" "$group" >/dev/null
    info "Removed $user from $group."
  fi
}

# Agent must not see real source projects, approval sockets, workspace files,
# Executor RPC, or Project Store internals.
for group in nexbridge-approval nexbridge-project-read nexbridge-project-write nexbridge-workspace nexbridge-executor-rpc nexbridge-executor nexbridge-project-store; do
  remove_member nexbridge-agent "$group"
done

# Executor may access only its private primary group, RPC endpoint and assigned workspaces.
for group in nexbridge-approval nexbridge-project-read nexbridge-project-write nexbridge-agent nexbridge-project-store; do
  remove_member nexbridge-executor "$group"
done
ensure_member nexbridge-executor nexbridge-workspace
ensure_member nexbridge-executor nexbridge-executor-rpc

# Project Store is the only service identity with source read/write membership.
for group in nexbridge-approval nexbridge-project-read nexbridge-project-write nexbridge-workspace; do
  ensure_member nexbridge-project-store "$group"
done
for group in nexbridge-executor-rpc nexbridge-agent nexbridge-executor; do
  remove_member nexbridge-project-store "$group"
done

# The interactive owner Broker may request approvals and connect to Executor.
ensure_member "$OWNER_USER" nexbridge-approval
ensure_member "$OWNER_USER" nexbridge-executor-rpc

agent_uid="$(id -u nexbridge-agent)"
executor_uid="$(id -u nexbridge-executor)"
project_store_uid="$(id -u nexbridge-project-store)"
owner_uid="$(id -u "$OWNER_USER")"
[[ "$agent_uid" != "$executor_uid" && "$agent_uid" != "$project_store_uid" && \
   "$executor_uid" != "$project_store_uid" && "$owner_uid" != "$agent_uid" && \
   "$owner_uid" != "$executor_uid" && "$owner_uid" != "$project_store_uid" ]] || \
  fail "Owner, Agent, Project Store and Executor must have distinct non-root UIDs."

for group in nexbridge-approval nexbridge-project-read nexbridge-project-write nexbridge-workspace nexbridge-executor-rpc; do
  gid="$(getent group "$group" | cut -d: -f3)"
  [[ "$gid" -gt 0 ]] || fail "$group must use a non-root GID."
done

# Verify the final membership contract from NSS, not the current shell's groups.
for group in nexbridge-workspace nexbridge-executor-rpc; do
  id -nG nexbridge-executor | tr ' ' '\n' | grep -Fxq "$group" || fail "Executor missing $group."
done
for group in nexbridge-approval nexbridge-project-read nexbridge-project-write nexbridge-workspace; do
  id -nG nexbridge-project-store | tr ' ' '\n' | grep -Fxq "$group" || fail "Project Store missing $group."
done
for group in nexbridge-approval nexbridge-executor-rpc; do
  id -nG "$OWNER_USER" | tr ' ' '\n' | grep -Fxq "$group" || fail "Broker missing $group."
done
for group in nexbridge-approval nexbridge-project-read nexbridge-project-write nexbridge-workspace nexbridge-executor-rpc nexbridge-executor nexbridge-project-store; do
  ! id -nG nexbridge-agent | tr ' ' '\n' | grep -Fxq "$group" || fail "Agent unexpectedly belongs to $group."
done
for group in nexbridge-approval nexbridge-project-read nexbridge-project-write nexbridge-agent nexbridge-project-store; do
  ! id -nG nexbridge-executor | tr ' ' '\n' | grep -Fxq "$group" || fail "Executor unexpectedly belongs to $group."
done
for group in nexbridge-executor-rpc nexbridge-agent nexbridge-executor; do
  ! id -nG nexbridge-project-store | tr ' ' '\n' | grep -Fxq "$group" || fail "Project Store unexpectedly belongs to $group."
done

info ""
info "NexBridge service identity contract: PASS"
info "Owner Broker UID: $owner_uid"
info "Agent UID: $agent_uid"
info "Project Store UID: $project_store_uid"
info "Executor UID: $executor_uid"
info "Executor: workspace + executor-rpc only (no source or approval group)."
info "Project Store: approval + project-read + project-write + workspace."
info "Agent: no approval, source, workspace, or Executor RPC group."
info "No source project, ACL, key, environment file, systemd unit, or service was changed."
if [[ "$MODE" == "check" ]]; then
  info "Identity check completed without modifying the host."
else
  info "Identity bootstrap completed. Existing service processes must be restarted separately to adopt new supplementary groups."
fi

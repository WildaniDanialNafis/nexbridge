#!/usr/bin/env bash
set -Eeuo pipefail

# Bootstrap the identities/groups required by deploy/systemd templates.
# This never installs, enables, starts, or restarts NexBridge service units.
readonly AGENT_USER="nexbridge-agent"
readonly EXECUTOR_USER="nexbridge-executor"
readonly APPROVAL_GROUP="nexbridge-approval"
readonly PROJECT_READ_GROUP="nexbridge-project-read"
readonly PROJECT_WRITE_GROUP="nexbridge-project-write"
readonly WORKSPACE_GROUP="nexbridge-workspace"
readonly EXECUTOR_RPC_GROUP="nexbridge-executor-rpc"
readonly NOLOGIN="/usr/sbin/nologin"

MODE="check"
OWNER_USER=""
usage() {
  cat <<'USAGE'
Usage:
  sudo bash scripts/provision-linux-identities.sh --apply --owner <linux-login>
  bash scripts/provision-linux-identities.sh --check --owner <linux-login>

--check  Read-only verification of users, groups, linger, and directory metadata.
--apply  Create the Agent/Executor system users and required groups, add the
         owner to nexbridge-approval, grant Executor project group membership,
         enable Executor user-manager linger, and prepare empty directories.

The owner login is the interactive Broker identity. No separate Broker account
is created. No project ACLs, keys, metadata mirror entries, or service units
are installed or started.
USAGE
}
fail() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
info() { printf '%s\n' "$*"; }

while (($#)); do
  case "$1" in
    --check) MODE="check"; shift ;;
    --apply) MODE="apply"; shift ;;
    --owner)
      (($# >= 2)) || fail "--owner membutuhkan nama akun."
      OWNER_USER="$2"
      shift 2
      ;;
    --help|-h) usage; exit 0 ;;
    *) usage >&2; exit 2 ;;
  esac
done
[[ -n "$OWNER_USER" ]] || OWNER_USER="${SUDO_USER:-$(id -un)}"
[[ "$OWNER_USER" =~ ^[a-z_][a-z0-9_-]{0,31}$ ]] || fail "Nama akun owner tidak valid."
if [[ "$MODE" == "apply" && "$EUID" -ne 0 ]]; then
  fail "--apply wajib dijalankan melalui sudo."
fi
if [[ "$MODE" == "apply" ]]; then
  fail "Provisioning lama dinonaktifkan: model ini memberi Executor akses langsung ke source project. Tunggu Project Store / Snapshot Publisher dan helper provisioning pengganti."
fi
[[ -x "$NOLOGIN" ]] || fail "Akun nologin tidak ditemukan: $NOLOGIN."
for command in getent id stat install chown chmod groupadd useradd usermod loginctl; do
  command -v "$command" >/dev/null 2>&1 || fail "Perintah wajib tidak tersedia: $command."
done

group_gid() {
  local entry
  entry="$(getent group "$1" || true)"
  [[ -n "$entry" ]] || return 1
  cut -d: -f3 <<<"$entry"
}
user_entry() { getent passwd "$1" || true; }
user_groups() { id -nG "$1"; }

ensure_group() {
  local name="$1" gid
  gid="$(group_gid "$name" || true)"
  if [[ -z "$gid" ]]; then
    [[ "$MODE" == "apply" ]] || fail "Group $name belum ada; jalankan --apply."
    groupadd --system "$name"
    gid="$(group_gid "$name")"
  fi
  [[ "$gid" =~ ^[1-9][0-9]*$ ]] || fail "GID $name tidak valid."
  info "PASS group: $name (gid=$gid)"
}

ensure_system_user() {
  local name="$1" entry uid primary_gid home shell private_gid groups group
  entry="$(user_entry "$name")"
  if [[ -z "$entry" ]]; then
    [[ "$MODE" == "apply" ]] || fail "User $name belum ada; jalankan --apply."
    useradd --system --no-create-home --home-dir /nonexistent --shell "$NOLOGIN" --user-group "$name"
    entry="$(user_entry "$name")"
  fi
  IFS=: read -r _ _ uid primary_gid _ home shell <<<"$entry"
  [[ "$uid" =~ ^[1-9][0-9]*$ ]] || fail "UID $name harus non-root."
  [[ "$home" == "/nonexistent" && "$shell" == "$NOLOGIN" ]] || fail "User $name harus memakai home /nonexistent dan shell $NOLOGIN."
  private_gid="$(group_gid "$name" || true)"
  [[ -n "$private_gid" && "$primary_gid" == "$private_gid" ]] || fail "User $name harus memiliki private primary group bernama sama."
  groups="$(user_groups "$name")"
  for group in $groups; do
    if [[ "$name" == "$EXECUTOR_USER" ]]; then
      [[ "$group" == "$name" || "$group" == "$WORKSPACE_GROUP" || "$group" == "$EXECUTOR_RPC_GROUP" ]] || fail "User $name memiliki supplementary group tak diharapkan: $group."
    else
      [[ "$group" == "$name" ]] || fail "User $name memiliki supplementary group tak diharapkan: $group."
    fi
  done
  info "PASS identity: $name (uid=$uid)"
}

ensure_membership() {
  local user="$1" group="$2" groups
  groups="$(user_groups "$user")"
  if [[ " $groups " != *" $group "* ]]; then
    [[ "$MODE" == "apply" ]] || fail "User $user belum menjadi anggota $group; jalankan --apply."
    usermod --append --groups "$group" "$user"
    groups="$(user_groups "$user")"
  fi
  [[ " $groups " == *" $group "* ]] || fail "Membership $user:$group gagal."
  info "PASS membership: $user -> $group"
}

assert_no_symlink_components() {
  local path="$1" current="/" component
  local -a parts
  IFS='/' read -r -a parts <<<"$path"
  for component in "${parts[@]}"; do
    [[ -n "$component" ]] || continue
    current="${current%/}/$component"
    [[ ! -L "$current" ]] || fail "Path mengandung symlink; tidak diubah: $current."
  done
}

preflight_directory_target() {
  local path="$1" allowed_owner="$2"
  assert_no_symlink_components "$path"
  if [[ -e "$path" ]]; then
    [[ -d "$path" ]] || fail "Target path exists but is not a directory: $path."
    local current_owner
    current_owner="$(stat -c '%U' -- "$path")"
    [[ "$current_owner" == "$allowed_owner" || "$current_owner" == "root" ]] || fail "Refusing to change non-root directory ownership: $path."
  fi
}

ensure_directory() {
  local path="$1" owner="$2" group="$3" mode="$4"
  mode="${mode#0}"
  assert_no_symlink_components "$path"
  if [[ ! -e "$path" ]]; then
    [[ "$MODE" == "apply" ]] || fail "Direktori belum ada: $path."
    install -d -o "$owner" -g "$group" -m "$mode" "$path"
  else
    [[ -d "$path" ]] || fail "Path bukan direktori: $path."
    local actual current_owner
    actual="$(stat -c '%U:%G:%a' -- "$path")"
    if [[ "$actual" != "$owner:$group:$mode" ]]; then
      [[ "$MODE" == "apply" ]] || fail "$path memiliki metadata $actual; diharapkan $owner:$group:$mode."
      current_owner="$(stat -c '%U' -- "$path")"
      [[ "$current_owner" == "root" ]] || fail "Menolak mengambil alih direktori non-root: $path."
      chown "$owner:$group" -- "$path"
      chmod "$mode" -- "$path"
    fi
  fi
  [[ "$(stat -c '%U:%G:%a' -- "$path")" == "$owner:$group:$mode" ]] || fail "Metadata direktori tidak sesuai: $path."
  info "PASS directory: $path ($owner:$group $mode)"
}

owner_entry="$(user_entry "$OWNER_USER")"
[[ -n "$owner_entry" ]] || fail "Akun owner tidak ditemukan: $OWNER_USER."
IFS=: read -r _ _ owner_uid owner_gid _ owner_home owner_shell <<<"$owner_entry"
[[ "$owner_uid" =~ ^[1-9][0-9]*$ ]] || fail "Broker owner harus akun non-root."
[[ "$owner_shell" != "$NOLOGIN" && "$owner_shell" != "/bin/false" && -x "$owner_shell" ]] || fail "Broker owner harus memiliki shell login interaktif yang valid."
[[ "$owner_home" == /* && -d "$owner_home" ]] || fail "Home owner tidak valid."

# Inspect every target before creating accounts/groups so a symlink or
# unexpected pre-existing owner cannot leave a partially provisioned host.
preflight_directory_target /etc/nexbridge root
preflight_directory_target /srv/nexbridge root
preflight_directory_target /srv/nexbridge/projects "$OWNER_USER"
preflight_directory_target /var/lib/nexbridge-project-metadata root

ensure_group "$APPROVAL_GROUP"
ensure_group "$PROJECT_READ_GROUP"
ensure_group "$PROJECT_WRITE_GROUP"
ensure_group "$WORKSPACE_GROUP"
ensure_group "$EXECUTOR_RPC_GROUP"
ensure_system_user "$AGENT_USER"
ensure_system_user "$EXECUTOR_USER"

ensure_membership "$OWNER_USER" "$APPROVAL_GROUP"
ensure_membership "$OWNER_USER" "$EXECUTOR_RPC_GROUP"
ensure_membership "$EXECUTOR_USER" "$WORKSPACE_GROUP"
ensure_membership "$EXECUTOR_USER" "$EXECUTOR_RPC_GROUP"

agent_uid="$(id -u "$AGENT_USER")"
executor_uid="$(id -u "$EXECUTOR_USER")"
approval_gid="$(group_gid "$APPROVAL_GROUP")"
project_read_gid="$(group_gid "$PROJECT_READ_GROUP")"
project_write_gid="$(group_gid "$PROJECT_WRITE_GROUP")"
workspace_gid="$(group_gid "$WORKSPACE_GROUP")"
executor_rpc_gid="$(group_gid "$EXECUTOR_RPC_GROUP")"
[[ "$owner_uid" != "$agent_uid" && "$owner_uid" != "$executor_uid" && "$agent_uid" != "$executor_uid" ]] || fail "Owner, Agent, dan Executor wajib memiliki UID berbeda."

ensure_directory /etc/nexbridge root "$APPROVAL_GROUP" 0750
ensure_directory /srv/nexbridge root root 0755
ensure_directory /srv/nexbridge/projects "$OWNER_USER" "$PROJECT_READ_GROUP" 0750
ensure_directory /var/lib/nexbridge-project-metadata root "$AGENT_USER" 0550

if [[ "$MODE" == "apply" ]]; then
  loginctl enable-linger "$EXECUTOR_USER"
fi
linger="$(loginctl show-user "$EXECUTOR_USER" --property=Linger --value 2>/dev/null || true)"
[[ "$linger" == "yes" ]] || fail "Linger Executor belum aktif; jalankan --apply."

info ""
info "Dedicated service identity bootstrap: PASS"
info "NEXBRIDGE_AGENT_UID=$agent_uid"
info "NEXBRIDGE_BROKER_UID=$owner_uid"
info "NEXBRIDGE_EXECUTOR_UID=$executor_uid"
info "NEXBRIDGE_APPROVAL_GID=$approval_gid"
info "NEXBRIDGE_PROJECT_READ_GID=$project_read_gid"
info "NEXBRIDGE_PROJECT_WRITE_GID=$project_write_gid"
info "NEXBRIDGE_WORKSPACE_GID=$workspace_gid"
info "NEXBRIDGE_EXECUTOR_RPC_GID=$executor_rpc_gid"
if [[ "$MODE" == "apply" ]]; then
  info "Bootstrap selesai. Executor user-manager linger aktif."
  info "Tidak ada project ACL/mirror entry, key, environment file, atau unit NexBridge yang dibuat/diaktifkan."
else
  info "Identity and directory preflight: PASS"
fi

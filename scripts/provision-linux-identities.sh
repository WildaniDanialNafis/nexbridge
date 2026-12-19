#!/usr/bin/env bash
set -Eeuo pipefail

# Creates only the dedicated Linux identities and empty, root-controlled
# runtime directories. It never installs, enables, starts, or restarts units.
readonly AGENT_USER="nexbridge-agent"
readonly BROKER_USER="nexbridge-broker"
readonly EXECUTOR_USER="nexbridge-executor"
readonly SHARED_GROUP="nexbridge-shared"
readonly NOLOGIN="/usr/sbin/nologin"

MODE="check"
usage() {
  cat <<'USAGE'
Usage:
  sudo bash scripts/provision-linux-identities.sh --apply
  bash scripts/provision-linux-identities.sh --check

--check  Verify that identities and directory ownership already match.
--apply  Create missing system users/group and prepare empty runtime directories.
         Existing identities with unexpected shells, groups, or homes are rejected.
         This does not install/start services, create keys, or grant project access.
USAGE
}
fail() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
info() { printf '%s\n' "$*"; }

case "${1:---check}" in
  --check) MODE="check" ;;
  --apply) MODE="apply" ;;
  --help|-h) usage; exit 0 ;;
  *) usage >&2; exit 2 ;;
esac
[[ $# -le 1 ]] || fail "Gunakan tepat satu opsi."
if [[ "$MODE" == "apply" && "$EUID" -ne 0 ]]; then
  fail "--apply wajib dijalankan melalui sudo."
fi
[[ -x "$NOLOGIN" ]] || fail "Akun nologin tidak ditemukan: $NOLOGIN."
for command in getent id stat install chown chmod groupadd useradd usermod; do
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

ensure_shared_group() {
  local gid
  gid="$(group_gid "$SHARED_GROUP" || true)"
  if [[ -z "$gid" ]]; then
    [[ "$MODE" == "apply" ]] || fail "Group $SHARED_GROUP belum ada; jalankan --apply."
    groupadd --system "$SHARED_GROUP"
    gid="$(group_gid "$SHARED_GROUP")"
  fi
  [[ "$gid" =~ ^[1-9][0-9]*$ ]] || fail "GID $SHARED_GROUP tidak valid."
}

ensure_user() {
  local name="$1"
  local entry uid primary_gid home shell
  entry="$(user_entry "$name")"
  if [[ -z "$entry" ]]; then
    [[ "$MODE" == "apply" ]] || fail "User $name belum ada; jalankan --apply."
    useradd --system --no-create-home --home-dir /nonexistent --shell "$NOLOGIN" --user-group "$name"
    entry="$(user_entry "$name")"
  fi
  IFS=: read -r _ _ uid primary_gid _ home shell <<<"$entry"
  [[ "$uid" =~ ^[1-9][0-9]*$ ]] || fail "UID $name harus non-root."
  [[ "$home" == "/nonexistent" && "$shell" == "$NOLOGIN" ]] || fail "User $name harus memakai home /nonexistent dan shell $NOLOGIN."
  local private_gid
  private_gid="$(group_gid "$name" || true)"
  [[ -n "$private_gid" && "$primary_gid" == "$private_gid" ]] || fail "User $name harus memiliki private primary group bernama sama."

  local groups group
  groups="$(user_groups "$name")"
  for group in $groups; do
    if [[ "$group" != "$name" && "$group" != "$SHARED_GROUP" ]]; then
      fail "User $name memiliki supplementary group tak diharapkan: $group."
    fi
  done
  if [[ "$name" == "$AGENT_USER" ]]; then
    [[ " $groups " != *" $SHARED_GROUP "* ]] || fail "Agent tidak boleh menjadi anggota $SHARED_GROUP."
  elif [[ " $groups " != *" $SHARED_GROUP "* ]]; then
    if [[ "$MODE" == "apply" ]]; then
      usermod --append --groups "$SHARED_GROUP" "$name"
      groups="$(user_groups "$name")"
    else
      fail "User $name belum menjadi anggota $SHARED_GROUP; jalankan --apply."
    fi
  fi
  [[ " $groups " == *" $name "* ]] || fail "Primary group $name tidak ditemukan pada membership user."
  if [[ "$name" != "$AGENT_USER" ]]; then
    [[ " $groups " == *" $SHARED_GROUP "* ]] || fail "User $name wajib menjadi anggota $SHARED_GROUP."
  fi
  info "PASS identity: $name (uid=$uid, groups=$groups)"
}

assert_no_symlink_components() {
  local path="$1" current="/"
  local component
  IFS='/' read -r -a parts <<<"$path"
  for component in "${parts[@]}"; do
    [[ -n "$component" ]] || continue
    current="${current%/}/$component"
    [[ ! -L "$current" ]] || fail "Path mengandung symlink; tidak diubah: $current."
  done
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
    local actual
    actual="$(stat -c '%U:%G:%a' -- "$path")"
    local expected="$owner:$group:$mode"
    if [[ "$actual" != "$expected" ]]; then
      [[ "$MODE" == "apply" ]] || fail "$path memiliki metadata $actual; diharapkan $expected."
      local current_owner current_group
      current_owner="$(stat -c '%U' -- "$path")"
      [[ "$current_owner" == "root" ]] || fail "Menolak mengambil alih direktori non-root: $path."
      chown "$owner:$group" -- "$path"
      chmod "$mode" -- "$path"
    fi
  fi
  [[ "$(stat -c '%U:%G:%a' -- "$path")" == "$owner:$group:$mode" ]] || fail "Metadata direktori tidak sesuai: $path."
  info "PASS directory: $path ($owner:$group $mode)"
}

ensure_shared_group
ensure_user "$AGENT_USER"
ensure_user "$BROKER_USER"
ensure_user "$EXECUTOR_USER"

agent_uid="$(id -u "$AGENT_USER")"
broker_uid="$(id -u "$BROKER_USER")"
executor_uid="$(id -u "$EXECUTOR_USER")"
shared_gid="$(group_gid "$SHARED_GROUP")"
[[ "$agent_uid" != "$broker_uid" && "$agent_uid" != "$executor_uid" && "$broker_uid" != "$executor_uid" ]] || fail "Ketiga service wajib memiliki UID berbeda."
[[ "$agent_uid" -ne 0 && "$broker_uid" -ne 0 && "$executor_uid" -ne 0 ]] || fail "Service UID tidak boleh root."

ensure_directory /etc/nexbridge root "$SHARED_GROUP" 0750
ensure_directory /var/lib/nexbridge root root 0755
ensure_directory /var/lib/nexbridge/projects root root 0755
ensure_directory /var/lib/nexbridge/cache root "$EXECUTOR_USER" 0770

info ""
info "Dedicated service identities: PASS"
info "NEXBRIDGE_AGENT_UID=$agent_uid"
info "NEXBRIDGE_BROKER_UID=$broker_uid"
info "NEXBRIDGE_EXECUTOR_UID=$executor_uid"
info "NEXBRIDGE_SHARED_GID=$shared_gid"
if [[ "$MODE" == "apply" ]]; then
  info "Bootstrap selesai. Tidak ada unit systemd yang di-install, di-enable, atau di-start."
  info "Belum ada project ACL, runtime key, atau runtime.env yang dibuat."
else
  info "Identity and directory preflight: PASS"
fi

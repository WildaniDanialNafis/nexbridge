#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

# One-time bootstrap for the trusted NexBridge Ubuntu acceptance host.
# This provisions only dedicated non-login identities/groups, the reviewed
# root-owned acceptance controller, and one exact sudoers command. It never
# installs, enables, starts, or restarts NexBridge production services.

readonly OWNER_DEFAULT="nafis"
readonly REPOSITORY="WildaniDanialNafis/nexbridge"
readonly WORKSPACE="/home/nafis/actions-runner/_work/nexbridge/nexbridge"
readonly TRUSTED_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
readonly HELPER_SOURCE="scripts/nexbridge-host-acceptance-root.py"
readonly HELPER_GIT_BLOB_SHA256="1020de666e1a9b19e6e6ae61aa437398ecfe2f68d1708e4f90dc5811f81c3399"
readonly HELPER_DEST="/usr/local/libexec/nexbridge-host-acceptance"
readonly SUDOERS_DEST="/etc/sudoers.d/nexbridge-host-acceptance"
readonly SERVICE_USERS=(nexbridge-agent nexbridge-executor nexbridge-project-store)
readonly SERVICE_GROUPS=(
  nexbridge-agent nexbridge-executor nexbridge-project-store
  nexbridge-approval nexbridge-project-read nexbridge-project-write
  nexbridge-workspace nexbridge-executor-rpc
)

MODE="check"
OWNER="$OWNER_DEFAULT"
EXPECTED_COMMIT=""
while (($#)); do
  case "$1" in
    --check) MODE="check"; shift ;;
    --apply) MODE="apply"; shift ;;
    --owner)
      (($# >= 2)) || { echo "--owner requires a Linux login." >&2; exit 2; }
      OWNER="$2"; shift 2 ;;
    --expected-commit)
      (($# >= 2)) || { echo "--expected-commit requires a full Git commit SHA." >&2; exit 2; }
      EXPECTED_COMMIT="$2"; shift 2 ;;
    --help|-h)
      cat <<'USAGE'
Usage: sudo bash scripts/provision-host-acceptance.sh [--check|--apply] --expected-commit <64-char-sha> [--owner nafis]

--expected-commit  Require this exact reviewed SHA-256 Git commit as HEAD.
--check  Validate the target host and existing identity/helper configuration.
--apply  Create the dedicated identities/groups and install the root-owned
         host acceptance controller plus its narrowly scoped sudoers entry.

No production service, unit, project directory, ACL, key, or environment file
is installed, enabled, started, restarted, or modified.
USAGE
      exit 0 ;;
    *) echo "Unknown argument: $1" >&2; exit 2 ;;
  esac
done

fail() { printf 'BLOCKED: %s\n' "$*" >&2; exit 1; }
info() { printf '%s\n' "$*"; }
[[ "$OWNER" =~ ^[a-z_][a-z0-9_-]{0,31}$ ]] || fail "Invalid owner login."
[[ "$EXPECTED_COMMIT" =~ ^[0-9a-f]{64}$ ]] || fail "A full, lowercase SHA-256 --expected-commit is required."
[[ "$EUID" -eq 0 ]] || fail "Run this script from a root-owned reviewed checkout through sudo."

# Privileged code must come from a root-owned checkout, never the mutable
# self-hosted runner workspace.
[[ -d "$TRUSTED_ROOT" && ! -L "$TRUSTED_ROOT" ]] || fail "Trusted bootstrap checkout is missing or is a symlink."
[[ "$(stat -c '%U:%G' "$TRUSTED_ROOT")" == "root:root" ]] || fail "Trusted bootstrap checkout must be owned by root."
trusted_root_mode="$(stat -c '%a' "$TRUSTED_ROOT")"
[[ "$trusted_root_mode" =~ ^[0-7]{3,4}$ ]] || fail "Trusted checkout has an invalid permission mode."
(( (8#$trusted_root_mode & 0022) == 0 )) || fail "Trusted bootstrap checkout must not be group/world writable."
trusted_script="$TRUSTED_ROOT/scripts/provision-host-acceptance.sh"
trusted_scripts_dir="$TRUSTED_ROOT/scripts"
trusted_helper="$TRUSTED_ROOT/$HELPER_SOURCE"
[[ -d "$trusted_scripts_dir" && ! -L "$trusted_scripts_dir" ]] || fail "Trusted scripts directory is missing or is a symlink."
[[ "$(stat -c '%U:%G' "$trusted_scripts_dir")" == "root:root" ]] || fail "Trusted scripts directory must be owned by root."
[[ -f "$trusted_script" && ! -L "$trusted_script" ]] || fail "Trusted provisioner must be a regular non-symlink file."
[[ "$(stat -c '%U:%G' "$trusted_script")" == "root:root" ]] || fail "Trusted provisioner must be owned by root."
[[ -f "$trusted_helper" && ! -L "$trusted_helper" ]] || fail "Trusted root controller source is missing or is a symlink."
[[ "$(stat -c '%U:%G' "$trusted_helper")" == "root:root" ]] || fail "Trusted root controller source must be owned by root."
for trusted_file in "$trusted_script" "$trusted_helper"; do
  trusted_mode="$(stat -c '%a' "$trusted_file")"
  [[ "$trusted_mode" =~ ^[0-7]{3,4}$ ]] || fail "Trusted source has an invalid permission mode."
  (( (8#$trusted_mode & 0022) == 0 )) || fail "Trusted source must not be group/world writable."
done
[[ "$(git -C "$TRUSTED_ROOT" rev-parse --show-toplevel)" == "$TRUSTED_ROOT" ]] || fail "Provisioner must run from the root of its trusted checkout."
[[ "$(git -C "$TRUSTED_ROOT" rev-parse --show-object-format)" == "sha256" ]] || fail "Trusted checkout must use SHA-256 Git object format."
[[ "$(git -C "$TRUSTED_ROOT" rev-parse HEAD)" == "$EXPECTED_COMMIT" ]] || fail "Trusted checkout HEAD does not match --expected-commit."
git -C "$TRUSTED_ROOT" cat-file -e "$EXPECTED_COMMIT^{commit}" || fail "Expected commit object is unavailable."
[[ -z "$(git -C "$TRUSTED_ROOT" status --porcelain --untracked-files=all)" ]] || fail "Trusted bootstrap checkout must be completely clean."
[[ "$(readlink -f -- "${BASH_SOURCE[0]}")" == "$trusted_script" ]] || fail "Executed provisioner is not the tracked file in the trusted checkout."
[[ "$(git -C "$TRUSTED_ROOT" rev-parse "$EXPECTED_COMMIT:scripts/provision-host-acceptance.sh")" == "$(git -C "$TRUSTED_ROOT" hash-object "$trusted_script")" ]] || fail "Provisioner source differs from the expected commit."
[[ "$(git -C "$TRUSTED_ROOT" remote get-url origin)" == *"$REPOSITORY"* ]] || fail "Trusted checkout origin is not the approved NexBridge repository."
[[ "$(git -C "$TRUSTED_ROOT" hash-object "$trusted_helper")" == "$HELPER_GIT_BLOB_SHA256" ]] || fail "Trusted root controller source does not match the pinned reviewed Git blob."
[[ "$(git -C "$TRUSTED_ROOT" rev-parse "$EXPECTED_COMMIT:$HELPER_SOURCE")" == "$HELPER_GIT_BLOB_SHA256" ]] || fail "Expected commit does not contain the pinned root controller blob."

for command in getent id useradd groupadd usermod install visudo systemctl systemd-run git sha256sum mktemp stat readlink; do
  command -v "$command" >/dev/null 2>&1 || fail "Required command is unavailable: $command."
done

[[ -d "$WORKSPACE" && ! -L "$WORKSPACE" ]] || fail "Expected self-hosted runner checkout is missing or is a symlink: $WORKSPACE."
[[ "$(stat -c '%U' "$WORKSPACE")" == "$OWNER" ]] || fail "Runner checkout must be owned by $OWNER."
[[ "$(git -C "$WORKSPACE" rev-parse --show-object-format)" == "sha256" ]] || fail "Checkout must use SHA-256 Git object format."
[[ "$(git -C "$WORKSPACE" remote get-url origin)" == *"$REPOSITORY"* ]] || fail "Checkout origin is not the approved NexBridge repository."
# Runner workspace is untrusted candidate input. Its helper is never read
# or installed by this privileged provisioner.

owner_entry="$(getent passwd "$OWNER" || true)"
[[ -n "$owner_entry" ]] || fail "Owner login does not exist: $OWNER."
IFS=: read -r _ _ owner_uid owner_gid _ owner_home owner_shell <<<"$owner_entry"
[[ "$owner_uid" =~ ^[1-9][0-9]*$ && "$owner_home" == /* && -d "$owner_home" ]] || fail "Owner must be a non-root login with an existing home."
[[ "$owner_shell" != /usr/sbin/nologin && "$owner_shell" != /sbin/nologin && "$owner_shell" != /bin/false ]] || fail "Owner must have an interactive login shell."

# Require real system-manager support and the exact sandbox properties used
# by the acceptance controller before making any persistent host changes.
systemctl show --property=Version --value >/dev/null 2>&1 || fail "System systemd manager is unavailable."
probe_output="$(systemd-run --system --wait --pipe --collect \
  --property=Type=exec \
  --property=NoNewPrivileges=yes \
  --property=PrivateUsers=yes \
  --property=PrivateMounts=yes \
  --property=ProtectSystem=strict \
  --property=ProtectHome=yes \
  --property=PrivateTmp=yes \
  --property=PrivateDevices=yes \
  --property=ProtectKernelTunables=yes \
  --property=ProtectKernelModules=yes \
  --property=ProtectControlGroups=yes \
  --property=RestrictSUIDSGID=yes \
  --property=LockPersonality=yes \
  --property=RestrictRealtime=yes \
  --property=UMask=0077 \
  -- /usr/bin/true 2>&1)" || fail "Target systemd/kernel cannot start the required hardened transient service: $probe_output"

ensure_group() {
  local name="$1"
  if ! getent group "$name" >/dev/null; then
    [[ "$MODE" == "apply" ]] || fail "Missing group $name (rerun with --apply)."
    groupadd --system "$name"
  fi
  local gid
  gid="$(getent group "$name" | cut -d: -f3)"
  [[ "$gid" =~ ^[1-9][0-9]*$ ]] || fail "Group $name has an invalid/non-root GID."
}
for group in "${SERVICE_GROUPS[@]}"; do ensure_group "$group"; done

ensure_user() {
  local name="$1" primary="$2"
  if ! getent passwd "$name" >/dev/null; then
    [[ "$MODE" == "apply" ]] || fail "Missing service account $name (rerun with --apply)."
    useradd --system --no-create-home --home-dir /nonexistent \
      --shell /usr/sbin/nologin --gid "$primary" "$name"
  fi
  local entry uid gid home shell expected_gid
  entry="$(getent passwd "$name")"
  IFS=: read -r _ _ uid gid _ home shell <<<"$entry"
  expected_gid="$(getent group "$primary" | cut -d: -f3)"
  [[ "$uid" =~ ^[1-9][0-9]*$ && "$gid" == "$expected_gid" ]] || fail "$name must have a unique non-root UID and private primary group $primary."
  [[ "$home" == /nonexistent && "$shell" == /usr/sbin/nologin ]] || fail "$name must use /nonexistent and /usr/sbin/nologin."
}

ensure_user nexbridge-agent nexbridge-agent
ensure_user nexbridge-executor nexbridge-executor
ensure_user nexbridge-project-store nexbridge-project-store

set_exact_service_groups() {
  local user="$1"; shift
  local -a wanted=("$@")
  local actual
  actual="$(id -G "$user" | tr ' ' '\n' | sort -n | tr '\n' ' ')"
  local wanted_ids=() group
  for group in "${wanted[@]}"; do wanted_ids+=("$(getent group "$group" | cut -d: -f3)"); done
  local primary_gid
  primary_gid="$(id -g "$user")"
  wanted_ids+=("$primary_gid")
  local expected
  expected="$(printf '%s\n' "${wanted_ids[@]}" | sort -n | uniq | tr '\n' ' ')"
  if [[ "$actual" != "$expected" ]]; then
    [[ "$MODE" == "apply" ]] || fail "$user group memberships differ from the required exact set."
    if (("${#wanted[@]}" == 0)); then
      usermod --groups "" "$user"
    else
      local csv
      csv="$(IFS=,; echo "${wanted[*]}")"
      usermod --groups "$csv" "$user"
    fi
  fi
  actual="$(id -G "$user" | tr ' ' '\n' | sort -n | uniq | tr '\n' ' ')"
  [[ "$actual" == "$expected" ]] || fail "Could not establish exact group memberships for $user."
}
set_exact_service_groups nexbridge-agent
set_exact_service_groups nexbridge-executor nexbridge-executor-rpc nexbridge-workspace
set_exact_service_groups nexbridge-project-store nexbridge-approval nexbridge-project-read nexbridge-project-write nexbridge-workspace

# The interactive Broker identity retains its ordinary host groups; only the
# two narrowly required NexBridge memberships are appended.
for group in nexbridge-approval nexbridge-executor-rpc; do
  if ! id -nG "$OWNER" | tr ' ' '\n' | grep -Fxq "$group"; then
    [[ "$MODE" == "apply" ]] || fail "$OWNER is missing required membership $group."
    usermod --append --groups "$group" "$OWNER"
  fi
done

uids="$(printf '%s\n' "$owner_uid" "$(id -u nexbridge-agent)" "$(id -u nexbridge-executor)" "$(id -u nexbridge-project-store)" | sort -n | uniq | wc -l)"
gids="$(printf '%s\n' "$owner_gid" "$(id -g nexbridge-agent)" "$(id -g nexbridge-executor)" "$(id -g nexbridge-project-store)" | sort -n | uniq | wc -l)"
[[ "$uids" -eq 4 && "$gids" -eq 4 ]] || fail "Broker, Agent, Executor and Project Store must have distinct UIDs and primary GIDs."

if [[ "$MODE" == "check" ]]; then
  [[ -f "$HELPER_DEST" && ! -L "$HELPER_DEST" ]] || fail "Root-owned controller is not installed."
  [[ "$(stat -c '%U:%G:%a' "$HELPER_DEST")" == "root:root:755" ]] || fail "Installed controller ownership/mode is unsafe."
  [[ -f "$SUDOERS_DEST" && ! -L "$SUDOERS_DEST" ]] || fail "Scoped sudoers entry is not installed."
  [[ "$(stat -c '%U:%G:%a' "$SUDOERS_DEST")" == "root:root:440" ]] || fail "Scoped sudoers ownership/mode is unsafe."
  visudo -cf "$SUDOERS_DEST" >/dev/null || fail "Scoped sudoers syntax is invalid."
  [[ "$(sha256sum "$HELPER_DEST" | cut -d' ' -f1)" == "$(sha256sum "$trusted_helper" | cut -d' ' -f1)" ]] || fail "Installed controller differs from the trusted bootstrap source."
  info "PASS: host identities, systemd sandbox prerequisites, controller and sudoers are present."
  exit 0
fi

# Install the reviewed controller atomically. The controller itself binds each
# later invocation to the exact checkout SHA and its own source hash.
install -d -o root -g root -m 0755 /usr/local/libexec
tmp_helper="$(mktemp /usr/local/libexec/.nexbridge-host-acceptance.XXXXXX)"
trap 'rm -f -- "$tmp_helper"' EXIT
install -o root -g root -m 0755 "$trusted_helper" "$tmp_helper"
mv -f -- "$tmp_helper" "$HELPER_DEST"
trap - EXIT

sudoers_tmp="$(mktemp /etc/sudoers.d/.nexbridge-host-acceptance.XXXXXX)"
trap 'rm -f -- "$sudoers_tmp"' EXIT
printf '%s ALL=(root) NOPASSWD: %s\n' "$OWNER" "$HELPER_DEST" >"$sudoers_tmp"
chown root:root "$sudoers_tmp"
chmod 0440 "$sudoers_tmp"
visudo -cf "$sudoers_tmp" >/dev/null || fail "Generated sudoers entry failed validation."
mv -f -- "$sudoers_tmp" "$SUDOERS_DEST"
trap - EXIT
visudo -cf "$SUDOERS_DEST" >/dev/null || fail "Installed sudoers entry failed validation."

[[ "$(stat -c '%U:%G:%a' "$HELPER_DEST")" == "root:root:755" ]] || fail "Controller installation metadata is invalid."
[[ "$(stat -c '%U:%G:%a' "$SUDOERS_DEST")" == "root:root:440" ]] || fail "Sudoers installation metadata is invalid."
[[ "$(sha256sum "$HELPER_DEST" | cut -d' ' -f1)" == "$(sha256sum "$trusted_helper" | cut -d' ' -f1)" ]] || fail "Installed controller digest does not match the trusted bootstrap source."

info "PASS: NexBridge host acceptance bootstrap completed."
info "Owner Broker: $OWNER (uid=$owner_uid)"
info "Agent: nexbridge-agent (uid=$(id -u nexbridge-agent))"
info "Executor: nexbridge-executor (uid=$(id -u nexbridge-executor))"
info "Project Store: nexbridge-project-store (uid=$(id -u nexbridge-project-store))"
info "Installed only the acceptance controller and its exact sudoers command."
info "No production services or systemd units were installed, enabled, started, or restarted."

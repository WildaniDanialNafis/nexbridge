#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

readonly SOURCE_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
readonly HELPER_SOURCE="${SOURCE_DIR}/nexbridge-executor-sandbox"
readonly HELPER_TARGET="/usr/local/libexec/nexbridge-executor-sandbox"
readonly POLICY_TARGET="/etc/nexbridge/executor-sandbox.json"
readonly SUDOERS_TARGET="/etc/sudoers.d/nexbridge-executor-sandbox"
readonly SCOPE_REGISTRY="/var/lib/nexbridge/executor-sandbox-scopes"

MODE="check"
EXPECTED_SHA256=""
while (($#)); do
  case "$1" in
    --check) MODE="check"; shift ;;
    --apply) MODE="apply"; shift ;;
    --expected-sha256)
      (($# >= 2)) || { echo "--expected-sha256 requires a SHA-256 digest." >&2; exit 2; }
      EXPECTED_SHA256="$2"; shift 2 ;;
    --help|-h)
      cat <<'USAGE'
Usage: sudo bash agent/packaging/upgrade-executor-sandbox.sh [--check|--apply] --expected-sha256 <64-char-sha256>

--check  Verify that the installed root helper exactly matches the reviewed source.
--apply  Atomically replace only /usr/local/libexec/nexbridge-executor-sandbox.
         Existing policy, sudoers, registry, and NexBridge services are preserved.

Run from a root-owned, non-group/world-writable checkout containing the reviewed
helper source. --apply refuses to proceed while workspace scopes or registry
records exist. It does not restart or stop any service.
USAGE
      exit 0 ;;
    *) echo "Unknown argument: $1" >&2; exit 2 ;;
  esac
done

fail() { printf 'BLOCKED: %s\n' "$*" >&2; exit 1; }
info() { printf '%s\n' "$*"; }

[[ "$EUID" -eq 0 ]] || fail "Run this upgrade procedure as root."
[[ "$EXPECTED_SHA256" =~ ^[0-9a-f]{64}$ ]] || fail "A full lowercase --expected-sha256 digest is required."
[[ -d "$SOURCE_DIR" && ! -L "$SOURCE_DIR" ]] || fail "Helper source directory is missing or is a symlink."
[[ "$(stat -c '%u' "$SOURCE_DIR")" == "0" ]] || fail "Reviewed source directory must be root-owned."
SOURCE_MODE="$(stat -c '%a' "$SOURCE_DIR")"
(( (8#$SOURCE_MODE & 0022) == 0 )) || fail "Reviewed source directory must not be group/world writable."
[[ -f "$HELPER_SOURCE" && ! -L "$HELPER_SOURCE" ]] || fail "Reviewed helper source must be a regular non-symlink file."
[[ "$(stat -c '%u' "$HELPER_SOURCE")" == "0" ]] || fail "Reviewed helper source must be root-owned."
SOURCE_MODE="$(stat -c '%a' "$HELPER_SOURCE")"
(( (8#$SOURCE_MODE & 0022) == 0 )) || fail "Reviewed helper source must not be group/world writable."

for directory in /usr/local/libexec /etc/nexbridge /etc/sudoers.d /var/lib/nexbridge "$SCOPE_REGISTRY"; do
  [[ -d "$directory" && ! -L "$directory" ]] || fail "Required real directory is missing: $directory"
  [[ "$(stat -c '%u' "$directory")" == "0" ]] || fail "Directory must be root-owned: $directory"
  directory_mode="$(stat -c '%a' "$directory")"
  (( (8#$directory_mode & 0022) == 0 )) || fail "Directory must not be group/world writable: $directory"
done

[[ -f "$POLICY_TARGET" && ! -L "$POLICY_TARGET" ]] || fail "Existing Executor policy is missing or is a symlink."
[[ "$(stat -c '%u:%a' "$POLICY_TARGET")" == "0:600" ]] || fail "Executor policy must remain root-owned mode 0600."
[[ -f "$SUDOERS_TARGET" && ! -L "$SUDOERS_TARGET" ]] || fail "Existing Executor sudoers file is missing or is a symlink."
[[ "$(stat -c '%u:%a' "$SUDOERS_TARGET")" == "0:440" ]] || fail "Executor sudoers must remain root-owned mode 0440."
visudo -cf "$SUDOERS_TARGET" >/dev/null || fail "Existing Executor sudoers syntax is invalid."
[[ -f "$HELPER_TARGET" && ! -L "$HELPER_TARGET" ]] || fail "Installed Executor helper is missing or is a symlink."
[[ "$(stat -c '%u:%a' "$HELPER_TARGET")" == "0:755" ]] || fail "Installed Executor helper must be root-owned mode 0755."

SOURCE_SHA256="$(sha256sum "$HELPER_SOURCE" | awk '{print $1}')"
[[ "$SOURCE_SHA256" == "$EXPECTED_SHA256" ]] || fail "Reviewed helper source digest does not match --expected-sha256."
INSTALLED_SHA256="$(sha256sum "$HELPER_TARGET" | awk '{print $1}')"

if [[ "$INSTALLED_SHA256" == "$EXPECTED_SHA256" ]]; then
  info "PASS: installed Executor sandbox helper already matches the reviewed source ($EXPECTED_SHA256)."
  exit 0
fi

if [[ "$MODE" == "check" ]]; then
  fail "Installed helper is stale (installed=$INSTALLED_SHA256 expected=$EXPECTED_SHA256). Re-run with --apply after reviewing the target host."
fi

ACTIVE_SCOPES="$(systemctl list-units --all --plain --no-legend --no-pager 'nexbridge-workspace-*.service')"
[[ -z "$ACTIVE_SCOPES" ]] || fail "Workspace systemd scopes exist; do not replace the helper until they have been safely drained."
REGISTRY_ENTRY="$(find "$SCOPE_REGISTRY" -mindepth 1 -maxdepth 1 -print -quit)"
[[ -z "$REGISTRY_ENTRY" ]] || fail "Workspace scope registry is not empty; reconcile scopes before replacing the helper."

TEMP_HELPER="$(mktemp /usr/local/libexec/.nexbridge-executor-sandbox.XXXXXX)"
cleanup() {
  local status=$?
  trap - EXIT
  [[ -z "${TEMP_HELPER:-}" ]] || rm -f -- "$TEMP_HELPER" || status=1
  return "$status"
}
trap cleanup EXIT

install -o root -g root -m 0755 "$HELPER_SOURCE" "$TEMP_HELPER"
[[ "$(sha256sum "$TEMP_HELPER" | awk '{print $1}')" == "$EXPECTED_SHA256" ]] || fail "Staged helper digest changed before activation."
mv -T -- "$TEMP_HELPER" "$HELPER_TARGET"
TEMP_HELPER=""
trap - EXIT

[[ "$(stat -c '%u:%a' "$HELPER_TARGET")" == "0:755" ]] || fail "Upgraded helper ownership/mode is invalid."
[[ "$(sha256sum "$HELPER_TARGET" | awk '{print $1}')" == "$EXPECTED_SHA256" ]] || fail "Installed helper digest does not match the reviewed source."
info "PASS: Executor sandbox helper upgraded atomically."
info "Preserved the existing policy, sudoers rule, scope registry, and all NexBridge services."
info "No service was stopped, started, enabled, disabled, or restarted."

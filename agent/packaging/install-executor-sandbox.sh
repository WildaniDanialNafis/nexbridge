#!/usr/bin/env bash
set -euo pipefail

if [[ ${EUID} -ne 0 ]]; then
  echo "Run this installer as root." >&2
  exit 1
fi

SOURCE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HELPER_SOURCE="${SOURCE_DIR}/nexbridge-executor-sandbox"
SUDOERS_SOURCE="${SOURCE_DIR}/nexbridge-executor-sandbox.sudoers"

HELPER_TARGET="/usr/local/libexec/nexbridge-executor-sandbox"
POLICY_TARGET="/etc/nexbridge/executor-sandbox.json"
SUDOERS_TARGET="/etc/sudoers.d/nexbridge-executor-sandbox"

for file in "$HELPER_SOURCE" "$SUDOERS_SOURCE"; do
  if [[ ! -f "$file" || -L "$file" ]]; then
    echo "Required source file is missing or is a symlink: $file" >&2
    exit 1
  fi
done

command -v visudo >/dev/null 2>&1 || {
  echo "visudo is required." >&2
  exit 1
}

if [[ ! -d /etc/nexbridge || -L /etc/nexbridge ]]; then
  echo "/etc/nexbridge must exist as a real directory." >&2
  exit 1
fi

if [[ ! -f "$POLICY_TARGET" || -L "$POLICY_TARGET" ]]; then
  echo "A reviewed regular policy file must exist at $POLICY_TARGET." >&2
  exit 1
fi

POLICY_UID="$(stat -c '%u' "$POLICY_TARGET")"
POLICY_MODE="$(stat -c '%a' "$POLICY_TARGET")"

if [[ "$POLICY_UID" != "0" || "$POLICY_MODE" != "600" ]]; then
  echo "Policy must already be root-owned with mode 0600." >&2
  echo "Current policy: uid=$POLICY_UID mode=$POLICY_MODE" >&2
  exit 1
fi

for directory in /usr/local/libexec /etc/sudoers.d /var/lib/nexbridge; do
  if [[ ! -e "$directory" ]]; then
    install -d -o root -g root -m 0755 "$directory"
  elif [[ ! -d "$directory" || -L "$directory" ]]; then
    echo "Expected a real directory: $directory" >&2
    exit 1
  fi

  DIR_UID="$(stat -c '%u' "$directory")"
  DIR_MODE="$(stat -c '%a' "$directory")"

  if [[ "$DIR_UID" != "0" ]] || (( (8#$DIR_MODE & 0022) != 0 )); then
    echo "Directory must be root-owned and not group/world writable: $directory" >&2
    exit 1
  fi
done

SCOPE_REGISTRY="/var/lib/nexbridge/executor-sandbox-scopes"
if [[ ! -e "$SCOPE_REGISTRY" && ! -L "$SCOPE_REGISTRY" ]]; then
  install -d -o root -g root -m 0700 "$SCOPE_REGISTRY"
fi
if [[ ! -d "$SCOPE_REGISTRY" || -L "$SCOPE_REGISTRY" ]]; then
  echo "Workspace scope registry must be a real directory: $SCOPE_REGISTRY" >&2
  exit 1
fi
REGISTRY_UID="$(stat -c '%u' "$SCOPE_REGISTRY")"
REGISTRY_MODE="$(stat -c '%a' "$SCOPE_REGISTRY")"
if [[ "$REGISTRY_UID" != "0" || "$REGISTRY_MODE" != "700" ]]; then
  echo "Workspace scope registry must be root-owned with mode 0700." >&2
  exit 1
fi

# This installer is for first-time installation only.
for target in "$HELPER_TARGET" "$SUDOERS_TARGET"; do
  if [[ -e "$target" || -L "$target" ]]; then
    echo "Refusing to replace an existing target: $target" >&2
    echo "Use a separately reviewed upgrade procedure." >&2
    exit 1
  fi
done

TEMP_SUDOERS="$(mktemp /etc/sudoers.d/.nexbridge-executor-sandbox.XXXXXX)"
TEMP_HELPER="$(mktemp /usr/local/libexec/.nexbridge-executor-sandbox.XXXXXX)"
HELPER_INSTALLED=0

cleanup() {
  local status=$?
  trap - EXIT

  if [[ "$HELPER_INSTALLED" == "1" ]]; then
    if [[ -e "$SUDOERS_TARGET" ]]; then
      rm -f -- "$SUDOERS_TARGET" || status=1
    fi
    rm -f -- "$HELPER_TARGET" || status=1
  fi

  [[ -z "$TEMP_SUDOERS" ]] || rm -f -- "$TEMP_SUDOERS" || status=1
  [[ -z "$TEMP_HELPER" ]] || rm -f -- "$TEMP_HELPER" || status=1

  return "$status"
}
trap cleanup EXIT

install -o root -g root -m 0440 "$SUDOERS_SOURCE" "$TEMP_SUDOERS"
install -o root -g root -m 0755 "$HELPER_SOURCE" "$TEMP_HELPER"

visudo -cf "$TEMP_SUDOERS"

# Install helper first. It is not sudo-authorized until sudoers is activated.
mv -T -- "$TEMP_HELPER" "$HELPER_TARGET"
TEMP_HELPER=""
HELPER_INSTALLED=1

# Activate the narrowly scoped sudo rule last.
mv -T -- "$TEMP_SUDOERS" "$SUDOERS_TARGET"
TEMP_SUDOERS=""

visudo -cf "$SUDOERS_TARGET"
HELPER_INSTALLED=0

echo "Executor sandbox helper and sudoers installed."
echo "Existing policy and /etc/nexbridge metadata were preserved."

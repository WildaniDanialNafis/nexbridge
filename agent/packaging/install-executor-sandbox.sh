#!/usr/bin/env bash
set -euo pipefail

if [[ ${EUID} -ne 0 ]]; then
  echo "Run this installer as root." >&2
  exit 1
fi

SOURCE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
install -d -o root -g root -m 0755 /usr/local/libexec /etc/nexbridge /etc/sudoers.d
install -o root -g root -m 0755 "${SOURCE_DIR}/nexbridge-executor-sandbox" /usr/local/libexec/nexbridge-executor-sandbox

if [[ ! -e /etc/nexbridge/executor-sandbox.json ]]; then
  install -o root -g root -m 0600 "${SOURCE_DIR}/nexbridge-executor-sandbox.json.example" /etc/nexbridge/executor-sandbox.json
  echo "Created /etc/nexbridge/executor-sandbox.json; configure its explicit project allowlist before enabling production."
else
  chown root:root /etc/nexbridge/executor-sandbox.json
  chmod 0600 /etc/nexbridge/executor-sandbox.json
fi

install -o root -g root -m 0440 "${SOURCE_DIR}/nexbridge-executor-sandbox.sudoers" /etc/sudoers.d/nexbridge-executor-sandbox
visudo -cf /etc/sudoers.d/nexbridge-executor-sandbox

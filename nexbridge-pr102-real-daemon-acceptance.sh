#!/usr/bin/env bash
# NexBridge PR #102 real-daemon acceptance wrapper.
# Disposable VM only. No package installation, permission changes, systemd
# configuration changes, service restarts, or production-host operations.

set -Eeuo pipefail
umask 077

readonly EXPECTED_UBUNTU_ID="ubuntu"
readonly EXPECTED_UBUNTU_VERSION="26.04"
readonly EXPECTED_UBUNTU_PRETTY_NAME="Ubuntu 26.04.1 LTS"
readonly EXPECTED_KERNEL_BASE="7.0.0"
readonly EXPECTED_SYSTEMD_VERSION="259.9-0ubuntu0.1"
readonly EXPECTED_SUDO_RS_VERSION="0.2.13-0ubuntu1.3"
readonly EXPECTED_SUDO_PATH="/usr/lib/cargo/bin/sudo"

readonly LOG_DIR="${NEXBRIDGE_ACCEPTANCE_LOG_DIR:-$PWD/nexbridge-pr102-acceptance-$(date -u +%Y%m%dT%H%M%SZ)}"
readonly SUMMARY="$LOG_DIR/acceptance-summary.txt"
readonly ENV_LOG="$LOG_DIR/environment.txt"
readonly CGROUP_LOG="$LOG_DIR/cgroup-diagnostics.txt"
readonly COMMAND_LOG="$LOG_DIR/acceptance-command.log"

mkdir -p "$LOG_DIR"
: >"$SUMMARY"; : >"$ENV_LOG"; : >"$CGROUP_LOG"; : >"$COMMAND_LOG"

record() { printf '%s\n' "$*" | tee -a "$SUMMARY"; }

capture_cgroups() {
  {
    printf 'timestamp=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    printf 'systemd=%s\n' "$(systemd --version | head -n1)"
    printf '%s\n' 'cgroup_mount:'
    findmnt -no TARGET,FSTYPE,OPTIONS /sys/fs/cgroup || true
    printf '%s\n' 'systemd_scope_and_service_inventory:'
    systemctl list-units --all --no-legend --plain --type=scope --type=service 2>&1 || true
    python3 - "${NEXBRIDGE_SCOPE_UNIT:-}" <<'PY'
import errno
import os
import subprocess
import sys

requested = sys.argv[1].strip()
units = set()
if requested:
    units.add(requested)
else:
    result = subprocess.run(
        ["systemctl", "list-units", "--all", "--no-legend", "--plain",
         "--type=scope", "--type=service"],
        text=True, capture_output=True, check=False,
    )
    for line in result.stdout.splitlines():
        fields = line.split()
        if fields and any(word in fields[0].lower()
                          for word in ("nexbridge", "workspace", "executor")):
            units.add(fields[0])

if not units:
    print("NO_MATCHING_SCOPE_OR_SERVICE; set NEXBRIDGE_SCOPE_UNIT to the exact transient unit name")
for unit in sorted(units):
    result = subprocess.run(
        ["systemctl", "show", unit, "--property=Id", "--property=ControlGroup",
         "--property=ActiveState", "--property=SubState"],
        text=True, capture_output=True, check=False,
    )
    print(f"UNIT={unit}")
    print(f"SYSTEMCTL_EXIT={result.returncode}")
    if result.stdout:
        print(result.stdout.rstrip())
    if result.stderr:
        print(f"SYSTEMCTL_STDERR={result.stderr.rstrip()}")
    props = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
    control_group = props.get("ControlGroup", "")
    if not control_group:
        print("CONTROLGROUP=EMPTY_OR_UNAVAILABLE")
        continue
    path = os.path.normpath(os.path.join("/sys/fs/cgroup", control_group.lstrip("/")))
    print(f"CONTROLGROUP={control_group}")
    print(f"CGROUP_PATH={path}")
    try:
        st = os.stat(path)
        print(f"CGROUP_STAT=PASS mode={oct(st.st_mode)} inode={st.st_ino}")
    except OSError as exc:
        print(
            f"CGROUP_STAT=FAIL errno={exc.errno} "
            f"errno_name={errno.errorcode.get(exc.errno, 'UNKNOWN')} "
            f"message={exc.strerror!r}"
        )
        print(f"CGROUP_LSTAT_PATH={path}")
PY
  } >>"$CGROUP_LOG" 2>&1
}

on_exit() {
  rc=$?
  capture_cgroups || true
  if grep -q '^RESULT=BLOCKED$' "$SUMMARY"; then
    :
  elif (( rc != 0 )); then
    record "RESULT=FAIL"
    record "EXIT_CODE=$rc"
  fi
  record "CGROUP_LOG=$CGROUP_LOG"
}
trap on_exit EXIT

blocked() {
  record "RESULT=BLOCKED"
  record "REASON=$*"
  record "LOG_DIR=$LOG_DIR"
  exit 2
}

{
  . /etc/os-release
  printf 'ID=%s\nVERSION_ID=%s\nPRETTY_NAME=%s\n' \
    "${ID:-unknown}" "${VERSION_ID:-unknown}" "${PRETTY_NAME:-unknown}"
  printf 'KERNEL_RELEASE=%s\n' "$(uname -r)"
  printf 'KERNEL_BASE=%s\n' "$(uname -r | sed -E 's/^([0-9]+\.[0-9]+\.[0-9]+).*/\1/')"
  printf 'SYSTEMD_PACKAGE=%s\n' "$(dpkg-query -W -f='${Version}' systemd 2>&1)"
  printf 'SUDO_RS_PACKAGE=%s\n' "$(dpkg-query -W -f='${Version}' sudo-rs 2>&1)"
  printf 'SUDO_REALPATH=%s\n' "$(readlink -f "$(command -v sudo)" 2>/dev/null || true)"
  printf 'CGROUP_FS=%s\n' "$(stat -fc '%T' /sys/fs/cgroup 2>&1)"
  printf 'CGROUP_MOUNT='
  findmnt -no TARGET,FSTYPE,OPTIONS /sys/fs/cgroup 2>&1 || true
} | tee "$ENV_LOG"

actual_id="$(. /etc/os-release; printf '%s' "${ID:-}")"
actual_ubuntu="$(. /etc/os-release; printf '%s' "${VERSION_ID:-}")"
actual_pretty_name="$(. /etc/os-release; printf '%s' "${PRETTY_NAME:-}")"
actual_kernel="$(uname -r | sed -E 's/^([0-9]+\.[0-9]+\.[0-9]+).*/\1/')"
actual_systemd="$(dpkg-query -W -f='${Version}' systemd 2>/dev/null || true)"
actual_sudo_rs="$(dpkg-query -W -f='${Version}' sudo-rs 2>/dev/null || true)"
actual_sudo_path="$(readlink -f "$(command -v sudo)" 2>/dev/null || true)"

[[ "$actual_id" == "$EXPECTED_UBUNTU_ID" ]] ||
  blocked "Ubuntu distribution mismatch: expected $EXPECTED_UBUNTU_ID, got $actual_id"
[[ "$actual_ubuntu" == "$EXPECTED_UBUNTU_VERSION" ]] ||
  blocked "Ubuntu version mismatch: expected $EXPECTED_UBUNTU_VERSION, got $actual_ubuntu"
[[ "$actual_pretty_name" == "$EXPECTED_UBUNTU_PRETTY_NAME" ]] ||
  blocked "Ubuntu release mismatch: expected $EXPECTED_UBUNTU_PRETTY_NAME, got $actual_pretty_name"
[[ "$actual_kernel" == "$EXPECTED_KERNEL_BASE" ]] ||
  blocked "Kernel base mismatch: expected $EXPECTED_KERNEL_BASE, got $actual_kernel"
[[ "$actual_systemd" == "$EXPECTED_SYSTEMD_VERSION" ]] ||
  blocked "systemd mismatch: expected $EXPECTED_SYSTEMD_VERSION, got $actual_systemd"
[[ "$actual_sudo_rs" == "$EXPECTED_SUDO_RS_VERSION" ]] ||
  blocked "sudo-rs mismatch: expected $EXPECTED_SUDO_RS_VERSION, got $actual_sudo_rs"
[[ "$actual_sudo_path" == "$EXPECTED_SUDO_PATH" ]] ||
  blocked "sudo executable mismatch: expected $EXPECTED_SUDO_PATH, got $actual_sudo_path"
[[ "$(stat -fc '%T' /sys/fs/cgroup)" == "cgroup2fs" ]] ||
  blocked "Unified cgroup v2 required; /sys/fs/cgroup is not cgroup2fs"
[[ "$EUID" -ne 0 ]] || blocked "Run as the normal acceptance operator, not root"
sudo -n true || blocked "Non-interactive sudo is unavailable"

record "BASELINE=PASS"
record "UBUNTU=$actual_id $actual_ubuntu"
record "UBUNTU_PRETTY_NAME=$actual_pretty_name"
record "KERNEL_BASE=$actual_kernel"
record "SYSTEMD=$actual_systemd"
record "SUDO_RS=$actual_sudo_rs"
record "SUDO_PATH=$actual_sudo_path"
record "KERNEL_FLAVOR_LIMITATION=generic and Azure flavor/ABI differences accepted when kernel base is 7.0.0"

if (($# == 0)); then
  set -- sudo -n bash /usr/local/libexec/nexbridge-real-daemon-acceptance
fi

record "ACCEPTANCE_COMMAND=$*"
record "ACCEPTANCE_STARTED=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
set +e
"$@" 2>&1 | tee "$COMMAND_LOG"
command_rc=${PIPESTATUS[0]}
set -e
record "ACCEPTANCE_EXIT_CODE=$command_rc"
record "COMMAND_LOG=$COMMAND_LOG"
capture_cgroups

if (( command_rc != 0 )); then
  record "RESULT=FAIL"
  exit "$command_rc"
fi

record "RESULT=PASS"
record "LOG_DIR=$LOG_DIR"

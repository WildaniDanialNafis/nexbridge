#!/usr/bin/env bash
set -euo pipefail

bash -n scripts/provision-project-store-identities.sh
bash -n scripts/provision-host-acceptance.sh

MODE="${1:---preflight-only}"
HOST_IDS=(
  HOST-001 HOST-002 HOST-003 HOST-004 HOST-005
  HOST-006 HOST-007 HOST-008 HOST-009 HOST-010
)

if [[ "$MODE" != "--preflight-only" ]]; then
  echo "Refusing host execution: target-host case execution requires the separately reviewed disposable service fixture and case runner." >&2
  exit 2
fi

FIXTURE_ROOT="$(mktemp -d /tmp/nexbridge-host-acceptance.XXXXXX)"
chmod 0700 "$FIXTURE_ROOT"
cleanup() {
  case "$FIXTURE_ROOT" in
    /tmp/nexbridge-host-acceptance.*)
      rm -rf -- "$FIXTURE_ROOT"
      ;;
    *)
      echo "Refusing cleanup outside the dedicated host fixture root." >&2
      exit 3
      ;;
  esac
}
trap cleanup EXIT

touch "$FIXTURE_ROOT/.nexbridge-host-fixture"
chmod 0600 "$FIXTURE_ROOT/.nexbridge-host-fixture"
python3 - "$FIXTURE_ROOT" <<'PY'
import ctypes
import grp
import json
import os
import platform
import pwd
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

fixture = Path(sys.argv[1]).resolve(strict=True)
if fixture.parent != Path("/tmp") or not fixture.name.startswith("nexbridge-host-acceptance."):
    raise SystemExit("Host fixture escaped its dedicated temporary root.")
marker = fixture / ".nexbridge-host-fixture"
info = marker.lstat()
if not marker.is_file() or marker.is_symlink() or info.st_uid != os.geteuid():
    raise SystemExit("Host fixture marker ownership or type is invalid.")

def command_available(*argv):
    executable = shutil.which(argv[0])
    if not executable:
        return False
    try:
        return subprocess.run([executable, *argv[1:]], stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              timeout=3, check=False).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False

def command_diagnostic(*argv):
    executable = shutil.which(argv[0])
    if not executable:
        return {"supported": False, "reason": "executable-not-found"}
    try:
        result = subprocess.run(
            [executable, *argv[1:]], stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, timeout=15, check=False,
        )
        return {
            "supported": result.returncode == 0,
            "exit_code": result.returncode,
            "stdout": result.stdout[-600:].strip(),
            "stderr": result.stderr[-600:].strip(),
        }
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"supported": False, "reason": type(exc).__name__}

def systemd_service_property_probe(property_name, value="yes"):
    return command_diagnostic(
        "sudo", "-n", "systemd-run", "--system", "--wait", "--pipe",
        "--property=Type=exec", "--property=NoNewPrivileges=yes",
        f"--property={property_name}={value}", "--", "/usr/bin/true",
    )

def account_details(name):
    try:
        account = pwd.getpwnam(name)
    except KeyError:
        return {"present": False}
    memberships = {group.gr_name for group in grp.getgrall() if account.pw_name in group.gr_mem}
    try:
        memberships.add(grp.getgrgid(account.pw_gid).gr_name)
    except KeyError:
        pass
    return {
        "present": True,
        "uid": account.pw_uid,
        "primary_gid": account.pw_gid,
        "non_login_shell": account.pw_shell in {"/usr/sbin/nologin", "/sbin/nologin", "/bin/false"},
        "nexbridge_groups": sorted(name for name in memberships if name.startswith("nexbridge-")),
    }

def group_exists(name):
    try:
        grp.getgrnam(name)
        return True
    except KeyError:
        return False

def landlock_abi():
    # Linux landlock_create_ruleset(NULL, 0, LANDLOCK_CREATE_RULESET_VERSION).
    syscall = getattr(os, "SYS_landlock_create_ruleset", 444)
    libc = ctypes.CDLL(None, use_errno=True)
    result = libc.syscall(ctypes.c_long(syscall), ctypes.c_void_p(), ctypes.c_size_t(0), ctypes.c_uint(1))
    return int(result) if result >= 0 else 0

def has_subuid_range():
    uid = os.getuid()
    try:
        for line in Path("/etc/subuid").read_text(encoding="utf-8").splitlines():
            fields = line.split(":")
            if len(fields) == 3 and fields[0] in {str(uid), pwd.getpwuid(uid).pw_name} and int(fields[2]) >= 1000:
                return True
    except (OSError, ValueError, KeyError):
        pass
    return False

service_accounts = {
    role: account_details("nexbridge-" + role)
    for role in ("agent", "executor", "project-store")
}
service_accounts["broker_is_owner_login"] = {
    "present": True,
    "uid": os.geteuid(),
    "primary_gid": os.getegid(),
    "nexbridge_groups": sorted(
        group.gr_name for group in grp.getgrall()
        if group.gr_name.startswith("nexbridge-")
        and (group.gr_gid in set(os.getgroups()) | {os.getegid()} or pwd.getpwuid(os.getuid()).pw_name in group.gr_mem)
    ),
}
required_groups = (
    "nexbridge-approval", "nexbridge-project-read", "nexbridge-project-write",
    "nexbridge-workspace", "nexbridge-executor-rpc",
)
groups = {name: group_exists(name) for name in required_groups}

sudo_nopasswd = command_available("sudo", "-n", "true")
user_namespace = command_available("unshare", "-Ur", "true")
mount_namespace = command_available("unshare", "-m", "true")
systemd_system_scope = command_available(
    "sudo", "-n", "systemd-run", "--system", "--wait", "--pipe", "--quiet",
    "--property=Type=exec", "--property=NoNewPrivileges=yes", "--", "/usr/bin/true"
)

ids = [f"HOST-{number:03d}" for number in range(1, 11)]
report = {
    "schema_version": 1,
    "candidate_sha": os.environ.get("GITHUB_SHA"),
    "timestamp": datetime.now(timezone.utc).isoformat(),
    "preflight_only": True,
    "target_host_execution": False,
    "fixture_root": str(fixture),
    "environment": {
        "kernel": platform.release(),
        "architecture": platform.machine(),
        "uid": os.geteuid(),
        "gid": os.getegid(),
        "supplementary_group_count": len(os.getgroups()),
        "landlock_abi": landlock_abi(),
        "systemd_system_scope": systemd_system_scope,
        "systemd_scope_sandbox": command_diagnostic(
            "sudo", "-n", "systemd-run", "--system", "--scope", "--quiet", "--collect",
            "--property=NoNewPrivileges=yes",
            "--property=PrivateUsers=yes",
            "--property=ProtectSystem=strict",
            "--property=ReadWritePaths=/tmp",
            "--property=PrivateTmp=yes",
            "--property=PrivateDevices=yes",
            "--property=ProtectKernelTunables=yes",
            "--property=ProtectKernelModules=yes",
            "--property=ProtectControlGroups=yes",
            "--property=RestrictSUIDSGID=yes",
            "--property=LockPersonality=yes",
            "--property=RestrictRealtime=yes",
            "--property=UMask=0077",
            "--", "/usr/bin/true",
        ),
        "systemd_service_minimal": command_diagnostic(
            "sudo", "-n", "systemd-run", "--system", "--wait", "--pipe",
            "--property=Type=exec", "--property=NoNewPrivileges=yes",
            "--", "/usr/bin/true",
        ),
        "systemd_service_private_users": command_diagnostic(
            "sudo", "-n", "systemd-run", "--system", "--wait", "--pipe",
            "--property=Type=exec", "--property=NoNewPrivileges=yes",
            "--property=PrivateUsers=yes", "--", "/usr/bin/true",
        ),
        "systemd_service_protect_system": command_diagnostic(
            "sudo", "-n", "systemd-run", "--system", "--wait", "--pipe",
            "--property=Type=exec", "--property=NoNewPrivileges=yes",
            "--property=ProtectSystem=strict", "--", "/usr/bin/true",
        ),
        "systemd_service_property_probes": {
            "PrivateTmp": systemd_service_property_probe("PrivateTmp"),
            "PrivateDevices": systemd_service_property_probe("PrivateDevices"),
            "ProtectKernelTunables": systemd_service_property_probe("ProtectKernelTunables"),
            "ProtectKernelModules": systemd_service_property_probe("ProtectKernelModules"),
            "ProtectControlGroups": systemd_service_property_probe("ProtectControlGroups"),
            "RestrictSUIDSGID": systemd_service_property_probe("RestrictSUIDSGID"),
            "LockPersonality": systemd_service_property_probe("LockPersonality"),
            "RestrictRealtime": systemd_service_property_probe("RestrictRealtime"),
            "ReadWritePaths": systemd_service_property_probe("ReadWritePaths", "/tmp"),
            "UMask": systemd_service_property_probe("UMask", "0077"),
        },
        "systemd_service_sandbox_no_collect": command_diagnostic(
            "sudo", "-n", "systemd-run", "--system", "--wait", "--pipe",
            "--property=Type=exec", "--property=NoNewPrivileges=yes",
            "--property=PrivateUsers=yes", "--property=ProtectSystem=strict",
            "--property=ReadWritePaths=/tmp", "--property=PrivateTmp=yes",
            "--property=PrivateDevices=yes", "--property=ProtectKernelTunables=yes",
            "--property=ProtectKernelModules=yes", "--property=ProtectControlGroups=yes",
            "--property=RestrictSUIDSGID=yes", "--property=LockPersonality=yes",
            "--property=RestrictRealtime=yes", "--property=UMask=0077",
            "--", "/usr/bin/true",
        ),
        "systemd_service_sandbox": command_diagnostic(
            "sudo", "-n", "systemd-run", "--system", "--wait", "--pipe", "--quiet", "--collect",
            "--property=NoNewPrivileges=yes",
            "--property=PrivateUsers=yes",
            "--property=ProtectSystem=strict",
            "--property=ReadWritePaths=/tmp",
            "--property=PrivateTmp=yes",
            "--property=PrivateDevices=yes",
            "--property=ProtectKernelTunables=yes",
            "--property=ProtectKernelModules=yes",
            "--property=ProtectControlGroups=yes",
            "--property=RestrictSUIDSGID=yes",
            "--property=LockPersonality=yes",
            "--property=RestrictRealtime=yes",
            "--property=UMask=0077",
            "--", "/usr/bin/true",
        ),
        "systemd_system_scope": systemd_system_scope,
        "systemd_system_scope_sandbox": command_diagnostic(
            "sudo", "-n", "systemd-run", "--system", "--scope", "--quiet", "--collect",
            "--property=NoNewPrivileges=yes",
            "--property=PrivateUsers=yes",
            "--property=ProtectSystem=strict",
            "--property=ReadWritePaths=/tmp",
            "--property=PrivateTmp=yes",
            "--property=PrivateDevices=yes",
            "--property=ProtectKernelTunables=yes",
            "--property=ProtectKernelModules=yes",
            "--property=ProtectControlGroups=yes",
            "--property=RestrictSUIDSGID=yes",
            "--property=LockPersonality=yes",
            "--property=RestrictRealtime=yes",
            "--property=UMask=0077",
            "--", "/usr/bin/true",
        ),
        "user_namespace": user_namespace,
        "mount_namespace": mount_namespace,
        "sudo_noninteractive": sudo_nopasswd,
        "subuid_range_available": has_subuid_range(),
        "commands": {name: shutil.which(name) is not None for name in
                     ("setpriv", "runuser", "useradd", "groupadd", "systemd-run")},
        "service_accounts_present": service_accounts,
        "service_groups_present": groups,
    },
    "cases": [
        {
            "test_id": test_id,
            "status": "BLOCKED",
            "reason": "Read-only capability inventory only; the isolated HOST acceptance assertions have not yet executed.",
        }
        for test_id in ids
    ],
}
Path("host-acceptance-preflight.json").write_text(
    json.dumps(report, indent=2, sort_keys=True) + "\n",
    encoding="utf-8",
)
print("Read-only target-host capability inventory completed; no service identities or host configuration were changed.")
PY

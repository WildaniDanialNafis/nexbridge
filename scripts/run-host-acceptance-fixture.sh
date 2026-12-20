#!/usr/bin/env bash
set -euo pipefail

MODE="${1:---preflight-only}"
HOST_IDS=(
  HOST-001 HOST-002 HOST-003 HOST-004 HOST-005
  HOST-006 HOST-007 HOST-008 HOST-009 HOST-010
)

if [[ "$MODE" != "--preflight-only" ]]; then
  echo "Refusing host execution: target-host case execution requires the separately approved service fixture and case runner." >&2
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
import json
import os
import platform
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
        "systemd_run_available": Path("/usr/bin/systemd-run").exists(),
        "landlock_lsm_present": Path("/sys/kernel/security/lsm").exists(),
    },
    "cases": [
        {
            "test_id": test_id,
            "status": "BLOCKED",
            "reason": "GitHub-hosted preflight is not the approved Ubuntu target host; no target-host assertion was executed.",
        }
        for test_id in ids
    ],
}
Path("host-acceptance-preflight.json").write_text(
    json.dumps(report, indent=2, sort_keys=True) + "\n",
    encoding="utf-8",
)
print("Host fixture preflight completed; HOST-001..HOST-010 remain BLOCKED.")
PY

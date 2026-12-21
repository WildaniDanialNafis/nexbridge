#!/usr/bin/env bash
set -euo pipefail

# The owner Broker is a systemd-managed transient service attached to an
# interactive PTY. Human approval continues to use /dev/tty; no approval
# material is accepted over the Agent/Cloudflare relay.
if [[ $# -ne 0 ]]; then
  echo "Usage: bash scripts/start-owner-broker-systemd.sh" >&2
  exit 64
fi
if [[ ! -t 0 || ! -t 1 ]]; then
  echo "Owner Broker must be started from an interactive foreground terminal." >&2
  exit 2
fi
if [[ ! -r /dev/tty ]]; then
  echo "Owner Broker requires an accessible controlling terminal." >&2
  exit 2
fi
if ! command -v systemd-run >/dev/null 2>&1 || ! command -v systemctl >/dev/null 2>&1; then
  echo "systemd-run and systemctl are required." >&2
  exit 2
fi
if [[ ! -r /etc/nexbridge/broker.env ]]; then
  echo "Missing protected Broker configuration: /etc/nexbridge/broker.env" >&2
  exit 2
fi
if [[ ! -x /opt/nexbridge/agent/.venv/bin/python ]]; then
  echo "NexBridge Agent virtualenv is missing from /opt/nexbridge." >&2
  exit 2
fi
if ! systemctl --user show-environment >/dev/null 2>&1; then
  echo "The owner systemd user manager is unavailable; refusing unmanaged Broker startup." >&2
  exit 2
fi
if systemctl --user is-active --quiet nexbridge-owner-broker.service; then
  echo "The NexBridge Owner Broker is already active." >&2
  exit 3
fi

# A transient *service* (not a scope) is supervised by the user's systemd
# manager. --pty is essential: LocalApprovalGate reads and verifies /dev/tty.
# Restart=on-failure recovers a crashed Broker process; replay protection and
# one-shot grants remain in the Broker's durable state database.
exec systemd-run \
  --user \
  --pty \
  --wait \
  --collect \
  --unit=nexbridge-owner-broker.service \
  --property=Type=exec \
  --property=Restart=on-failure \
  --property=RestartSec=2s \
  --property=KillMode=control-group \
  --property=NoNewPrivileges=yes \
  --property=UMask=0077 \
  --property=EnvironmentFile=/etc/nexbridge/broker.env \
  --property=WorkingDirectory=/opt/nexbridge/agent \
  -- /opt/nexbridge/agent/.venv/bin/python -u -m nexbridge_agent.service broker

# NexBridge v0.3.4 — Physical LAN Detection Fix

## Root cause

The v0.3.3 launcher derived the dashboard IP only from `ip -4 route get 1.1.1.1`. On some systems, a VPN, Docker network, bridge, or virtual adapter may be selected as the route source. The phone may still reach the laptop through its Wi-Fi address, but Next.js then allow-lists only the wrong virtual address. The WebSocket URL follows the host used by the browser, so the dashboard can remain disconnected when the correct LAN origin is not used/allowed.

## Changes

- Enumerate all active global IPv4 addresses on the laptop.
- Detect physical and wireless interfaces using interface state, carrier, and sysfs.
- Deprioritize common virtual interfaces (Docker, bridges, VPNs, Tailscale, WireGuard, etc.).
- Prefer a connected Wi-Fi interface for phone access, then a physical default-route NIC and other physical Ethernet interfaces.
- Allow all detected physical LAN IPs in Next.js `allowedDevOrigins`.
- Print the primary dashboard URL and additional physical LAN URLs.
- Add `NEXBRIDGE_LAN_IP_OVERRIDE` for an explicitly selected active address.
- Add regression tests for virtual-route vs Wi-Fi selection, multiple physical addresses, inactive interfaces, and manual override.
- Preserve all v0.3.3 functionality: Project Manager, Git Manager, Bash Paste Console, process lifecycle, folder manager, Worker status handshake, and stale Agent replacement.

## Manual acceptance

On the laptop, run `npm run start:lan`. Confirm the primary URL uses the actual Wi-Fi/Ethernet address reachable by the phone. Open the printed URL on the phone. Worker logs must show both `role=agent` and `role=dashboard` with `101 Switching Protocols`. Confirm folders and projects load.

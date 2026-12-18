# QA Release Matrix — NexBridge v0.3.4

## Automated checks executed in the build workspace

| Area | Check | Result |
|---|---|---:|
| Frontend | ESLint (`npm run lint`) | PASS, 0 warnings |
| Frontend | Next.js production build + TypeScript (`npm run build`) | PASS |
| Bridge + LAN | URL rewriting, request IDs, physical Wi-Fi selection, virtual-interface filtering, multiple IPs, override | 12/12 PASS |
| LAN detector CLI | Executed against build host network interfaces | PASS |
| Worker | JavaScript syntax and Durable Object regression tests | 5/5 PASS |
| Worker config | Wrangler TOML parse | PASS |
| Python Agent | Folder, project, process, Git, and pasted Bash tests | 29/29 PASS |
| Launcher | Bash syntax (`bash -n scripts/start-lan.sh`) | PASS |

**Total automated tests: 46/46 PASS.** ESLint and Next.js build/TypeScript also passed.

The full `npm run qa:local` orchestration was not executed end-to-end in the packaging workspace because the Wrangler CLI package was not available locally and npm registry installation timed out. Worker source syntax, Durable Object tests, and Wrangler TOML parsing were run independently and passed. On the user's Ubuntu machine, `npm install` installs Wrangler before `npm run qa:local` is run.

## Manual acceptance required on laptop + phone

1. `npm run start:lan` should select the physical Wi-Fi address when the phone connects over the same WLAN. For the reported machine, expected Wi-Fi address is `192.168.18.248`, not the virtual/default-route address `172.16.0.2`.
2. Launcher should list all active physical LAN dashboard URLs.
3. `NEXBRIDGE_ALLOWED_DEV_ORIGINS` should include the Wi-Fi address used by the phone.
4. Worker log should record both `role=agent` and `role=dashboard` with successful WebSocket upgrades.
5. Dashboard should show Agent online and display folders/projects.
6. Bash Paste Console, Git Manager, process controls, and folder creation should remain available.

Actual mobile network acceptance cannot be performed in the package build environment.

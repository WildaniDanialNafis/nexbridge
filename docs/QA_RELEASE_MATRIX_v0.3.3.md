# QA Release Matrix — NexBridge v0.3.3

## Automated checks

| Area | Check | Result |
|---|---|---:|
| Frontend | ESLint | PASS |
| Frontend | Next.js production build + TypeScript | PASS |
| Bridge utility | URL rewrite and request ID tests | 6/6 PASS |
| Worker | JavaScript syntax | PASS |
| Worker Durable Object | Status, forwarding, stale Agent replacement, disconnect tests | 5/5 PASS |
| Worker config | Wrangler TOML parse | PASS |
| Python Agent | Folder, projects, process, Git and pasted Bash tests | 29/29 PASS |

Total automated tests: 40/40 PASS, plus build and configuration validation.

## Manual acceptance still required

| Scenario | Expected |
|---|---|
| Start via `npm run start:lan` | Worker, Agent and Next.js start together |
| Open dashboard from phone | Device status becomes ONLINE |
| Status request/poll | Dashboard recovers status without page reload |
| Project discovery | Folders with `package.json` appear |
| Downloads list | Existing folders appear |
| Pasted multi-line Bash | Script output streams and can be stopped |

Actual phone/laptop network validation was not possible in the build environment.

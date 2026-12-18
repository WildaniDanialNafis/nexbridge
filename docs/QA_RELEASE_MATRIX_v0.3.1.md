# QA Release Matrix — NexBridge v0.3.1

## Automated checks executed

| ID | Area | Check | Result |
|---|---|---|---|
| A-01 | Install | Dependency preflight script syntax | PASS (source-reviewed) |
| A-02 | Frontend | ESLint (`eslint .`) | PASS |
| A-03 | Frontend | Next.js production build | PASS |
| A-04 | Frontend | TypeScript build check | PASS |
| A-05–A-10 | Bridge | LAN URL and request-ID tests | PASS (6/6) |
| A-11 | Worker | JavaScript syntax (`node --check`) | PASS |
| A-12 | Worker | Wrangler TOML parse | PASS |
| A-13–A-35 | Agent | Folder, discovery, process, command and Git tests | PASS (23/23) |
| A-36 | Combined | `npm run qa:local` | PASS |

## Manual acceptance still required

| ID | Scenario | Expected |
|---|---|---|
| M-01 | Fresh `npm install` on target Ubuntu | All required binaries installed; install exits normally |
| M-02 | `npm run setup:lan` followed by `npm run start:lan` | Worker, Agent and Next.js become ready |
| M-03 | Open dashboard from HP on same Wi-Fi | Device ONLINE and projects listed |
| M-04 | Open Git Manager on a GitHub-connected project | Branch, remote and working-tree status appear |
| M-05 | Fetch/Pull a test repository | Remote refs/worktree update with confirmation |
| M-06 | Stage, commit and push a test change | Commit created and pushed to configured remote |
| M-07 | Run `npm run dev` from Command Console | Process becomes RUNNING and output streams |
| M-08 | Stop the process | Process becomes STOPPED |

The automated Git tests use isolated temporary repositories. They do not modify the user's real repositories or contact GitHub. Mobile acceptance, fresh dependency install, Wrangler runtime and real GitHub authentication remain target-device checks.

# QA Release Matrix — NexBridge v0.2.0

## Automated checks

| ID | Area | Check | Expected |
|---|---|---|---|
| A-01 | Frontend | ESLint | PASS |
| A-02 | Frontend | Next.js production build | PASS |
| A-03 | Frontend | TypeScript compile | PASS |
| A-04 | Bridge | Resolve loopback relay to phone hostname | PASS |
| A-05 | Bridge | Request ID fallback without `crypto.randomUUID` | PASS |
| A-06 | Agent | List folders and create folder | PASS |
| A-07 | Agent | Reject path traversal and duplicate folder | PASS |
| A-08 | Project discovery | Detect direct `package.json` projects only | PASS |
| A-09 | Project discovery | Detect npm/pnpm/Yarn/Bun | PASS |
| A-10 | Security | Reject symlink project and nested project path | PASS |
| A-11 | Script validation | Reject invalid script names | PASS |
| A-12 | Process management | Start process and capture stdout/stderr | PASS |
| A-13 | Process management | Stop process group and record stopped state | PASS |

## Manual laptop/HP acceptance checks

| ID | Scenario | Expected |
|---|---|---|
| M-01 | Run `npm run start:lan` | Worker, Agent, and Next.js become ready from one launcher |
| M-02 | Open dashboard on HP over same Wi-Fi | Device reports ONLINE |
| M-03 | Open Projects | Immediate child folders with valid `package.json` are listed |
| M-04 | Select `dev` on a trusted project | Confirmation shows project, cwd, and package command |
| M-05 | Approve run | Process card appears with PID and RUNNING status |
| M-06 | Observe output | stdout/stderr appears in process output panel |
| M-07 | Stop process | Process becomes STOPPED; child process group terminates |
| M-08 | Restart process | New managed process ID/PID is shown |
| M-09 | Run one-shot `build`/`lint` script | COMPLETED or FAILED with exit code |
| M-10 | Refresh browser | Agent process state and recent active process output are restored |
| M-11 | Create folder from Downloads view | Folder appears in laptop `~/Downloads` |
| M-12 | Press Ctrl+C on launcher | Agent stops managed process groups and all three services exit |

Physical acceptance checks require the user's Ubuntu laptop and HP and are not claimed as completed by the archive QA run.

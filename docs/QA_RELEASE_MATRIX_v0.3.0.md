# QA Release Matrix — NexBridge v0.3.0

## Automated QA completed

| ID | Area | Check | Result |
|---|---|---|---|
| A-01 | Frontend | ESLint | PASS |
| A-02 | Frontend | Next.js production build | PASS |
| A-03 | Frontend | TypeScript compile | PASS |
| A-04–A-09 | Bridge | LAN URL and request-ID tests | PASS (6 tests) |
| A-10–A-16 | Agent | Folder/project/process/command validation | PASS |
| A-17–A-20 | Git Manager | Local repository status, approval gate, stage operation, remote credential redaction | PASS |

## Manual acceptance still required on the target Ubuntu laptop and HP

| ID | Scenario | Expected |
|---|---|---|
| M-01 | Launch `npm run start:lan` | Worker, Agent and Next.js become ready |
| M-02 | Open dashboard from HP on same Wi-Fi | Device ONLINE |
| M-03 | Open Git Manager on a GitHub-connected project | Branch, remote and working-tree status appear |
| M-04 | Fetch/Pull a test repository | Remote refs/worktree update; confirmation appears |
| M-05 | Stage, commit and push a test change | Commit created and pushed to configured remote |
| M-06 | Run `git status` in Command Console | Output appears as managed process output |
| M-07 | Run `npm run dev` from Command Console | Process becomes RUNNING; output streams |
| M-08 | Stop command-console process | Process becomes STOPPED |
| M-09 | Attempt `git reset --hard` or shell chaining | Agent rejects the command |
| M-10 | Reopen dashboard | Process list and recent running process log tail are restored |

The automated tests use isolated temporary repositories and fake package-manager executables; they do not modify the user's real repositories or contact GitHub. Physical HP acceptance and real GitHub authentication remain manual checks.

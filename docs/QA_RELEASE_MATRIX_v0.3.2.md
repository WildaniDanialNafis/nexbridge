# QA Release Matrix — NexBridge v0.3.2

## Automated checks

| ID | Area | Check | Expected |
|---|---|---|---|
| A-01 | Frontend | ESLint | PASS |
| A-02 | Frontend | Next.js production build and TypeScript | PASS |
| A-03–A-08 | Bridge | URL/request-ID compatibility tests | 6/6 PASS |
| A-09 | Worker | JavaScript syntax and Wrangler TOML parse | PASS |
| A-10–A-32 | Agent baseline | Folder, discovery, process, Git and legacy command tests | 23/23 PASS |
| A-33–A-35 | Bash paste | Multi-line/chaining/pipe/redirect normalization and invalid-input tests | 3/3 PASS |
| A-36–A-38 | Bash process | Run pasted script, approval required, Stop process | 3/3 PASS |

## Manual acceptance still required on target Ubuntu/HP

| ID | Scenario | Expected |
|---|---|---|
| M-01 | Fresh `npm install` | Dependencies install and `npm run qa:local` completes |
| M-02 | `npm run setup:lan` + `npm run start:lan` | Worker, Agent and Next.js become ready |
| M-03 | Open dashboard from HP on same Wi-Fi | Device ONLINE and projects listed |
| M-04 | Paste `git status\ngit pull --ff-only` | Both commands execute sequentially in selected project |
| M-05 | Paste `git pull --ff-only && npm install && npm run build` | Shell chaining executes and streams output |
| M-06 | Paste `npm run dev` | Process stays RUNNING and streams logs |
| M-07 | Stop a running Bash script | Process group stops and status becomes STOPPED |
| M-08 | Paste a Markdown-fenced block copied from ChatGPT | Fences are removed before execution |

No actual project or GitHub repository is modified by the automated tests. Real GitHub authentication and mobile acceptance remain manual checks on the user's laptop.

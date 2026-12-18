# NexBridge v0.2.0 — Remote Development Workspace

## Added

- Project Discovery for `package.json` projects directly inside `~/Downloads`.
- Framework detection for Next.js, Vite, Nuxt, Angular, Create React App, Astro, and generic Node.js.
- Package manager detection for npm, pnpm, Yarn, and Bun.
- Script Explorer for every valid script entry in each project's `package.json`.
- Explicit confirmation before starting a package script.
- Persistent Process Manager with start, stop, restart, PID, working directory, status, exit code, and timestamp.
- Realtime stdout/stderr output through the WebSocket relay.
- Process status and bounded recent log replay when a dashboard reconnects.
- Maximum of eight active managed processes and up to forty process-history entries.

## Changed

- Cloudflare Durable Object now routes dashboard requests only to Agent sockets and Agent output only to dashboard sockets.
- Agent supports project/process protocol messages in addition to the original folder operations.
- Normal Agent shutdown sends SIGTERM/SIGKILL to managed process groups.
- Dashboard reorganized around Projects, Processes, and Downloads views.
- Product metadata and documentation updated to Remote Development Workspace.

## Retained

- The v0.1.3 LAN pairing and folder create/list functionality.
- One-command LAN startup and setup scripts.
- Separate Agent/Dashboard random tokens in owner-only local files.

## QA coverage

- ESLint: passed.
- Next.js production build + TypeScript: passed.
- Bridge utility tests: 6 passed.
- Python Agent tests: 12 passed, including subprocess output capture and process stop.
- Physical testing with the user's HP/Ubuntu laptop is not performed by the archive build and must be verified after installation.

## Known limitations

- No automatic `npm install`/dependency installation.
- Only direct child project folders under `~/Downloads` are discovered.
- Process metadata/log tail is in memory and is lost on Agent restart.
- Script execution is not sandboxed and inherits the Ubuntu user's OS permissions.
- LAN-only prototype; no public Cloudflare deployment or internet remote access.

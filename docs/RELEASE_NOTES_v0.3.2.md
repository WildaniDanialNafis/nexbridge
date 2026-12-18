# NexBridge v0.3.2 — Bash Paste Console

## Main addition

The Command Console now accepts a complete pasted Bash block rather than a single allowlisted command. Multi-line commands, shell chaining (`&&`, `||`, `;`), pipes, redirects, variables, command substitution, loops, conditionals and heredocs are supported.

## Runtime

- New Worker/Agent protocol request: `run_shell_script`.
- Script runs with Bash in the selected project's initial working directory.
- stdout/stderr are streamed into the dashboard and Process Manager.
- Running scripts can be stopped, restarted and inspected after completion.
- Maximum pasted script size: 16,000 characters.
- Browser confirmation and Agent approval flag are required for every script.
- Common Markdown fences and copied terminal prompts are normalized.
- Console supports Ctrl+Enter / Cmd+Enter to submit.

## Reliability and UI refinements

- Updated sidebar navigation marks to stable text marks instead of symbol glyphs to reduce browser-dependent hydration differences.
- Updated release labels and LAN launcher output to v0.3.2.
- Agent unit tests no longer require installing the WebSocket package merely to test local process/filesystem logic; runtime still requires `websockets` and the Agent launcher installs it in its virtual environment.

## Limitations

The paste console runs non-interactive Bash with stdin closed; it is not yet a full interactive PTY. It runs as the Ubuntu user and is not an OS sandbox. Keep NexBridge on a trusted private LAN; do not expose this prototype to the public internet.

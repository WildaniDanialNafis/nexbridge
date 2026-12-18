# Command Console — NexBridge v0.3.4

## Interaction model

The Command Console is a **Bash paste runner** for trusted local development commands. Select a detected project and paste a complete command block into the editor. A block may contain multiple lines and normal Bash syntax, including:

- sequential commands on separate lines or separated by `;`
- `&&` and `||` chaining
- pipes (`|`) and redirects (`>`, `>>`, `<`)
- `cd`, shell variables, command substitution, loops, conditionals and heredocs
- Git, npm/pnpm/yarn/bun, build, lint, test and development-server commands

The script is sent to the Python Agent as one `run_shell_script` request. The Agent starts `/bin/bash --noprofile --norc -c <script>` in the selected project's directory. stdout/stderr are streamed back to the dashboard. Each script is registered with the Process Manager and can be stopped or restarted. A pasted script is limited to 16,000 characters and the dashboard sends it with an explicit approval flag after showing a confirmation dialog.

The editor supports Ctrl+Enter (or Cmd+Enter) to submit. Markdown code fences and common copied `user@host:path$` prompts at the beginning of lines are normalized by the Agent before execution.

## Important execution details

- This is a non-interactive Bash script process, **not a full interactive PTY**. Commands that require keyboard input, a password prompt, `sudo` password entry, editors such as `vim`, or terminal UI programs are not supported in this release. stdin is closed.
- The initial working directory is the selected project. The script can use `cd` and can access any path allowed to the Ubuntu user.
- The process runs with the same OS account permissions as the NexBridge Agent. Selecting a project directory does not sandbox shell execution.
- Script execution is available only for detected, non-symlink, immediate child projects of `~/Downloads` containing a regular `package.json`.
- At most eight managed processes may run concurrently. Process output is streamed and a bounded tail is retained in Agent memory.
- Every pasted script requires a visible browser confirmation. Review the full script before accepting it.

## Compatibility

The older `run_terminal_command` request remains available for compatibility with v0.3.1 clients, but the v0.3.2 dashboard uses `run_shell_script` for pasted Bash blocks.

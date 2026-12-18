# Git Manager — NexBridge v0.3.2

## Supported repository scope

Git Manager operates only on a project selected from the Agent's non-recursive `~/Downloads` project list. A project is accepted only if it is an immediate child directory, not a symlink, contains a regular `package.json`, and its Git top-level directory equals the selected project directory.

## Status information

The Agent returns current branch, configured upstream, ahead/behind counts, staged/modified/untracked paths, sanitized remote URLs, and up to five recent commits. HTTP remote URLs containing embedded user/password credentials are redacted before returning to the dashboard.

## Actions

| Action | Git argv | Confirmation |
|---|---|---|
| Status | `git status --porcelain=v1 -b` | No (read-only) |
| Fetch | `git fetch --prune origin` | Yes |
| Pull | `git pull --ff-only [origin <branch>]` | Yes |
| Stage all | `git add --all` | Yes |
| Commit | `git commit -m <message>` | Yes |
| Push | `git push [origin <branch>]` | Yes |
| Switch branch | `git switch <branch>` | Yes |
| Branch list | `git branch -a -vv` | No |
| Remote list | `git remote -v` | No |
| Log | `git log -12 --oneline --decorate` | No |
| Diff summary | `git diff --stat` | No |

Pull is fast-forward-only to avoid silently creating merge commits. Force push, hard reset, clean, remote URL modification, Git config modification, and repository deletion are not exposed as buttons. `GIT_TERMINAL_PROMPT=0` prevents interactive credential prompts from hanging the Agent.

GitHub authentication is not stored by NexBridge. The Agent inherits the Ubuntu user's Git configuration, credential helper, and SSH agent environment. Configure those in the user's local account before using Fetch/Pull/Push.

# cswap-overflow

A Claude Code plugin for people who use **cswap** ([claude-swap](https://github.com/realiti4/claude-swap)) with two or more Claude accounts. It needs cswap 1.1.0 or newer.

Before token-heavy work, it asks whether to run that work as a subagent-style worker on your other account or keep it on the current one. If you pick the worker, it runs it and reads the worker's report back into your session.

## The problem

The prompt cache and the conversation context belong to one account. If you run `cswap switch` in the middle of a task, the next turn rebuilds everything from scratch on the new account.

This plugin never switches accounts. It starts a separate headless Claude on the other account with `cswap run`. Your session keeps its context and its cache, and the heavy reading uses the other account's quota.

## Requirements

- cswap 1.1.0 or newer, with at least two accounts added (`cswap add`). The commands it uses exist from cswap 0.17.0. It still requires 1.1.0, because before that release a `cswap list` run inside a `cswap run` session could sign out other sessions (cswap #433). The script runs `cswap list` from whatever session calls it, so that case applies.
- Claude Code with plugin support.
- Python 3.9 or newer on your `PATH` as `python3`. The script uses only the standard library. It was run on Python 3.9.6 and 3.14.

Tested on cswap 1.5.0, Claude Code 2.1.340 and macOS only. Linux and Windows are untested. On Windows, the skill's `python3` command may need to be `python` or `py`.

Install cswap with `uv tool install claude-swap` (or `pipx install claude-swap`). Upgrade it with `cswap upgrade`.

## Install

```
/plugin marketplace add robert903/cswap-overflow
/plugin install cswap-overflow@cswap-overflow
```

From a shell, use `claude plugin marketplace add robert903/cswap-overflow` and `claude plugin install cswap-overflow@cswap-overflow`.

This installs one skill, `overflow`. Claude loads it on its own before heavy work. You can also call it with `/cswap-overflow:overflow`.

## First-time setup

Do this once for each account a worker will run on:

1. **Start a session on that account** from each project folder you'll use: `cswap run <n>`. That way the account's session profile exists and the project is trusted.
2. **Sign in to MCP servers that use OAuth.** In that session, run `/mcp` and sign in. OAuth tokens belong to each account, so a server you signed in to on your main account isn't signed in on the other one yet.
3. **Block your own MCP write tools.** Add their names to `~/.cswap-overflow/deny.txt`, one rule per line. Lines starting with `#` are comments. For example:

   ```
   mcp__<server>__create_*
   mcp__<server>__update_*
   mcp__<server>__delete_*
   ```

   The built-in list covers Claude Code's own tools, claude.ai connectors and common git, GitHub, publish and deploy commands. It doesn't know your MCP servers.

## Usage

Start work as usual. When the next step looks heavy, Claude runs the skill. Heavy means 15 or more files, a whole repo, a crawl, broad web research, 3 or more subagents, or 30 or more tool calls. Claude first shows a short plain-text summary like this:

```
Heavy: reading all 140 files under docs/ to map every config option.
main   account 1 (you@example.com) · 5h 62% (resets 17:00, in 1h 20m) · 7d 41% (resets Dec 11 09:00, in 3d 2h)
worker account 2 (you@example.org) · 5h 8% (resets 18:30, in 2h 50m) · 7d 12% (resets Dec 13 14:00, in 5d 7h)
pick: overflow. Both have room. Overflowing saves this account's quota and keeps this session's context small
```

Then it asks you to choose:

- **Overflow to account 2 (Recommended).** The worker does the work, and Claude reads its report.
- **Continue here.** The work stays on this account, and Claude won't ask again for this task.
- **Split.** The worker does the reading, and this session does the step only it can do, such as posting or publishing.

You can also just say "overflow this" or "do it here".

The script is `skills/overflow/overflow.py`:

| command | what it does |
|---|---|
| `run --name <slug> --prompt-file <f>` | Starts a worker and prints a header and its report. Options: `--cwd`, `--account`, `--model`, `--effort`, `--deny '<rule>'`. |
| `ask <run> --prompt '...'` | Sends a follow-up to the same worker, with its context and account. |
| `log <run> [--show N] [--grep RE]` | Lists every tool call the worker made, shows one in full, or searches all results. |
| `list [--n N]` | Lists recent runs. |
| `quota [--account N]` | Shows both accounts' 5-hour and 7-day usage and a pick. |

`<run>` is any unique part of a run id, or `last`.

The worker account is the one you pass with `--account`. Without it, the script uses the `OVERFLOW_ACCOUNT` environment variable, then the first cswap account that isn't active. Runs are saved in `~/.cswap-overflow/runs/<id>/`. Each run keeps its prompt, the full stream-json, the report, the effective deny list and any files the worker wrote.

## How it works

- `overflow.py run` calls `cswap run <n> --no-share-history -- -p --output-format stream-json --verbose ...` in the folder you choose. The worker loads that folder's CLAUDE.md, `.mcp.json` and permissions, plus your skills, settings and user MCP servers. cswap shares those into the account's session profile.
- `--no-share-history` keeps worker sessions out of the shared `--resume` list.
- The brief goes in on stdin. A worker contract is added with `--append-system-prompt-file`. It tells the worker that nobody can answer it, that it must not do outward actions, and how to write its handoff report.
- Your session's plugins don't live in the other account's profile. The script reads the plugins you have enabled and passes each install folder with `--plugin-dir`.
- Follow-ups use `--resume <session id>` on the same account.
- The worker's environment is scrubbed of `CLAUDE_CODE_*`, `CLAUDECODE`, `CLAUDE_PID`, `CLAUDE_CONFIG_DIR`, `AI_AGENT`, `CLAUDE_EFFORT` and terminal-app variables (`ORCA_*`). Without that, it would inherit your session's ids, messaging socket and terminal hooks. The script sets `OVERFLOW_WORKER=1`, so a worker can't start workers.

## Safety model

Workers run with `--permission-mode bypassPermissions`, because nobody is there to approve a prompt. The deny list is the guard. It is passed as `--disallowedTools` and built from three layers:

1. the built-in `skills/overflow/deny.txt`;
2. `~/.cswap-overflow/deny.txt`, if you have one;
3. any `--deny` rules for that run.

What was tested, on Claude Code 2.1.340 with bypassPermissions:

- Exact tool names and `mcp__` wildcards are removed from the worker's tool list. The wildcard can sit anywhere in the name: `mcp__server__*`, `mcp__server__prefix_*`, `mcp__server__*word*` and `mcp__*__*word*` all work. The built-in list removed every write tool of the claude.ai Slack and Claude Docs connectors and kept all 19 of their read tools.
- `Bash(*...*)` rules refuse matching commands, including inside a compound command. Bash stays available for everything else.

What wasn't tested:

- The claude.ai connector rules match words in tool names (`send`, `create`, `update`, `delete`, `upload` and others). They were checked against the Slack and Claude Docs connectors only. Other connectors, such as Gmail or Calendar, are covered only if their write tools use those words.
- Bash rules match text, so a command written another way can get past them, such as one run through a script or an alias.
- MCP tools that both read and write (a single `exec` tool, say) can't be blocked by name without blocking their reads.

The worker contract tells the worker never to send, post, push, deploy or publish, and to leave drafts as files. That's an instruction, not an enforced rule.

## Limits

- **claude.ai connectors belong to each account.** A worker sees the other account's connectors, not yours.
- **Plugins load through `--plugin-dir`.** A plugin installed from a local directory marketplace has no install path, so it isn't passed. The run header names any enabled plugin that didn't load.
- **The browser profile is shared.** A browser MCP server drives the same profile for both accounts, so don't give a worker browser work while your session is using the browser.
- **The trigger depends on the skill description.** Claude decides when to load the skill from its description. It can miss a heavy task or ask about a light one. You can always ask for it, or call `/cswap-overflow:overflow`.
- **MCP sign-ins are per account.** A server you haven't signed in to on the other account doesn't connect, and the run header lists it.

Using more than one subscription is subject to each plan's terms. Check yours.

## License

MIT

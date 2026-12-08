---
name: overflow
description: Load BEFORE starting token-heavy work in any session (reading 15+ files or a big pile such as a whole repo, a crawl, transcripts, logs or large exports; broad web research; a fan-out of 3+ subagents or a workflow; a long analysis of 30+ tool calls). Needs cswap (claude-swap) with two or more Claude accounts. It has the user choose between running the work as a subagent-style worker on their other cswap account and continuing on this one, and it runs the worker with `cswap run`: same CLAUDE.md, skills, plugins and MCP servers, an evidence report back, follow-ups to the same worker, and a log of every tool call. Also load it when the user says overflow, offload, "the other account" or "run it on account N". Skip it for outward actions (sends, posts, pushes, deploys, publishing), step-by-step work with the user, and inside a worker.
---

# Overflow

Requires **cswap** (claude-swap, https://github.com/realiti4/claude-swap) 1.1.0 or newer, with two or more accounts added. The script checks and says how to install or upgrade.

A worker is a headless `claude -p` run on another cswap account, started with `cswap run` in a folder you choose. It never switches this session's account, so this session keeps its context and prompt cache. The worker loads that folder's CLAUDE.md, `.mcp.json` and permissions, plus this login's skills, settings, enabled plugins and user MCP servers, all read fresh at each launch. It runs with permissions bypassed, except for the tools blocked in `deny.txt` (built in) and `~/.cswap-overflow/deny.txt` (the user's own). It can't ask anyone anything.

Script: `python3 "${CLAUDE_SKILL_DIR}/overflow.py"`. Runs live in `~/.cswap-overflow/runs/<id>/`.

## 0. Ask first, once per task

**Token-heavy** means the next piece of work will read a lot. Rough guide: more than ~100k tokens of material, or any of:
- 15+ files, or a big pile: a whole repo or docs folder, a crawl, call transcripts, logs, exports with thousands of rows;
- broad web research (many searches and fetches);
- a fan-out of 3+ subagents, or a workflow;
- a long analysis you expect to take 30+ tool calls.

Quick lookups, edits to a few files, one report pull and drafting from context you already hold are not heavy. Don't ask for those.

**Exempt.** Don't ask; do it here:
- Outward actions: sending email or messages, posting, commenting, writes to shared systems, git push, PRs, releases, deploys. The worker can't do them.
- Publishing: claude.ai artifacts, claude.ai Docs or design projects, anything that shares a page or document.
- Work that rests on context from this conversation that can't be written into a brief.
- Step-by-step work with the user.
- Browser work while this session is using the browser (both would drive the same browser profile).
- Tools that aren't connected on the other account (the worker's header lists them after a run).
- You are a worker: `OVERFLOW_WORKER=1` is set. That variable is the only test. A session that just happens to run on another cswap account isn't a worker, and it still asks.
- Nobody can answer: a headless, scheduled or scripted run with no one at the keyboard. Continue here.
- The user already chose for this task, or their message says "overflow" or "do it here". Follow that choice.

**Mixed tasks** (heavy reading, then an exempt step such as publishing or posting a draft) get a split: the worker does the reading, then this session does the exempt step.

**The ask.** Run `overflow.py quota`. Then, in plain text: what's heavy and why (one line, with what you'd read), the two usage lines, and the pick with its reason. Then AskUserQuestion with the recommended option first:
- "Overflow to account N (Recommended)": the worker does it, and you read its report.
- "Continue here": do it on this account, and don't ask again for this task.
- "Split: worker reads, I <exempt step> here": only for mixed tasks.

`quota` picks *continue here* when the other account is near its limit, and *overflow* otherwise. If you know something it doesn't (the task needs this conversation's context, say), change the pick and say why.

## 1. Brief it like a subagent

The worker knows nothing from this conversation. Write the prompt to a file with:
- the goal and the exact question;
- what is already known or ruled out;
- where to look: paths, issue or ticket ids, dashboards or properties, date ranges;
- scope, and what to leave alone;
- what you need back: tables, quotes, numbers, drafts as files.

## 2. Start it in the background

```
python3 "${CLAUDE_SKILL_DIR}/overflow.py" run --name <slug> --prompt-file <file> \
  [--cwd <folder>] [--model <model>] [--effort <level>] [--account <n>] [--deny '<rule>']
```

Use the Bash tool with `run_in_background: true`. You're told when it exits, and its output holds a header (account, session, turns, time, which MCP servers didn't connect, any missing plugins) and then the report. `--cwd` defaults to the current folder, so start it in the folder whose CLAUDE.md and MCP servers the task needs. Several workers can run at once. `--account` (or the `OVERFLOW_ACCOUNT` environment variable) picks the worker account; otherwise it's the first cswap account that isn't active. `--deny` adds a blocked tool rule for this run only. While it runs, don't edit the files it's working on.

## 3. Read the report, drill down only where needed

The report gives the answer, findings with quoted evidence and sources, what was ruled out, what wasn't verified, and files. When you need more than the report:
- `overflow.py log <run>`: numbered list of every tool call, with input and result size.
- `overflow.py log <run> --show 12`: the full input and result of call 12.
- `overflow.py log <run> --grep '<regex>'`: matching lines across every tool result.
- Files the worker wrote are in its run folder.

`<run>` is any unique part of the run id, or `last`.

## 4. Follow up instead of starting over

`overflow.py ask <run> --prompt '...'` resumes the same worker with its context and its account. Use it for "go deeper on X" or "quote the rows behind Y". It's the equivalent of SendMessage to a subagent.

## Rules

- A worker's report is a claim, as a subagent's is. Check what you relay to the user against the source.
- Workers never do outward actions. If the task ends in a send, post, push or other write to a shared system, the worker writes a draft file and this session asks the user.
- Workers can't start workers.
- `overflow.py list` shows recent runs.

## Not the same as this account

- **MCP sign-ins are per account.** A server that needs OAuth needs one sign-in on the other account: `cswap run <n>`, then `/mcp`. The header lists any server that didn't connect.
- **claude.ai connectors belong to the account.** The worker sees the other account's connectors, not this one's. Their write tools are blocked.
- **Plugins** pass through `--plugin-dir` from this login's installed plugins. The header names any that didn't load.
- **Browser:** a browser MCP server drives the same browser profile for both accounts. Don't give a worker browser work while this session is using the browser.

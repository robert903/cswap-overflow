#!/usr/bin/env python3
"""overflow: run a Claude Code worker on another cswap account, like a subagent.

Needs cswap (claude-swap, https://github.com/realiti4/claude-swap) with two or more
accounts. It never switches accounts: the worker is a separate headless Claude started
with `cswap run`, so the calling session keeps its context and prompt cache.

  overflow.py run  --name SLUG (--prompt TEXT | --prompt-file F | --prompt-file -)
                   [--cwd DIR] [--account N|EMAIL|ALIAS] [--model M] [--effort E] [--deny RULE ...]
  overflow.py ask  RUN (--prompt TEXT | --prompt-file F | --prompt-file -)
  overflow.py log  RUN [--show N] [--grep REGEX]
  overflow.py list [--n N]
  overflow.py quota [--account N|EMAIL|ALIAS]

RUN is a run id, any unique part of one, or "last".
Worker account: --account, else $OVERFLOW_ACCOUNT, else the first cswap account that
isn't the active one.
"""
import argparse
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent
CONTRACT = SKILL_DIR / "worker-contract.md"
DENY_FILE = SKILL_DIR / "deny.txt"
HOME = Path.home() / ".cswap-overflow"
RUNS = HOME / "runs"
USER_DENY_FILE = HOME / "deny.txt"
# The calling session's config dir: where its settings and installed plugins live.
# Read before the worker's env is scrubbed (CLAUDE_CONFIG_DIR is one of the scrubbed keys).
CLAUDE_HOME = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude").expanduser()
DEFAULT_CLAUDE_HOME = Path.home() / ".claude"

# The commands used exist from cswap 0.17.0 (`cswap list --json` with usage.fiveHour and
# usage.sevenDay, `cswap run N -- <claude args>`, `--no-share-history`). 1.1.0 is required
# because before it a `cswap list` run inside a `cswap run` session could sign out other
# sessions (cswap #433), and this script calls `cswap list` from whatever session runs it.
MIN_CSWAP = (1, 1, 0)
INSTALL_HINT = "uv tool install claude-swap   (or: pipx install claude-swap)"
UPGRADE_HINT = "cswap upgrade"

# The worker must not inherit the calling session's ids, sockets or terminal-app hooks:
# Claude Code's own CLAUDE_CODE_* / CLAUDECODE / CLAUDE_PID variables would make it look
# like part of the parent session, CLAUDE_CONFIG_DIR would point it at the parent's
# profile instead of the one `cswap run` sets up, and terminal apps such as Orca (ORCA_*)
# would attribute its activity to the parent's tab.
SCRUB_PREFIXES = ("CLAUDE_CODE_", "ORCA_")
SCRUB_KEYS = {"CLAUDECODE", "CLAUDE_PID", "CLAUDE_CONFIG_DIR", "AI_AGENT", "CLAUDE_EFFORT"}


def die(msg):
    sys.exit(f"overflow: {msg}")


def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return default


def check_cswap():
    if not shutil.which("cswap"):
        die("cswap (claude-swap) is not installed or not on PATH.\n"
            f"Install it:  {INSTALL_HINT}\n"
            "Then add your accounts: https://github.com/realiti4/claude-swap")
    out = subprocess.run(["cswap", "--version"], capture_output=True, text=True)
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", out.stdout + out.stderr)
    need = ".".join(map(str, MIN_CSWAP))
    if not m:
        die(f"could not read `cswap --version`. cswap-overflow needs cswap {need} or newer.\n"
            f"Upgrade:  {UPGRADE_HINT}")
    have = tuple(int(x) for x in m.groups())
    if have < MIN_CSWAP:
        die(f"cswap {'.'.join(map(str, have))} is too old; cswap-overflow needs {need} or newer.\n"
            f"Upgrade:  {UPGRADE_HINT}")


def cswap_accounts():
    out = subprocess.run(["cswap", "list", "--json"], capture_output=True, text=True).stdout
    try:
        return json.loads(out)["accounts"]
    except (ValueError, KeyError, TypeError):
        die("could not read `cswap list --json`")


def pick_account(explicit=None):
    accounts = cswap_accounts()
    explicit = explicit or os.environ.get("OVERFLOW_ACCOUNT")
    if explicit:
        for a in accounts:
            if explicit in (str(a.get("number")), a.get("email"), a.get("alias")):
                return str(a["number"]), a.get("email", "")
        die(f"no cswap account {explicit!r}")
    others = [a for a in accounts if not a.get("active")]
    if not others:
        die("cswap has no second account to run a worker on. Add one: cswap add")
    return str(others[0]["number"]), others[0].get("email", "")


def enabled_plugins(cwd):
    enabled = {}
    for f in (CLAUDE_HOME / "settings.json", CLAUDE_HOME / "settings.local.json",
              Path(cwd) / ".claude" / "settings.json", Path(cwd) / ".claude" / "settings.local.json"):
        enabled.update((read_json(f, {}) or {}).get("enabledPlugins") or {})
    return [key for key, on in enabled.items() if on]


def installed_plugins():
    """installed_plugins.json from the calling session's config dir, then ~/.claude.
    A `cswap run` session's own profile may not have one; the default login's does."""
    installed = {}
    for home in dict.fromkeys((CLAUDE_HOME, DEFAULT_CLAUDE_HOME)):
        data = read_json(home / "plugins" / "installed_plugins.json", {}) or {}
        for key, entries in (data.get("plugins") or {}).items():
            installed.setdefault(key, entries)
    return installed


def plugin_dirs(cwd):
    """Install paths of the plugins the calling session has enabled, read fresh each launch.
    Plugins from a directory marketplace have no install path and load from their source."""
    installed = installed_plugins()
    dirs = []
    for key in enabled_plugins(cwd):
        entries = installed.get(key) or []
        path = entries[0].get("installPath", "") if entries else ""
        if path and Path(path).is_dir():
            dirs.append(path)
    return dirs


def read_rules(path):
    rules = []
    try:
        lines = Path(path).read_text().splitlines()
    except OSError:
        return rules
    for line in lines:
        line = line.strip()
        if line and not line.startswith("#"):
            rules.append(line)
    return rules


def deny_rules(extra=()):
    """Built-in deny.txt, then ~/.cswap-overflow/deny.txt if it exists, then --deny."""
    rules = read_rules(DENY_FILE) + read_rules(USER_DENY_FILE) + list(extra)
    return list(dict.fromkeys(rules))


def worker_env(run_dir):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(SCRUB_PREFIXES) and k not in SCRUB_KEYS}
    env["OVERFLOW_WORKER"] = "1"
    env["OVERFLOW_RUN_DIR"] = str(run_dir)
    return env


def read_events(stream):
    events = []
    try:
        lines = Path(stream).read_text(errors="replace").splitlines()
    except OSError:
        return events
    for line in lines:
        line = line.strip()
        if line.startswith("{"):
            try:
                events.append(json.loads(line))
            except ValueError:
                pass
    return events


def summarize(stream, rc, seconds):
    events = read_events(stream)
    init = next((e for e in events if e.get("type") == "system" and e.get("subtype") == "init"), {})
    result = next((e for e in reversed(events) if e.get("type") == "result"), None) or {}
    servers = init.get("mcp_servers") or []
    return {
        "status": "ok" if result and not result.get("is_error") else "error",
        "exit_code": rc,
        "session_id": result.get("session_id") or init.get("session_id"),
        "turns": result.get("num_turns"),
        "cost_usd": result.get("total_cost_usd"),
        "seconds": round(seconds),
        "mcp_connected": sum(1 for s in servers if s.get("status") == "connected"),
        "mcp_problems": [f'{s.get("name")} ({s.get("status")})' for s in servers
                         if s.get("status") != "connected"],
        "tools": len(init.get("tools") or []),
        "plugins": [p.get("name") for p in init.get("plugins") or [] if isinstance(p, dict)],
        "report": result.get("result") or "",
    }


def launch(meta, run_dir, prompt, tag, resume=None):
    # --no-share-history keeps worker sessions out of the shared `--resume` list; the run
    # folder keeps the full stream.
    cmd = ["cswap", "run", meta["account"], "--no-share-history", "--",
           "-p", "--output-format", "stream-json", "--verbose",
           "--permission-mode", "bypassPermissions",
           "--append-system-prompt-file", str(CONTRACT),
           "--add-dir", str(run_dir)]
    for d in plugin_dirs(meta["cwd"]):
        cmd += ["--plugin-dir", d]
    if resume:
        cmd += ["--resume", resume]
    if meta.get("model"):
        cmd += ["--model", meta["model"]]
    if meta.get("effort"):
        cmd += ["--effort", meta["effort"]]
    rules = deny_rules(meta.get("deny", []))
    (run_dir / "deny-effective.txt").write_text("\n".join(rules) + "\n")
    # --disallowedTools takes every following argument, so it stays last; the prompt goes on stdin.
    cmd += ["--disallowedTools", *rules]
    stream = run_dir / f"stream-{tag}.jsonl"
    started = time.time()
    with open(stream, "w") as out, open(run_dir / "stderr.log", "a") as err:
        proc = subprocess.run(cmd, input=prompt, text=True, stdout=out, stderr=err,
                              cwd=meta["cwd"], env=worker_env(run_dir))
    return summarize(stream, proc.returncode, time.time() - started)


def save_meta(run_dir, meta):
    (run_dir / "meta.json").write_text(json.dumps(meta, indent=2))


def fmt_secs(s):
    s = int(s or 0)
    return f"{s // 60}m{s % 60:02d}s" if s >= 60 else f"{s}s"


def print_summary(meta, run_dir, s, tag):
    cost = f'${s["cost_usd"]:.2f} API-equivalent' if s.get("cost_usd") is not None else "cost n/a"
    print(f'overflow {meta["id"]} · account {meta["account"]} ({meta["email"]}) · {s["status"]}')
    print(f'session {s["session_id"]} · {s["turns"]} turns · {fmt_secs(s["seconds"])} · {cost}')
    access = f'mcp: {s["mcp_connected"]} connected'
    if s["mcp_problems"]:
        access += " · not connected: " + ", ".join(s["mcp_problems"])
    access += f' · {s["tools"]} tools'
    missing = [k.split("@")[0] for k in enabled_plugins(meta["cwd"]) if k.split("@")[0] not in s["plugins"]]
    if missing:
        access += " · plugins MISSING: " + ", ".join(missing)
    print(access)
    print(f"folder: {run_dir}")
    print("--- report" + (f" (follow-up {tag - 1})" if tag > 1 else ""))
    if s["report"]:
        print(s["report"])
    else:
        tail = (run_dir / "stderr.log").read_text(errors="replace")[-1500:] if (run_dir / "stderr.log").exists() else ""
        print(f'(no report; exit code {s["exit_code"]})\n{tail}')


def get_prompt(a):
    if a.prompt:
        return a.prompt
    if a.prompt_file == "-":
        return sys.stdin.read()
    if a.prompt_file:
        return Path(a.prompt_file).read_text()
    die("give --prompt or --prompt-file")


def find_run(ref):
    runs = sorted(p for p in RUNS.glob("*") if (p / "meta.json").exists())
    if not runs:
        die("no runs yet")
    if ref == "last":
        return runs[-1]
    hits = [p for p in runs if ref in p.name]
    if len(hits) != 1:
        die(f"{len(hits)} runs match {ref!r}")
    return hits[0]


def record(meta, run_dir, tag, prompt, s):
    (run_dir / f"prompt-{tag}.md").write_text(prompt)
    (run_dir / f"report-{tag}.md").write_text(s["report"])
    meta["exchanges"][-1].update({k: v for k, v in s.items() if k != "report"})
    save_meta(run_dir, meta)


def cmd_run(a):
    account, email = pick_account(a.account)
    slug = re.sub(r"[^a-z0-9]+", "-", a.name.lower()).strip("-")[:40] or "run"
    run_id = f"{dt.datetime.now():%Y%m%d-%H%M%S}-{slug}"
    run_dir = RUNS / run_id
    run_dir.mkdir(parents=True)
    cwd = str(Path(a.cwd or os.getcwd()).resolve())
    meta = {"id": run_id, "account": account, "email": email, "cwd": cwd,
            "model": a.model, "effort": a.effort, "deny": a.deny or [],
            "created": dt.datetime.now().isoformat(timespec="seconds"),
            "exchanges": [{"tag": 1, "status": "running"}]}
    save_meta(run_dir, meta)
    prompt = f"Run folder for any files you write: {run_dir}\n\n{get_prompt(a)}"
    s = launch(meta, run_dir, prompt, 1)
    record(meta, run_dir, 1, prompt, s)
    print_summary(meta, run_dir, s, 1)


def cmd_ask(a):
    run_dir = find_run(a.run)
    meta = read_json(run_dir / "meta.json")
    session = next((x.get("session_id") for x in reversed(meta["exchanges"]) if x.get("session_id")), None)
    if not session:
        die("this run has no session to resume")
    tag = len(meta["exchanges"]) + 1
    meta["exchanges"].append({"tag": tag, "status": "running"})
    save_meta(run_dir, meta)
    prompt = get_prompt(a)
    s = launch(meta, run_dir, prompt, tag, resume=session)
    record(meta, run_dir, tag, prompt, s)
    print_summary(meta, run_dir, s, tag)


def result_text(content):
    if isinstance(content, str):
        return content
    parts = []
    for c in content or []:
        if isinstance(c, dict):
            parts.append(c.get("text") if c.get("type") == "text" else f'[{c.get("type")}]')
    return "\n".join(p for p in parts if p)


def brief_input(inp):
    for key in ("command", "file_path", "pattern", "query", "url", "path", "description", "prompt"):
        if key in inp:
            v = str(inp[key])
            break
    else:
        v = json.dumps(inp, ensure_ascii=False)
    v = " ".join(v.split())
    return v[:160] + ("…" if len(v) > 160 else "")


def tool_calls(run_dir):
    calls, results = [], {}
    streams = sorted(run_dir.glob("stream-*.jsonl"), key=lambda p: int(p.stem.split("-")[1]))
    for stream in streams:
        tag = int(stream.stem.split("-")[1])
        for e in read_events(stream):
            content = (e.get("message") or {}).get("content")
            if not isinstance(content, list):
                continue
            for b in content:
                if not isinstance(b, dict):
                    continue
                if e.get("type") == "assistant" and b.get("type") == "tool_use":
                    calls.append({"id": b.get("id"), "tag": tag, "name": b.get("name"), "input": b.get("input") or {}})
                elif e.get("type") == "user" and b.get("type") == "tool_result":
                    results[b.get("tool_use_id")] = (result_text(b.get("content")), bool(b.get("is_error")))
    for n, c in enumerate(calls, 1):
        c["n"] = n
        c["result"], c["error"] = results.get(c["id"], ("", False))
    return calls


def cmd_log(a):
    run_dir = find_run(a.run)
    calls = tool_calls(run_dir)
    if a.show:
        c = next((c for c in calls if c["n"] == a.show), None) or die(f"no call {a.show}")
        print(f'[{c["n"]}] {c["name"]}' + (" (error)" if c["error"] else ""))
        print(json.dumps(c["input"], indent=2, ensure_ascii=False))
        print("--- result")
        print(c["result"])
        return
    if a.grep:
        rx = re.compile(a.grep, re.I)
        shown = 0
        for c in calls:
            for line in c["result"].splitlines():
                if rx.search(line):
                    print(f'[{c["n"]} {c["name"]}] {line.strip()[:300]}')
                    shown += 1
                    if shown >= 200:
                        print("… (200 lines shown; narrow the pattern)")
                        return
        return
    tag = None
    for c in calls:
        if c["tag"] != tag:
            tag = c["tag"]
            print(f"--- exchange {tag}")
        mark = " ✗" if c["error"] else ""
        print(f'{c["n"]:>3}. {c["name"]}{mark}  {brief_input(c["input"])}  → {len(c["result"]):,} chars')


def window(a, key):
    w = ((a.get("usage") or {}).get(key)) or {}
    return w.get("pct"), w.get("clock"), w.get("countdown")


def minutes(countdown):
    """'1h 35m' / '4m' / '6d 22h' -> minutes."""
    total = 0
    for n, unit in re.findall(r"(\d+)\s*([dhm])", countdown or ""):
        total += int(n) * {"d": 1440, "h": 60, "m": 1}[unit]
    return total


def usage_line(role, a):
    parts = []
    for key, label in (("fiveHour", "5h"), ("sevenDay", "7d")):
        pct, clock, countdown = window(a, key)
        parts.append(f"{label} {pct:.0f}% (resets {clock}, in {countdown})" if pct is not None else f"{label} n/a")
    return f'{role:<7}account {a.get("number")} ({a.get("email")}) · ' + " · ".join(parts)


def tight(a, five_at, seven_at):
    """Near a limit that won't reset within half an hour."""
    five, _, five_in = window(a, "fiveHour")
    seven, _, _ = window(a, "sevenDay")
    return bool((five or 0) >= five_at and minutes(five_in) > 30) or (seven or 0) >= seven_at


def cmd_quota(a):
    accounts = cswap_accounts()
    main = next((x for x in accounts if x.get("active")), None)
    number, _ = pick_account(a.account)
    worker = next(x for x in accounts if str(x.get("number")) == number)
    if main:
        print(usage_line("main", main))
    print(usage_line("worker", worker))
    if main and str(main.get("number")) == number:
        print(f"pick: continue here. Account {number} is the one this session already uses")
    elif tight(worker, 85, 90):
        print(f"pick: continue here. Account {number} is near its limit")
    elif main and tight(main, 80, 85):
        print(f'pick: overflow. Account {main.get("number")} is near its limit')
    else:
        note = ""
        five, _, five_in = window(main or {}, "fiveHour")
        if (five or 0) >= 80 and minutes(five_in) <= 30:
            note = f" Main's 5h window resets in {five_in}, so it isn't a limit."
        print(f"pick: overflow. Both have room.{note} Overflowing saves this account's quota "
              "and keeps this session's context small")


def cmd_list(a):
    metas = sorted(RUNS.glob("*/meta.json"), reverse=True)[: a.n]
    if not metas:
        print(f"no runs yet in {RUNS}")
    for m in metas:
        meta = read_json(m) or {}
        last = (meta.get("exchanges") or [{}])[-1]
        print(f'{meta.get("id")}  acct {meta.get("account")}  {last.get("status")}  '
              f'{len(meta.get("exchanges", []))} exchange(s)  {meta.get("cwd")}')


def main():
    p = argparse.ArgumentParser(
        prog="overflow.py",
        description="Run a Claude Code worker on another cswap account, like a subagent. "
                    "Needs cswap %s or newer with two or more accounts." % ".".join(map(str, MIN_CSWAP)))
    sub = p.add_subparsers(dest="cmd", required=True, metavar="{run,ask,log,list,quota}")
    r = sub.add_parser("run", help="start a worker and print its report",
                       description="Start a worker on the other account and print its report.")
    r.add_argument("--name", required=True, help="short slug for the run id")
    r.add_argument("--prompt", help="the brief, inline")
    r.add_argument("--prompt-file", help="the brief from a file, or - for stdin")
    r.add_argument("--cwd", help="folder the worker starts in (default: current folder)")
    r.add_argument("--account", help="cswap account number, email or alias "
                                     "(default: $OVERFLOW_ACCOUNT, else the first inactive account)")
    r.add_argument("--model", help="model for the worker")
    r.add_argument("--effort", help="effort level for the worker")
    r.add_argument("--deny", action="append", metavar="RULE",
                   help="extra blocked tool rule for this run (repeatable)")
    k = sub.add_parser("ask", help="send a follow-up to the same worker",
                       description="Resume a run's worker with a follow-up prompt.")
    k.add_argument("run", help='run id, a unique part of one, or "last"')
    k.add_argument("--prompt", help="the follow-up, inline")
    k.add_argument("--prompt-file", help="the follow-up from a file, or - for stdin")
    g = sub.add_parser("log", help="list or search a run's tool calls",
                       description="List a run's tool calls, show one in full, or grep their results.")
    g.add_argument("run", help='run id, a unique part of one, or "last"')
    g.add_argument("--show", type=int, metavar="N", help="full input and result of call N")
    g.add_argument("--grep", metavar="REGEX", help="matching lines across every tool result")
    ls = sub.add_parser("list", help="recent runs", description="List recent runs.")
    ls.add_argument("--n", type=int, default=15, help="how many (default 15)")
    q = sub.add_parser("quota", help="both accounts' usage and a pick",
                       description="Show this account's and the worker account's usage, "
                                   "and pick overflow or continue here.")
    q.add_argument("--account", help="worker account to compare (default as for run)")
    a = p.parse_args()
    if a.cmd in ("run", "ask") and os.environ.get("OVERFLOW_WORKER"):
        die("a worker can't start workers")
    check_cswap()
    {"run": cmd_run, "ask": cmd_ask, "log": cmd_log, "list": cmd_list, "quota": cmd_quota}[a.cmd](a)


if __name__ == "__main__":
    main()

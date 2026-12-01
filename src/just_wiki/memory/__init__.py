"""Optional: find setup facts and stale claims in agents' own memory files, and with [memory] fix, settle them.

Agents keep private memory (Claude Code's auto-memory, Hermes' MEMORY.md, notes in a folder). Setup facts copied there (an
address, a path, a unit name) drift away from the wiki and then beat it, because memory is loaded before the wiki is read.
This finds such copies by pattern, and asks an LLM whether an entry contradicts the wiki or is stale. Findings go to lint,
the Memory tab and the morning line. With fix = true the steward run settles each audit finding itself (fix.py: the LLM
rewrites, deletes or clears it, or sends a correction note when the wiki is the wrong side; code checks every rewrite and
backs the file up first). Off unless [memory] enabled.

  [memory]
  enabled = true
  nightly = true                  # the nightly run does the audit (false: you schedule `memory nightly`)
  presets = ["network", "paths"]  # network, paths, chat-ids, models; see patterns.py
  path_prefixes = ["/srv/"]       # for "paths"
  fix = true                      # the steward run settles audit findings (default false: report only)
  [[memory.sources]]
  agent = "claude"
  kind = "claude-code"            # claude-code | hermes | markdown-dir | file; path defaults to ~/.claude/projects/*/memory
  [[memory.sources]]
  agent = "hermes"
  kind = "hermes"
  path = "~/.hermes/memories"

  just-wiki memory scan                 the units holding a setup fact now (exit 1 if any)
  just-wiki memory audit                memory vs. wiki: contradicts or stale (needs an LLM)
  just-wiki memory nightly              the audit (the nightly run calls this; lint does the scan)
  just-wiki memory check [--all]        the audit now, then the fix when fix = true (the web UI's Check now);
                                        --all asks again about every memory, not only what changed
  just-wiki memory ignore ID [why]      stop reporting an audit finding until its entry changes
  just-wiki memory unignore ID          report an ignored finding again
  just-wiki memory fix                  settle the audit findings now (the steward run does it when fix = true)
  just-wiki memory restore ID           put back the file a logged change backed up
  just-wiki memory report [--json]      the Memory tab as text or JSON
  just-wiki memory line                 one line for a morning report
  just-wiki memory status               settings, sources, counts
"""
import json
import sys

from .. import store as w
from . import audit, fix, report, scan, state


def off(out=print):
    out("memory is off: add [memory] enabled = true and at least one [[memory.sources]] to wiki.toml (see just-wiki memory help)")
    return 0


def check(force=False, out=print):
    """The audit now, then the fix when [memory] fix = true: what the night and the steward run do, on demand.
    logs/memory-check.json says whether one is running (the web UI shows it)."""
    import os
    f = state.logs() / "memory-check.json"
    f.write_text(json.dumps({"started": w.now(), "pid": os.getpid(), "running": True, "all": force}) + "\n")
    rc, said = 0, []
    try:
        found = audit.run(out=lambda x: (said.append(x), out(x)), force=force,
                          trigger="manual-all" if force else "manual")
        if found and state.cfg().get("fix"):
            rc = 1 if fix.run(out=lambda x: (said.append(x), out(x))) else 0
    except Exception as e:  # noqa: BLE001 - keep the state file honest
        said.append(f"failed: {e!r}")
        rc = 1
    finally:
        f.write_text(json.dumps({**json.loads(f.read_text()), "running": False, "ended": w.now(), "rc": rc,
                                 "said": said[-6:]}) + "\n")
    return rc


def check_state():
    """The last manual check (logs/memory-check.json), running=False if its process is gone."""
    from pathlib import Path
    try:
        s = json.loads((state.logs() / "memory-check.json").read_text())
    except (OSError, ValueError):
        return {}
    if s.get("running") and not Path(f"/proc/{s.get('pid')}").exists():
        s["running"] = False
    return s


def nightly(out=print):
    """The audit. Never raises into the nightly run's other steps."""
    if not state.enabled() or not state.cfg().get("audit", True):
        return 0
    try:
        audit.run(out=out)
    except Exception as e:  # noqa: BLE001 - a failing audit must not stop the nightly run
        out(f"memory audit failed: {e!r}")
        return 1
    return 0


def main(args):
    w.require_root()
    cmd = args[0] if args else "help"
    rest = args[1:]
    c = state.cfg()
    if cmd in ("help", "-h", "--help"):
        print(__doc__.strip())
        return 0
    if cmd == "nightly" and not state.enabled():
        return 0
    if cmd in ("run", "facts", "candidates"):
        print(f"just-wiki memory {cmd}: removed; memory is report-only now (just-wiki memory help)", file=sys.stderr)
        return 0 if cmd == "run" else 2                      # `run` stays harmless for old timers
    if cmd != "status" and not c["sources"]:
        return off()
    if cmd == "scan":
        hits = scan.scan()
        for h in hits:
            print(f"{h['where']}: {[t.text for t in h['tokens']]}\n   {h['line'][:160]}")
        print(f"{len(hits)} unit(s) hold a setup fact")
        return 1 if hits else 0
    if cmd == "audit":
        audit.run()
        return 0
    if cmd == "nightly":
        return nightly()
    if cmd == "check":
        return check(force="--all" in rest)
    if cmd == "fix":
        if not c.get("fix"):
            print("just-wiki memory fix: off ([memory] fix = true turns it on)", file=sys.stderr)
            return 2
        return 1 if fix.run() else 0
    if cmd == "restore":
        if not rest:
            print("usage: just-wiki memory restore ID", file=sys.stderr)
            return 2
        return fix.restore(rest[0])
    if cmd == "ignore":
        if not rest:
            print("usage: just-wiki memory ignore ID [why]", file=sys.stderr)
            return 2
        return audit.ignore(rest[0], " ".join(rest[1:]))
    if cmd == "unignore":
        if not rest:
            print("usage: just-wiki memory unignore ID", file=sys.stderr)
            return 2
        return audit.unignore(rest[0])
    if cmd == "report":
        print(json.dumps(report.build(), ensure_ascii=False) if "--json" in rest else report.text())
        return 0
    if cmd == "line":
        s = report.line()
        if s:
            print(s)
        return 0
    if cmd == "status":
        mode = "the steward fixes findings" if c.get("fix") else "report only"
        print(f"memory: {'on' if state.enabled() else 'off'}, {mode}, presets {c['presets']}, "
              f"audit {'on' if c.get('audit', True) else 'off'} (asks only on changes)")
        for s in scan.all_sources():
            print(f"  source {s.agent} ({s.kind}): {len(s.files())} file(s), {len(s.units())} unit(s) at {s.pattern}")
        print(f"  audit verdicts kept: {len(state.read_json(state.verdicts_file(), {}))}, "
              f"ignored: {len(state.read_json(state.ignore_file(), {}))}")
        old = state.removed_keys()
        if old:
            print(f"  wiki.toml still sets {', '.join(old)}: removed settings, they do nothing (delete them)")
        return 0
    print(f"just-wiki memory: unknown command {cmd!r} (just-wiki memory help)", file=sys.stderr)
    return 2

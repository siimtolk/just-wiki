"""Memory fix: the steward run settles each audit finding without asking anyone ([memory] fix = true).

The audit (audit.py) finds memory entries that contradict the wiki or are stale. For each finding, during the steward
run, the LLM sees the entry, the audit's reason and the wiki pages it was compared with, and picks one action:

  fix         rewrite the entry so it agrees with the wiki: keep its instruction or preference, put the wiki page's
              name where a setup value was
  delete      a stale entry: a dated status or a decision the wiki has replaced, with no instruction worth keeping
  ignore      the audit was wrong: the entry is fine as it is (it is not reported again until it changes)
  wiki_wrong  the entry is right and the wiki is not: a correction note goes to the inbox for the steward

Code checks a rewrite before anything is written, because an earlier automatic rewriter broke entries (lost what to
check, kept a value, garbled a rule):

  - the entry is still the text the audit judged (an agent may have changed it since)
  - the new text holds no setup fact the scan patterns find, and names at least one existing wiki page
  - it keeps at least half of the old entry's words that are not setup values (the instruction survives)
  - it is not more than half again as long as the old entry

A rewrite that fails gets one retry with the problems; then the finding stays for the next run (and in the report).
Every change backs up the whole file first (logs/memory-backups/<date>/), writes Hermes entries under their .lock as
Hermes does, logs one line ("memory | fix <where>: why") and is listed in logs/memory-fixes.json for the morning line.
"""
import fcntl
import json
import re
import shutil
from datetime import date

from .. import store as w
from . import audit, scan, sources, state

PROMPT = """An AI agent's private memory entry disagrees with the shared wiki, which is the source of truth. Memory may
hold only how to work and preferences; setup facts (addresses, ports, paths, units, ids, models, times) live in the
wiki, and memory names the wiki page instead.

ENTRY ({where}):
{entry}

THE AUDIT SAID: {verdict}: {reason}

WIKI PAGES IT WAS COMPARED WITH:
{pages}

Pick one and answer with one JSON object only:
{{"action": "fix", "entry": "<the whole new entry>", "why": "<few words>"}}
    keep every instruction and preference of the entry, in its words where you can; replace each setup value with
    the wiki page that holds it (e.g. "see wiki systems/hermes"); correct what the pages say is no longer true
{{"action": "delete", "why": "<few words>"}}
    only for a stale entry that holds no instruction or preference: a dated status, or a decision the pages replaced
{{"action": "ignore", "why": "<few words>"}}
    the audit was wrong: the entry agrees with the pages, or it is a preference they don't cover
{{"action": "wiki_wrong", "note": "<what the wiki should say, and why the entry is right>"}}
    the entry is right and the pages are out of date
{problems}"""


def fixes_file():
    return state.logs() / "memory-fixes.json"


def backup(path):
    d = state.logs() / "memory-backups" / date.today().isoformat()
    d.mkdir(parents=True, exist_ok=True)
    dest = d / f"{path.parent.parent.name}--{path.parent.name}--{path.name}"
    if not dest.exists():                            # the first copy of the day is the one to go back to
        shutil.copy2(path, dest)
    return dest


def find_unit(eid):
    """The memory document whose text the audit judged as `eid`, or None (changed or gone since)."""
    for s in scan.all_sources():
        for u in s.documents():
            if audit.entry_id(u.text) == eid:
                return u
    return None


def write_unit(u, new):
    """Replace the unit's text with `new` ("" deletes it). Hermes: one entry, under its .lock. Others: the file body,
    frontmatter kept (a Claude memory file whose body is deleted is removed, and so is its MEMORY.md line)."""
    if u.kind == "hermes":
        with open(u.path.with_suffix(u.path.suffix + ".lock"), "a") as lk:
            fcntl.flock(lk, fcntl.LOCK_EX)
            text = u.path.read_text(encoding="utf-8")
            entries = text.split(sources.HERMES_SEP)
            hit = [i for i, e in enumerate(entries) if e == u.text]
            if len(hit) != 1:
                raise ValueError("the entry changed while fixing it")
            if new:
                entries[hit[0]] = new.strip()
            else:
                entries.pop(hit[0])
            u.path.write_text(sources.HERMES_SEP.join(entries), encoding="utf-8")
        return
    text = u.path.read_text(encoding="utf-8")
    lines = text.splitlines()
    head = lines[:lines.index("---", 1) + 1] if lines and lines[0] == "---" and "---" in lines[1:] else []
    if "\n".join(sources.body_lines(text)).strip() != u.text.strip():
        raise ValueError("the entry changed while fixing it")
    if new:
        u.path.write_text("\n".join(head) + ("\n\n" if head else "") + new.strip() + "\n", encoding="utf-8")
        return
    u.path.unlink()
    index = u.path.parent / "MEMORY.md"
    if index.exists():
        kept = [x for x in index.read_text(encoding="utf-8").splitlines() if f"({u.path.name})" not in x]
        index.write_text("\n".join(kept) + "\n", encoding="utf-8")


def problems(old, new, pats, page_ids):
    """Why a rewrite may not be written ([] = fine)."""
    out = []
    if not new.strip():
        return ["the new entry is empty (use delete for that)"]
    facts = [t.text for line in new.splitlines() for t in pats.tokens(line)]
    if facts:
        out.append(f"it still holds setup values ({', '.join(facts[:5])}): name the wiki page instead")
    if not any(re.search(rf"(?<![\w/-]){re.escape(p)}(?![\w-])", new) for p in page_ids):
        out.append("it names no wiki page (write e.g. 'see wiki systems/hermes')")
    values = {t.text.lower() for line in old.splitlines() for t in pats.tokens(line)}
    words = {k for k in audit.keywords(old) if not any(k in v for v in values)}
    kept = words & audit.keywords(new)
    if words and len(kept) < len(words) / 2:
        out.append(f"it lost the entry's instruction: keep its words ({', '.join(sorted(words - kept)[:8])} are gone)")
    if len(new) > 1.5 * len(old) + 80:
        out.append("it is much longer than the entry: keep it as short as it was")
    return out


def run(out=print):
    """Settle every current finding. Returns the number of findings left."""
    if not state.cfg().get("fix"):
        return 0
    data = state.read_json(state.audit_file(), {})
    found = data.get("findings", [])
    if not found:
        return 0
    c = scan.llm_config()
    if not c:
        out("memory fix: no [memory] llm: findings stay for a person")
        return len(found)
    from .. import notes
    from ..pipeline import LLM
    llm = LLM({**c, "max_tokens": int(c.get("fix_max_tokens") or 4000)})
    pats = state.patterns()
    page_texts = state.page_texts()
    page_ids = [p for p in page_texts if not p.startswith("inbox")]
    log = state.read_json(fixes_file(), [])
    left, done = [], {}
    for f in found:
        u = find_unit(f["id"])
        if u is None:                                    # changed or gone: the next audit judges it again
            out(f"memory fix: {f['where']} changed since the audit; skipped")
            continue
        shown = f.get("context") or "\n\n".join(f"[{p}]\n{page_texts.get(p, '')[:3000]}" for p in f.get("pages", [])) or "(none)"
        r, issues = {}, []
        for _attempt in range(2):
            ask = PROMPT.format(where=f["where"], entry=u.text[:3000], verdict=f["verdict"], reason=f["reason"],
                                pages=shown, problems=("\nYOUR LAST REWRITE WAS REFUSED: " + "; ".join(issues))
                                if issues else "")
            try:
                r = json.loads(re.search(r"\{.*\}", llm.chat("You keep agents' memories in line with the wiki.", ask,
                                                             kind="memory"), re.S).group(0))
            except (RuntimeError, ValueError, AttributeError) as e:
                r, issues = {}, [f"no usable answer ({type(e).__name__})"]
                continue
            if r.get("action") != "fix":
                break
            issues = problems(u.text, str(r.get("entry") or ""), pats, page_ids)
            if not issues:
                break
        action, why = r.get("action"), str(r.get("why") or r.get("note") or "")[:300]
        try:
            if action == "fix" and not issues:
                saved = backup(u.path)
                write_unit(u, str(r["entry"]))
            elif action == "delete" and f["verdict"] == "stale":
                saved = backup(u.path)
                write_unit(u, "")
            elif action == "ignore":
                audit.ignore(f["id"], f"steward: {why}", out=lambda *_: None)
                saved = None
            elif action == "wiki_wrong":
                ok, msg = notes.submit("steward", "correction", f"Memory entry right, wiki out of date: {f['where']}"[:90],
                                       f"{r.get('note', '')}\n\nMemory entry ({f['where']}):\n{u.text[:1500]}",
                                       [f"memory {f['where']}"], topic=(f.get("pages") or [""])[0])
                audit.ignore(f["id"], f"steward: wiki is the wrong side ({msg})", out=lambda *_: None)
                saved = None
                r["note_id"] = re.sub(r"^Saved as (\S+?)\.? .*$", r"\1", msg, flags=re.S) if ok else ""
            else:
                left.append(f)
                out(f"memory fix: {f['where']} left for a person ({'; '.join(issues) or action or 'no answer'})")
                continue
        except (OSError, ValueError, KeyError) as e:
            left.append(f)
            out(f"memory fix: {f['where']} not changed: {e}")
            continue
        line = f"{action} {f['where']}: {why}"
        w.append_log("memory", line)
        log.append({"at": w.now(), "id": f["id"], "where": f["where"], "path": str(u.path), "action": action, "why": why,
                    "backup": str(saved) if saved else None, "old": u.text[:1500],
                    "new": str(r.get("entry") or "")[:1500] if action == "fix" else None,
                    **({"note": r["note_id"], "note_page": (f.get("pages") or [""])[0]} if r.get("note_id") else {})})
        done[action] = done.get(action, 0) + 1
        out(f"memory fix: {line}")
    state.write_json(fixes_file(), log[-200:])
    state.append_check({"at": w.now(), "trigger": "fix", "findings": len(found), "fixed": done, "left": len(left)})
    data["findings"] = [x for x in data.get("findings", []) if x in left]
    state.write_json(state.audit_file(), data)
    return len(left)


def since(day):
    """The fixes logged on or after `day` (YYYY-MM-DD)."""
    return [x for x in state.read_json(fixes_file(), []) if str(x.get("at", ""))[:10] >= day]


def restore(fid, out=print):
    """Put back the file a logged change (by finding id) backed up: the way back from a bad fix."""
    hit = [x for x in state.read_json(fixes_file(), []) if x["id"] == fid and x.get("backup")]
    if not hit:
        out(f"no change with a backup for {fid!r} (logs/memory-fixes.json)")
        return 1
    x = hit[-1]
    shutil.copy2(x["backup"], x["path"])
    log = state.read_json(fixes_file(), [])
    for y in log:
        if y["id"] == fid and y.get("backup") == x["backup"]:
            y["restored"] = w.now()
    state.write_json(fixes_file(), log)
    out(f"restored {x['path']} from {x['backup']} (the whole file as it was before the first change that day)")
    return 0

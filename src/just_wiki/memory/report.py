"""The memory report: the data of the web UI's Memory tab, a plain-text view and a one-line summary.

build() returns the panel format of web/__init__.py (sections of stats, tables and cards). Sources: the memories
themselves (read-only), logs/memory-audit.json and the ignore list.
"""
import re
import time
from datetime import datetime

from . import scan, state

KIND_LABEL = {"host_path": "absolute host path", "model": "model name", "unit": "systemd unit", "chat_id": "chat id", "port": "port",
              "address": "address", "url": "URL", "other": "other"}


def tile(label, value, note="", tone=""):
    return {"label": label, "value": str(value), "note": note, "tone": tone}


def link(text, page):
    return {"text": text, "href": "/" + page} if page else text


def check_cell(eid, where, flagged, verdicts, ignored, findings):
    """What the scan and the audit say about one memory, as a table cell."""
    if where in flagged:
        return {"text": "holds a setup fact", "tag": "bad"}
    if eid in findings:
        return {"text": findings[eid]["verdict"], "tag": "bad"}
    if eid in ignored:
        return {"text": f"ignored: {verdicts.get(eid, {}).get('verdict', '?')}", "tag": "warn"}
    v = verdicts.get(eid)
    if not v:
        return {"text": "not checked yet", "tag": "warn"}
    return {"text": f"ok · {v.get('at', '')[5:]}", "tag": "ok"}


def build():
    """The Memory tab. Besides the panel sections it returns the raw hits, findings and ignored list, which the web UI
    shows with buttons (sections with a "key" are those lists, for the text view and other readers)."""
    from .audit import entry_id
    state.reset()
    pats = state.patterns()
    hits = scan.scan(pats)
    audit = state.read_json(state.audit_file(), {})
    findings = audit.get("findings", [])
    ignored = state.read_json(state.ignore_file(), {})
    verdicts = state.read_json(state.verdicts_file(), {})
    docs = [d for s in scan.all_sources() for d in s.documents()]
    flagged = {h["where"] for h in hits}
    cfg = state.cfg()
    sections = [{"heading": "Overview", "stats": [
        tile("holding a fact now", len(flagged), "memories with a copied setup fact", "warn" if flagged else "ok"),
        tile("audit findings", len(findings), "contradicts or outdated by the wiki", "warn" if findings else "ok"),
        tile("ignored", len(ignored), "findings someone chose to leave"),
        tile("memories watched", len(docs), f"{len(cfg['sources'])} source(s); last audit {audit.get('at', 'never')}")],
        "text": "Memory should hold how to work with you, never setup facts. This only reports: fix a memory by editing "
                "its file; nothing here rewrites one."}]
    old = state.removed_keys()
    if old:
        sections[0]["text"] += f" wiki.toml still sets {', '.join(old)}: removed settings that do nothing now (delete them)."

    sections.append({"key": "hits", "heading": "Holding a fact now",
                     **({"items": [{"title": h["where"], "text": f"{', '.join(t.text for t in h['tokens'][:4])}: {h['line'][:160]}",
                                    "tag": "drift"} for h in hits]} if hits else {"text": "None."})})
    sections.append({"key": "audit", "heading": "Memory audit findings",
                     "text": "None." if not findings else "`just-wiki memory ignore <id>` silences one.",
                     "items": [{"title": f"{f['id']} · {f['where']}", "text": f["reason"], "tag": f["verdict"]} for f in findings]})

    fnd = {f["id"]: f for f in findings}
    irows = []
    for d in docs:
        eid = entry_id(d.text)
        ptrs = sorted(set(re.findall(r"\(see wiki ([a-z]+/[a-z0-9-]+)\)", d.text)) | set(re.findall(r"wiki `?([a-z]+/[a-z0-9-]+)", d.text)))
        ptrs = [p for p in ptrs if p in state.page_texts()]
        first = next((x.strip("#-* ").strip() for x in d.text.splitlines() if x.strip()), "")
        irows.append([d.agent, d.label, first[:110] + ("…" if len(first) > 110 else ""),
                      check_cell(eid, d.where, flagged, verdicts, ignored, fnd),
                      datetime.fromtimestamp(d.path.stat().st_mtime).strftime("%d.%m"), [link(p, p) for p in ptrs] or ""])
    sections.append({"heading": f"Memories ({len(docs)})",
                     "text": "Every memory file or entry the sources list. Check: the pattern scan and the audit's last verdict "
                             f"(asked again when the entry changes or after {cfg.get('recheck_days', 14)} days). Wiki: the pages it points to.",
                     "table": {"columns": ["Agent", "Memory", "Starts with", "Check", "Changed", "Wiki"], "rows": irows}})

    own = {str(p.get("name")) for p in cfg.get("patterns") or []}
    sections.append({"heading": "Patterns the scan looks for", "fold": True,
                     "text": "A memory line holding one of these is a copy of a setup fact that can drift from the wiki. Presets "
                             "and your own [[memory.patterns]] in wiki.toml.",
                     "table": {"columns": ["Pattern", "Kind", "Source"],
                               "rows": [[n, KIND_LABEL.get(k, k), "yours" if n in own else "preset"] for n, k in pats.names()]}})
    return {"title": "Agent memory", "updated": time.strftime("%Y-%m-%d %H:%M"), "sections": sections,
            "hits": [{"where": h["where"], "tokens": [t.text for t in h["tokens"]], "line": h["line"]} for h in hits],
            "findings": findings, "ignored": ignored}


def text(p=None):
    p = p or build()
    out = [f"{p['title']} ({p['updated']})"]
    for s in p["sections"]:
        out.append(f"\n## {s['heading']}")
        out += [f"  {t['label']}: {t['value']} ({t['note']})" for t in s.get("stats", [])]
        if s.get("text") and not s.get("stats"):
            out.append(f"  {s['text']}")
        if s.get("table"):
            for row in s["table"]["rows"][:40]:
                out.append("  " + " | ".join(c if isinstance(c, str) else (c.get("text", "") if isinstance(c, dict) else "") for c in row))
        out += [f"  - {i['title']}: {i['text']}" for i in s.get("items", [])]
    return "\n".join(out)


def line():
    """One line for a morning report: memories holding a fact, and the audit's findings with their ids."""
    parts = []
    where = sorted({h["where"] for h in scan.scan()})
    if where:
        parts.append(f"memory drift: {len(where)} file(s) hold a setup fact ({', '.join(where[:3])}"
                     + (" …" if len(where) > 3 else "") + ")")
    from . import fix
    done = fix.since(_yesterday())
    if done:
        kinds = {}
        for x in done:
            kinds[x["action"]] = kinds.get(x["action"], 0) + 1
        parts.append("memory fixed by the steward: " + ", ".join(f"{n} {k}" for k, n in kinds.items()) + " ("
                     + ", ".join(x["where"] for x in done[:3]) + (" …" if len(done) > 3 else "") + ")")
    fnd = state.read_json(state.audit_file(), {}).get("findings", [])
    if fnd:
        parts.append(f"memory audit: {len(fnd)} finding(s): " + ", ".join(f"{x['id']} {x['where']} ({x['verdict']})" for x in fnd[:3]))
    return "; ".join(parts)


def _yesterday():
    from datetime import date, timedelta
    return (date.today() - timedelta(days=1)).isoformat()

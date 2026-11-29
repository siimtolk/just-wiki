"""Find setup facts in agents' memories. Read-only: the memories are never rewritten.

An earlier version swapped each value for "(see wiki <page>)" in place. That broke sentences ("check (see wiki x) before
a search" no longer says what to check) and hid the line from later scans, so it is gone: a finding goes to lint, the
Memory tab and the morning line, and the agent or a person fixes the entry with its meaning intact.
"""
from .. import store as w
from . import sources as src
from . import state


def all_sources():
    return src.load(state.cfg())


def scan(pats=None):
    """[{where, label, line, tokens}] of the units (a line, or a Hermes entry) holding a setup fact now."""
    pats = pats or state.patterns()
    hits = []
    for s in all_sources():
        for u in s.units():
            toks = [t for line in u.text.splitlines() for t in pats.tokens(line)]
            if toks:
                hits.append({"where": u.where, "label": u.label, "line": u.text[:200], "tokens": toks, "unit": u})
    return hits


def lint_lines():
    """WARNING lines for just-wiki lint (one per memory file)."""
    seen, out = set(), []
    for h in scan():
        if h["where"] not in seen:
            seen.add(h["where"])
            out.append(f"memory drift: {h['where']} holds a setup fact ({h['tokens'][0].text!r}); move the fact to the wiki "
                       "and leave the entry's instruction with a pointer to the page")
    return out


def llm_config():
    c = state.cfg().get("llm") or {}
    if not (c.get("base_url") and c.get("model")):
        c = (w.cfg()["steward"].get("llm") or {})
    return c if c.get("base_url") and c.get("model") else None

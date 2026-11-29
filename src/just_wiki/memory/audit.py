"""Memory audit: does an agent's memory contradict or outlive what the wiki says? Report only.

The scan finds copied values. It cannot see an entry that says "use X" after the wiki recorded a decision to use Y. This
reads every memory document (a Hermes entry, a Claude memory file's body), finds the three wiki pages that share most of
its words, and asks the LLM for a verdict: ok | contradicts | stale. (A rule that the wiki also states is fine: memory is
meant to hold how to work, so a duplicate is not a finding.)

Verdicts are kept per entry (logs/memory-audit-verdicts.json, keyed by the entry's text) and asked again only when the
entry changes or the verdict is older than [memory] recheck_days. Page edits do not re-ask, so a finding does not flip
from night to night. Each finding has a short id (from the entry's text): `just-wiki memory ignore <id> [why]` stops it
from being reported; when the entry changes it gets a new id and is judged again. At most MAX_CALLS model calls per run.
Findings go to logs/memory-audit.json, the Memory tab and the morning line. Without an LLM nothing is asked.
"""
import hashlib
import re
from datetime import date

from .. import store as w
from . import scan, state

MAX_CALLS = 40
STOP = {"this", "that", "with", "from", "have", "when", "will", "your", "must", "into", "they", "then", "there",
        "their", "about", "which", "should", "never", "always", "only", "also", "each", "does", "than", "them", "been"}
PROMPT = """You check an AI agent's private memory entry against pages of the shared wiki, which is the source of truth.

Memory entry:
{entry}

Wiki pages that share its words:
{pages}

Answer with one JSON object and nothing else: {{"verdict": "ok" | "contradicts" | "stale", "reason": "<one sentence>"}}
- contradicts: the entry says something the pages say is different or no longer true.
- stale: the entry is a dated status or a decision the pages have clearly replaced.
- ok: it is a preference or a way of working, or it agrees with the pages (repeating a page is fine), or the pages
  do not cover it."""


def keywords(text):
    return set(re.findall(r"[^\W\d_]{5,}", text.lower())) - STOP


def entry_id(text):
    return hashlib.sha256(text.strip().encode()).hexdigest()[:8]


def candidates(entry, pages, n=3):
    """[(score, page id, text)] of the wiki pages sharing most keywords with the entry (score >= 3)."""
    kw = keywords(entry)
    scored = [(len(kw & keywords(t)), pid, t) for pid, t in pages.items()]
    return sorted([x for x in scored if x[0] >= 3], key=lambda x: (-x[0], x[1]))[:n]


def parse(answer):
    import json
    m = re.search(r"\{.*\}", answer, re.S)
    try:
        d = json.loads(m.group(0)) if m else {}
    except ValueError:
        d = {}
    v = d.get("verdict")
    return (v, str(d.get("reason", ""))[:300]) if v in ("ok", "contradicts", "stale") else (None, answer[:120])


def due(verdict, today, days):
    try:
        return (today - date.fromisoformat(verdict.get("at", ""))).days >= days
    except ValueError:
        return True


def run(out=print, ask=True):
    """Judge the memories; ask=False only rebuilds the findings from the kept verdicts (no model calls)."""
    state.reset()
    pages = {pid: t for pid, t in state.page_texts().items() if not pid.startswith("inbox")}
    old = state.read_json(state.verdicts_file(), {})
    ignored = state.read_json(state.ignore_file(), {})
    days = int(state.cfg().get("recheck_days") or 14)
    today = date.today()
    c = scan.llm_config() if ask else None
    llm = None
    if c:
        from ..pipeline import LLM
        llm = LLM({**c, "max_tokens": 600})
    verdicts, findings, calls = {}, [], 0
    for s in scan.all_sources():
        for u in s.documents():
            eid = entry_id(u.text)
            where = f"{u.agent} {u.label}"
            v = old.get(eid)
            if (v is None or due(v, today, days)) and llm and calls < MAX_CALLS:
                cands = candidates(u.text, pages)
                if cands:
                    calls += 1
                    shown = "\n\n".join(f"[{pid}]\n{t[:1500]}" for _, pid, t in cands)
                    try:
                        verdict, reason = parse(llm.chat("You judge memory entries against the wiki.",
                                                         PROMPT.format(entry=u.text[:1500], pages=shown), kind="memory"))
                    except Exception as e:  # noqa: BLE001 - the model is down: keep the old verdicts, try tomorrow
                        out(f"memory audit: the LLM is unavailable ({type(e).__name__}); stopping")
                        llm = None
                        verdict = None
                    if verdict:
                        v = {"verdict": verdict, "reason": reason, "pages": [p for _, p, _ in cands], "at": today.isoformat()}
                else:
                    v = {"verdict": "ok", "reason": "no wiki page covers it", "pages": [], "at": today.isoformat()}
            if v is None:
                continue
            verdicts[eid] = {**v, "where": where}            # entries that are gone drop out of the file
            if v["verdict"] in ("contradicts", "stale") and eid not in ignored:
                findings.append({"id": eid, "where": where, "verdict": v["verdict"], "reason": v["reason"],
                                 "pages": v.get("pages", []), "entry": u.text[:200]})
    state.write_json(state.verdicts_file(), verdicts)
    prev = state.read_json(state.audit_file(), {})
    state.write_json(state.audit_file(), {"at": w.now() if ask else prev.get("at", w.now()),
                                          "asked": calls if ask else prev.get("asked", 0), "findings": findings})
    for f in findings:
        out(f"{f['id']} {f['verdict']}: {f['where']} — {f['reason']}")
    out(f"memory audit: {calls} asked, {len(findings)} findings")
    return findings


def ignore(eid, why="", out=print):
    """Stop reporting a finding (until its entry changes)."""
    data = state.read_json(state.audit_file(), {})
    found = next((f for f in data.get("findings", []) if f["id"] == eid), None)
    if not found:
        out(f"no current finding {eid!r} (just-wiki memory report lists them)")
        return 1
    ign = state.read_json(state.ignore_file(), {})
    ign[eid] = {"where": found["where"], "verdict": found["verdict"], "why": why, "at": w.now()}
    state.write_json(state.ignore_file(), ign)
    data["findings"] = [f for f in data["findings"] if f["id"] != eid]
    state.write_json(state.audit_file(), data)
    out(f"ignored {eid} ({found['where']})")
    return 0


def unignore(eid, out=print):
    """Report an ignored finding again (now, from its kept verdict)."""
    ign = state.read_json(state.ignore_file(), {})
    if eid not in ign:
        out(f"{eid!r} is not ignored")
        return 1
    del ign[eid]
    state.write_json(state.ignore_file(), ign)
    run(out=lambda *_: None, ask=False)
    out(f"{eid} is reported again")
    return 0

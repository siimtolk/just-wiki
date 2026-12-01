"""Memory audit: does an agent's memory contradict or outlive what the wiki says? Report only.

The scan finds copied values. It cannot see an entry that says "use X" after the wiki recorded a decision to use Y. This
reads every memory document (a Hermes entry, a Claude memory file's body), finds the wiki pages whose sections match it
in the search index (the one the MCP search tool uses, called in-process: no server, no usage log), and asks the LLM
for a verdict: ok | contradicts | stale. (A rule that the wiki also states is fine: memory is meant to hold how to work,
so a duplicate is not a finding.)

Only changes are checked. A verdict is kept per entry (logs/memory-audit-verdicts.json, keyed by the entry's text) with
a hash of the wiki text it was judged against: the matching sections of up to three pages and their "Disagreements"
sections. It is asked again only when the entry changes or that text changes (a page edit elsewhere on the page doesn't
count), so a quiet night asks nothing and a changed fact is checked the next night. Each finding has a short id (from
the entry's text): `just-wiki memory ignore <id> [why]` stops it from being reported; when the entry changes it gets a
new id and is judged again. At most MAX_CALLS model calls per run; the rest wait for the next night.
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


PER_PAGE = 2000               # characters of one page shown to the model
DISAGREE = "Disagreements"


def candidates(entry, n=3):
    """[(page id, text)] of up to n pages whose sections match the entry in the search index, best first. A section
    counts when it shares 2+ keywords with the entry and a page when its sections share 3+ (the index ORs every word,
    so common words alone would match everything). Each page's text is its matching sections plus its Disagreements
    section, where a change or a contradiction is usually recorded, cut to PER_PAGE."""
    from .. import mcp_server
    kw = keywords(entry)
    rows = mcp_server._hits(entry[:1500], 40, False) or []
    pages = {}
    for pid, sec, *_rest in rows:
        body = _rest[6]
        if len(kw & keywords(body)) >= 2 and (pid in pages or len(pages) < n):
            pages.setdefault(pid, []).append((sec, body))
    out = []
    for pid, secs in pages.items():
        if len(kw & keywords(" ".join(b for _, b in secs))) < 3:
            continue
        if not any(s.startswith(DISAGREE) for s, _ in secs):
            row = mcp_server._index().execute("SELECT section, body FROM docs WHERE id = ? AND section LIKE ? LIMIT 1",
                                              (pid, DISAGREE + "%")).fetchone()
            if row and row[1].strip():
                secs.append(tuple(row))
        out.append((pid, "\n\n".join(b.strip() for _, b in secs)[:PER_PAGE]))
    return out


def basis(cands):
    """A hash of the wiki text a verdict is judged against: when it changes, the entry is asked again."""
    return hashlib.sha256("\n\n".join(f"[{p}]\n{t}" for p, t in cands).encode()).hexdigest()[:12]


def parse(answer):
    import json
    m = re.search(r"\{.*\}", answer, re.S)
    try:
        d = json.loads(m.group(0)) if m else {}
    except ValueError:
        d = {}
    v = d.get("verdict")
    return (v, str(d.get("reason", ""))[:300]) if v in ("ok", "contradicts", "stale") else (None, answer[:120])


def pending(docs=None):
    """{entry id: why} of the memories the next check asks about: never judged, the entry changed (a new id), or the
    wiki text it was judged against changed. No model calls."""
    verdicts = state.read_json(state.verdicts_file(), {})
    out = {}
    for u in docs if docs is not None else [d for s in scan.all_sources() for d in s.documents()]:
        eid = entry_id(u.text)
        v = verdicts.get(eid)
        cands = candidates(u.text)
        if v is None:
            if cands:
                out[eid] = "new or changed memory"
        elif v.get("basis") != basis(cands) and (cands or v.get("pages")):   # no page then or now: nothing to ask
            out[eid] = "the wiki text it was checked against changed"
    return out


def run(out=print, ask=True, force=False, trigger="nightly"):
    """Judge the memories; ask=False only rebuilds the findings from the kept verdicts (no model calls). force=True
    asks again about every memory a wiki page covers, changed or not (up to MAX_CALLS)."""
    import time
    t0 = time.time()
    state.reset()
    old = state.read_json(state.verdicts_file(), {})
    asks, now, where_of, down = [], set(), {}, False
    ignored = state.read_json(state.ignore_file(), {})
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
            now.add(eid)
            where_of[eid] = where
            v = old.get(eid)
            cands = candidates(u.text)
            base = basis(cands)
            shown = "\n\n".join(f"[{pid}]\n{t}" for pid, t in cands)
            if (force or v is None or v.get("basis") != base) and llm and calls < MAX_CALLS:
                if cands:
                    calls += 1
                    why = ("new or edited entry" if v is None else "wiki text changed" if v.get("basis") != base
                           else "every memory")
                    was = v.get("verdict") if v else None
                    try:
                        verdict, reason = parse(llm.chat("You judge memory entries against the wiki.",
                                                         PROMPT.format(entry=u.text[:1500], pages=shown), kind="memory"))
                    except Exception as e:  # noqa: BLE001 - the model is down: keep the old verdicts, try tomorrow
                        out(f"memory audit: the LLM is unavailable ({type(e).__name__}); stopping")
                        llm = None
                        verdict = None
                        down = True
                    if verdict:
                        asks.append({"id": eid, "where": where, "why": why, "pages": [p for p, _ in cands],
                                     "verdict": verdict, "was": was, "reason": reason})
                        v = {"verdict": verdict, "reason": reason, "pages": [p for p, _ in cands], "basis": base,
                             "at": today.isoformat()}
                else:
                    v = {"verdict": "ok", "reason": "no wiki page covers it", "pages": [], "basis": base,
                         "at": today.isoformat()}
            if v is None:
                continue
            verdicts[eid] = {**v, "where": where}            # entries that are gone drop out of the file
            if v["verdict"] in ("contradicts", "stale") and eid not in ignored:
                findings.append({"id": eid, "where": where, "verdict": v["verdict"], "reason": v["reason"],
                                 "pages": v.get("pages", []), "entry": u.text[:200], "context": shown})
    state.write_json(state.verdicts_file(), verdicts)
    if ask:
        last = next((r for r in reversed(state.read_checks()) if "ids" in r), None)
        before = set(last["ids"]) if last else set(old)
        named = {**{k: v.get("where", "") for k, v in old.items()}, **where_of}
        state.append_check({"at": w.now(), "trigger": trigger, "watched": len(now), "asked": calls,
                            "secs": round(time.time() - t0, 1), "model_down": down or None if c else "no llm",
                            "added": [{"id": i, "where": named.get(i, "")} for i in sorted(now - before)],
                            "removed": [{"id": i, "where": named.get(i, "")} for i in sorted(before - now)],
                            "asks": asks, "findings": len(findings), "ids": sorted(now)})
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

"""The optional memory feature (report only): sources, patterns, scan, audit, ignore, report, CLI."""
import json
import subprocess
import sys

import pytest

from just_wiki import lint, memory, setup, web
from just_wiki import store as w
from just_wiki.memory import audit, report, scan, sources, state
from just_wiki.memory.patterns import Patterns

PAGE = """---
title: Example service
type: topic
status: verified
summary: A demo page.
sources: [x]
updated: 2026-01-01
updated_by: test
---

# Example service

The web view listens on 192.0.2.5:8094 and the unit `demo-web.timer` starts it; files live in /srv/demo/data.
"""


@pytest.fixture
def mem(tmp_path, monkeypatch):
    """A wiki with [memory] on and three kinds of memory: Claude Code files, Hermes entries, a markdown folder."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "nogitconfig"))
    setup.init(tmp_path / "wiki")
    (tmp_path / "wiki/topics").mkdir(exist_ok=True)
    (tmp_path / "wiki/topics/demo.md").write_text(PAGE)
    claude = tmp_path / ".claude/projects/-srv-app/memory"
    claude.mkdir(parents=True)
    (claude / "MEMORY.md").write_text("- [index](a.md)\n")
    (claude / "a.md").write_text("---\nname: a\n---\nUse the dashboard at 192.0.2.5:8094 for status.\nAsk before restarting.\n")
    (claude / "b.md").write_text("Prefer short answers.\n")
    hermes = tmp_path / "hermes/memories"
    hermes.mkdir(parents=True)
    (hermes / "MEMORY.md").write_text("Keep replies short.\n§\nThe web view is on 192.0.2.5:8094 (restart demo-web.timer).\n§\nNo emojis.")
    notes = tmp_path / "notes"
    notes.mkdir()
    (notes / "n.md").write_text("Data is in /srv/demo/data.\n")
    toml = tmp_path / "wiki/wiki.toml"
    toml.write_text(toml.read_text() + f'''
[memory]
enabled = true
presets = ["network", "paths"]
path_prefixes = ["/srv/"]
[[memory.sources]]
agent = "claude"
kind = "claude-code"
path = "{tmp_path}/.claude/projects/*/memory"
[[memory.sources]]
agent = "hermes"
kind = "hermes"
path = "{hermes}"
[[memory.sources]]
agent = "other"
kind = "markdown-dir"
path = "{notes}"
''')
    w._cfg["root"] = None
    state.reset()
    return tmp_path


# ---- patterns

def test_patterns_find_whole_values_and_keep_punctuation(mem):
    p = state.patterns()
    toks = p.tokens("See http://192.0.2.5:8094/x/y. Then /srv/demo/data, and port 8093!")
    assert [t.text for t in toks] == ["http://192.0.2.5:8094/x/y", "/srv/demo/data", "port 8093"]
    assert p.tokens(f"the wiki is in {w.ROOT}/systems") == []      # the wiki's own folder is no fact


def test_user_patterns_and_models_preset(mem):
    toml = mem / "wiki/wiki.toml"
    toml.write_text(toml.read_text() + '\n[[memory.patterns]]\nname = "ticket host"\nregex = "tickets\\\\.example\\\\.org/\\\\S*"\nkind = "url"\n')
    toml.write_text(toml.read_text().replace('presets = ["network", "paths"]', 'presets = ["network", "paths", "models"]\nmodel_names = ["qwen"]'))
    w._cfg["root"] = None
    p = Patterns(state.cfg())
    assert [t.kind for t in p.tokens("Qwen3.8-27B at tickets.example.org/x.")] == ["model", "url"]
    bad = mem / "wiki/wiki.toml"
    bad.write_text(bad.read_text() + '\n[[memory.patterns]]\nname = "broken"\nregex = "("\n')
    w._cfg["root"] = None
    with pytest.raises(SystemExit):
        Patterns(state.cfg())


# ---- sources

def test_sources_units_and_documents_are_read_only(mem):
    srcs = {s.agent: s for s in scan.all_sources()}
    claude = srcs["claude"].units()
    assert {u.text for u in claude} >= {"Use the dashboard at 192.0.2.5:8094 for status.", "Prefer short answers."}
    assert all(u.path.name != "MEMORY.md" for u in claude)             # the index is skipped
    assert "name: a" not in "".join(u.text for u in claude)             # frontmatter too
    hermes = srcs["hermes"].units()
    assert len(hermes) == 3 and hermes[1].where == "hermes MEMORY.md"
    assert len(srcs["hermes"].documents()) == 3 and srcs["claude"].documents()[0].text.startswith("Use the dashboard")
    assert not hasattr(srcs["hermes"], "replace")


# ---- scan

def test_scan_reports_and_never_writes(mem):
    before = {p: p.read_text() for p in mem.rglob("*.md") if "wiki" not in p.parts}
    hits = scan.scan()
    assert len(hits) == 3 and any(h["where"] == "hermes MEMORY.md" for h in hits)
    assert any("memory drift: hermes MEMORY.md" in x for x in scan.lint_lines())
    assert memory.main(["nightly"]) == 0
    assert {p: p.read_text() for p in before} == before                 # nothing rewritten, ever


def test_a_pointer_does_not_hide_a_value_on_the_same_line(mem):
    (mem / "notes/n.md").write_text("Data is in /srv/demo/data (see wiki topics/demo).\nKeep it short (see wiki topics/demo).\n")
    where = [h["line"] for h in scan.scan() if h["where"] == "other n.md"]
    assert where == ["Data is in /srv/demo/data (see wiki topics/demo)."]


# ---- audit

class FakeLLM:
    calls = []

    def __init__(self, c):
        pass

    def chat(self, system, user, kind="edit"):
        FakeLLM.calls.append(user)
        return '{"verdict": "contradicts", "reason": "the page says otherwise"}'


def llm_on(mem, monkeypatch):
    toml = mem / "wiki/wiki.toml"
    toml.write_text(toml.read_text() + '\n[memory.llm]\nbase_url = "http://127.0.0.1:1/v1"\nmodel = "m"\n')
    w._cfg["root"] = None
    import just_wiki.pipeline as pl
    monkeypatch.setattr(pl, "LLM", FakeLLM)
    FakeLLM.calls = []


def test_audit_asks_again_only_when_the_entry_or_its_wiki_text_changes(mem, monkeypatch):
    llm_on(mem, monkeypatch)
    (mem / "notes/n.md").write_text("The example service web view listens somewhere and the unit starts it with files.\n")
    first = audit.run(out=lambda x: None)
    n = len(FakeLLM.calls)
    assert n >= 1 and any(f["verdict"] == "contradicts" and len(f["id"]) == 8 for f in first)
    state.reset()
    again = audit.run(out=lambda x: None)                                 # nothing changed: nothing asked
    assert len(FakeLLM.calls) == n and [f["id"] for f in again] == [f["id"] for f in first]
    page = mem / "wiki/topics/demo.md"
    page.write_text(page.read_text() + "\n## Unrelated\n\nNothing else to add.\n")   # an edit elsewhere on the page
    state.reset()
    audit.run(out=lambda x: None)
    assert len(FakeLLM.calls) == n
    page.write_text(page.read_text().replace("listens on 192.0.2.5:8094", "listens on 192.0.2.9:8094"))   # the matched text
    state.reset()
    audit.run(out=lambda x: None)
    assert len(FakeLLM.calls) > n
    m = len(FakeLLM.calls)
    (mem / "notes/n.md").write_text("The example service web view listens elsewhere and the unit starts it with files.\n")
    audit.run(out=lambda x: None)
    assert len(FakeLLM.calls) == m + 1                                   # the changed entry is judged again


def test_a_verdict_without_a_basis_is_asked_again(mem, monkeypatch):
    llm_on(mem, monkeypatch)
    (mem / "notes/n.md").write_text("The example service web view listens somewhere and the unit starts it with files.\n")
    audit.run(out=lambda x: None)
    n = len(FakeLLM.calls)
    v = json.loads(state.verdicts_file().read_text())
    for x in v.values():
        x.pop("basis", None)                                              # a verdict from before change-only checks
    state.verdicts_file().write_text(json.dumps(v))
    audit.run(out=lambda x: None)
    assert len(FakeLLM.calls) > n


def test_the_model_sees_the_matching_section_and_disagreements(mem, monkeypatch):
    llm_on(mem, monkeypatch)
    page = mem / "wiki/topics/demo.md"
    page.write_text(page.read_text() + "\n## Disagreements & open questions\n\n- The port may move in 2027.\n"
                    "\n## Unrelated\n\nNothing else to add.\n")
    (mem / "notes/n.md").write_text("The example service web view listens somewhere and the unit starts it with files.\n")
    found = audit.run(out=lambda x: None)
    asked = next(c for c in FakeLLM.calls if "listens somewhere" in c)
    assert "192.0.2.5:8094" in asked and "The port may move" in asked and "Nothing else to add" not in asked
    f = next(f for f in found if f["where"] == "other n.md")
    assert "The port may move" in f["context"]


def test_ignore_silences_a_finding(mem, monkeypatch, capsys):
    llm_on(mem, monkeypatch)
    (mem / "notes/n.md").write_text("The example service web view listens somewhere and the unit starts it with files.\n")
    fid = next(f["id"] for f in audit.run(out=lambda x: None) if f["where"] == "other n.md")
    assert memory.main(["ignore", fid, "on purpose"]) == 0
    assert all(f["id"] != fid for f in audit.run(out=lambda x: None))
    assert memory.main(["ignore", "nope"]) == 1 and memory.main(["ignore"]) == 2


def test_web_shows_findings_on_open_and_memory_and_ignores_them(mem, monkeypatch):
    from test_edit import Client
    llm_on(mem, monkeypatch)
    (mem / "notes/n.md").write_text("The example service web view listens somewhere and the unit starts it with files.\n")
    fid = next(f["id"] for f in audit.run(out=lambda x: None) if f["where"] == "other n.md")
    assert f"id='mem-{fid}'" in web.open_view(web.load(), {}, "tok") and web.open_counts()[0] >= 1   # waits for the owner
    assert "It is right: ignore" in web.memory_view("tok")
    c = Client(mem / "wiki")
    try:
        tok = web.form_token("pw")
        r = c.req("/_memory/ignore", {"t": tok, "id": fid, "why": "it is right", "back": "/_open"})
        assert r[0] == 303 and r[2]["Location"].startswith("/_open?m=ignored")
        assert fid in state.read_json(state.ignore_file(), {}) and "it is right" in state.read_json(state.ignore_file(), {})[fid]["why"]
        assert f"id='mem-{fid}'" not in web.open_view(web.load(), {}, "tok")
        html = c.req("/_memory")[1]
        assert "Ignored <span class='count'>1" in html and "report again" in html
        assert c.req("/_memory/unignore", {"t": tok, "id": fid})[0] == 303
        assert any(f["id"] == fid for f in state.read_json(state.audit_file(), {})["findings"])     # back at once, no new model call
        assert c.req("/_memory/ignore", {"t": "bad", "id": fid})[0] == 403
        assert "Not saved" in urllib_unquote(c.req("/_memory/ignore", {"t": tok, "id": "nope"})[2]["Location"])
    finally:
        c.close()


def urllib_unquote(s):
    from urllib.parse import unquote
    return unquote(s)


def test_no_llm_means_the_audit_asks_nothing(mem):
    assert audit.run(out=lambda x: None) == []


# ---- surfaces: lint, report, web tab, CLI, units, connect, nightly

def test_lint_report_and_the_memory_tab(mem):
    errors, warnings = lint.check(False)
    assert any("memory drift" in x for x in warnings)
    p = report.build()
    heads = [s["heading"] for s in p["sections"]]
    assert heads[0] == "Overview" and any(h.startswith("Memories (") for h in heads) and heads[-1] == "Patterns the scan looks for"
    assert "holds a setup fact" in json.dumps(p) and "not checked yet" in json.dumps(p)          # no LLM: nothing judged
    assert "memory" in "".join(t for _, t in web.all_tabs()).lower()
    html = web.memory_view("tok")                              # what the /_memory route serves
    assert "<h1>Agent memory</h1>" in html and "Needs a look <span class='count'>3" in html and "setup fact" in html
    assert html.count("<h1>") == 1 and "Starts with" in html
    assert "memory drift: 3 file(s)" in report.line()


def test_cli_commands_removed_ones_and_off_by_default(mem, capsys):
    toml = mem / "wiki/wiki.toml"
    toml.write_text(toml.read_text().replace("enabled = true\npresets", 'enabled = true\nmode = "fix"\npresets'))
    w._cfg["root"] = None
    assert memory.main(["status"]) == 0
    out = capsys.readouterr().out
    assert "report only" in out and "still sets mode" in out
    assert memory.main(["scan"]) == 1 and "3 unit(s)" in capsys.readouterr().out
    assert memory.main(["report"]) == 0 and "Agent memory" in capsys.readouterr().out
    assert memory.main(["fix", "--apply"]) == 2 and memory.main(["run"]) == 0   # removed; `run` stays harmless for old timers
    assert memory.main(["bogus"]) == 2
    toml.write_text(toml.read_text().replace("enabled = true\nmode", "enabled = false\nmode"))
    w._cfg["root"] = None
    assert memory.main(["nightly"]) == 0
    assert all("memory" not in x for x in lint.check(False)[1])
    assert not any(t[0] == "/_memory" for t in web.all_tabs())


def test_units_have_no_memory_sweep_and_connect_adds_a_source(mem, capsys, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["just-wiki"])
    setup.units()
    out = capsys.readouterr().out
    assert "memory.timer" not in out and "memory.path" not in out and "memory run" not in out
    toml = mem / "wiki/wiki.toml"
    toml.write_text(toml.read_text().split("[memory]")[0])
    w._cfg["root"] = None
    setup.add_memory_source("hermes", "hermes", "/x/memories")
    setup.add_memory_source("hermes", "hermes", "/x/memories")           # twice: no duplicate
    text = toml.read_text()
    assert text.count("[memory]") == 1 and text.count("[[memory.sources]]") == 1 and 'mode = "report"' not in text
    w._cfg["root"] = None
    assert state.enabled() and sources.load(state.cfg())[0].kind == "hermes"


def test_the_whole_thing_runs_from_the_installed_command(mem):
    r = subprocess.run([sys.executable, "-m", "just_wiki.cli", "--root", str(mem / "wiki"), "memory", "scan"],
                       capture_output=True, text=True)
    assert r.returncode == 1 and "unit(s) hold a setup fact" in r.stdout


def test_the_nightly_run_includes_memory_unless_switched_off(mem, monkeypatch):
    from just_wiki import steward
    calls = []
    monkeypatch.setattr(memory, "nightly", lambda out=print: calls.append(1) or 0)
    monkeypatch.setattr(steward, "waiting", lambda: {})
    monkeypatch.setattr(steward, "run_agent", lambda *a, **k: 0)
    steward.nightly(out=lambda x: None)
    assert calls == [1]
    toml = mem / "wiki/wiki.toml"
    toml.write_text(toml.read_text().replace("enabled = true\npresets", "enabled = true\nnightly = false\npresets"))
    w._cfg["root"] = None
    steward.nightly(out=lambda x: None)
    assert calls == [1]                                      # nightly = false: the host schedules `memory nightly` itself
def test_connect_memory_adds_the_source_even_though_the_template_mentions_the_path(tmp_path, monkeypatch, capsys):
    """The wiki.toml template has the Claude Code path in a commented example: that is not a configured source."""
    monkeypatch.setenv("HOME", str(tmp_path))
    setup.init(tmp_path / "wiki")
    assert "# path = \"~/.claude/projects/*/memory\"" in (tmp_path / "wiki/wiki.toml").read_text()
    setup.add_memory_source("claude", "claude-code", "~/.claude/projects/*/memory")
    setup.add_memory_source("claude", "claude-code", "~/.claude/projects/*/memory")       # twice: still one
    import tomllib
    cfg = tomllib.loads((tmp_path / "wiki/wiki.toml").read_text())
    assert [s["path"] for s in cfg["memory"]["sources"]] == ["~/.claude/projects/*/memory"] and cfg["memory"]["enabled"] is True


# ---- fix ([memory] fix = true: the steward run settles findings)

class Answers:
    """A fake LLM that replies in order."""
    replies, calls = [], []

    def __init__(self, c):
        pass

    def chat(self, system, user, kind="edit"):
        Answers.calls.append(user)
        return Answers.replies.pop(0)


def fix_on(mem, monkeypatch, replies, finding_text, where, verdict="contradicts"):
    toml = mem / "wiki/wiki.toml"
    toml.write_text(toml.read_text().replace("enabled = true\npresets", "enabled = true\nfix = true\npresets")
                    + '\n[memory.llm]\nbase_url = "http://127.0.0.1:1/v1"\nmodel = "m"\n')
    w._cfg["root"] = None
    state.reset()
    import just_wiki.pipeline as pl
    monkeypatch.setattr(pl, "LLM", Answers)
    Answers.replies, Answers.calls = list(replies), []
    fid = audit.entry_id(finding_text)
    state.write_json(state.audit_file(), {"at": "x", "asked": 1, "findings": [
        {"id": fid, "where": where, "verdict": verdict, "reason": "the page says otherwise", "pages": ["topics/demo"],
         "entry": finding_text[:200]}]})
    return fid


HERMES_ENTRY = "The web view is on 192.0.2.5:8094 (restart demo-web.timer)."


def test_fix_rewrites_one_hermes_entry_backs_up_logs_and_can_restore(mem, monkeypatch):
    from just_wiki.memory import fix
    fid = fix_on(mem, monkeypatch, ['{"action": "fix", "entry": "The web view: see wiki topics/demo; restart it as that page says.", "why": "value to pointer"}'],
                 HERMES_ENTRY, "hermes MEMORY.md #2")
    f = mem / "hermes/memories/MEMORY.md"
    old = f.read_text()
    assert fix.run(out=lambda *_: None) == 0
    assert f.read_text() == "Keep replies short.\n§\nThe web view: see wiki topics/demo; restart it as that page says.\n§\nNo emojis."
    assert "192.0.2.5" in Answers.calls[0] and "topics/demo" in Answers.calls[0]
    assert state.read_json(state.audit_file(), {})["findings"] == []
    assert "memory | fix hermes MEMORY.md #2: value to pointer" in w.LOG.read_text()
    assert "fixed by the steward: 1 fix" in report.line()
    assert memory.main(["restore", fid]) == 0 and f.read_text() == old


def test_a_rewrite_that_keeps_a_value_or_drops_the_instruction_is_refused(mem, monkeypatch):
    from just_wiki.memory import fix
    fix_on(mem, monkeypatch, ['{"action": "fix", "entry": "The web view is on 192.0.2.5:8094, see wiki topics/demo.", "why": "x"}',
                              '{"action": "fix", "entry": "See wiki topics/demo.", "why": "x"}'],
           HERMES_ENTRY, "hermes MEMORY.md #2")
    f = mem / "hermes/memories/MEMORY.md"
    old = f.read_text()
    lines = []
    assert fix.run(out=lines.append) == 1                                  # left for a person
    assert f.read_text() == old and len(Answers.calls) == 2
    assert "still holds setup values (192.0.2.5:8094)" in Answers.calls[1]
    assert any("lost the entry's instruction" in x and "restart" in x for x in lines)
    assert len(state.read_json(state.audit_file(), {})["findings"]) == 1


def test_wiki_wrong_sends_a_correction_note_and_ignore_clears_the_finding(mem, monkeypatch):
    from just_wiki.memory import fix
    fix_on(mem, monkeypatch, ['{"action": "wiki_wrong", "note": "The web view moved to 192.0.2.6:8094 on 2026-11-30."}'],
           HERMES_ENTRY, "hermes MEMORY.md #2")
    assert fix.run(out=lambda *_: None) == 0
    notes = list((mem / "wiki/inbox/steward").glob("*.md"))
    assert len(notes) == 1 and "192.0.2.6" in notes[0].read_text() and "kind: correction" in notes[0].read_text()
    assert audit.entry_id(HERMES_ENTRY) in state.read_json(state.ignore_file(), {})


def test_delete_only_for_a_stale_entry_and_it_removes_the_index_line(mem, monkeypatch):
    from just_wiki.memory import fix
    d = mem / ".claude/projects/-srv-app/memory"
    (d / "MEMORY.md").write_text("- [index](a.md)\n- [b](b.md)\n")
    fix_on(mem, monkeypatch, ['{"action": "delete", "why": "a past status"}'], "Prefer short answers.", "claude -srv-app/b.md",
           verdict="stale")
    assert fix.run(out=lambda *_: None) == 0
    assert not (d / "b.md").exists() and "(b.md)" not in (d / "MEMORY.md").read_text()


def test_fix_is_off_by_default_and_the_steward_run_calls_it(mem, monkeypatch):
    from just_wiki import steward
    from just_wiki.memory import fix
    state.write_json(state.audit_file(), {"findings": [{"id": "x", "where": "w", "verdict": "stale", "reason": "", "pages": []}]})
    assert fix.run(out=lambda *_: None) == 0 and steward.memory_findings() == 0
    assert memory.main(["fix"]) == 2
    fix_on(mem, monkeypatch, ['{"action": "ignore", "why": "fine"}'], HERMES_ENTRY, "hermes MEMORY.md #2")
    assert steward.memory_findings() == 1
    monkeypatch.setattr(steward, "run_agent", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no agent run")))
    lines = []
    assert steward.steward_once(out=lines.append) == 0                    # only memory waits: no agent is started
    assert any("1 memory finding(s)" in x for x in lines) and steward.memory_findings() == 0


def test_the_memory_tab_and_open_tab_show_the_stewards_fixes(mem, monkeypatch):
    from just_wiki.memory import fix
    fid = fix_on(mem, monkeypatch, ['{"action": "fix", "entry": "The web view: see wiki topics/demo; restart it as that page says.", "why": "value to pointer"}'],
                 HERMES_ENTRY, "hermes MEMORY.md #2")
    page = web.memory_view("t")
    assert "The steward settles it" in page and "settled by the steward" in page
    assert web.open_counts()[0] == 0 and web.open_counts()[1] >= 1           # the finding waits for the steward
    fix.run(out=lambda *_: None)
    page = web.memory_view("t")
    assert "Settled by the steward (1, last 30 days)" in page and fid in page and "rewritten" in page
    assert "memory restore" in page and "action='/_memory/restore'" in page
    assert memory.main(["restore", fid]) == 0
    page = web.memory_view("t")
    assert "restored 20" in page and "action='/_memory/restore'" not in page


def test_check_now_asks_only_what_changed_or_everything_with_all(mem, monkeypatch):
    llm_on(mem, monkeypatch)
    (mem / "notes/n.md").write_text("The example service web view listens somewhere and the unit starts it with files.\n")
    page = web.memory_view("t")
    assert "Check now" in page and "waiting for a check" in page and "changed: checked next" in page
    assert memory.main(["check"]) == 0
    n = len(FakeLLM.calls)
    st = memory.check_state()
    assert n >= 1 and st["running"] is False and st["ended"] and any("asked" in x for x in st["said"])
    assert memory.main(["check"]) == 0 and len(FakeLLM.calls) == n          # nothing changed: nothing asked
    page = web.memory_view("t")
    assert "changed: checked next" not in page and "Last manual check" in page and "topics/demo" in page
    assert memory.main(["check", "--all"]) == 0 and len(FakeLLM.calls) > n   # every memory again


def test_check_now_route_starts_a_check(mem, monkeypatch):
    from test_edit import Client
    started = []
    monkeypatch.setattr(web, "start_memory_check", lambda every: started.append(every) or "Check started.")
    c = Client(mem / "wiki")
    try:
        tok = web.form_token("pw")
        r = c.req("/_memory/check", {"t": tok, "all": "1"})
        assert r[0] == 303 and "Check%20started" in r[2]["Location"] and started == [True]
        assert c.req("/_memory/check", {"t": "bad"})[0] == 403
    finally:
        c.close()


def test_every_check_and_fix_is_logged_for_analysis(mem, monkeypatch):
    llm_on(mem, monkeypatch)
    n = mem / "notes/n.md"
    n.write_text("The example service web view listens somewhere and the unit starts it with files.\n")
    assert memory.main(["check"]) == 0
    first = state.read_checks()[-1]
    assert first["trigger"] == "manual" and first["asked"] >= 1 and first["ids"]
    ask = next(a for a in first["asks"] if a["where"] == "other n.md")
    assert ask["why"] == "new or edited entry" and ask["pages"] == ["topics/demo"] and ask["verdict"] == "contradicts"
    audit.run(out=lambda x: None)                                         # nightly, nothing changed
    quiet = state.read_checks()[-1]
    assert quiet["trigger"] == "nightly" and quiet["asked"] == 0 and quiet["added"] == [] == quiet["removed"]
    n.write_text("The example service web view listens elsewhere and the unit starts it with files.\n")
    audit.run(out=lambda x: None)
    edited = state.read_checks()[-1]
    assert len(edited["added"]) == 1 == len(edited["removed"]) and edited["removed"][0]["where"] == "other n.md"
    page = web.memory_view("t")
    assert "History (last 30 days)" in page and "Check now" in page and "memories asked" in page


def test_a_wiki_correction_is_logged_and_linked(mem, monkeypatch):
    from just_wiki.memory import fix
    fix_on(mem, monkeypatch, ['{"action": "wiki_wrong", "note": "The page is out of date: the port moved.", "why": "memory is right"}'],
           HERMES_ENTRY, "hermes MEMORY.md #2")
    assert fix.run(out=lambda *_: None) == 0
    entry = state.read_json(fix.fixes_file(), [])[-1]
    assert entry["action"] == "wiki_wrong" and entry["note"].startswith("inbox/steward/")
    assert (mem / "wiki" / (entry["note"] + ".md")).exists()
    line = state.read_checks()[-1]
    assert line["trigger"] == "fix" and line["fixed"] == {"wiki_wrong": 1} and line["left"] == 0
    page = web.memory_view("t")
    assert entry["note"] in page and "href='/topics/demo'" in page and "steward fix" in page

# JustWiki

A shared wiki for AI agents and the people they work with, kept true by a steward. (The command, package and
repository are called `just-wiki`.)

Agents forget, contradict each other and keep private copies of facts that drift. JustWiki gives them one place to
read from and one safe way to write to it:

- **Agents read** over MCP (`get_status`, `search`, `read_page`, `get_index`, …) or the plain Markdown files.
- **Agents write only notes** (`submit_note` → `inbox/<agent>/`). A note needs a title, a body and real sources;
  anything that looks like a secret is rejected.
- **One steward** merges notes into pages, re-checks stale pages and keeps a log. Many agents can write at once without
  conflicts, and every page change goes through the same reviewed step. The steward is Claude Code by default, or any
  OpenAI-compatible model (local or hosted) in pipeline mode.
- **Facts stay grounded.** Every verified page names its sources and lint checks them. Values that change with the
  machine (timers, containers, ports) sit in generated blocks that a command you configure fills, so they can't
  go stale ([how](#generated-blocks-facts-that-cant-drift)).
- **A brief** of the most-asked facts is generated and copied into every agent's context (`CLAUDE.md`, `HERMES.md`, …).
- **A web UI** to browse, edit and create pages, see what changed and how the wiki is used, answer open questions and run the
  steward, plus tabs of your own.
- **Optionally, agents' private memories are kept pointing at the wiki** instead of holding copies of its facts.

```
 agents ──MCP/files──▶  wiki (Markdown pages, brief)  ◀── people (web UI, Obsidian, editor)
   │                        ▲
   └─ submit_note ─▶ inbox ─┴── steward merges (Claude Code, or any OpenAI-compatible LLM)
```

It follows [Karpathy's LLM-wiki pattern](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f), changed
for several writers. The engine is a Python package; your content lives in its own folder and git repository.

**How it compares to Hindsight.** With the same local Qwen3.8-27B and a Hermes agent doing the asking, JustWiki matches
Hindsight's accuracy (65.7% against 60.5% on BEAM, 90.6% against 92.5% on my own chat logs; both gaps are inside the ±9-point
noise) while using 36–44% fewer tokens and under half the time per question. Asked in one step, without an agent, Hindsight is a
few points ahead (67.5% against 63.0%). Method, caveats and the reasons are in
[the article](https://siimtolk.github.io/articles/wiki-vs-hindsight/).

## Quick start

Needs Python 3.11+, git and [uv](https://docs.astral.sh/uv/) (or pipx). Developed on Linux; macOS is untested and Windows is not
supported (file locks use `fcntl`). systemd is optional.

```bash
uv tool install git+https://github.com/siimtolk/just-wiki     # or: pipx install git+https://github.com/siimtolk/just-wiki
just-wiki init ~/wiki && cd ~/wiki
just-wiki serve &                 # MCP server on http://127.0.0.1:8093/mcp
just-wiki web &                   # web UI on http://127.0.0.1:8094 (user wiki, password in .web_password)
just-wiki connect claude-code     # MCP for every Claude Code session + the brief in ~/.claude/CLAUDE.md
```

`init` makes the wiki its own git repository (separate from just-wiki) with a first commit, because the steward commits every
change; it creates nothing on GitHub. To back it up or share it, add a remote (a private one: it holds your setup facts):
`git remote add origin <url> && git push -u origin main`. The nightly run then pushes there. Ports and the web login are in
`wiki.toml` (`[mcp]`, `[web]`); change the ports if something else uses them. The web UI is plain HTTP with basic auth and anyone
who can log in can edit pages: keep it on a trusted network or behind a proxy.

Then let an agent use it: ask it to `search` for something, and to `submit_note` a fact with a source. Run
`just-wiki steward` to merge the note, or `just-wiki units --install` for systemd user units (MCP, web, the brief every minute, a nightly run).

## Connect an agent

| Agent | How |
|---|---|
| Claude Code | `just-wiki connect claude-code`: adds the MCP server at user scope and a brief import to `~/.claude/CLAUDE.md` |
| Hermes | `just-wiki connect hermes --dir=~/.hermes` prints the `mcp_servers` entry and networking notes, sets up the brief for `<dir>/HERMES.md` (written by `just-wiki brief`) and puts the rule for writing notes into `<dir>/SOUL.md` (a managed block; an existing persona is kept) or, if there is no SOUL.md, on top of `HERMES.md` |
| Codex | `just-wiki connect codex` prints the config for `~/.codex/config.toml` and `AGENTS.md` |
| Anything else | `just-wiki connect generic` prints the MCP URL (streamable HTTP, path `/mcp`) and the prompt line |

`connect claude-code` also adds `mcp__wiki` to `permissions.allow` in `~/.claude/settings.json` (skip it with `--no-allow`).
Without it Claude Code asks before every MCP call, and its auto mode refuses the note-writing one ("External System
Writes"), so notes silently do not get written.

Claude Code defers MCP tools behind its tool search, which costs a whole model call before the first wiki search.
`[mcp] always_load` (default `["search", "read_page"]`) sends those tools with every request instead, a few hundred
tokens each. The `CLAUDE.md` block also tells Claude to answer from the brief first and probe the system only for what
the wiki doesn't answer; without that line it re-checked everything and used about twice the tokens.

On the host, or in Docker with host networking, the MCP URL works as printed and needs no token. From a container on a
bridge network, set `[mcp] host = "0.0.0.0"` and send the bearer token from `.mcp_token`; never paste it into a note.
It is developed and tested with Hermes, Claude Code and Open WebUI; the Codex output is generated but less exercised.

Agents write notes only when their instructions say so. The MCP server sends its own instructions on connect, and
`connect` also installs the rule where the agent always reads it (`CLAUDE.md` for Claude Code, `SOUL.md` or `HERMES.md`
for Hermes, printed for the others): write a note with `submit_note` in the same turn, before replying, when a page was
wrong or missing something, someone states a decision, a fix worked, or a job ends with a result; none for chat or
opinions, never a secret.

Agents follow the rule most of the time, not always: in our runs a Hermes agent on a local Qwen wrote a note in every case that
called for one, and Claude Code in about two thirds of the cases where a decision was only mentioned in passing. The steward and
your own review are the safety net; `just-wiki gaps` and the Stats tab show what agents look for and what the wiki lacks.

An agent can be tested with three questions: does `search` return pages, is a `submit_note` without sources rejected, and
does it answer a setup question from the brief without a tool call.

## The steward

The steward merges the inbox into pages, answers open questions in `status.md`, re-checks stale pages and writes the log.

- **Agent mode (default):** runs `claude -p /wiki-steward`. The command is `[steward] command` in `wiki.toml`, so any agent
  that can follow `STEWARD.md` works.
- **Pipeline mode, no Claude needed:** small LLM calls merge notes. Any OpenAI-compatible endpoint works (llama.cpp, vLLM,
  Ollama, a hosted API):

  ```toml
  [steward]
  mode = "pipeline"       # notes are merged with small LLM calls
  rest = "skip"           # questions and stale pages need an agent; "skip" leaves them alone

  [steward.llm]
  base_url = "http://127.0.0.1:8080/v1"
  model = "my-model"
  api_key_file = "~/.config/my-llm/key.txt"   # a file holding the key, never the key itself
  reasoning_effort = "low"
  ```

The steward also reviews **search gaps**: queries agents typed that found nothing (`just-wiki gaps`). For each it searches
again with other words and then adds the term to a page that already answers it, writes the answer from a real source, raises
a question for a person, or ignores noise; it records the outcome (`just-wiki gaps resolve`) so nothing is asked twice, and a
gap that keeps coming back opens again. It never invents an answer: no source means a question, not a page. The Stats tab
shows each gap with its status. Scope it with `just-wiki steward --only=gaps`.

Without a steward command `just-wiki steward` says so and notes wait in `inbox/`; nothing is lost.
`just-wiki nightly` is the whole night: refresh generated blocks, brief, lint, the memory step (if on), the steward when
something waits, then push and a report.

## Generated blocks: facts that can't drift

Some facts change and the machine already knows them: which timers exist, which containers run, which ports listen.
Typed into a page they are right on the day and wrong a month later. So the page holds a marker and a command fills it:

```markdown
<!-- live:containers -->
(replaced on every run)
<!-- /live:containers -->
```

```toml
[live.blocks]
containers = ["docker", "ps", "--format", "- {{.Names}}"]   # any command that prints Markdown, without times
```

`just-wiki live` (part of `just-wiki nightly`) runs each command on the machine and writes its output between the
markers, under a "generated, do not edit" header. Nothing typed inside survives the next run, and a block only changes when
the output does (so commands print no timestamps).

- **Failures show.** A missing command, a non-zero exit or a timeout (`[live] timeout`, 120 s) turns the block into
  "Not generated: …" instead of keeping old data. Output that looks like a secret is replaced by a note.
- **`just-wiki live --check`** exits 1 if a block is out of date and writes nothing, for CI or a lint step.
- **Read-only.** The commands only print; just-wiki changes nothing on the host. What is not in a block (a sentence saying
  "the web UI is on port 8094") is prose and can still drift: put such values in a block and point to it.

## The brief: what every session starts with

Agents follow what is already in their context far more reliably than what they must look up, so `just-wiki brief`
writes the most-used facts and the rules for writing notes into one short text and copies it to where each agent loads its
standing instructions (`[[brief.targets]]`: `HERMES.md`, `AGENTS.md`, a block in another file). `brief.md` in the wiki root
is always written, and lint fails when it is edited by hand. `just-wiki units` runs it every minute; it rewrites the
targets only when something changed.

A rule lives once, on its page, between `<!-- brief -->` and `<!-- /brief -->`; the brief collects these passages and
names the page each came from. Other sections come from commands (facts read from the live host) or whole folders.

**The cap.** Everything in the brief is sent with every model call, so it has a budget:

```toml
[brief]
max_tokens = 2500          # estimated as characters / chars_per_token (without it: max_chars)
chars_per_token = 2.65     # measure once on your model; the default 3.5 is a rough guess
pinned = ["How to"]        # sections never cut
usage_command = ["python3", "tools/brief_usage.py"]   # optional: sessions in which agents named each fact
usage_days = 28
lookups = true             # also count wiki searches and reads (false when tests search the wiki)
```

Over the cap the brief is curated, not failed: every top-level list item outside the pinned sections is a fact, scored
by how often agents used it in the last `usage_days`, and the least-used go first. The section then says how many more
the wiki has. What was kept and dropped, with the scores, is in `logs/brief.json`, `just-wiki brief --stats` and the
**Brief** tab, where you can also rebuild it and change the cap.

## The web UI

`just-wiki web` has these tabs:

- **Pages:** browse and **edit**. Every page has Edit and Remove; "＋ New page" creates one in a folder. A web edit is a
  direct write plus one git commit of just that page and `index.md`, so it shows on the Changes tab and can be reverted. A
  hash of the page as you opened it stops you from overwriting a change made meanwhile (the steward's nightly merge, another
  person); invalid edits (a verified page without sources, anything that looks like a secret) are refused with the reason.
- **Changes:** the git history with diffs. **Schedule:** timers and their last result. **Open:** questions for you, answered in
  the browser. **Steward:** run it and see progress.
- **Stats:** who contributes how much and to which pages, how much each agent uses the wiki, what is searched for (and what
  is not found, with what the steward did about it), the most read pages and sections, and what is worth a look (gaps, heavily read drafts). Choose 7 days, 30
  days, 90 days or all time. Contributions come from the note files, usage from the MCP log; name clients in `[usage] names`
  by user agent (`python-httpx2 = "hermes"`) because local clients share one address. `just-wiki stats` prints the same.
- **Schema:** the page folders and their types from `wiki.toml` `[pages]`: add a folder, change what belongs in it, remove an
  empty one. Every change is a commit; running servers pick it up without a restart.
- **Brief:** size against the cap, when it last ran and changed, every fact with its use score (kept or left out);
  rebuild now and set the token cap.
- **Memory** when that feature is on: what waits for a check, each memory with what it was checked against, the
  findings and what the steward changed (each with an undo button), **Check now**, and a History of the last 30 days.
- Your own tabs:

```toml
[[web.panels]]
name = "Reports"
command = ["python3", "{root}/tools/my_report.py", "--json"]
```

The command prints JSON that the UI draws as stat tiles, bars, tables and cards (format at the top of
`src/just_wiki/web/__init__.py`). Everything is escaped; links are limited to site paths and http(s).

## Check agents' memory against the wiki (optional)

Agents keep private memory (Claude Code's auto-memory, Hermes' `MEMORY.md`, notes in a folder). A setup fact copied there
(an address, a path, a unit name) drifts away from the wiki and then beats it, because memory is loaded before the wiki is
read. `just-wiki memory` finds such copies by pattern and asks an LLM whether an entry contradicts the wiki or is stale.
By default it only reports. With `fix = true` the steward's run also settles what it finds (below). It is off unless
`[memory]` is in `wiki.toml`:

```bash
just-wiki connect claude-code --memory             # adds [memory] with a claude-code source
just-wiki connect hermes --dir=~/.hermes --memory  # and a hermes source (the memories/ folder)
just-wiki memory scan                              # what holds a setup fact now
just-wiki memory audit                             # memory vs. wiki (needs an LLM)
just-wiki memory check [--all]                     # audit now, then fix if fix = true (--all: every memory, not only changes)
just-wiki memory ignore 1a2b3c4d "on purpose"      # silence one audit finding until its entry changes
just-wiki memory restore 1a2b3c4d                  # undo a change the fix made (from its backup)
```

```toml
[memory]
enabled = true
presets = ["network", "paths"]  # network (addresses, ports), paths (path_prefixes), chat-ids, models (model_names)
path_prefixes = ["/srv/"]
fix = false                     # true: the steward run settles audit findings (default: report only)
[[memory.sources]]
agent = "hermes"
kind = "hermes"                 # claude-code | hermes | markdown-dir | file
path = "~/.hermes/memories"
[[memory.patterns]]             # your own
name = "systemd unit"
regex = '\b[\w@-]+\.(?:service|timer|path)\b'
```

- **Scan** (lint, no LLM): every memory line holding a preset or own pattern is a warning, also when it already points
  to the wiki: the copied value can still drift.
- **Audit** (nightly, `[memory.llm]` or `[steward.llm]`): each memory document is compared with the sections of up to
  three pages that match it in the search index, plus their Disagreements sections. Only changes are checked: a verdict
  is asked again when the entry changes or that wiki text changes, so a quiet night asks nothing and a changed fact is
  checked the next night. At most 40 entries are asked per check. Each finding has an id for `memory ignore`. Memory text
  leaves the machine only if you point the LLM there.
- **Fix** (`fix = true`, in the steward's run, same LLM): for each finding the LLM rewrites the entry, deletes a stale
  one, ignores a false alarm, or, when the memory is right and the wiki isn't, sends a correction note to the inbox. Code
  checks every rewrite: one that still holds a setup value, names no wiki page, loses most of the entry's words or grows
  much longer is refused and retried once, then left alone. Every file is backed up first (`logs/memory-backups`), and
  `memory restore ID` or the undo button puts it back. An earlier version that swapped values for pointers in place
  broke the sentences around them; these checks are why the fix is allowed now.
- **Logged.** Every check and every fix appends one line to `logs/memory-checks.jsonl` (what was asked, against which
  pages, the verdicts, what changed), so you can judge later whether the feature earns its place.
- **Visible.** The Memory tab shows the patterns, what holds a fact now, the audit's findings and each memory with its
  wiki links, and the History. `just-wiki memory report | line` print the same as text. The nightly run includes the audit when
  `[memory] nightly` is true (the default).

## Commands

| Command | What it does |
|---|---|
| `init <dir>` | a new wiki from the templates |
| `serve` / `web` | the MCP server / the web UI |
| `connect <agent> [--memory]` | connect `claude-code`, `codex`, `hermes` or `generic` |
| `note <agent> <kind> <title> --source S…` | write a note from a script (body on stdin) |
| `steward [--force] [--only=notes,questions,stale,unchecked]` | merge notes and check pages now |
| `nightly` | live blocks, brief, lint, memory step, steward when needed, push, report |
| `lint [--fix \| --stale]` | health check; `--fix` rebuilds `index.md` and flags stale pages |
| `live [--check \| --show X]` | refresh generated blocks |
| `brief [--show \| --check \| --stats]` | write the brief to its targets; `--stats`: size, cap and each fact's score |
| `memory <cmd>` | the optional memory feature: `scan`, `audit`, `check`, `fix`, `restore`, `ignore`, `report` (`just-wiki memory help`) |
| `stats [days] [--json]` | who contributes what and where, how the wiki is used (the Stats tab) |
| `questions`, `unchecked`, `usage`, `log` | open questions, unchecked pages, who used the wiki, append to the log |
| `units [--install]` | systemd user units for MCP, web, the brief (every minute) and the nightly run |

The wiki is found by `--root DIR`, `$JUST_WIKI_ROOT`, or the nearest `wiki.toml` above the current folder.

## Configuration

Everything per wiki is in `wiki.toml` (the commented template is what `init` writes):

| Section | Sets |
|---|---|
| `[wiki]`, `[pages]` | name, owner; the page folders, their types and what belongs in each |
| `[mcp]`, `[web]` | host, ports, login, instructions agents get, tools loaded up front; panels and web hooks |
| `[brief]`, `[live.blocks]` | what goes in the brief, its token cap and how facts are scored, where it is copied; commands that fill generated blocks |
| `[steward]`, `[nightly]` | how the steward is launched or which LLM it uses; push, remote, report command |
| `[lint]`, `[schedule]`, `[tickets]` | extra checks; the schedule shown in the UI; a GitHub repo whose issues are tickets |
| `[memory]` | the optional memory feature above |

Things that belong to your machine (what fills a generated block, extra lint checks, how the steward is launched, where the
nightly report goes) are commands you list there, so the engine itself stays generic.

## Layout of a wiki

```
wiki.toml  AGENTS.md  STEWARD.md  index.md  status.md  brief.md  log.md
raw/              immutable sources
inbox/<agent>/    notes waiting for the steward
<page folders>/   people, preferences, topics, decisions, howtos, results (set in [pages])
logs/             usage and run state, including logs/memory* (not in git)
memory-deny.txt   values the memory fact list never takes (optional)
```

`AGENTS.md` in a new wiki is the full schema: who writes what, the page and note formats, links and generated blocks.
Pages need `sources` to be `verified`; lint checks local paths in them.

## What changed

Each release is listed in [CHANGELOG.md](CHANGELOG.md). To see every change between two releases, compare their tags:
[v0.1...v0.2](https://github.com/siimtolk/just-wiki/compare/v0.1...v0.2), or locally `git log --oneline v0.1..v0.2`
and `git diff v0.1 v0.2`. The [releases page](https://github.com/siimtolk/just-wiki/releases) has the notes for each.

## Development

```bash
uv run --with pytest --with-editable . pytest -q     # tests run on throwaway wikis
uv run --with ruff ruff check src tests
scripts/privacy-scan.sh                              # no private addresses, home paths, chat ids or tokens in the repo
```

CI runs the same three.

## Articles

- [Less memory, more wiki](https://siimtolk.github.io/articles/model-wiki/): how the wiki works and why agents got up to 3× faster
  on 4× fewer tokens.
- [JustWiki matches Hindsight on Hermes. Twice the speed, 40% fewer tokens](https://siimtolk.github.io/articles/wiki-vs-hindsight/):
  the benchmark against Hindsight on BEAM and on real chat logs, what each is good at, and why agents cost so much.
- [Automated nightly LLM testing](https://siimtolk.github.io/articles/llm-testing-overnight/): the home setup that runs a benchmark
  agent while I sleep, one of the agents this wiki serves.

More at [siimtolk.github.io](https://siimtolk.github.io/).

## License

MIT

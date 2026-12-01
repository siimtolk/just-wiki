# Changelog

What changed in each release of JustWiki, newest first. Every change between two releases:
`git log --oneline v0.1..v0.2`, or on GitHub [compare v0.1...v0.2](https://github.com/siimtolk/just-wiki/compare/v0.1...v0.2).

## [v0.2] - 2026-12-02

### Added
- **Brief token cap and curation.** `[brief] max_tokens` with `chars_per_token`; over the cap the least-used facts
  are left out first, scored by agents' use over `usage_days` (`usage_command`) and wiki lookups (`lookups`).
  The section says how many more the wiki has. `just-wiki brief --stats` and `logs/brief.json` show every score.
- **Brief tab** in the web UI: size against the cap, when the brief last ran and changed, each fact kept or left out;
  rebuild now and set the cap.
- **Memory fix** (`[memory] fix = true`): the steward's run settles audit findings with the LLM: rewrite, delete,
  ignore, or a correction note when the wiki is wrong. Code checks every rewrite, files are backed up first, and
  `just-wiki memory restore ID` undoes a change.
- `just-wiki memory check [--all]`: the audit now, then the fix. **Check now** on the Memory tab runs it.
- Every memory check and fix is logged to `logs/memory-checks.jsonl`; the Memory tab has a History of the last
  30 days, shows what waits for a check, what each memory was checked against, and an undo button per change.
- `[mcp] always_load` (default `search`, `read_page`): Claude Code gets these tools up front instead of spending a
  tool-search call before the first wiki search.
- `just-wiki units` adds a timer that rebuilds the brief every minute.

### Changed
- **Memory audit checks only what changed:** a new or edited entry, or a change in the wiki text it was last checked
  against. Pages are matched through the search index (the sections of up to three pages). `recheck_days` is gone.
- The Claude Code connect line says to answer from the brief first and probe only for what the wiki doesn't answer.
- The steward re-checks the draft pages agents rely on most.
- Stats count waiting notes only when they are older than the last steward run.

## [v0.1] - 2026-11-06

### Added
- First release: MCP server, web UI, inbox notes and steward (agent or pipeline mode), lint, live blocks, brief,
  nightly run, questions, search gaps, usage and stats, agent memory scan and audit, systemd units.

"""Shared state of the memory feature: settings, files under logs/, the wiki's pages."""
import json

from .. import store as w
from .patterns import Patterns

_pages = {}
REMOVED = ("mode", "max_fixes", "backup_dir", "backup_days", "interval_min", "facts", "fact_folders", "fact_kinds",
           "deny_file", "fact_exclude", "rules_files", "fallback_command",
           "recheck_days")


def cfg():
    return w.cfg()["memory"]


def enabled():
    return bool(cfg().get("enabled"))


def removed_keys():
    """Settings of the old rewriting memory feature still in wiki.toml (they do nothing now)."""
    return [k for k in REMOVED if k in cfg()]     # the defaults no longer hold them, so any is the user's


def logs():
    d = w.ROOT / "logs"
    d.mkdir(exist_ok=True)
    return d


def audit_file():
    return logs() / "memory-audit.json"


def verdicts_file():
    return logs() / "memory-audit-verdicts.json"


def ignore_file():
    return logs() / "memory-audit-ignore.json"


def read_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default
    except (OSError, ValueError):
        return default


def write_json(path, data):
    path.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")


def reset():
    _pages.clear()


def page_texts():
    """{page id: text} of every page (read once per run)."""
    if not _pages:
        _pages.update({w.page_id(p): p.read_text(encoding="utf-8") for p in w.pages()})
    return _pages


def patterns():
    return Patterns(cfg())

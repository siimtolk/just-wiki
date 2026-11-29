"""What counts as a setup fact in an agent's memory.

Two layers, all matched as whole values (so "http://192.0.2.5:8094/x" is one value):

  presets      conservative built-ins, switched on by name in [memory] presets:
                 network   IPv4 addresses (with :port and /path), "port 8093", "localhost:8080"
                 paths     host paths under the folders in [memory] path_prefixes (e.g. ["/srv/", "/Data/"])
                 chat-ids  messenger group ids (a long digit string with the WhatsApp-style group suffix)
                 models    the names in [memory] model_names, with a version tail (qwen3.8-27b)
  patterns     your own: [[memory.patterns]] name, regex, kind (default "other")

A pointer to the wiki ("(see wiki <page>)") does not excuse a value next to it: the value is still a copy that can drift.
The wiki's own folder is where agents are told to look, so paths under it are no facts.
"""
import re
from dataclasses import dataclass

from .. import store as w

TAIL = r"[^\s,;)'\"`]*"
PRESETS = ("network", "paths", "chat-ids", "models")
TRAIL = ".:,;!?"          # punctuation after a value belongs to the sentence, not to the value


@dataclass
class Token:
    start: int
    end: int
    text: str
    name: str
    kind: str


def preset_patterns(cfg):
    """[(name, kind, compiled)] of the switched-on presets."""
    out = []
    presets = set(cfg.get("presets") or [])
    if "network" in presets:
        ipv4 = r"(?:https?://)?\b\d{1,3}(?:\.\d{1,3}){3}(?::\d{2,5})?(?:/" + TAIL + ")?"
        out += [("IPv4 address", "address", re.compile(ipv4)),
                ("port number", "port", re.compile(r"\bport \d{2,5}\b", re.IGNORECASE)),
                ("localhost port", "address", re.compile(r"localhost:\d{2,5}", re.IGNORECASE))]
    if "paths" in presets:
        for p in cfg.get("path_prefixes") or []:
            out.append((f"host path {p}", "host_path", re.compile(r"(?<![\w.~/-])" + re.escape(p) + r"(?=[\w.~-])" + TAIL)))
    if "chat-ids" in presets:
        out.append(("chat id", "chat_id", re.compile(r"\b\d{15,}@g\.us")))
    if "models" in presets and cfg.get("model_names"):
        alt = "|".join(re.escape(n) for n in sorted(cfg["model_names"], key=len, reverse=True))
        out.append(("model name", "model", re.compile(r"\b(?:" + alt + r")[\w.\-]*", re.IGNORECASE)))
    return out


def user_patterns(cfg):
    out = []
    for i, p in enumerate(cfg.get("patterns") or []):
        try:
            out.append((str(p.get("name") or f"pattern {i + 1}"), str(p.get("kind") or "other"), re.compile(p["regex"])))
        except (KeyError, re.error, TypeError) as e:
            raise SystemExit(f"just-wiki: [[memory.patterns]] #{i + 1} is not usable: {e!r}") from None
    return out


class Patterns:
    """The patterns of the wiki's [memory] section."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.items = preset_patterns(cfg) + user_patterns(cfg)
        self.root = str(w.ROOT)

    def tokens(self, line):
        """Non-overlapping Tokens in a line (earliest first, the longest wins), the wiki's own folder left out."""
        found = []
        for name, kind, rx in self.items:
            for m in rx.finditer(line):
                text = m.group(0)
                if text.startswith(self.root) or not text.strip(TRAIL):
                    continue
                trimmed = text.rstrip(TRAIL)
                found.append(Token(m.start(), m.start() + len(trimmed), trimmed, name, kind))
        found.sort(key=lambda t: (t.start, -(t.end - t.start)))
        out, last = [], -1
        for t in found:
            if t.start >= last:
                out.append(t)
                last = t.end
        return out

    def names(self):
        return [(n, k) for n, k, _ in self.items]

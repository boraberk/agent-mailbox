"""config.py: the one place where the toolkit learns where it lives and how it is configured.

Every other tool imports this module instead of hard-coding a folder or a session name.

  ROOT      project root. The environment variable AGENTS_ROOT wins; otherwise the parent folder of tools/.
            Tests point AGENTS_ROOT at a temporary folder, so they never touch live state.
  TOOLS     ROOT/tools: where the tools keep their data (status/, res/, memory/ ...). The code itself is
            imported from the folder this file is in (CODE), which is the same folder unless AGENTS_ROOT is set.
  setting(key, default)
            one value from the optional ROOT/settings.json (see settings.example.json); a missing file, a broken
            file or a missing key gives the built-in default below, else `default`.
  mailboxes()
            the mailbox / board names from the optional ROOT/mailboxes.json (a JSON list, see
            mailboxes.example.json); default: a short generic example list.
  coordinator()
            the coordinator's mailbox name (setting "coordinator_box").
  wsl_path(p)
            a Windows path (C:\\x\\y) as WSL sees it (/mnt/c/x/y); other paths are returned unchanged.

Known keys of settings.json (all optional):
  coordinator_box      name of the coordinator's mailbox (default "coordinator")
  timezone             IANA time zone for "once a day" jobs (default "UTC")
  resources            capacities of the resource book (res.py). Default:
                       {"cpu": <os.cpu_count()>, "gpu": 1, "ram": 0, "vram": 0, "vram_card": 0}
                       ram / vram in GB; 0 means "not limited" (set real numbers here to share them).
                       vram = the share jobs may book, vram_card = what the card reports (leave the
                       difference free for the desktop). A partial dict is merged over the defaults.
  unwatched_boxes      boxes that have their own watcher elsewhere: mailbox_wait.py and coord_watch.py leave them alone
  dispatch_senders     senders whose mail in another session's box makes coord_watch.py queue a wake-up
                       (default ["user"]; a room note, id "room:...", is always dispatched)
  old_names            {"old-name": "new-name"} for renamed boards / mailboxes
  memory_quality_tool  optional external checker run once a day by memory_quality.py (path, relative to ROOT
                       or absolute; empty = feature off)
  memory_timer_tool    optional external tool memory_quality.py runs with --apply each step (empty = off)
  teams                {"team": ["box", "box-*"]}: boxes that are away together, see away.py (default none)
  usage_codex_sessions optional folder with Codex session logs; usage_watch.py reads only their usage-limit numbers
                       (empty = off, the logs are not opened)
Standard library only.
"""
import json
import os

CODE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.environ.get("AGENTS_ROOT") or os.path.dirname(CODE))
TOOLS = os.path.join(ROOT, "tools")
SETTINGS_FILE = os.path.join(ROOT, "settings.json")
MAILBOXES_FILE = os.path.join(ROOT, "mailboxes.json")

DEFAULTS = {
    "coordinator_box": "coordinator",
    "timezone": "UTC",
    "resources": {"cpu": os.cpu_count() or 1, "gpu": 1, "ram": 0, "vram": 0, "vram_card": 0},
    "unwatched_boxes": [],
    "dispatch_senders": ["user"],
    "old_names": {},
    "memory_quality_tool": "",
    "memory_timer_tool": "",
    "usage_codex_sessions": "",
    "teams": {},
}
DEFAULT_MAILBOXES = ["coordinator", "research", "lab"]


def _read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def setting(key, default=None):
    """value of `key` from ROOT/settings.json, else the built-in default, else `default`.
    The file is read on every call (it is small), so a change applies without a restart.
    A dict value is merged over the built-in dict (e.g. {"resources": {"cpu": 8}} keeps gpu/ram/vram)."""
    d = _read(SETTINGS_FILE)
    builtin = DEFAULTS.get(key, default)
    if not isinstance(d, dict) or key not in d:
        return builtin
    v = d[key]
    if isinstance(builtin, dict) and isinstance(v, dict):
        merged = dict(builtin)
        merged.update(v)
        return merged
    return v


def mailboxes():
    """mailbox / board names from ROOT/mailboxes.json (a non-empty list of strings), else DEFAULT_MAILBOXES"""
    d = _read(MAILBOXES_FILE)
    if isinstance(d, list) and d and all(isinstance(x, str) for x in d):
        return list(d)
    return list(DEFAULT_MAILBOXES)


def coordinator():
    """the coordinator's mailbox name"""
    return str(setting("coordinator_box") or "coordinator")


def wsl_path(p):
    """C:\\a\\b -> /mnt/c/a/b; anything else unchanged"""
    if p and len(p) > 2 and p[1] == ":":
        return "/mnt/" + p[0].lower() + p[2:].replace("\\", "/")
    return p


def script(name):
    """the command line to show users for a tool, e.g. script("status.py") -> python <CODE>/status.py"""
    return "python " + os.path.join(CODE, name)

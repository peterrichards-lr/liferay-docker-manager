"""Who created a project, who last started it, and when (LDM-#2778, LDM-#2779).

Two groups of meta keys:

- **Creation** (`created_*`): written once, by whichever command creates the
  project, and never overwritten. A project that existed before these fields
  has none of them, and none are back-filled -- the next person to run it is
  not its creator, and the folder's own timestamps are reset by copies,
  restores and imports.
- **Last started** (`last_started_*`): rewritten after every successful start,
  so the date means "this last worked then".

The agent hint (`*_by_agent`, `*_agent_session`) is best effort and for
diagnosis only. LDM sees its environment, which can be set or stripped, so it
must never decide anything. It is read from an explicit list of named marker
variables, never a prefix match: some agent variables carry credentials.

Personal fields -- who and on which machine -- are shown by `ldm info` and
`ldm info --json --meta`, which the user deliberately asks for, and are kept
out of everything that leaves the machine without being asked for: packages
(their metadata is an explicit dict, `snapshot/archive.py`) and the shared
debug bundle (`diagnostics/doctor.py`).
"""

from __future__ import annotations

import os
import re
import sys
from datetime import datetime

CREATED_AT = "created_at"
CREATED_BY = "created_by"
CREATED_ON = "created_on"
CREATED_VIA = "created_via"
CREATED_FROM = "created_from"
CREATED_BY_AGENT = "created_by_agent"
CREATED_AGENT_SESSION = "created_agent_session"
CREATED_INTERACTIVE = "created_interactive"

LAST_STARTED_AT = "last_started_at"
LAST_STARTED_BY = "last_started_by"
LAST_STARTED_BY_AGENT = "last_started_by_agent"
LAST_STARTED_AGENT_SESSION = "last_started_agent_session"
LAST_STARTED_INTERACTIVE = "last_started_interactive"

# LDM-#2779: written only by `import`, and never updated by a run despite its
# name. Retired in favour of `last_started_at`: no longer written, and dropped
# from a project's meta on its next successful start, so the two never
# disagree.
RETIRED_LAST_RUN = "last_run"

CREATION_KEYS = (
    CREATED_AT,
    CREATED_BY,
    CREATED_ON,
    CREATED_VIA,
    CREATED_FROM,
    CREATED_BY_AGENT,
    CREATED_AGENT_SESSION,
    CREATED_INTERACTIVE,
)
LAST_STARTED_KEYS = (
    LAST_STARTED_AT,
    LAST_STARTED_BY,
    LAST_STARTED_BY_AGENT,
    LAST_STARTED_AGENT_SESSION,
    LAST_STARTED_INTERACTIVE,
)
PROVENANCE_KEYS = CREATION_KEYS + LAST_STARTED_KEYS

# Who, on which machine, and in which agent conversation. Never in a package
# or a shared diagnostic.
PERSONAL_KEYS = frozenset(
    {
        CREATED_BY,
        CREATED_ON,
        CREATED_BY_AGENT,
        CREATED_AGENT_SESSION,
        LAST_STARTED_BY,
        LAST_STARTED_BY_AGENT,
        LAST_STARTED_AGENT_SESSION,
    }
)

# Named markers only (LDM-#2778). Observed, not documented contracts: Claude
# Code's shells set `CLAUDECODE` and `CLAUDE_CODE_ENTRYPOINT`. Never widen this
# to a prefix match -- Claude Code also sets a messaging token.
AGENT_MARKERS: tuple[tuple[str, str], ...] = (
    ("CLAUDECODE", "claude-code"),
    ("CLAUDE_CODE_ENTRYPOINT", "claude-code"),
)
# Set by some environments to the agent's name. Its value is recorded only
# when it looks like a name, so a stray value cannot smuggle anything in.
GENERIC_AGENT_MARKER = "AI_AGENT"
# The ID of the Claude Code session transcript: an identifier, not a secret.
AGENT_SESSION_MARKERS: tuple[str, ...] = ("CLAUDE_CODE_SESSION_ID",)

_AGENT_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_SESSION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


def now_iso() -> str:
    """A timezone-aware ISO 8601 timestamp, in the machine's local offset."""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def current_username() -> str | None:
    from ldm_core.utils import get_real_username

    try:
        return get_real_username() or None
    except Exception:
        return None


def current_hostname() -> str | None:
    import socket

    try:
        return socket.gethostname() or None
    except Exception:
        return None


def detect_agent(env=None) -> tuple[str | None, str | None]:
    """`(agent name, session id)`, each None when no marker says so."""
    env = os.environ if env is None else env
    agent = next((name for var, name in AGENT_MARKERS if env.get(var)), None)
    if agent is None:
        generic = (env.get(GENERIC_AGENT_MARKER) or "").strip()
        if generic:
            agent = generic if _AGENT_NAME.match(generic) else "unknown"
    session = None
    for var in AGENT_SESSION_MARKERS:
        value = (env.get(var) or "").strip()
        if value and _SESSION_ID.match(value):
            session = value
            break
    return agent, session


def is_interactive(manager) -> bool:
    """A TTY on stdin and stdout, and no `-y`."""
    if getattr(manager, "non_interactive", False):
        return False
    try:
        return bool(sys.stdin.isatty() and sys.stdout.isatty())
    except Exception:
        return False


def created_via(manager, fallback: str) -> str:
    """The command the user typed (`init`, `run`, `quickstart`...)."""
    command = getattr(getattr(manager, "args", None), "command", None)
    return command if isinstance(command, str) and command else fallback


def strip_provenance(meta: dict) -> dict:
    """Drop every provenance key, for meta copied from another project."""
    for key in PROVENANCE_KEYS:
        meta.pop(key, None)
    return meta


def without_personal(meta: dict) -> dict:
    """A copy without the personal fields, for anything that gets shared."""
    return {k: v for k, v in meta.items() if k not in PERSONAL_KEYS}


def strip_personal_from_meta_text(text: str) -> str:
    """The meta file's text without the personal fields, for a shared bundle.

    Handles both meta formats `read_meta` accepts: a JSON object, and flat
    `key=value` lines.
    """
    import json

    try:
        data = json.loads(text)
    except ValueError:
        data = None
    if isinstance(data, dict):
        return json.dumps(without_personal(data), indent=4)
    kept = [
        line
        for line in text.splitlines(keepends=True)
        if line.split("=", 1)[0].strip() not in PERSONAL_KEYS
    ]
    return "".join(kept)


def stamp_creation(meta: dict, manager, via: str, created_from=None) -> dict:
    """Record who created the project, once. An existing record is kept."""
    if meta.get(CREATED_AT):
        return meta
    meta[CREATED_AT] = now_iso()
    meta[CREATED_VIA] = via
    _set_or_drop(meta, CREATED_FROM, created_from)
    _set_or_drop(meta, CREATED_BY, current_username())
    _set_or_drop(meta, CREATED_ON, current_hostname())
    agent, session = detect_agent()
    _set_or_drop(meta, CREATED_BY_AGENT, agent)
    _set_or_drop(meta, CREATED_AGENT_SESSION, session)
    meta[CREATED_INTERACTIVE] = str(is_interactive(manager)).lower()
    return meta


def stamp_last_started(meta: dict, manager) -> dict:
    """Record a successful start. Call only once the start has succeeded."""
    meta[LAST_STARTED_AT] = now_iso()
    _set_or_drop(meta, LAST_STARTED_BY, current_username())
    agent, session = detect_agent()
    # Dropped when absent: a hint left over from the previous start would
    # describe someone else.
    _set_or_drop(meta, LAST_STARTED_BY_AGENT, agent)
    _set_or_drop(meta, LAST_STARTED_AGENT_SESSION, session)
    meta[LAST_STARTED_INTERACTIVE] = str(is_interactive(manager)).lower()
    meta.pop(RETIRED_LAST_RUN, None)
    return meta


def record_last_started(manager, root, project_meta=None) -> None:
    """Stamp the project's meta file after a successful start.

    Read-modify-write of the file on disk, so a start never writes back a
    stale in-memory dict. Best effort: failing to record must not fail a
    start that worked.
    """
    try:
        meta = manager.read_meta(root) or {}
        if not meta:
            return
        stamp_last_started(meta, manager)
        manager.write_meta(root, meta)
        if isinstance(project_meta, dict) and project_meta is not meta:
            for key in (*LAST_STARTED_KEYS, RETIRED_LAST_RUN):
                if key in meta:
                    project_meta[key] = meta[key]
                else:
                    project_meta.pop(key, None)
    except Exception:
        pass


def package_origin(name, version=None) -> str:
    """`created_from` for a project imported from a package."""
    return f"package:{name}@{version}" if version else f"package:{name}"


def seed_origin(tag, db_type, seed_version) -> str:
    """`created_from` for a project bootstrapped from a pre-warmed seed."""
    return f"seed:{tag}/{db_type}@{seed_version}"


def release_tag_from_asset(asset) -> str | None:
    """The release tag in a GitHub asset's download URL, if it has one."""
    url = (asset or {}).get("browser_download_url") or ""
    match = re.search(r"/releases/download/([^/]+)/", url)
    return match.group(1) if match else None


def _set_or_drop(meta: dict, key: str, value) -> None:
    if value:
        meta[key] = value
    else:
        meta.pop(key, None)

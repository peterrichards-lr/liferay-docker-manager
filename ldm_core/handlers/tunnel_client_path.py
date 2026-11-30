"""Where an lfr-tunnel client may be run from. LDM-#2562.

InfoSec's endpoint-protection rules exclude exactly one location (LDM-#1576):

    ~/liferay/lfr-tunnel/lfr-tunnel                 (macOS, Linux)
    %USERPROFILE%\\liferay\\lfr-tunnel\\lfr-tunnel.exe  (Windows)

Running a client from anywhere else -- an old ``runningpoc\\bin`` copy, a
Homebrew install, ``~/.ldm/bin`` -- is what SentinelOne blocks, and LDM runs a
candidate (``-version``) merely to find out whether it works. So the rule is
decided on the path, before anything is executed:

* the excluded location is tried BEFORE PATH, so a stray old copy on PATH never
  wins over a good install;
* a PATH or legacy candidate whose resolved path is not the excluded binary is
  reported and never run;
* an explicit override (``LDM_LFR_TUNNEL_BIN``, ``lfr_tunnel_bin``) is the
  user's own choice and is still run -- outside Liferay's endpoint protection
  it is legitimate -- but it is warned about.

Nothing here executes a binary.
"""

import os
import platform
import shutil
from pathlib import Path

from ldm_core.utils import get_actual_home

#: lfr-tunnel's own guide to moving an install into the excluded location.
MOVE_DOC_URL = (
    "https://github.com/peterrichards-lr/lfr-tunnel/blob/master/docs/"
    "infosec.md#moving-an-older-install"
)

#: Where a candidate came from. Overrides are the user's explicit choice.
SOURCE_ENV = "LDM_LFR_TUNNEL_BIN"
SOURCE_CONFIG = "lfr_tunnel_bin"
SOURCE_EXCLUDED = "excluded"
SOURCE_PATH = "PATH"
SOURCE_LEGACY = "legacy"
OVERRIDE_SOURCES = frozenset({SOURCE_ENV, SOURCE_CONFIG})


def is_windows():
    return platform.system().lower() == "windows"


def client_name():
    return "lfr-tunnel.exe" if is_windows() else "lfr-tunnel"


def excluded_client_path():
    """The one location endpoint protection allows a client to run from."""
    return get_actual_home() / "liferay" / "lfr-tunnel" / client_name()


def legacy_client_path():
    """Where LDM installed a client before v2.21.0. Never written to again."""
    return get_actual_home() / ".ldm" / "bin" / client_name()


def install_command():
    """The lfr-tunnel installer, which installs into the excluded location."""
    if is_windows():
        return "irm https://tunnel.lfr-demo.se/install.ps1 | iex"
    return "curl -fsSL https://tunnel.lfr-demo.se/install.sh | sh"


def _same_file(a, b):
    """Resolved-path equality; case-insensitive where the filesystem is."""
    try:
        ra, rb = Path(a).resolve(), Path(b).resolve()
    except OSError:
        return False
    return os.path.normcase(str(ra)) == os.path.normcase(str(rb))


def is_excluded(path):
    """Whether running `path` runs the excluded binary (symlinks followed)."""
    return _same_file(path, excluded_client_path())


def candidates(env_value=None, config_value=None):
    """Every place a client may be, in the order LDM considers them.

    Yields ``(source, path)`` with each path resolved (LDM-#1871: endpoint
    protection keys on the path a binary is invoked by, so a symlink must be
    followed before anything is decided). Missing files are skipped.
    """
    raw = []
    if env_value:
        raw.append((SOURCE_ENV, Path(env_value)))
    if config_value:
        raw.append((SOURCE_CONFIG, Path(config_value)))
    raw.append((SOURCE_EXCLUDED, excluded_client_path()))
    on_path = shutil.which(client_name())
    if on_path:
        raw.append((SOURCE_PATH, Path(on_path)))
    raw.append((SOURCE_LEGACY, legacy_client_path()))

    seen = set()
    for source, path in raw:
        try:
            if not path.exists():
                continue
            resolved = path.resolve()
        except OSError:
            continue
        key = os.path.normcase(str(resolved))
        if key in seen:
            continue
        seen.add(key)
        yield source, resolved


def may_run(source, path):
    """Whether LDM may execute this candidate at all."""
    return source in OVERRIDE_SOURCES or is_excluded(path)


def refusal_text(path):
    """(summary, tip) for a client LDM will not run."""
    summary = (
        f"Not running the lfr-tunnel client at '{path}': it is outside "
        f"'{excluded_client_path().parent}', the only location endpoint "
        "protection allows, so running it gets it blocked or quarantined."
    )
    tip = (
        f"Reinstall it there with: {install_command()}\n"
        f"    Then remove the old copy (and its PATH entry). See {MOVE_DOC_URL}\n"
        "    Not on a machine with Liferay's endpoint protection? Point "
        f"{SOURCE_ENV} at it to use it anyway."
    )
    return summary, tip


def override_warning(path, source):
    """The warning for an explicit override outside the excluded location."""
    return (
        f"Using the lfr-tunnel client at '{path}' because {source} names it. "
        f"It is outside '{excluded_client_path().parent}': on a machine with "
        "Liferay's endpoint protection, running it will be blocked. "
        f"Install with '{install_command()}' and point {source} there, or "
        "remove the setting."
    )


def shadowing_copy():
    """A different client that `lfr-tunnel` typed in a shell would run.

    LDM no longer runs it, but the user's own `lfr-tunnel -upgrade` would, so
    doctor reports it -- whatever LDM itself uses: the lfr-tunnel installer
    sets LDM_LFR_TUNNEL_BIN, and a stray copy earlier on PATH still shadows
    the good install in a shell. None when PATH resolves to the excluded
    binary, or to nothing.
    """
    on_path = shutil.which(client_name())
    if not on_path or is_excluded(on_path):
        return None
    try:
        return Path(on_path).resolve()
    except OSError:
        return None

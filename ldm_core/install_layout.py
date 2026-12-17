"""How this LDM was installed, and how to start it again (LDM-#2714).

LDM runs in one of four layouts, and several features need to know which:

- **self-contained** (from v2.28.0, macOS/Linux): `<root>/bin/ldm` is a sh
  launcher running `<root>/python/bin/python3 -I -m ldm_core`. `sys.executable`
  is the bundled interpreter and `sys.argv[0]` is a `.py` path inside its
  site-packages -- so the old test "argv[0] ends in .py, so this is a source
  checkout" gets it wrong.
- **frozen** (Windows, PyInstaller --onefile or --onedir): `sys.executable` is
  `ldm.exe`.
- **zipapp** (shiv, before v2.28.0): the system python3 runs the zipapp at
  `sys.argv[0]`.
- **source**: a checkout or pip install, run as `python liferay_docker.py`,
  `python -m ldm_core` or the `ldm` console script.

Everything here reads the process as it is; nothing is cached, so tests can
patch `sys.executable`, `sys.argv` and `sys.frozen`.
"""

from __future__ import annotations

import sys
from pathlib import Path

# Written by scripts/package_standalone.py at the root of every archive.
BUILD_MARKER = "BUILD.json"


def standalone_root() -> Path | None:
    """The self-contained install folder (`~/liferay/ldm`), or None.

    Recognised by its shape rather than its location, so a `--prefix` install
    or a copy unpacked anywhere still counts: `sys.executable` is
    `<root>/python/bin/python3*`, beside `<root>/bin/ldm` and `<root>/BUILD.json`.
    """
    if getattr(sys, "frozen", False) or not sys.executable:
        return None
    exe = Path(sys.executable).resolve()
    if exe.parent.name != "bin" or exe.parent.parent.name != "python":
        return None
    root = exe.parent.parent.parent
    if (root / BUILD_MARKER).is_file() and (root / "bin" / "ldm").is_file():
        return root
    return None


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def windows_onedir_root() -> Path | None:
    """The folder of a PyInstaller --onedir build (`~/liferay/ldm`), or None.

    From v2.28.0 Windows ships `ldm.exe` beside an `_internal` folder. The
    older single-file `ldm-windows.exe` has no `_internal` (LDM-#2510).
    """
    if not is_frozen() or not sys.executable:
        return None
    exe_dir = Path(sys.executable).resolve().parent
    if (exe_dir / "_internal").is_dir():
        return exe_dir
    return None


def is_source_checkout() -> bool:
    """Running from source: not frozen, not self-contained, argv[0] a .py file.

    The same rule the callers used before LDM-#2714, minus the self-contained
    build, whose argv[0] is also a .py file.
    """
    if is_frozen() or standalone_root() is not None:
        return False
    return Path(sys.argv[0]).suffix.lower() == ".py"


def launcher_path() -> Path:
    """The file a user runs as `ldm`, for messages, autostart entries and
    integrity checks.

    Self-contained: `<root>/bin/ldm`. Frozen: the exe (`sys.argv[0]` may be a
    bare `ldm` that would resolve against the current directory). Otherwise
    `sys.argv[0]`: the zipapp, or the script a source run was started with.
    """
    root = standalone_root()
    if root is not None:
        return root / "bin" / "ldm"
    if is_frozen():
        return Path(sys.executable).resolve()
    return Path(sys.argv[0]).resolve()


def ldm_self_cmd() -> list[str]:
    """argv that starts this same LDM again; append the subcommand to it.

    Frozen: `[ldm.exe]`. Passing `argv[0]` as well, as the callers did, gave
    the exe its own path as the first argument, which argparse rejected.
    Self-contained: the bundled interpreter, isolated, as the launcher runs it.
    Otherwise: the interpreter and the zipapp or script, as before.
    """
    if is_frozen():
        return [sys.executable]
    if standalone_root() is not None:
        return [sys.executable, "-I", "-m", "ldm_core"]
    return [sys.executable, str(Path(sys.argv[0]).resolve())]

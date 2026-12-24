"""`ldm upgrade` for the self-contained builds, by way of the release's installer.

LDM-#2510. From v2.28.0 a release is a folder (`~/liferay/ldm`), not one file,
and the release carries its own installer (`install.sh` / `install.ps1`, LDM-
#2511) that downloads the archive, checks it against `checksums.txt` and swaps
the folder in atomically, putting the old one back if anything fails. So an
upgrade does not repeat any of that: it fetches the TARGET release's installer,
checks the installer itself against that release's `checksums.txt`, and runs it.
Running the target's installer, not one bundled with this build, means the
release being installed decides how it is installed.

Two cases arrive here:

- **a self-contained install** upgrading itself: the installer is pointed at
  the install's own folder, with PATH left as it is;
- **an older single-file install** (`/usr/local/bin/ldm`, `~/bin/ldm.exe`)
  moving to v2.28.0 or later -- the migration. The installer puts the new
  build in `~/liferay/ldm` without sudo, and the old file is then replaced by a
  symlink to the new launcher (macOS/Linux), so every shell, IDE and launchd
  context that ran the old path runs the new install. That replacement is the
  one step that can need root: one `sudo ln`, interactively, or the exact
  command as a privileged step (#2517) when non-interactive.

Windows cannot replace files a running program has open, so there the
installer runs in its own window once this ldm.exe has exited.

Nothing is downloaded to the system temp folder (LDM-#2787): endpoint
protection may quarantine files there. The installer and checksums.txt are
staged in `<install>/.staging/upgrade-*`, which the installer in turn stages
its own downloads beside.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path, PurePath

from ldm_core.constants import GITHUB_REPO_URL
from ldm_core.ui import UI

INSTALLERS = {"posix": "install.sh", "windows": "install.ps1"}

# The first release published as archives with installers.
SELF_CONTAINED_SINCE = (2, 28, 0)

# Seconds the installer may take, download included (about 40 MB).
INSTALLER_TIMEOUT = 900


def liferay_dir(home: Path) -> Path:
    """`~/liferay`, reusing an existing folder whose name differs only in case.

    The same rule as the installers: an exact `liferay` wins, otherwise an
    existing `Liferay` (or any casing) is reused and never renamed.
    """
    found = None
    with contextlib.suppress(OSError):
        for entry in home.iterdir():
            if not entry.is_dir():
                continue
            if entry.name == "liferay":
                return entry
            if found is None and entry.name.lower() == "liferay":
                found = entry
    return found or home / "liferay"


def default_prefix() -> Path:
    return liferay_dir(Path.home()) / "ldm"


# Inside the install, so endpoint-protection exclusions for the install cover
# every download too (LDM-#2787). The installers use the same name.
STAGING_DIR = ".staging"
# This module's folders in it; the installers use install.* beside them.
UPGRADE_STAGE_PREFIX = "upgrade-"


def make_upgrade_stage(prefix: Path) -> Path:
    """A new, empty `<prefix>/.staging/upgrade-*` folder for this upgrade.

    `prefix` is created if it does not exist yet (a migration into
    `~/liferay/ldm`). Folders an interrupted upgrade left behind are removed
    first, so they cannot get in the way.
    """
    root = prefix / STAGING_DIR
    root.mkdir(parents=True, exist_ok=True)
    for stale in root.glob(f"{UPGRADE_STAGE_PREFIX}*"):
        shutil.rmtree(stale, ignore_errors=True)
    # dir= given: tempfile never consults the system temp folder.
    return Path(tempfile.mkdtemp(prefix=UPGRADE_STAGE_PREFIX, dir=root))


def discard_upgrade_stage(stage: Path) -> None:
    """Remove `stage`, then `.staging` and its prefix if that left them empty.

    A successful install has already removed `stage`, with the previous
    install it was in. A prefix left empty is one a failed migration created.
    """
    shutil.rmtree(stage, ignore_errors=True)
    for folder in (stage.parent, stage.parent.parent):
        with contextlib.suppress(OSError):
            folder.rmdir()


def release_url(version: str, name: str) -> str:
    return f"{GITHUB_REPO_URL}/releases/download/v{version.lstrip('v')}/{name}"


def checksum_for(checksums_text: str, name: str) -> str | None:
    """The SHA-256 recorded for `name` (sha256sum format), or None."""
    found = [
        parts[0].lower()
        for parts in (line.split() for line in checksums_text.splitlines())
        if len(parts) >= 2 and parts[-1].lstrip("*") == name
    ]
    return found[0] if len(found) == 1 else None


def _download(url: str, dest: Path) -> None:
    import requests

    response = requests.get(url, headers={"User-Agent": "ldm-cli"}, timeout=60)
    if response.status_code == 404:
        UI.die(
            f"{url.rsplit('/', 1)[-1]} was not found in that release. A "
            "release build may still be publishing; try again in a few minutes."
        )
    response.raise_for_status()
    dest.write_bytes(response.content)


def fetch_verified_installer(
    version: str, workdir: Path, windows: bool
) -> tuple[Path, Path]:
    """Download the release's installer and checksums.txt; refuse a mismatch.

    Returns (installer, checksums). The installer verifies the archive against
    the same checksums.txt, so one trusted file covers both.
    """
    name = INSTALLERS["windows" if windows else "posix"]
    installer = workdir / name
    checksums = workdir / "checksums.txt"
    _download(release_url(version, "checksums.txt"), checksums)
    _download(release_url(version, name), installer)
    expected = checksum_for(
        checksums.read_text(encoding="utf-8", errors="replace"), name
    )
    actual = hashlib.sha256(installer.read_bytes()).hexdigest()
    if expected is None or expected != actual:
        UI.die(
            f"{name} from v{version} does not match that release's checksums.txt. "
            "Nothing was changed.",
            tip=(
                "Re-run 'ldm upgrade'. If it fails again, report it at "
                f"{GITHUB_REPO_URL}/issues rather than installing by hand."
            ),
        )
    return installer, checksums


def installer_argv(
    installer: Path, checksums: Path, version: str, prefix: Path | None
) -> list[str]:
    """argv for install.sh. `prefix` given: upgrade that install, PATH untouched."""
    argv = ["/bin/sh", str(installer), "--version", f"v{version.lstrip('v')}"]
    argv += ["--checksums", str(checksums)]
    if prefix is not None:
        argv += ["--prefix", str(prefix), "--no-path"]
    return argv


def link_legacy_binary(legacy: Path, launcher: Path, non_interactive: bool) -> bool:
    """Replace the old single-file `legacy` with a symlink to `launcher`.

    Without sudo when the folder is writable; otherwise one `sudo ln`, or, when
    non-interactive, the exact command as a privileged step (exit 6). Returns
    False if the user declined or sudo failed; the new install still works.
    """
    try:
        staged = legacy.with_name(f".{legacy.name}.ldm-link-{os.getpid()}")
        with contextlib.suppress(FileNotFoundError):
            staged.unlink()
        staged.symlink_to(launcher)
        os.replace(staged, legacy)
        return True
    except OSError:
        with contextlib.suppress(OSError):
            staged.unlink()

    ln = ["ln", "-sfn", str(launcher), str(legacy)]
    if non_interactive:
        from ldm_core import privileged

        privileged.require(
            f"{legacy} is root-owned; pointing it at the new install needs root once",
            ["sudo", *ln],
            alternative="ldm upgrade (without -y)",
        )
    UI.info(
        f"{legacy} is owned by root. Your password is needed once, to point it "
        f"at the new install. Later upgrades need no password."
    )
    # os.system rather than subprocess, as the old upgrader did (LDM-412): it
    # gives sudo a TTY for the password prompt.
    if os.system(shlex.join(["sudo", *ln])) == 0:  # nosec B605 -- fixed argv, quoted
        return True
    UI.warning(f"{legacy} was left as it was. Point it at the new install with:")
    print(f"\n    {UI.CYAN}{shlex.join(['sudo', *ln])}{UI.COLOR_OFF}\n")
    return False


def publishes_installer(version: str) -> bool:
    """Whether release `version` ships the archives and installers (v2.28.0+)."""
    match = re.match(r"v?(\d+)\.(\d+)\.(\d+)", version)
    if match is None:
        return False
    return tuple(map(int, match.groups())) >= SELF_CONTAINED_SINCE


def upgrade_posix(
    version: str, standalone: Path | None, legacy: Path | None, non_interactive: bool
) -> bool:
    """Install `version` with its own install.sh. True on success."""
    prefix = standalone if standalone is not None else default_prefix()
    stage = make_upgrade_stage(prefix)
    try:
        installer, checksums = fetch_verified_installer(version, stage, windows=False)
        argv = installer_argv(installer, checksums, version, standalone)
        if standalone is None:
            # Migrating: name the folder explicitly so the link below points at
            # exactly what the installer wrote. PATH is the installer's to set.
            argv += ["--prefix", str(prefix)]
        UI.detail(f"Running the v{version} installer...")
        try:
            # It downloads the archive: bounded, so a stalled download can't
            # hang the upgrade. The installer restores the old folder itself.
            result = subprocess.run(argv, check=False, timeout=INSTALLER_TIMEOUT)  # nosec B603 -- hash-checked script
        except subprocess.TimeoutExpired:
            UI.error(
                f"The v{version} installer did not finish within "
                f"{INSTALLER_TIMEOUT // 60} minutes and was stopped. LDM is "
                "unchanged; check your network and run 'ldm upgrade' again."
            )
            return False
        if result.returncode != 0:
            UI.error(
                f"The v{version} installer failed (exit {result.returncode}). "
                "It restores the previous install if it had moved it, so LDM "
                "is unchanged."
            )
            return False
    finally:
        discard_upgrade_stage(stage)

    if legacy is not None and legacy.resolve() != (prefix / "bin" / "ldm").resolve():
        if link_legacy_binary(legacy, prefix / "bin" / "ldm", non_interactive):
            UI.success(f"{legacy} now runs the install in {prefix}.")
    return True


def windows_script(
    pid: int,
    installer: PurePath,
    checksums: PurePath,
    version: str,
    prefix: PurePath | None,
    legacy: PurePath | None,
    migrate_to: PurePath | None = None,
) -> str:
    """The PowerShell the updater window runs once this ldm.exe has exited.

    `prefix`: upgrade that install in place, PATH untouched. `migrate_to`:
    install a single-file `legacy` ldm.exe's replacement there, PATH managed
    by the installer.
    """

    def q(value: object) -> str:
        return "'" + str(value).replace("'", "''") + "'"

    args = f"-Version {q('v' + version.lstrip('v'))} -Checksums {q(checksums)}"
    if prefix is not None:
        args += f" -Prefix {q(prefix)} -NoPath"
    elif migrate_to is not None:
        args += f" -Prefix {q(migrate_to)}"
    lines = [
        "$Host.UI.RawUI.WindowTitle = 'LDM upgrade'",
        "$env:PYINSTALLER_RESET_ENVIRONMENT = '1'",
        f"Wait-Process -Id {pid} -Timeout 120 -ErrorAction SilentlyContinue",
        "$ok = $false",
        f"try {{ & {q(installer)} {args}; $ok = $true }} catch {{ Write-Host $_ -ForegroundColor Red }}",
    ]
    if legacy is not None and migrate_to is not None:
        # The new folder now comes first on the user PATH, but only for
        # terminals opened from now on: one already open keeps the PATH it
        # started with. Deleting the old ldm.exe left 'ldm' unknown there
        # (v2.28.0-pre.2 on Windows). So the old one becomes an ldm.cmd beside
        # it that runs the new install -- the Windows counterpart of the
        # symlink macOS and Linux get.
        shim = legacy.with_suffix(".cmd")
        target = migrate_to / "ldm.exe"
        lines += [
            "if ($ok) {",
            f"    Set-Content -LiteralPath {q(shim)} -Encoding ASCII -Value @("
            f"'@echo off', '{_cmd_quote(target)} %*', 'exit /b %ERRORLEVEL%')",
            f"    Remove-Item -LiteralPath {q(legacy)} -Force -ErrorAction SilentlyContinue",
            "}",
        ]
    lines += [
        "if ($ok) { Write-Host 'LDM upgrade complete. Terminals that are already open keep working; new ones use the new install directly.' -ForegroundColor Green }",
        "else { Write-Host 'The upgrade did not complete; LDM is unchanged.' -ForegroundColor Yellow }",
        "Write-Host 'This window closes in 60 seconds.'",
        "Start-Sleep -Seconds 60",
        # Only this upgrade's folder, in <install>\.staging. A successful
        # install has already removed it with the previous install.
        f"Remove-Item -LiteralPath {q(installer.parent)} -Recurse -Force -ErrorAction SilentlyContinue",
    ]
    staging = installer.parent.parent
    if staging.name == STAGING_DIR:
        # Then .staging, and the install folder a failed migration created,
        # go too -- each only if it is empty, so never an install.
        lines.append(
            f"foreach ($d in @({q(staging)}, {q(staging.parent)})) "
            "{ if ((Test-Path -LiteralPath $d) -and "
            "@(Get-ChildItem -LiteralPath $d -Force).Count -eq 0) "
            "{ Remove-Item -LiteralPath $d -Force -ErrorAction SilentlyContinue } }"
        )
    return "\r\n".join(lines) + "\r\n"


def _cmd_quote(path: PurePath) -> str:
    """`path` double-quoted for a .cmd line, inside a single-quoted PS string.

    `%` would expand in cmd and `'` would end the PowerShell string, so both
    are escaped; `"` cannot occur in a Windows path.
    """
    return '"' + str(path).replace("%", "%%").replace("'", "''") + '"'


def encoded_command(script: str) -> str:
    """-EncodedCommand payload: no quoting survives PS 5.1 otherwise."""
    return base64.b64encode(script.encode("utf-16-le")).decode("ascii")


def _windows_powershell_environment():
    """The updater's environment, without PSModulePath.

    The updater runs in Windows PowerShell 5.1 (`powershell.exe`). Started from
    PowerShell 7, LDM inherits a PSModulePath that lists PowerShell 7's module
    folders first, and 5.1 then loads PowerShell 7's copy of
    Microsoft.PowerShell.Utility, which lacks the script functions 5.1 keeps
    there: the upgrade stopped at "The term 'Get-FileHash' is not recognized".
    With the variable absent, 5.1 builds its own default.
    """
    from ldm_core.utils import child_process_environment

    env = child_process_environment()
    for key in [k for k in env if k.upper() == "PSMODULEPATH"]:
        del env[key]
    return env


def upgrade_windows(version: str, standalone: Path | None, legacy: Path | None) -> None:
    """Stage the installer and start it in its own window; this process exits."""
    # In <install>\.staging, never %TEMP% (LDM-#2787). Not removed here: the
    # updater window outlives this process and deletes the folder itself.
    prefix = standalone if standalone is not None else default_prefix()
    stage = make_upgrade_stage(prefix)
    try:
        installer, checksums = fetch_verified_installer(version, stage, windows=True)
    except BaseException:
        discard_upgrade_stage(stage)
        raise
    script = windows_script(
        os.getpid(),
        installer,
        checksums,
        version,
        standalone,
        legacy,
        migrate_to=prefix if standalone is None else None,
    )
    flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010)
    # Detached: the window outlives this process, so there is nothing here to
    # time out. The download inside it is bounded by the script's own fetch.
    subprocess.Popen(  # nosec B603 B607 -- fixed argv, hash-checked script
        [
            "powershell.exe",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-EncodedCommand",
            encoded_command(script),
        ],
        creationflags=flags,
        env=_windows_powershell_environment(),
    )
    UI.success("Upgrade staged. It completes in a separate window once this one exits.")
    sys.exit(0)


# --- First-run offer (LDM-#2510) ---------------------------------------------
#
# A release before v2.28.0 upgrades with its OWN code, a `sudo install` into
# /usr/local/bin, so whatever version someone jumps from, they arrive here
# still in a single-file install. The first interactive run of a v2.28.0+
# single-file build offers the move once; `ldm upgrade` makes it either way.

# ~/.ldmrc key recording that the offer was made, so it is made once.
OFFER_KEY = "install_migration_offered"

# Commands that must not be interrupted by a question: the upgrade migrates
# anyway, and the rest are machine-facing or about the install itself.
_NO_OFFER = {("system", "upgrade"), ("upgrade", None), ("mcp", None), ("tray", None)}


def legacy_install() -> Path | None:
    """The single-file `ldm` this process runs from, on macOS/Linux, or None.

    None for a self-contained or Windows install, and for a source checkout.
    """
    from ldm_core.install_layout import (
        is_frozen,
        is_source_checkout,
        launcher_path,
        standalone_root,
    )

    if sys.platform.startswith("win") or is_frozen():
        return None
    if standalone_root() is not None or is_source_checkout():
        return None
    exe = launcher_path()
    if exe.suffix.lower() == ".py" or not exe.is_file():
        return None
    return exe


def single_file_build() -> Path | None:
    """The single-file build this process runs from, on any platform, or None.

    LDM-#2788. macOS/Linux: `legacy_install()`, the shiv zipapp. Windows: a
    frozen `ldm.exe` with no `_internal` beside it -- the one-file build that
    unpacks into %TEMP%\\_MEI*, as opposed to the --onedir build in
    ~/liferay/ldm. The same split `run_upgrade` routes on.
    """
    from ldm_core.install_layout import is_frozen, windows_onedir_root

    if is_frozen():
        if windows_onedir_root() is not None or not sys.executable:
            return None
        return Path(sys.executable).resolve()
    return legacy_install()


SINGLE_FILE_NOTICE = (
    "This single-file build of LDM is unsupported, and single-file downloads "
    "stop being published at the end of January 2027. Run 'ldm upgrade' (or "
    "'ldm upgrade --repair' if already on the latest version) to move to the "
    "installed build."
)


def warn_single_file_build(args) -> bool:
    """LDM-#2788: say once per run that single-file builds are unsupported.

    On stderr, so it never reaches the stdout a script parses. Silent under
    `--json` / LDM_JSON=1 and `--quiet`, for `ldm upgrade` itself (the remedy)
    and for the stdio servers (`mcp`, `tray`). It is shown under `-y` and
    without a terminal, like the binary-mode warning: a scripted host is the
    one most likely to be left on a single-file build. Returns whether it
    printed. Never raises.
    """
    try:
        from ldm_core import privileged

        command = (getattr(args, "command", None), getattr(args, "subcommand", None))
        if (
            command in _NO_OFFER
            or (command[0], None) in _NO_OFFER
            or getattr(args, "json", False) is True
            or privileged.json_requested()
            or UI.QUIET_MODE
        ):
            return False
        if single_file_build() is None:
            return False
        UI.warning(SINGLE_FILE_NOTICE, file=sys.stderr)
        return True
    except Exception:
        return False


def _offer_applies(args, non_interactive: bool) -> bool:
    """Whether this run may be asked: an interactive human, not a machine."""
    from ldm_core.constants import VERSION

    command = (getattr(args, "command", None), getattr(args, "subcommand", None))
    machine_facing = (
        non_interactive
        or getattr(args, "json", False) is True
        or not (sys.stdin.isatty() and sys.stdout.isatty())
    )
    return not (
        command in _NO_OFFER
        or (command[0], None) in _NO_OFFER
        or machine_facing
        or not publishes_installer(VERSION)
    )


def offer_migration(args, non_interactive: bool) -> None:
    """Offer once to move a single-file install into ~/liferay/ldm.

    Interactive terminals only: a script or agent is never asked, and never
    sees its output change. Best effort; it never stops the command.
    """
    from ldm_core.constants import VERSION

    if not _offer_applies(args, non_interactive):
        return
    legacy = legacy_install()
    if legacy is None:
        return

    from ldm_core.utils import (
        get_actual_home,
        load_global_config_safe,
        save_global_config_safe,
    )

    rc = get_actual_home() / ".ldmrc"
    data = load_global_config_safe(rc)
    if data.get(OFFER_KEY):
        return
    data[OFFER_KEY] = VERSION
    save_global_config_safe(rc, data)

    target = default_prefix()
    UI.info(
        f"\nLDM now installs into {target}, a folder you own, so upgrades "
        f"need no password. This copy runs from {legacy}."
    )
    if not UI.confirm(f"Move it to {target} now?", "Y"):
        UI.info(
            "Left as it is. 'ldm upgrade' will move it, or run "
            "'ldm upgrade --repair' to move it now. You won't be asked again."
        )
        return
    if upgrade_posix(VERSION, None, legacy, non_interactive=False):
        UI.success(
            f"LDM v{VERSION} is installed in {target}. Open a new terminal to use it."
        )

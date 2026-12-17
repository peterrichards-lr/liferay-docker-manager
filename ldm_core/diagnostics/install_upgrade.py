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
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import os
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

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
    with tempfile.TemporaryDirectory(prefix="ldm-upgrade-") as tmp:
        installer, checksums = fetch_verified_installer(
            version, Path(tmp), windows=False
        )
        argv = installer_argv(installer, checksums, version, standalone)
        if standalone is None:
            # Migrating: name the folder explicitly so the link below points at
            # exactly what the installer wrote. PATH is the installer's to set.
            prefix = default_prefix()
            argv += ["--prefix", str(prefix)]
        else:
            prefix = standalone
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

    if legacy is not None and legacy.resolve() != (prefix / "bin" / "ldm").resolve():
        if link_legacy_binary(legacy, prefix / "bin" / "ldm", non_interactive):
            UI.success(f"{legacy} now runs the install in {prefix}.")
    return True


def windows_script(
    pid: int,
    installer: Path,
    checksums: Path,
    version: str,
    prefix: Path | None,
    legacy: Path | None,
) -> str:
    """The PowerShell the updater window runs once this ldm.exe has exited."""

    def q(value: object) -> str:
        return "'" + str(value).replace("'", "''") + "'"

    args = f"-Version {q('v' + version.lstrip('v'))} -Checksums {q(checksums)}"
    if prefix is not None:
        args += f" -Prefix {q(prefix)} -NoPath"
    lines = [
        "$Host.UI.RawUI.WindowTitle = 'LDM upgrade'",
        "$env:PYINSTALLER_RESET_ENVIRONMENT = '1'",
        f"Wait-Process -Id {pid} -Timeout 120 -ErrorAction SilentlyContinue",
        "$ok = $false",
        f"try {{ & {q(installer)} {args}; $ok = $true }} catch {{ Write-Host $_ -ForegroundColor Red }}",
    ]
    if legacy is not None:
        # The new folder now comes first on the user PATH; the old single-file
        # ldm.exe would only be a stale second copy.
        lines.append(
            f"if ($ok) {{ Remove-Item -LiteralPath {q(legacy)} -Force -ErrorAction SilentlyContinue }}"
        )
    lines += [
        "if ($ok) { Write-Host 'LDM upgrade complete. Open a new terminal to use it.' -ForegroundColor Green }",
        "else { Write-Host 'The upgrade did not complete; LDM is unchanged.' -ForegroundColor Yellow }",
        "Write-Host 'This window closes in 60 seconds.'",
        "Start-Sleep -Seconds 60",
        f"Remove-Item -LiteralPath {q(installer.parent)} -Recurse -Force -ErrorAction SilentlyContinue",
    ]
    return "\r\n".join(lines) + "\r\n"


def encoded_command(script: str) -> str:
    """-EncodedCommand payload: no quoting survives PS 5.1 otherwise."""
    return base64.b64encode(script.encode("utf-16-le")).decode("ascii")


def upgrade_windows(version: str, standalone: Path | None, legacy: Path | None) -> None:
    """Stage the installer and start it in its own window; this process exits."""
    from ldm_core.utils import child_process_environment

    # Not a TemporaryDirectory: the updater window outlives this process and
    # deletes the folder itself when it is done.
    workdir = Path(tempfile.mkdtemp(prefix="ldm-upgrade-"))
    installer, checksums = fetch_verified_installer(version, workdir, windows=True)
    script = windows_script(
        os.getpid(), installer, checksums, version, standalone, legacy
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
        env=child_process_environment(),
    )
    UI.success("Upgrade staged. It completes in a separate window once this one exits.")
    sys.exit(0)

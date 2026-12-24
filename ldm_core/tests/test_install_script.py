"""scripts/install.sh and scripts/install.ps1, the user-folder installers (LDM-#2511).

Every test runs the real script against archives built here, in a temporary
HOME (and USERPROFILE), with ``LDM_INSTALL_SKIP_RUN_CHECK=1`` so the unpacked
``bin/ldm`` is never executed. The fixture launchers are written with mode 0644:
nothing named ``ldm`` is ever made executable or spawned (LDM-#1898).

Platform, uid and libc come from the scripts' TEST-ONLY overrides, so the
refusals (root, unsupported arch, musl) are exercised on any host and a CI
container running as root still tests the normal path.

A canary in ``tearDown`` asserts the real home's shell profiles, ``~/.local/bin/ldm``
and ``~/liferay`` were not touched.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from typing import ClassVar

REPO_ROOT = Path(__file__).resolve().parents[2]
INSTALL_SH = REPO_ROOT / "scripts" / "install.sh"
INSTALL_PS1 = REPO_ROOT / "scripts" / "install.ps1"

LINUX_ASSET = "ldm-linux-x86_64.tar.gz"
MAC_ASSET = "ldm-macos-arm64.tar.gz"
WINDOWS_ASSET = "ldm-windows.zip"
RC_BEGIN = "# >>> ldm installer >>>"

# Enough for the script's tools (tar, awk, shasum/sha256sum, mktemp, curl),
# and nothing that might hold a real ldm.
BASE_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"


def _real_home() -> Path:
    """The developer's home, from the account database rather than HOME."""
    try:
        import pwd

        return Path(pwd.getpwuid(os.getuid()).pw_dir)
    except (ImportError, KeyError):
        return Path("~").expanduser()


_CANARY_PATHS = (
    ".zshrc",
    ".bashrc",
    ".bash_profile",
    ".bash_login",
    ".profile",
    ".local/bin/ldm",
    "liferay/ldm",
    "Liferay/ldm",
)


def _snapshot_real_home() -> dict[str, tuple | None]:
    """What the installer could have changed in the developer's real home."""
    home = _real_home()
    snap: dict[str, tuple | None] = {}
    for rel in _CANARY_PATHS:
        path = home / rel
        try:
            st = path.lstat()
        except OSError:
            snap[rel] = None
            continue
        snap[rel] = (st.st_mode, st.st_size, st.st_mtime_ns, st.st_ino)
    return snap


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _add_file(tar: tarfile.TarFile, name: str, data: bytes, mode: int = 0o644):
    info = tarfile.TarInfo(name)
    info.size = len(data)
    info.mode = mode
    tar.addfile(info, io.BytesIO(data))


def _add_dir(tar: tarfile.TarFile, name: str):
    info = tarfile.TarInfo(name)
    info.type = tarfile.DIRTYPE
    info.mode = 0o755
    tar.addfile(info)


def build_tarball(
    path: Path,
    version: str = "2.28.0",
    *,
    marker: str = "",
    omit: tuple[str, ...] = (),
    extra_top: str = "",
) -> Path:
    """An ``ldm-<target>.tar.gz`` laid out like the release: one ``ldm/`` folder."""
    build = json.dumps(
        {
            "ldm": version,
            "target": "test",
            "python": "3.12.0",
            "python_build_standalone": "test",
        }
    ).encode()
    with tarfile.open(path, "w:gz") as tar:
        _add_dir(tar, "ldm")
        _add_dir(tar, "ldm/bin")
        _add_dir(tar, "ldm/python")
        if "bin/ldm" not in omit:
            # 0644: a launcher stand-in, never executable, never run.
            _add_file(tar, "ldm/bin/ldm", b"#!/bin/sh\nexit 0\n")
        if "BUILD.json" not in omit:
            _add_file(tar, "ldm/BUILD.json", build)
        _add_file(tar, "ldm/python/README", b"fake interpreter\n")
        if marker:
            _add_file(tar, f"ldm/{marker}", b"marker\n")
        if extra_top:
            _add_file(tar, extra_top, b"stray\n")
    return path


def build_zip(path: Path, version: str = "2.28.0", *, marker: str = "") -> Path:
    """An ``ldm-windows.zip`` laid out like PyInstaller --onedir output."""
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("ldm/ldm.exe", b"MZ not a real executable\n")
        zf.writestr("ldm/_internal/base_library.zip", b"fake\n")
        zf.writestr("ldm/BUILD.json", json.dumps({"ldm": version}))
        if marker:
            zf.writestr(f"ldm/{marker}", b"marker\n")
    return path


def write_checksums(path: Path, entries: dict[str, str]) -> Path:
    path.write_text("".join(f"{digest}  {name}\n" for name, digest in entries.items()))
    return path


class _InstallerTestBase(unittest.TestCase):
    def setUp(self):
        self._canary_before = _snapshot_real_home()
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name).resolve()
        self.home = root / "home"
        self.home.mkdir()
        self.dist = root / "dist"
        self.dist.mkdir()

    def tearDown(self):
        self._tmp.cleanup()
        self.assertEqual(
            self._canary_before,
            _snapshot_real_home(),
            "the installer touched the REAL home -- a test is not isolated",
        )

    def leftovers(self, parent: Path) -> list[str]:
        """Staging or backup folders the installer should have removed."""
        if not parent.is_dir():
            return []
        return sorted(p.name for p in parent.iterdir() if p.name.startswith(".ldm-"))


@unittest.skipIf(os.name == "nt", "install.sh is the macOS/Linux installer")
class TestInstallSh(_InstallerTestBase):
    def asset(self, version="2.28.0", name=LINUX_ASSET, **kwargs) -> Path:
        sub = self.dist / version
        sub.mkdir(exist_ok=True)
        return build_tarball(sub / name, version, **kwargs)

    def checksums_for(self, archive: Path, name: str | None = None) -> Path:
        return write_checksums(
            archive.parent / "checksums.txt",
            {name or archive.name: _sha256(archive)},
        )

    def run_sh(
        self, *args, env=None, shell="/bin/zsh", path=BASE_PATH, stdin_script=False
    ):
        full_env = {
            "HOME": str(self.home),
            "PATH": path,
            "SHELL": shell,
            "LDM_INSTALL_SKIP_RUN_CHECK": "1",
            "LDM_INSTALL_TEST_UID": "1000",
            "LDM_INSTALL_TEST_UNAME_S": "Linux",
            "LDM_INSTALL_TEST_UNAME_M": "x86_64",
            "LDM_INSTALL_TEST_LIBC": "glibc",
        }
        full_env.update(env or {})
        if stdin_script:
            cmd = ["/bin/sh", "-s", "--", *map(str, args)]
            stdin = INSTALL_SH.read_text()
        else:
            cmd = ["/bin/sh", str(INSTALL_SH), *map(str, args)]
            stdin = None
        return subprocess.run(
            cmd,
            input=stdin,
            capture_output=True,
            text=True,
            env=full_env,
            cwd=str(self.home),
            timeout=60,
            check=False,
        )

    def install(self, archive: Path, *extra, **kwargs):
        return self.run_sh(
            "--archive",
            archive,
            "--checksums",
            archive.parent / "checksums.txt",
            *extra,
            **kwargs,
        )

    def assert_ok(self, result):
        self.assertEqual(
            result.returncode, 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        )

    def build_version(self, prefix: Path) -> str:
        return json.loads((prefix / "BUILD.json").read_text())["ldm"]

    # --- location ----------------------------------------------------------

    def test_installs_into_home_liferay_ldm(self):
        archive = self.asset()
        self.checksums_for(archive)
        result = self.install(archive)
        self.assert_ok(result)
        prefix = self.home / "liferay" / "ldm"
        self.assertTrue((prefix / "bin" / "ldm").is_file())
        self.assertEqual(self.build_version(prefix), "2.28.0")
        self.assertEqual(self.leftovers(prefix.parent), [])
        self.assertIn(str(prefix), result.stdout)

    def test_existing_uppercase_liferay_is_reused_never_renamed(self):
        upper = self.home / "Liferay"
        upper.mkdir()
        (upper / "keep.txt").write_text("mine")
        archive = self.asset()
        self.checksums_for(archive)
        result = self.install(archive)
        self.assert_ok(result)
        names = os.listdir(self.home)
        self.assertIn("Liferay", names)
        self.assertNotIn("liferay", names)
        self.assertEqual((upper / "keep.txt").read_text(), "mine")
        self.assertTrue((upper / "ldm" / "bin" / "ldm").is_file())
        self.assertEqual(sorted(os.listdir(upper)), ["keep.txt", "ldm"])
        # On a case-insensitive disk the folder alone cannot tell the two
        # spellings apart; what the installer reports and writes to PATH can.
        self.assertIn(f"into {upper / 'ldm'}", result.stdout)
        self.assertIn(
            f'"{upper / "ldm" / "bin"}:$PATH"', (self.home / ".zshrc").read_text()
        )

    def test_prefix_option(self):
        archive = self.asset()
        self.checksums_for(archive)
        prefix = self.home / "tools" / "ldm"
        self.assert_ok(self.install(archive, "--prefix", prefix, "--no-path"))
        self.assertTrue((prefix / "BUILD.json").is_file())
        self.assertFalse((self.home / "liferay").exists())

    def test_refuses_to_replace_a_folder_that_is_not_an_install(self):
        prefix = self.home / "stuff"
        prefix.mkdir()
        (prefix / "notes.txt").write_text("precious")
        archive = self.asset()
        self.checksums_for(archive)
        result = self.install(archive, "--prefix", prefix, "--no-path")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("does not look like an LDM install", result.stderr)
        self.assertEqual(os.listdir(prefix), ["notes.txt"])

    # --- verification ------------------------------------------------------

    def _install_v1(self) -> Path:
        v1 = self.asset("2.28.0", marker="only-in-v1")
        self.checksums_for(v1)
        self.assert_ok(self.install(v1))
        return self.home / "liferay" / "ldm"

    def test_checksum_mismatch_is_refused_and_existing_install_kept(self):
        prefix = self._install_v1()
        v2 = self.asset("2.28.1")
        write_checksums(v2.parent / "checksums.txt", {v2.name: "0" * 64})
        result = self.install(v2)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Checksum mismatch", result.stderr)
        self.assertEqual(self.build_version(prefix), "2.28.0")
        self.assertTrue((prefix / "only-in-v1").is_file())
        self.assertEqual(self.leftovers(prefix.parent), [])

    def test_missing_checksum_entry_is_refused_and_existing_install_kept(self):
        prefix = self._install_v1()
        v2 = self.asset("2.28.1")
        write_checksums(
            v2.parent / "checksums.txt", {"ldm-macos-arm64.tar.gz": _sha256(v2)}
        )
        result = self.install(v2)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no entry for ldm-linux-x86_64.tar.gz", result.stderr)
        self.assertEqual(self.build_version(prefix), "2.28.0")
        self.assertEqual(self.leftovers(prefix.parent), [])

    def test_archive_without_checksums_is_refused(self):
        archive = self.asset()
        result = self.run_sh("--archive", archive)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--checksums", result.stderr)
        self.assertFalse((self.home / "liferay").exists())

    def test_archive_for_another_platform_is_refused(self):
        archive = self.asset(name=MAC_ASSET)
        self.checksums_for(archive)
        result = self.install(archive)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("needs ldm-linux-x86_64.tar.gz", result.stderr)

    def test_archive_without_launcher_is_refused(self):
        archive = self.asset(omit=("bin/ldm",))
        self.checksums_for(archive)
        result = self.install(archive)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no ldm/bin/ldm", result.stderr)
        self.assertFalse((self.home / "liferay" / "ldm").exists())
        self.assertEqual(self.leftovers(self.home / "liferay"), [])

    def test_archive_with_extra_top_level_entry_is_refused(self):
        archive = self.asset(extra_top="stray.txt")
        self.checksums_for(archive)
        result = self.install(archive)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("single ldm/ folder", result.stderr)

    def test_requested_version_must_match_the_archive(self):
        archive = self.asset("2.28.0")
        self.checksums_for(archive)
        result = self.install(archive, "--version", "v2.29.0")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not the requested v2.29.0", result.stderr)

    # --- swap --------------------------------------------------------------

    def test_reinstall_replaces_the_folder_and_leaves_no_backup(self):
        prefix = self._install_v1()
        v2 = self.asset("2.28.1")
        self.checksums_for(v2)
        self.assert_ok(self.install(v2))
        self.assertEqual(self.build_version(prefix), "2.28.1")
        # Replaced, not merged over.
        self.assertFalse((prefix / "only-in-v1").exists())
        self.assertEqual(sorted(os.listdir(prefix.parent)), ["ldm"])

    def test_failed_swap_restores_the_previous_install(self):
        prefix = self._install_v1()
        v2 = self.asset("2.28.1")
        self.checksums_for(v2)
        result = self.install(v2, env={"LDM_INSTALL_TEST_FAIL_SWAP": "1"})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("restored", result.stderr)
        self.assertEqual(self.build_version(prefix), "2.28.0")
        self.assertTrue((prefix / "only-in-v1").is_file())
        self.assertEqual(sorted(os.listdir(prefix.parent)), ["ldm"])

    # --- staging inside the install (LDM-#2787) ----------------------------

    def test_a_prefix_holding_only_an_interrupted_stage_is_installed_into(self):
        # A fresh install killed mid-download leaves only <prefix>/.staging.
        prefix = self.home / "liferay" / "ldm"
        stale = prefix / ".staging" / "install.killed"
        stale.mkdir(parents=True)
        (stale / LINUX_ASSET).write_text("half a download")
        archive = self.asset()
        self.checksums_for(archive)
        self.assert_ok(self.install(archive))
        self.assertEqual(self.build_version(prefix), "2.28.0")
        self.assertFalse((prefix / ".staging").exists())
        self.assertEqual(sorted(os.listdir(prefix.parent)), ["ldm"])

    def test_a_failed_install_clears_a_stale_stage_and_leaves_none(self):
        prefix = self._install_v1()
        (prefix / ".staging" / "install.killed").mkdir(parents=True)
        v2 = self.asset("2.28.1")
        write_checksums(v2.parent / "checksums.txt", {v2.name: "0" * 64})
        result = self.install(v2)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.build_version(prefix), "2.28.0")
        self.assertFalse((prefix / ".staging").exists())
        self.assertEqual(sorted(os.listdir(prefix.parent)), ["ldm"])

    def test_the_upgrade_folder_beside_the_stage_is_left_for_ldm_upgrade(self):
        # `ldm upgrade` runs the installer from <prefix>/.staging/upgrade-*,
        # with --checksums in that folder: clearing stale stages must not
        # take it, or the checksums go before they are read.
        prefix = self._install_v1()
        upgrade = prefix / ".staging" / "upgrade-abc"
        upgrade.mkdir(parents=True)
        v2 = self.asset("2.28.1")
        staged = upgrade / "checksums.txt"
        staged.write_bytes(self.checksums_for(v2).read_bytes())
        self.assert_ok(self.run_sh("--archive", v2, "--checksums", staged))
        self.assertEqual(self.build_version(prefix), "2.28.1")
        # It went with the previous install, as it does in a real upgrade.
        self.assertFalse((prefix / ".staging").exists())
        self.assertEqual(sorted(os.listdir(prefix.parent)), ["ldm"])

    def test_a_failed_swap_of_a_fresh_install_leaves_nothing(self):
        archive = self.asset()
        self.checksums_for(archive)
        result = self.install(archive, env={"LDM_INSTALL_TEST_FAIL_SWAP": "1"})
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("restored", result.stderr)
        self.assertEqual(os.listdir(self.home / "liferay"), [])

    # --- PATH --------------------------------------------------------------

    def test_zsh_profile_block_is_added_once(self):
        zshrc = self.home / ".zshrc"
        zshrc.write_text("# my settings\nalias ll='ls -l'\n")
        archive = self.asset()
        self.checksums_for(archive)
        self.assert_ok(self.install(archive))
        self.assert_ok(self.install(archive))
        text = zshrc.read_text()
        self.assertTrue(text.startswith("# my settings\nalias ll='ls -l'\n"))
        self.assertEqual(text.count(RC_BEGIN), 1)
        bin_dir = self.home / "liferay" / "ldm" / "bin"
        self.assertIn(f'export PATH="{bin_dir}:$PATH"', text)

    def test_zsh_profile_is_created_when_missing(self):
        archive = self.asset()
        self.checksums_for(archive)
        self.assert_ok(self.install(archive))
        self.assertEqual((self.home / ".zshrc").read_text().count(RC_BEGIN), 1)

    def test_profile_block_puts_the_folder_on_path(self):
        """The block must work, not merely exist: source it and look."""
        archive = self.asset()
        self.checksums_for(archive)
        self.assert_ok(self.install(archive, shell="/bin/sh"))
        profile = self.home / ".profile"
        bin_dir = self.home / "liferay" / "ldm" / "bin"
        probe = subprocess.run(
            ["/bin/sh", "-c", '. "$1"; . "$1"; printf %s "$PATH"', "sh", str(profile)],
            capture_output=True,
            text=True,
            env={"PATH": BASE_PATH, "HOME": str(self.home)},
            check=True,
        )
        entries = probe.stdout.split(":")
        self.assertEqual(entries[0], str(bin_dir))
        # Sourcing twice does not add it twice.
        self.assertEqual(entries.count(str(bin_dir)), 1)

    def test_bash_on_macos_writes_bashrc_and_login_profile(self):
        archive = self.asset(name=MAC_ASSET)
        self.checksums_for(archive)
        result = self.install(
            archive,
            shell="/bin/bash",
            env={
                "LDM_INSTALL_TEST_UNAME_S": "Darwin",
                "LDM_INSTALL_TEST_UNAME_M": "arm64",
            },
        )
        self.assert_ok(result)
        self.assertEqual((self.home / ".bashrc").read_text().count(RC_BEGIN), 1)
        # No .bash_profile existed, so .profile is the one a login shell reads;
        # creating .bash_profile would have hidden it.
        self.assertEqual((self.home / ".profile").read_text().count(RC_BEGIN), 1)
        self.assertFalse((self.home / ".bash_profile").exists())

    def test_local_bin_on_path_gets_a_symlink_instead_of_a_profile_edit(self):
        local_bin = self.home / ".local" / "bin"
        local_bin.mkdir(parents=True)
        archive = self.asset()
        self.checksums_for(archive)
        self.assert_ok(self.install(archive, path=f"{local_bin}:{BASE_PATH}"))
        link = local_bin / "ldm"
        self.assertTrue(link.is_symlink())
        self.assertEqual(
            str(link.readlink()), str(self.home / "liferay" / "ldm" / "bin" / "ldm")
        )
        self.assertFalse((self.home / ".zshrc").exists())
        # A re-install keeps the same link.
        self.assert_ok(self.install(archive, path=f"{local_bin}:{BASE_PATH}"))
        self.assertTrue(link.is_symlink())

    def test_foreign_ldm_in_local_bin_is_left_alone(self):
        local_bin = self.home / ".local" / "bin"
        local_bin.mkdir(parents=True)
        foreign = local_bin / "ldm"
        foreign.write_text("pip console script stand-in\n")
        archive = self.asset()
        self.checksums_for(archive)
        self.assert_ok(self.install(archive, path=f"{local_bin}:{BASE_PATH}"))
        self.assertFalse(foreign.is_symlink())
        self.assertEqual(foreign.read_text(), "pip console script stand-in\n")
        self.assertEqual((self.home / ".zshrc").read_text().count(RC_BEGIN), 1)

    def test_no_path_touches_no_profile_and_no_link(self):
        local_bin = self.home / ".local" / "bin"
        local_bin.mkdir(parents=True)
        archive = self.asset()
        self.checksums_for(archive)
        self.assert_ok(
            self.install(archive, "--no-path", path=f"{local_bin}:{BASE_PATH}")
        )
        self.assertEqual(os.listdir(local_bin), [])
        self.assertEqual(
            sorted(p for p in os.listdir(self.home) if p.startswith(".")), [".local"]
        )

    def test_no_path_with_a_link_to_the_install_gives_no_path_advice(self):
        # `ldm upgrade` runs the installer with --no-path, and an upgraded
        # single-file install already has a link to the launcher at its old
        # path. Telling the user to add the folder to PATH was wrong advice.
        legacy_bin = self.home / "legacy-bin"
        legacy_bin.mkdir()
        launcher = self.home / "liferay" / "ldm" / "bin" / "ldm"
        (legacy_bin / "ldm").symlink_to(launcher)
        archive = self.asset()
        self.checksums_for(archive)
        result = self.install(archive, "--no-path", path=f"{legacy_bin}:{BASE_PATH}")
        self.assert_ok(result)
        out = result.stdout + result.stderr
        self.assertIn(
            f"'ldm' on your PATH ({legacy_bin / 'ldm'}) already runs this install.", out
        )
        self.assertNotIn("To use ldm, put", out)
        self.assertNotIn("comes first on your PATH", out)

    def test_no_path_without_ldm_on_path_still_gives_path_advice(self):
        archive = self.asset()
        self.checksums_for(archive)
        result = self.install(archive, "--no-path")
        self.assert_ok(result)
        out = result.stdout + result.stderr
        self.assertIn("To use ldm, put", out)
        self.assertNotIn("already runs this install", out)

    # --- refusals ----------------------------------------------------------

    def test_root_is_refused_before_anything_is_written(self):
        archive = self.asset()
        self.checksums_for(archive)
        result = self.install(archive, env={"LDM_INSTALL_TEST_UID": "0"})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("as root", result.stderr)
        self.assertEqual(os.listdir(self.home), [])

    def test_unsupported_platforms_are_refused(self):
        cases = [
            ({"LDM_INSTALL_TEST_UNAME_M": "riscv64"}, "Unsupported Linux architecture"),
            (
                {
                    "LDM_INSTALL_TEST_UNAME_S": "Darwin",
                    "LDM_INSTALL_TEST_UNAME_M": "ppc",
                },
                "Unsupported macOS architecture",
            ),
            ({"LDM_INSTALL_TEST_UNAME_S": "FreeBSD"}, "Unsupported operating system"),
            ({"LDM_INSTALL_TEST_LIBC": "musl"}, "musl"),
        ]
        for env, message in cases:
            with self.subTest(env=env):
                result = self.run_sh("--dry-run", env=env)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)
                self.assertEqual(os.listdir(self.home), [])

    def test_bad_version_is_refused(self):
        result = self.run_sh("--version", "latest; rm -rf /", "--dry-run")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--version", result.stderr)

    # --- sources -----------------------------------------------------------

    def test_dry_run_changes_nothing(self):
        result = self.run_sh("--dry-run", "--version", "2.28.0")
        self.assert_ok(result)
        self.assertIn(
            "releases/download/v2.28.0/ldm-linux-x86_64.tar.gz", result.stdout
        )
        self.assertEqual(os.listdir(self.home), [])

    def test_latest_is_the_default_source(self):
        result = self.run_sh("--dry-run")
        self.assert_ok(result)
        self.assertIn(
            "liferay-docker-manager/releases/latest/download/ldm-linux-x86_64.tar.gz",
            result.stdout,
        )

    def test_runs_when_piped_to_sh(self):
        """The documented `curl ... | sh -s -- <options>` form."""
        archive = self.asset()
        self.checksums_for(archive)
        result = self.run_sh(
            "--archive",
            archive,
            "--checksums",
            archive.parent / "checksums.txt",
            stdin_script=True,
        )
        self.assert_ok(result)
        self.assertTrue((self.home / "liferay" / "ldm" / "bin" / "ldm").is_file())

    @unittest.skipUnless(
        shutil.which("curl", path=BASE_PATH), "curl is not on the base PATH"
    )
    def test_downloads_from_base_url(self):
        archive = self.asset()
        self.checksums_for(archive)
        result = self.run_sh("--base-url", archive.parent.as_uri())
        self.assert_ok(result)
        self.assertIn("Verified SHA-256", result.stdout)
        self.assertEqual(self.build_version(self.home / "liferay" / "ldm"), "2.28.0")

    @unittest.skipUnless(
        shutil.which("curl", path=BASE_PATH), "curl is not on the base PATH"
    )
    def test_downloaded_checksum_mismatch_is_refused(self):
        archive = self.asset()
        write_checksums(archive.parent / "checksums.txt", {archive.name: "f" * 64})
        result = self.run_sh("--base-url", archive.parent.as_uri())
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Checksum mismatch", result.stderr)
        self.assertFalse((self.home / "liferay" / "ldm").exists())


def _pwsh() -> str | None:
    return shutil.which("pwsh") or shutil.which("powershell")


@unittest.skipUnless(
    _pwsh(), "pwsh/powershell is not on PATH; install.ps1 cannot be exercised here"
)
class TestInstallPs1(_InstallerTestBase):
    def setUp(self):
        super().setUp()
        self.user_path_file = Path(self._tmp.name) / "user-path.txt"
        self.pwsh_home = Path(self._tmp.name) / "pwsh-home"
        self.pwsh_home.mkdir()

    def asset(self, version="2.28.0", **kwargs) -> Path:
        sub = self.dist / version
        sub.mkdir(exist_ok=True)
        archive = build_zip(sub / WINDOWS_ASSET, version, **kwargs)
        write_checksums(sub / "checksums.txt", {WINDOWS_ASSET: _sha256(archive)})
        return archive

    def run_ps1(self, *args, env=None):
        full_env = dict(os.environ)
        for key in list(full_env):
            if key.startswith("LDM_INSTALL_"):
                del full_env[key]
        full_env.update(
            {
                # pwsh writes its own caches under HOME; the installer uses
                # USERPROFILE, so the two are kept apart to observe it alone.
                "HOME": str(self.pwsh_home),
                "USERPROFILE": str(self.home),
                "LDM_INSTALL_SKIP_RUN_CHECK": "1",
                "LDM_INSTALL_TEST_PLATFORM": "windows",
                "LDM_INSTALL_TEST_ARCH": "AMD64",
                "LDM_INSTALL_TEST_ADMIN": "0",
                "LDM_INSTALL_TEST_USER_PATH_FILE": str(self.user_path_file),
            }
        )
        full_env.update(env or {})
        return subprocess.run(
            [
                _pwsh() or "pwsh",
                "-NoProfile",
                "-NonInteractive",
                "-File",
                str(INSTALL_PS1),
                *map(str, args),
            ],
            capture_output=True,
            text=True,
            env=full_env,
            cwd=str(self.home),
            timeout=120,
            check=False,
        )

    def install(self, archive: Path, *extra, **kwargs):
        return self.run_ps1(
            "-Archive",
            archive,
            "-Checksums",
            archive.parent / "checksums.txt",
            *extra,
            **kwargs,
        )

    def assert_ok(self, result):
        self.assertEqual(
            result.returncode, 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        )

    def build_version(self, prefix: Path) -> str:
        return json.loads((prefix / "BUILD.json").read_text())["ldm"]

    def test_installs_and_puts_the_folder_first_on_the_user_path_once(self):
        self.user_path_file.write_text(r"C:\Tools;C:\Users\me\bin")
        archive = self.asset()
        self.assert_ok(self.install(archive))
        self.assert_ok(self.install(archive))
        prefix = self.home / "liferay" / "ldm"
        self.assertTrue((prefix / "ldm.exe").is_file())
        self.assertTrue((prefix / "_internal").is_dir())
        entries = self.user_path_file.read_text().split(";")
        self.assertEqual(entries[0], str(prefix))
        self.assertEqual(entries.count(str(prefix)), 1)
        self.assertEqual(entries[1:], [r"C:\Tools", r"C:\Users\me\bin"])
        self.assertEqual(self.leftovers(prefix.parent), [])

    def test_installs_when_get_filehash_is_unavailable(self):
        """Windows PowerShell 5.1 started from PowerShell 7 -- as `ldm upgrade`
        starts its updater -- can load PowerShell 7's copy of
        Microsoft.PowerShell.Utility, which has no Get-FileHash. The installer
        must verify the checksum without it."""
        archive = self.asset()
        # Expand-Archive too (LDM-#2797, pre.2): PowerShell 7's copy of the
        # module fails in 5.1 with "Cannot find an overload for
        # ExtractToDirectory and the argument count: 3".
        command = (
            "function global:Get-FileHash { throw "
            "\"The term 'Get-FileHash' is not recognized\" }; "
            "function global:Expand-Archive { throw "
            '\'Cannot find an overload for "ExtractToDirectory" '
            'and the argument count: "3".\' }; '
            f"& '{INSTALL_PS1}' -Archive '{archive}' "
            f"-Checksums '{archive.parent / 'checksums.txt'}'"
        )
        full_env = dict(os.environ)
        for key in list(full_env):
            if key.startswith("LDM_INSTALL_"):
                del full_env[key]
        full_env.update(
            {
                "HOME": str(self.pwsh_home),
                "USERPROFILE": str(self.home),
                "LDM_INSTALL_SKIP_RUN_CHECK": "1",
                "LDM_INSTALL_TEST_PLATFORM": "windows",
                "LDM_INSTALL_TEST_ARCH": "AMD64",
                "LDM_INSTALL_TEST_ADMIN": "0",
                "LDM_INSTALL_TEST_USER_PATH_FILE": str(self.user_path_file),
            }
        )
        result = subprocess.run(
            [_pwsh() or "pwsh", "-NoProfile", "-NonInteractive", "-Command", command],
            capture_output=True,
            text=True,
            env=full_env,
            cwd=str(self.home),
            timeout=120,
            check=False,
        )
        self.assert_ok(result)
        self.assertIn("Verified SHA-256", result.stdout + result.stderr)
        self.assertTrue((self.home / "liferay" / "ldm" / "ldm.exe").is_file())

    def test_a_tampered_archive_is_still_refused(self):
        archive = self.asset()
        with archive.open("ab") as f:
            f.write(b"tampered")
        result = self.install(archive)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Checksum mismatch", result.stdout + result.stderr)

    def test_no_path_upgrade_with_the_install_on_path_gives_no_path_advice(self):
        # `ldm upgrade` re-runs the installer with -NoPath over an install that
        # is already on PATH; telling the user to add it was wrong advice.
        archive = self.asset()
        self.assert_ok(self.install(archive))
        prefix = self.home / "liferay" / "ldm"
        # The script reads $env:Path. Windows matches names case-insensitively;
        # pwsh elsewhere does not, so set the spelling it reads there.
        path_var = "PATH" if os.name == "nt" else "Path"
        result = self.install(archive, "-NoPath", env={path_var: str(prefix)})
        self.assert_ok(result)
        out = result.stdout + result.stderr
        self.assertIn(
            f"'ldm' on your PATH ({prefix / 'ldm.exe'}) already runs this install.", out
        )
        self.assertNotIn("To use ldm, put", out)

    def test_no_path_without_the_install_on_path_still_gives_path_advice(self):
        result = self.install(self.asset(), "-NoPath")
        self.assert_ok(result)
        out = result.stdout + result.stderr
        self.assertIn("To use ldm, put", out)
        self.assertNotIn("already runs this install", out)

    def test_existing_uppercase_liferay_is_reused_never_renamed(self):
        upper = self.home / "Liferay"
        upper.mkdir()
        (upper / "keep.txt").write_text("mine")
        result = self.install(self.asset())
        self.assert_ok(result)
        names = os.listdir(self.home)
        self.assertIn("Liferay", names)
        self.assertNotIn("liferay", names)
        self.assertTrue((upper / "ldm" / "ldm.exe").is_file())
        # On a case-insensitive disk the folder alone cannot tell the two
        # spellings apart; the user PATH entry can.
        self.assertEqual(
            self.user_path_file.read_text().split(";")[0], str(upper / "ldm")
        )

    def test_checksum_mismatch_is_refused_and_existing_install_kept(self):
        self.assert_ok(self.install(self.asset("2.28.0", marker="only-in-v1")))
        prefix = self.home / "liferay" / "ldm"
        v2 = self.asset("2.28.1")
        write_checksums(v2.parent / "checksums.txt", {WINDOWS_ASSET: "0" * 64})
        result = self.install(v2)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Checksum mismatch", result.stdout + result.stderr)
        self.assertEqual(self.build_version(prefix), "2.28.0")
        self.assertEqual(self.leftovers(prefix.parent), [])

    def test_missing_checksum_entry_is_refused(self):
        v1 = self.asset()
        write_checksums(
            v1.parent / "checksums.txt", {"ldm-linux-x86_64.tar.gz": "0" * 64}
        )
        result = self.install(v1)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no entry for ldm-windows.zip", result.stdout + result.stderr)
        self.assertFalse((self.home / "liferay" / "ldm").exists())

    def test_reinstall_replaces_the_folder_and_leaves_no_backup(self):
        self.assert_ok(self.install(self.asset("2.28.0", marker="only-in-v1")))
        prefix = self.home / "liferay" / "ldm"
        self.assert_ok(self.install(self.asset("2.28.1")))
        self.assertEqual(self.build_version(prefix), "2.28.1")
        self.assertFalse((prefix / "only-in-v1").exists())
        self.assertEqual(sorted(os.listdir(prefix.parent)), ["ldm"])

    def test_failed_swap_restores_the_previous_install(self):
        self.assert_ok(self.install(self.asset("2.28.0", marker="only-in-v1")))
        prefix = self.home / "liferay" / "ldm"
        result = self.install(
            self.asset("2.28.1"), env={"LDM_INSTALL_TEST_FAIL_SWAP": "1"}
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("restored", result.stdout + result.stderr)
        self.assertEqual(self.build_version(prefix), "2.28.0")
        self.assertTrue((prefix / "only-in-v1").is_file())
        self.assertEqual(sorted(os.listdir(prefix.parent)), ["ldm"])

    # --- staging inside the install (LDM-#2787) ----------------------------

    def test_a_prefix_holding_only_an_interrupted_stage_is_installed_into(self):
        prefix = self.home / "liferay" / "ldm"
        stale = prefix / ".staging" / "install.killed"
        stale.mkdir(parents=True)
        (stale / WINDOWS_ASSET).write_text("half a download")
        self.assert_ok(self.install(self.asset()))
        self.assertEqual(self.build_version(prefix), "2.28.0")
        self.assertFalse((prefix / ".staging").exists())
        self.assertEqual(sorted(os.listdir(prefix.parent)), ["ldm"])

    def test_a_failed_install_clears_a_stale_stage_and_leaves_none(self):
        self.assert_ok(self.install(self.asset("2.28.0")))
        prefix = self.home / "liferay" / "ldm"
        (prefix / ".staging" / "install.killed").mkdir(parents=True)
        v2 = self.asset("2.28.1")
        write_checksums(v2.parent / "checksums.txt", {WINDOWS_ASSET: "0" * 64})
        result = self.install(v2)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.build_version(prefix), "2.28.0")
        self.assertFalse((prefix / ".staging").exists())
        self.assertEqual(sorted(os.listdir(prefix.parent)), ["ldm"])

    def test_the_upgrade_folder_beside_the_stage_is_left_for_ldm_upgrade(self):
        self.assert_ok(self.install(self.asset("2.28.0")))
        prefix = self.home / "liferay" / "ldm"
        upgrade = prefix / ".staging" / "upgrade-abc"
        upgrade.mkdir(parents=True)
        v2 = self.asset("2.28.1")
        staged = upgrade / "checksums.txt"
        staged.write_bytes((v2.parent / "checksums.txt").read_bytes())
        self.assert_ok(self.run_ps1("-Archive", v2, "-Checksums", staged, "-NoPath"))
        self.assertEqual(self.build_version(prefix), "2.28.1")
        self.assertFalse((prefix / ".staging").exists())
        self.assertEqual(sorted(os.listdir(prefix.parent)), ["ldm"])

    def test_a_failed_swap_of_a_fresh_install_leaves_nothing(self):
        result = self.install(self.asset(), env={"LDM_INSTALL_TEST_FAIL_SWAP": "1"})
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("restored", result.stdout + result.stderr)
        self.assertEqual(os.listdir(self.home / "liferay"), [])

    def test_administrator_is_refused_before_anything_is_written(self):
        result = self.install(self.asset(), env={"LDM_INSTALL_TEST_ADMIN": "1"})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Administrator", result.stdout + result.stderr)
        self.assertEqual(os.listdir(self.home), [])
        self.assertFalse(self.user_path_file.exists())

    def test_unsupported_architecture_is_refused(self):
        result = self.run_ps1("-DryRun", env={"LDM_INSTALL_TEST_ARCH": "x86"})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(
            "Unsupported processor architecture", result.stdout + result.stderr
        )

    def test_no_path_leaves_the_user_path_alone(self):
        self.assert_ok(self.install(self.asset(), "-NoPath"))
        self.assertFalse(self.user_path_file.exists())

    def test_dry_run_changes_nothing(self):
        result = self.run_ps1("-DryRun", "-Version", "2.28.0")
        self.assert_ok(result)
        self.assertIn("releases/download/v2.28.0/ldm-windows.zip", result.stdout)
        self.assertEqual(os.listdir(self.home), [])


class TestInstallerParity(unittest.TestCase):
    """install.sh and install.ps1 must offer the same options and hooks."""

    SH_TO_PS: ClassVar[dict[str, str]] = {
        "--version": "Version",
        "--archive": "Archive",
        "--checksums": "Checksums",
        "--base-url": "BaseUrl",
        "--prefix": "Prefix",
        "--no-path": "NoPath",
        "--dry-run": "DryRun",
    }

    def setUp(self):
        self.sh = INSTALL_SH.read_text()
        self.ps1 = INSTALL_PS1.read_text()

    def test_every_option_has_a_twin(self):
        sh_options = set(re.findall(r"^\s+(--[a-z-]+)\)", self.sh, re.MULTILINE))
        self.assertEqual(sh_options, set(self.SH_TO_PS))
        param_block = self.ps1.split("param(", 1)[1].split(")\n", 1)[0]
        ps_params = set(re.findall(r"\$([A-Za-z]+)", param_block))
        self.assertEqual(ps_params, set(self.SH_TO_PS.values()))

    def test_shared_environment_hooks(self):
        for name in ("LDM_INSTALL_SKIP_RUN_CHECK", "LDM_INSTALL_TEST_FAIL_SWAP"):
            with self.subTest(name=name):
                self.assertIn(name, self.sh)
                self.assertIn(name, self.ps1)

    def test_same_release_source_and_install_folder(self):
        releases = "https://github.com/peterrichards-lr/liferay-docker-manager/releases"
        for text in (self.sh, self.ps1):
            self.assertIn(releases, text)
            self.assertIn("/latest/download", text)
            self.assertIn("checksums.txt", text)
        self.assertIn("ldm-windows.zip", self.ps1)
        for asset in (
            "ldm-macos-arm64.tar.gz",
            "ldm-macos-x86_64.tar.gz",
            "ldm-linux-x86_64.tar.gz",
            "ldm-linux-aarch64.tar.gz",
        ):
            self.assertIn(asset, self.sh)

    def test_neither_uses_sudo_or_elevation(self):
        # A sudo in command position; the refusal message may say "sudo".
        self.assertIsNone(
            re.search(r"^\s*(sudo|\$SUDO)\b|(\||&&|;)\s*sudo\s", self.sh, re.MULTILINE)
        )
        self.assertNotIn("-Verb RunAs", self.ps1)

    def test_powershell_half_is_ascii(self):
        self.assertTrue(INSTALL_PS1.read_bytes().isascii())


if __name__ == "__main__":
    unittest.main()

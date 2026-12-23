"""`ldm upgrade` through the release's installer (LDM-#2510).

Nothing here downloads, and no installer or sudo is run: the download, the
installer subprocess and `os.system` are all replaced. What is asserted is the
part this module owns -- which installer is trusted, how it is called for an
upgrade versus a migration, and how the old single-file install is pointed at
the new one.
"""

import base64
import contextlib
import hashlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from ldm_core import privileged
from ldm_core.diagnostics import install_upgrade as iu
from ldm_core.diagnostics import upgrade as up
from ldm_core.tests.test_install_layout import make_standalone


class TheLiferayFolderIsReusedNotRenamed(unittest.TestCase):
    def test_exact_existing_and_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            self.assertEqual(iu.liferay_dir(home), home / "liferay")
            (home / "Liferay").mkdir()
            self.assertEqual(iu.liferay_dir(home).name, "Liferay")
            # A file of that name is not a folder to install into.
            (home / "LIFERAY.txt").write_text("")
            self.assertEqual(iu.liferay_dir(home).name, "Liferay")


class OnlyAMatchingInstallerIsRun(unittest.TestCase):
    def test_checksum_lookup(self):
        text = "aa  ldm-linux\nBB *install.sh\ncc  other/install.sh.bak\n"
        self.assertEqual(iu.checksum_for(text, "install.sh"), "bb")
        self.assertIsNone(iu.checksum_for(text, "install.ps1"))
        self.assertIsNone(iu.checksum_for(text + "dd  install.sh\n", "install.sh"))

    def _fetch(self, body, recorded):
        def download(url, dest):
            if url.endswith("checksums.txt"):
                dest.write_text(f"{recorded}  install.sh\n")
            else:
                dest.write_bytes(body)

        def die(message, *_a, **_k):
            raise SystemExit(message)

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(iu, "_download", side_effect=download),
            patch.object(iu.UI, "die", side_effect=die),
        ):
            return iu.fetch_verified_installer("2.28.0", Path(tmp), windows=False)

    def test_a_tampered_installer_is_refused(self):
        body = b"#!/bin/sh\necho installer\n"
        with self.assertRaises(SystemExit) as ctx:
            self._fetch(body, hashlib.sha256(b"something else").hexdigest())
        self.assertIn("does not match", str(ctx.exception.code))

    def test_a_matching_installer_is_returned(self):
        body = b"#!/bin/sh\necho installer\n"
        installer, checksums = self._fetch(body, hashlib.sha256(body).hexdigest())
        self.assertEqual(installer.name, "install.sh")
        self.assertEqual(checksums.name, "checksums.txt")

    def test_releases_from_2_28_publish_the_installer(self):
        for version, expected in (
            ("2.27.7", False),
            ("v2.28.0-pre.1", True),
            ("2.28.0", True),
            ("3.0.0", True),
            ("nonsense", False),
        ):
            with self.subTest(version=version):
                self.assertEqual(iu.publishes_installer(version), expected)


class TheInstallerIsCalledForTheCase(unittest.TestCase):
    def test_upgrade_keeps_the_folder_and_path(self):
        argv = iu.installer_argv(
            Path("/t/install.sh"), Path("/t/c.txt"), "2.28.1", Path("/h/liferay/ldm")
        )
        self.assertEqual(
            argv,
            [
                "/bin/sh", "/t/install.sh", "--version", "v2.28.1",
                "--checksums", "/t/c.txt",
                "--prefix", "/h/liferay/ldm", "--no-path",
            ],
        )  # fmt: skip

    def setUp(self):
        # Every case stages in <prefix>/.staging (LDM-#2787), so the prefix
        # must be a real folder of the test's own, never the real home's.
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, self.tmp)
        self.prefix = self.tmp / "liferay" / "ldm"

    def _run_posix(self, standalone, legacy):
        calls = []

        def fetch(version, workdir, windows):
            return workdir / "install.sh", workdir / "checksums.txt"

        def run(argv, check, timeout):
            calls.append(argv)
            return SimpleNamespace(returncode=0)

        with (
            patch.object(iu, "fetch_verified_installer", side_effect=fetch),
            patch.object(iu.subprocess, "run", side_effect=run),
            patch.object(iu, "default_prefix", return_value=self.prefix),
            patch.object(iu, "link_legacy_binary", return_value=True) as link,
        ):
            self.assertTrue(iu.upgrade_posix("2.28.0", standalone, legacy, True))
        return calls[0], link

    def test_an_upgrade_never_touches_path_or_an_old_binary(self):
        argv, link = self._run_posix(self.prefix, None)
        self.assertEqual(argv[-3:], ["--prefix", str(self.prefix), "--no-path"])
        link.assert_not_called()

    def test_a_migration_installs_into_liferay_ldm_and_links_the_old_file(self):
        argv, link = self._run_posix(None, Path("/usr/local/bin/ldm"))
        self.assertEqual(argv[-2:], ["--prefix", str(self.prefix)])
        self.assertNotIn("--no-path", argv)
        link.assert_called_once_with(
            Path("/usr/local/bin/ldm"), self.prefix / "bin" / "ldm", True
        )

    def test_a_stalled_installer_is_stopped_and_links_nothing(self):
        def run(argv, check, timeout):
            self.assertEqual(timeout, iu.INSTALLER_TIMEOUT)
            raise iu.subprocess.TimeoutExpired(argv, timeout)

        with (
            patch.object(
                iu,
                "fetch_verified_installer",
                return_value=(Path("/t/install.sh"), Path("/t/c")),
            ),
            patch.object(iu.subprocess, "run", side_effect=run),
            patch.object(iu, "default_prefix", return_value=self.prefix),
            patch.object(iu, "link_legacy_binary") as link,
            patch.object(iu.UI, "error") as error,
        ):
            self.assertFalse(
                iu.upgrade_posix("2.28.0", None, Path("/usr/local/bin/ldm"), True)
            )
        link.assert_not_called()
        self.assertIn("LDM is unchanged", error.call_args[0][0])

    def test_a_failed_install_reports_and_links_nothing(self):
        with (
            patch.object(
                iu,
                "fetch_verified_installer",
                return_value=(Path("/t/install.sh"), Path("/t/c")),
            ),
            patch.object(
                iu.subprocess, "run", return_value=SimpleNamespace(returncode=1)
            ),
            patch.object(iu, "default_prefix", return_value=self.prefix),
            patch.object(iu, "link_legacy_binary") as link,
            patch.object(iu.UI, "error") as error,
        ):
            self.assertFalse(
                iu.upgrade_posix("2.28.0", None, Path("/usr/local/bin/ldm"), True)
            )
        link.assert_not_called()
        self.assertIn("LDM is unchanged", error.call_args[0][0])


@unittest.skipIf(sys.platform == "win32", "POSIX symlinks")
class TheOldBinaryBecomesALink(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, self.tmp)
        self.legacy = self.tmp / "usr-local-bin" / "ldm"
        self.legacy.parent.mkdir()
        self.legacy.write_text("old zipapp")  # never run
        self.launcher = self.tmp / "liferay" / "ldm" / "bin" / "ldm"
        self.launcher.parent.mkdir(parents=True)
        self.launcher.write_text("#!/bin/sh\n")
        privileged.reset()
        self.addCleanup(privileged.reset)

    def test_a_writable_folder_needs_no_sudo(self):
        with patch.object(iu.os, "system", side_effect=AssertionError("sudo")):
            self.assertTrue(
                iu.link_legacy_binary(self.legacy, self.launcher, non_interactive=True)
            )
        self.assertTrue(self.legacy.is_symlink())
        self.assertEqual(self.legacy.readlink(), self.launcher)
        self.assertEqual([p.name for p in self.legacy.parent.iterdir()], ["ldm"])

    def test_root_owned_non_interactive_hands_over_one_sudo_ln(self):
        with (
            patch.object(iu.os, "replace", side_effect=PermissionError),
            patch.object(iu.os, "system", side_effect=AssertionError("prompted")),
            patch("builtins.print"),
            patch.object(privileged.UI, "error"),
            patch.object(privileged.UI, "_print"),
            self.assertRaises(SystemExit) as ctx,
        ):
            iu.link_legacy_binary(self.legacy, self.launcher, non_interactive=True)
        self.assertEqual(ctx.exception.code, privileged.PRIVILEGED_STEP_EXIT_CODE)
        self.assertEqual(self.legacy.read_text(), "old zipapp")
        self.assertEqual(
            [p.name for p in self.legacy.parent.iterdir()], ["ldm"], "staged link left"
        )

    def test_root_owned_interactive_asks_once(self):
        with (
            patch.object(iu.os, "replace", side_effect=PermissionError),
            patch.object(iu.os, "system", return_value=0) as system,
            patch.object(iu.UI, "info"),
        ):
            self.assertTrue(
                iu.link_legacy_binary(self.legacy, self.launcher, non_interactive=False)
            )
        system.assert_called_once()
        cmd = system.call_args[0][0]
        self.assertTrue(cmd.startswith("sudo ln -sfn "), cmd)
        self.assertIn(str(self.launcher), cmd)

    def test_declining_leaves_the_old_install_working(self):
        with (
            patch.object(iu.os, "replace", side_effect=PermissionError),
            patch.object(iu.os, "system", return_value=256),
            patch.object(iu.UI, "info"),
            patch.object(iu.UI, "warning") as warning,
            patch("builtins.print"),
        ):
            self.assertFalse(
                iu.link_legacy_binary(self.legacy, self.launcher, non_interactive=False)
            )
        self.assertEqual(self.legacy.read_text(), "old zipapp")
        warning.assert_called_once()


class TheWindowsUpdaterRunsAfterExit(unittest.TestCase):
    def test_upgrade_script(self):
        script = iu.windows_script(
            4242,
            Path(r"C:\Temp\ldm-upgrade-x\install.ps1"),
            Path(r"C:\Temp\ldm-upgrade-x\checksums.txt"),
            "2.28.0",
            Path(r"C:\Users\o'neil\liferay\ldm"),
            None,
        )
        self.assertIn("Wait-Process -Id 4242", script)
        self.assertLess(script.index("Wait-Process"), script.index("-Version"))
        self.assertIn(r"-Prefix 'C:\Users\o''neil\liferay\ldm' -NoPath", script)
        self.assertNotIn("Remove-Item -LiteralPath 'C:\\Users", script)
        self.assertTrue(script.isascii())

    def test_migration_leaves_a_shim_where_the_old_exe_was(self):
        """v2.28.0-pre.2: deleting the old ldm.exe left 'ldm' unknown in every
        terminal already open, whose PATH predates the new folder. The old
        name now becomes an ldm.cmd that runs the new install."""
        from pathlib import PureWindowsPath as W

        script = iu.windows_script(
            1,
            W(r"C:\T\install.ps1"),
            W(r"C:\T\checksums.txt"),
            "2.28.0",
            None,
            W(r"C:\Users\me\bin\ldm.exe"),
            migrate_to=W(r"C:\Users\o'neil 100%\liferay\ldm"),
        )
        self.assertIn(r"-Prefix 'C:\Users\o''neil 100%\liferay\ldm'", script)
        self.assertNotIn("-NoPath", script)
        shim = script.index(r"Set-Content -LiteralPath 'C:\Users\me\bin\ldm.cmd'")
        removal = script.index(r"Remove-Item -LiteralPath 'C:\Users\me\bin\ldm.exe'")
        self.assertLess(shim, removal, "the shim must exist before the exe goes")
        self.assertIn(r"""'"C:\Users\o''neil 100%%\liferay\ldm\ldm.exe" %*'""", script)
        self.assertIn("exit /b %ERRORLEVEL%", script)
        # Both only once the install has succeeded.
        self.assertLess(script.index("if ($ok) {"), shim)
        self.assertTrue(script.isascii())

    def test_a_single_file_upgrade_migrates_to_liferay_ldm(self):
        seen = {}
        prefix = self._tmp() / "liferay" / "ldm"

        def script(*_args, **kwargs):
            seen.update(kwargs)
            return "Write-Host x"

        with (
            patch.object(
                iu,
                "fetch_verified_installer",
                return_value=(Path("/t/install.ps1"), Path("/t/c.txt")),
            ),
            patch.object(iu, "windows_script", side_effect=script),
            patch.object(iu, "default_prefix", return_value=prefix),
            patch.object(iu.subprocess, "Popen"),
            patch.object(iu.UI, "success"),
            self.assertRaises(SystemExit),
        ):
            iu.upgrade_windows("2.28.0", None, Path("/old/ldm.exe"))
        self.assertEqual(seen["migrate_to"], prefix)

    def _tmp(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, tmp)
        return tmp

    def test_an_in_place_upgrade_writes_no_shim(self):
        from pathlib import PureWindowsPath as W

        script = iu.windows_script(
            1, W(r"C:\T\install.ps1"), W(r"C:\T\c.txt"), "2.28.1",
            W(r"C:\Users\me\liferay\ldm"), None,
        )  # fmt: skip
        self.assertNotIn("Set-Content", script)
        self.assertIn("-NoPath", script)

    def test_encoded_command_round_trips(self):
        script = "Write-Host 'a \"b\"'\r\n"
        self.assertEqual(
            base64.b64decode(iu.encoded_command(script)).decode("utf-16-le"), script
        )


class RunUpgradeChoosesTheInstaller(unittest.TestCase):
    """The wiring in run_upgrade, driven through it with --repair."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, self.tmp)

    def _handler(self):
        handler = MagicMock()
        handler.manager.non_interactive = True
        handler.manager.args = SimpleNamespace(
            repair=True, pre_release=False, version=None, force=False
        )
        return handler

    def _die(self, message, *_a, **_k):
        raise SystemExit(message)

    def _no_single_file_download(self):
        return patch.object(
            up.tempfile,
            "mkstemp",
            side_effect=AssertionError("took the single-file download path"),
        )

    def test_a_standalone_install_upgrades_its_own_folder(self):
        root = make_standalone(self.tmp)
        main_py = root / "python/lib/python3.13/site-packages/ldm_core/__main__.py"
        with (
            patch.multiple(
                sys,
                executable=str(root / "python" / "bin" / "python3"),
                argv=[str(main_py), "upgrade"],
                create=True,
            ),
            patch.object(sys, "frozen", False, create=True),
            patch.object(up, "VERSION", "2.28.0"),
            patch.object(up.platform, "system", return_value="Linux"),
            patch.object(iu, "upgrade_posix", return_value=True) as posix,
            patch.object(up.UI, "success"),
            self._no_single_file_download(),
        ):
            up.run_upgrade(self._handler())
        posix.assert_called_once_with("2.28.0", root.resolve(), None, True)

    def test_a_standalone_install_will_not_go_below_2_28(self):
        root = make_standalone(self.tmp)
        main_py = root / "python/lib/python3.13/site-packages/ldm_core/__main__.py"
        with (
            patch.multiple(
                sys,
                executable=str(root / "python" / "bin" / "python3"),
                argv=[str(main_py), "upgrade"],
                create=True,
            ),
            patch.object(sys, "frozen", False, create=True),
            patch.object(up, "VERSION", "2.27.7"),
            patch.object(up.UI, "die", side_effect=self._die),
            patch.object(iu, "upgrade_posix", side_effect=AssertionError("ran")),
            self._no_single_file_download(),
            self.assertRaises(SystemExit) as ctx,
        ):
            up.run_upgrade(self._handler())
        self.assertIn("predates the self-contained builds", str(ctx.exception.code))

    def test_a_single_file_install_moving_to_2_28_is_migrated(self):
        zipapp = self.tmp / "usr-local-bin" / "ldm"
        zipapp.parent.mkdir()
        zipapp.write_text("zipapp")  # never run
        with (
            patch.multiple(
                sys, executable="/usr/bin/python3", argv=[str(zipapp)], create=True
            ),
            patch.object(sys, "frozen", False, create=True),
            patch.object(up, "VERSION", "2.28.0"),
            patch.object(up.platform, "system", return_value="Darwin"),
            patch.object(iu, "upgrade_posix", return_value=True) as posix,
            patch.object(up.UI, "success"),
            self._no_single_file_download(),
        ):
            up.run_upgrade(self._handler())
        posix.assert_called_once_with("2.28.0", None, zipapp.resolve(), True)

    def test_windows_hands_over_to_the_updater_window(self):
        exe_dir = self.tmp / "liferay" / "ldm"
        (exe_dir / "_internal").mkdir(parents=True)
        exe = exe_dir / "ldm.exe"
        exe.write_text("")  # never run
        with (
            patch.multiple(sys, executable=str(exe), argv=["ldm"], create=True),
            patch.object(sys, "frozen", True, create=True),
            patch.object(up, "VERSION", "2.28.0"),
            patch.object(up.platform, "system", return_value="Windows"),
            patch.object(iu, "upgrade_windows", side_effect=SystemExit(0)) as windows,
            patch.object(iu, "upgrade_posix", side_effect=AssertionError("posix")),
            self._no_single_file_download(),
            self.assertRaises(SystemExit),
        ):
            up.run_upgrade(self._handler())
        windows.assert_called_once_with("2.28.0", exe_dir.resolve(), None)


def _system_temp_is_off_limits():
    """Fails the test the moment anything asks for the system temp folder.

    Every tempfile function that is not given dir= -- mkstemp, mkdtemp,
    TemporaryDirectory, NamedTemporaryFile -- looks it up through
    gettempdir(), so this catches them all (LDM-#2787).
    """
    return patch.object(
        tempfile,
        "gettempdir",
        side_effect=AssertionError("the system temp folder was used"),
    )


class NothingIsStagedInTheSystemTempFolder(unittest.TestCase):
    """LDM-#2787: endpoint protection may quarantine files in /tmp or %TEMP%,
    so every upgrade download is staged in <install>/.staging instead."""

    BODY = b"#!/bin/sh\necho installer\n"

    def setUp(self):
        # Resolved: the upgrade resolves the binary's path (/var -> /private/var).
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(__import__("shutil").rmtree, self.tmp)
        self.prefix = self.tmp / "liferay" / "ldm"

    def _download(self, name):
        digest = hashlib.sha256(self.BODY).hexdigest()

        def download(url, dest):
            if url.endswith("checksums.txt"):
                dest.write_text(f"{digest}  {name}\n")
            else:
                dest.write_bytes(self.BODY)

        return patch.object(iu, "_download", side_effect=download)

    def _assert_staged(self, installer: Path):
        self.assertTrue(installer.is_file(), "the installer is not where it runs from")
        self.assertEqual(installer.parent.parent, self.prefix / ".staging")
        self.assertTrue(installer.parent.name.startswith("upgrade-"))
        self.assertTrue((installer.parent / "checksums.txt").is_file())

    def test_posix_upgrade_runs_the_installer_from_the_install_folder(self):
        self.prefix.mkdir(parents=True)
        (self.prefix / "BUILD.json").write_text("{}")
        stale = self.prefix / ".staging" / "upgrade-interrupted"
        stale.mkdir(parents=True)
        (stale / "install.sh").write_text("left by a killed upgrade")
        seen = []

        def run(argv, check, timeout):
            installer = Path(argv[1])
            self._assert_staged(installer)
            self.assertEqual(
                argv[argv.index("--checksums") + 1],
                str(installer.parent / "checksums.txt"),
            )
            seen.append(installer)
            return SimpleNamespace(returncode=0)

        with (
            _system_temp_is_off_limits(),
            self._download("install.sh"),
            patch.object(iu.subprocess, "run", side_effect=run),
        ):
            self.assertTrue(iu.upgrade_posix("2.28.1", self.prefix, None, True))
        self.assertEqual(len(seen), 1)
        self.assertFalse(stale.exists(), "a stale upgrade folder was left in the way")
        self.assertFalse((self.prefix / ".staging").exists())
        self.assertTrue((self.prefix / "BUILD.json").is_file())

    def test_a_failed_migration_leaves_no_staging_and_no_empty_install(self):
        def run(argv, check, timeout):
            self._assert_staged(Path(argv[1]))
            return SimpleNamespace(returncode=1)

        with (
            _system_temp_is_off_limits(),
            self._download("install.sh"),
            patch.object(iu.subprocess, "run", side_effect=run),
            patch.object(iu, "default_prefix", return_value=self.prefix),
            patch.object(iu.UI, "error"),
        ):
            self.assertFalse(
                iu.upgrade_posix("2.28.1", None, Path("/usr/local/bin/ldm"), True)
            )
        self.assertFalse(self.prefix.exists())
        self.assertTrue(self.prefix.parent.is_dir())

    def test_windows_upgrade_stages_the_installer_in_the_install_folder(self):
        self.prefix.mkdir(parents=True)
        (self.prefix / "ldm.exe").write_text("")  # never run
        with (
            _system_temp_is_off_limits(),
            self._download("install.ps1"),
            patch.object(iu.subprocess, "Popen") as popen,
            patch.object(iu.UI, "success"),
            self.assertRaises(SystemExit),
        ):
            iu.upgrade_windows("2.28.1", self.prefix, None)
        encoded = popen.call_args[0][0][-1]
        script = base64.b64decode(encoded).decode("utf-16-le")
        (folder,) = (self.prefix / ".staging").iterdir()
        # Left for the updater window, which runs it once this process exits.
        self._assert_staged(folder / "install.ps1")
        self.assertIn(f"& '{folder / 'install.ps1'}'", script)
        self.assertIn(f"Remove-Item -LiteralPath '{folder}' -Recurse", script)
        # The window's clean-up removes the install folder only if empty.
        self.assertNotIn(f"Remove-Item -LiteralPath '{self.prefix}' -Recurse", script)
        self.assertIn("Count -eq 0", script)

    def test_the_updater_does_not_inherit_powershell_7s_module_path(self):
        """Started from PowerShell 7, the 5.1 updater could not find
        Get-FileHash, because it loaded PowerShell 7's modules first."""
        self.prefix.mkdir(parents=True)
        (self.prefix / "ldm.exe").write_text("")  # never run
        ps7 = r"C:\Users\me\Documents\PowerShell\Modules;C:\Program Files\PowerShell\7\Modules"
        with (
            patch.dict(os.environ, {"PSModulePath": ps7, "KEEP_ME": "1"}),
            self._download("install.ps1"),
            patch.object(iu.subprocess, "Popen") as popen,
            patch.object(iu.UI, "success"),
            self.assertRaises(SystemExit),
        ):
            iu.upgrade_windows("2.28.1", self.prefix, None)
        env = popen.call_args.kwargs["env"]
        self.assertNotIn("PSMODULEPATH", {k.upper() for k in env})
        self.assertEqual(env.get("KEEP_ME"), "1")
        self.assertEqual(env.get("PYINSTALLER_RESET_ENVIRONMENT"), "1")

    def test_a_refused_windows_installer_leaves_nothing_behind(self):
        self.prefix.mkdir(parents=True)
        (self.prefix / "ldm.exe").write_text("")  # never run

        def download(url, dest):
            dest.write_text(
                "0" * 64 + "  install.ps1\n" if url.endswith(".txt") else "x"
            )

        def die(message, *_a, **_k):
            raise SystemExit(message)

        with (
            _system_temp_is_off_limits(),
            patch.object(iu, "_download", side_effect=download),
            patch.object(iu.UI, "die", side_effect=die),
            patch.object(iu.subprocess, "Popen", side_effect=AssertionError("ran")),
            self.assertRaises(SystemExit),
        ):
            iu.upgrade_windows("2.28.1", self.prefix, None)
        self.assertFalse((self.prefix / ".staging").exists())
        self.assertTrue((self.prefix / "ldm.exe").is_file())

    def _legacy_handler(self):
        handler = MagicMock()
        handler.manager.args = SimpleNamespace(
            pre_release=False,
            check_only=False,
            version=None,
            repair=False,
            non_interactive=True,
            force=False,
        )
        handler.manager.non_interactive = True
        return handler

    def _legacy_upgrade(self, exe, *extra):
        body = b"new-binary"
        digest = hashlib.sha256(body).hexdigest()

        def fake_get(target, **_kwargs):
            resp = MagicMock()
            resp.status_code = 200
            resp.iter_content = MagicMock(return_value=[body])
            resp.text = f"{digest}  ldm-linux\n"
            return resp

        with contextlib.ExitStack() as stack:
            for cm in (
                _system_temp_is_off_limits(),
                patch.object(up, "VERSION", "1.0.0"),
                patch.object(
                    up,
                    "check_for_updates",
                    return_value=("2.27.9", "https://example.invalid/ldm-linux"),
                ),
                patch.object(up.sys, "argv", [str(exe)]),
                patch.object(up.platform, "system", return_value="Linux"),
                patch("requests.get", side_effect=fake_get),
                patch.object(iu, "default_prefix", return_value=self.prefix),
                patch.object(up, "_announce_post_upgrade_actions"),
                patch.object(up, "is_completion_enabled", return_value=True),
                patch.object(up.UI, "success"),
                *extra,
            ):
                stack.enter_context(cm)
            up.run_upgrade(self._legacy_handler())
        return body

    def test_single_file_upgrade_downloads_beside_the_binary(self):
        exe = self.tmp / "bin" / "ldm"
        exe.parent.mkdir()
        exe.write_bytes(b"old")
        body = self._legacy_upgrade(exe)
        self.assertEqual(exe.read_bytes(), body)
        self.assertEqual(os.listdir(exe.parent), ["ldm"])
        self.assertFalse(self.prefix.exists())

    def test_single_file_upgrade_in_a_root_owned_folder_stages_in_liferay_ldm(self):
        exe = self.tmp / "bin" / "ldm"
        exe.parent.mkdir()
        exe.write_bytes(b"old")
        real_mkstemp = tempfile.mkstemp
        sources = []

        def mkstemp(prefix=None, dir=None):
            if dir is not None and Path(dir) == exe.parent:
                raise PermissionError(f"{dir} is owned by root")
            return real_mkstemp(prefix=prefix, dir=dir)

        def run(argv, check=False, timeout=None):
            if "install" in argv:
                source = Path(argv[-2])
                self.assertTrue(source.is_file())
                sources.append(source)
            elif "rm" in argv:
                Path(argv[-1]).unlink()
            return SimpleNamespace(returncode=0)

        self._legacy_upgrade(
            exe,
            patch.object(up.tempfile, "mkstemp", side_effect=mkstemp),
            patch.object(up, "_replace_binary", side_effect=PermissionError),
            patch.object(up.subprocess, "run", side_effect=run),
        )
        (source,) = sources
        self.assertEqual(source.parent, self.prefix / ".staging")
        self.assertFalse(self.prefix.exists(), "the emptied staging was left behind")


class TheFirstRunOfferIsMadeOnce(unittest.TestCase):
    """LDM-#2510: a single-file install is offered the move once, and only in
    an interactive terminal."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, self.tmp)
        self.legacy = self.tmp / "usr-local-bin" / "ldm"
        self.legacy.parent.mkdir()
        self.legacy.write_text("zipapp")  # never run

    def _offer(self, answer=True, tty=True, command="run", sub=None, **kw):
        args = SimpleNamespace(command=command, subcommand=sub, json=False)
        with (
            patch.dict(os.environ, {"LDM_HOME": str(self.tmp)}),
            patch.object(iu, "legacy_install", return_value=self.legacy),
            patch.object(iu.sys.stdin, "isatty", return_value=tty),
            patch.object(iu.sys.stdout, "isatty", return_value=tty),
            patch("ldm_core.constants.VERSION", "2.28.0"),
            patch.object(iu.UI, "confirm", return_value=answer) as confirm,
            patch.object(iu.UI, "info"),
            patch.object(iu.UI, "success"),
            patch.object(iu, "upgrade_posix", return_value=True) as posix,
        ):
            iu.offer_migration(args, kw.get("non_interactive", False))
        return confirm, posix

    def test_yes_migrates_this_version_into_liferay_ldm(self):
        confirm, posix = self._offer(answer=True)
        confirm.assert_called_once()
        posix.assert_called_once_with(
            "2.28.0", None, self.legacy, non_interactive=False
        )

    def test_it_is_asked_once_whatever_the_answer(self):
        confirm, _ = self._offer(answer=False)
        confirm.assert_called_once()
        confirm, posix = self._offer(answer=True)
        confirm.assert_not_called()
        posix.assert_not_called()

    def test_scripts_agents_and_the_upgrade_itself_are_never_asked(self):
        for kwargs in (
            {"tty": False},
            {"non_interactive": True},
            {"command": "system", "sub": "upgrade"},
            {"command": "mcp"},
        ):
            with self.subTest(**kwargs):
                confirm, posix = self._offer(**kwargs)
                confirm.assert_not_called()
                posix.assert_not_called()
        # None of those used up the one offer.
        confirm, _ = self._offer()
        confirm.assert_called_once()

    def test_only_a_single_file_install_is_offered(self):
        root = make_standalone(self.tmp / "s")
        main_py = root / "python/lib/python3.13/site-packages/ldm_core/__main__.py"
        with (
            patch.object(iu.sys, "platform", "darwin"),
            patch.object(sys, "frozen", False, create=True),
        ):
            with patch.multiple(
                sys,
                executable=str(root / "python" / "bin" / "python3"),
                argv=[str(main_py)],
                create=True,
            ):
                self.assertIsNone(iu.legacy_install())
            with patch.multiple(
                sys, executable="/usr/bin/python3", argv=[str(self.legacy)], create=True
            ):
                self.assertEqual(iu.legacy_install(), self.legacy.resolve())
            with patch.multiple(
                sys,
                executable="/usr/bin/python3",
                argv=["liferay_docker.py"],
                create=True,
            ):
                self.assertIsNone(iu.legacy_install())


if __name__ == "__main__":
    unittest.main()

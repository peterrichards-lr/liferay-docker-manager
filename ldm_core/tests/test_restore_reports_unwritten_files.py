"""A restore that could not write a file says so (LDM-#2609).

`_extract_snapshot_archive` sets `tar.errorlevel = 0` to ride out harmless
copystat/chmod failures. At errorlevel 0 Python's tarfile also swallows a
failed file WRITE -- it logs it at debug level and moves on -- so a member
that could not be created vanished while the import reported success. On
Windows that is any path past MAX_PATH; AICA's package already has a
160-character member, and `ldm quickstart` restores under the current
directory.

These drive the real restore, with one member's write failing the way a
too-long path does (`OSError` from `makefile`), and the real Windows
pre-flight with the platform and registry stubbed.
"""

import io
import os
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from ldm_core.snapshot.archive import (
    WINDOWS_MAX_PATH,
    ArchiveSnapshotService,
    refuse_paths_too_long_for_windows,
)

DEEP = "client-extensions/site-initializer/site-initializer/fragments/group/configuration.json"


class _Die(SystemExit):
    def __init__(self, message, **kwargs):
        super().__init__(1)
        self.message = message
        self.kwargs = kwargs


def _die(message, **kwargs):
    raise _Die(message, **kwargs)


def _archive(path, names):
    with tarfile.open(path, "w:gz") as tar:
        for name in names:
            data = name.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return path


class _Restore(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        env = patch.dict(
            os.environ, {"LDM_HOME": str(self.tmp / "ldm-home"), "LDM_DRY_RUN": ""}
        )
        env.start()
        self.addCleanup(env.stop)
        facade = MagicMock()
        facade.manager.args = MagicMock(force=False, no_osgi_seed=False)
        facade.manager.read_meta.return_value = {"tag": "2026.q1.12-lts"}
        self.svc = ArchiveSnapshotService(facade)
        self.consumer = self.tmp / "consumer"
        self.consumer.mkdir()
        self.tar = _archive(
            self.tmp / "files.tar.gz", ["files/portal-ext.properties", DEEP]
        )

    def restore(self):
        with patch("ldm_core.snapshot.archive.UI.die", side_effect=_die):
            self.svc._extract_snapshot_archive(self.tar, {"root": self.consumer})


class AFailedWriteFailsTheRestore(_Restore):
    def test_the_unwritten_file_is_named(self):
        real = tarfile.TarFile.makefile

        def makefile(self_tar, tarinfo, targetpath):
            if tarinfo.name == DEEP:
                raise OSError(2, "No such file or directory", targetpath)
            return real(self_tar, tarinfo, targetpath)

        with patch.object(tarfile.TarFile, "makefile", makefile):
            with self.assertRaises(_Die) as raised:
                self.restore()
        self.assertIn("did not write 1 file", raised.exception.message)
        self.assertIn(DEEP, raised.exception.kwargs["details"])

    def test_a_complete_restore_passes(self):
        self.restore()
        self.assertTrue((self.consumer / DEEP).is_file())


class ThePreFlightRunsBeforeAnythingIsWritten(_Restore):
    def test_a_refusal_leaves_the_project_untouched(self):
        with (
            patch(
                "ldm_core.snapshot.archive.refuse_paths_too_long_for_windows",
                side_effect=_Die("refused"),
            ) as preflight,
            self.assertRaises(_Die),
        ):
            self.restore()
        preflight.assert_called_once()
        self.assertEqual([], list(self.consumer.iterdir()))


class TheWindowsPreFlight(unittest.TestCase):
    def members(self, root, extra):
        name = "a/" + "x" * (extra) + ".json"
        info = tarfile.TarInfo(name)
        return [info], len(str(Path(root) / name))

    def test_too_long_without_long_paths_is_refused_before_writing(self):
        root = "C:/Users/someone/projects/aica"
        members, length = self.members(root, 300)
        self.assertGreater(length, WINDOWS_MAX_PATH)
        with (
            patch("ldm_core.snapshot.archive.UI.die", side_effect=_die),
            patch(
                "ldm_core.snapshot.archive._windows_long_paths_enabled",
                return_value=False,
            ),
            self.assertRaises(_Die) as raised,
        ):
            refuse_paths_too_long_for_windows(root, members, platform="win32")
        self.assertIn(f"{length} characters", raised.exception.message)
        self.assertIn("LongPathsEnabled", raised.exception.kwargs["tip"])

    def test_long_paths_enabled_lets_it_through(self):
        members, _ = self.members("C:/p", 300)
        with patch(
            "ldm_core.snapshot.archive._windows_long_paths_enabled", return_value=True
        ):
            refuse_paths_too_long_for_windows("C:/p", members, platform="win32")

    def test_short_enough_passes(self):
        members, length = self.members("C:/p", 100)
        self.assertLessEqual(length, WINDOWS_MAX_PATH)
        refuse_paths_too_long_for_windows("C:/p", members, platform="win32")

    def test_other_platforms_are_not_checked(self):
        members, _ = self.members("/home/someone", 300)
        refuse_paths_too_long_for_windows("/home/someone", members, platform="linux")


if __name__ == "__main__":
    unittest.main()

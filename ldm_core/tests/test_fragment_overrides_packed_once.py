"""A stateful snapshot carries `.ldm/fragment-overrides.json` once (LDM-#2608).

`.ldm` is one of the archived directories, so the recursive walk adds the
file; the archive writer then added it again explicitly. Every stateful
package (seen in AICA v3.3.61) held two members of the same name.

Drives the real archive writer and the real package filter.
"""

import os
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from ldm_core.snapshot.archive import (
    ArchiveSnapshotService,
    write_redistributable_payload,
)

MEMBER = ".ldm/fragment-overrides.json"


class FragmentOverridesPackedOnce(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        env = patch.dict(
            os.environ, {"LDM_HOME": str(self.tmp / "ldm-home"), "LDM_DRY_RUN": ""}
        )
        env.start()
        self.addCleanup(env.stop)

        self.root = self.tmp / "publisher"
        (self.root / ".ldm").mkdir(parents=True)
        (self.root / MEMBER).write_text('{"overrides": []}', encoding="utf-8")
        self.paths = {"root": self.root, "state": None}

        facade = MagicMock()
        facade.manager.args = MagicMock(force=False, no_osgi_seed=False)
        facade.manager.run_command.return_value = ""
        facade.manager.read_meta.return_value = {"tag": "2026.q1.12-lts"}
        self.svc = ArchiveSnapshotService(facade)

    def _archive(self):
        with patch("ldm_core.utils.reclaim_volume_permissions"):
            return self.svc._create_archive(self.paths, self.tmp / "snap", None)

    def test_the_snapshot_holds_it_once(self):
        with tarfile.open(self._archive()) as tar:
            self.assertEqual(tar.getnames().count(MEMBER), 1, tar.getnames())

    def test_the_package_payload_holds_it_once(self):
        payload = self.tmp / "package-files.tar.gz"
        write_redistributable_payload(self._archive(), payload)
        with tarfile.open(payload) as tar:
            self.assertEqual(tar.getnames().count(MEMBER), 1, tar.getnames())


if __name__ == "__main__":
    unittest.main()

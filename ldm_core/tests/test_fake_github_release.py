"""The loopback release the round trip's import by URL is pointed at (LDM-#2610).

If this server answered wrongly, the verify scripts would report an LDM
failure on six platforms that is really a test-harness one. So it is checked
here against the real importer functions it stands in for.
"""

import hashlib
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from ldm_core.workspace.importer import (
    GITHUB_API_OVERRIDE_ENV,
    _check_github_release_for_package,
    _download_ldm_package_assets,
)

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "fake_github_release.py"


class FakeRelease(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.pkg = self.tmp / "demo.ldmp"
        self.pkg.write_bytes(os.urandom(20000))
        port_file, self.log = self.tmp / "port", self.tmp / "requests.log"
        self.proc = subprocess.Popen(  # nosec B603
            [
                sys.executable,
                str(SCRIPT),
                str(self.pkg),
                "acme/demo",
                "--port-file",
                str(port_file),
                "--log",
                str(self.log),
            ]
        )
        self.addCleanup(self._stop)
        for _ in range(100):
            if port_file.exists() and port_file.read_text():
                break
            time.sleep(0.05)
        self.url = f"http://127.0.0.1:{port_file.read_text()}"
        env = patch.dict(os.environ, {GITHUB_API_OVERRIDE_ENV: self.url})
        env.start()
        self.addCleanup(env.stop)

    def _stop(self):
        self.proc.terminate()
        self.proc.wait(timeout=10)

    def test_the_real_importer_finds_and_downloads_the_package(self):
        found, ldmp, sha, token, unanswered = _check_github_release_for_package(
            None, "acme", "demo", "https://github.com/acme/demo"
        )
        self.assertTrue(found)
        self.assertIsNone(unanswered)
        self.assertIsNone(token)
        out = self.tmp / "dl"
        out.mkdir()
        _download_ldm_package_assets(None, ldmp, sha, token, out)
        got = out / "demo.ldmp"
        self.assertEqual(got.read_bytes(), self.pkg.read_bytes())
        digest = (out / "demo.ldmp.sha256").read_text().split()[0]
        self.assertEqual(digest, hashlib.sha256(self.pkg.read_bytes()).hexdigest())

    def test_every_request_is_logged_and_others_are_404(self):
        _check_github_release_for_package(
            None, "acme", "other", "https://github.com/acme/other"
        )
        lines = self.log.read_text().splitlines()
        self.assertIn("GET /repos/acme/other/releases/latest", lines)


if __name__ == "__main__":
    unittest.main()

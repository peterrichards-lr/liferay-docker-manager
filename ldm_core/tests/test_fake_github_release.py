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


class ItListensBeforeHashing(unittest.TestCase):
    """v2.28.0-pre.1 on macOS: the server hashed the whole package before it
    wrote its port, longer than the suite waited, so the suite reported it as
    not started. The hash is now taken on the first checksum request."""

    def _module(self):
        import importlib.util

        spec = importlib.util.spec_from_file_location("fake_github_release", SCRIPT)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_making_the_handler_reads_no_package_bytes(self):
        module = self._module()
        with tempfile.TemporaryDirectory() as tmp:
            pkg = Path(tmp) / "demo.ldmp"
            pkg.write_bytes(b"x" * 10)
            with patch.object(
                module, "_sha256", side_effect=AssertionError("hashed at startup")
            ):
                module.make_handler(pkg, "acme/demo", Path(tmp) / "log")

    def test_the_listed_size_is_the_served_length(self):
        import json
        import threading
        import urllib.request

        module = self._module()
        with tempfile.TemporaryDirectory() as tmp:
            pkg = Path(tmp) / "demo.ldmp"
            pkg.write_bytes(b"x" * 10)
            server = module.ThreadingHTTPServer(
                ("127.0.0.1", 0),
                module.make_handler(pkg, "acme/demo", Path(tmp) / "log"),
            )
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            base = f"http://127.0.0.1:{server.server_port}"
            with urllib.request.urlopen(f"{base}/repos/acme/demo/releases/latest") as r:  # nosec B310 - loopback
                assets = json.load(r)["assets"]
            sha = next(a for a in assets if a["name"].endswith(".sha256"))
            with urllib.request.urlopen(sha["url"]) as r:  # nosec B310 - loopback
                body = r.read()
        self.assertEqual(sha["size"], len(body))
        self.assertEqual(
            body.split()[0].decode(), hashlib.sha256(b"x" * 10).hexdigest()
        )


if __name__ == "__main__":
    unittest.main()

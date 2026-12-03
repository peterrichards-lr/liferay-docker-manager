"""LDM-#2588: a second OAuth rewrite of the same zip leaves it untouched.

Measured on 2.27.0 with ldm-cx-samples v1.4.1 (host ``e2e.localhost``): an
``ldm share start --provider lfr-tunnel-docker`` on a running project changed
the SHA-256 and mtime of seven zips in ``osgi/client-extensions`` -- the ones
with an OAuth block -- at the same size. The only change inside was
``buildTimestamp`` (and the entry dates). Liferay's file install saw seven
changed bundles 8 s later, stopped and restarted every one, re-ran the batch
import, and re-ran both site initializers over the pages and their fragment
overrides.

The cause: the guards test ``"localhost" in value``, which an address already
rewritten to ``<ext>.<project>.localhost`` still satisfies, and the
``.serviceScheme=https`` branch counted as a change when it already said
https. So every pass "modified" the config and repacked the zip.

The fixture is the samples' real shape: a JSON client-extension config with an
``oAuthApplicationHeadlessServer`` block on ``localhost:3002``.
"""

import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from ldm_core.tests.test_workspace import MockWorkspaceManager

CONFIG = {
    "ecopulse-headless-auth-oauth-application-headless-server": {
        "type": "oAuthApplicationHeadlessServer",
        "buildTimestamp": 1796310600980,
        ".serviceAddress": "localhost:3002",
        ".serviceScheme": "http",
        "homePageURL": "http://localhost:3002",
        "typeSettings": [
            ".serviceAddress=localhost:3002",
            ".serviceScheme=http",
        ],
    }
}


class ARewrittenZipIsNotRewrittenAgain(unittest.TestCase):
    def setUp(self):
        self.manager = MockWorkspaceManager()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.zip_path = Path(self._tmp.name) / "ecopulse-headless-auth.zip"
        with zipfile.ZipFile(self.zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(
                "ecopulse-headless-auth.client-extension-config.json",
                json.dumps(CONFIG, indent=2),
            )

    def rewrite(self, host_name, ssl=False):
        meta = {"ssl": "true" if ssl else "false"}
        self.manager.read_meta = lambda *_args, **_kw: meta  # type: ignore[method-assign,assignment,misc]
        with patch("ldm_core.workspace.utils.UI"):
            self.manager.workspace._rewrite_oauth_urls_in_zip(
                self.zip_path,
                host_name,
                "ecopulse-headless-auth",
                root_dir=Path(self._tmp.name),
            )
        return self.zip_path.read_bytes(), self.zip_path.stat().st_mtime_ns

    def config(self):
        with zipfile.ZipFile(self.zip_path) as zf:
            name = "ecopulse-headless-auth.client-extension-config.json"
            return json.loads(zf.read(name))[next(iter(CONFIG))]

    def test_on_a_dot_localhost_host(self):
        """The 2.27.0 default host, and the measured case."""
        first, first_mtime = self.rewrite("e2e.localhost")
        self.assertEqual(
            self.config()[".serviceAddress"], "ecopulse-headless-auth.e2e.localhost"
        )
        second, second_mtime = self.rewrite("e2e.localhost")
        self.assertEqual(second, first, "the zip was repacked a second time")
        self.assertEqual(second_mtime, first_mtime)

    def test_on_an_ssl_custom_domain(self):
        """`.serviceScheme=https` counted as a change when it already said it."""
        first, first_mtime = self.rewrite("acme.demo", ssl=True)
        self.assertIn(".serviceScheme=https", self.config()["typeSettings"])
        second, second_mtime = self.rewrite("acme.demo", ssl=True)
        self.assertEqual(second, first, "the zip was repacked a second time")
        self.assertEqual(second_mtime, first_mtime)

    def test_the_first_pass_still_rewrites_and_bumps_the_timestamp(self):
        """The guard must not stop the rewrite it exists for."""
        self.rewrite("e2e.localhost")
        config = self.config()
        self.assertEqual(
            config["homePageURL"], "http://ecopulse-headless-auth.e2e.localhost"
        )
        self.assertGreater(config["buildTimestamp"], 1796310600980)


if __name__ == "__main__":
    unittest.main()

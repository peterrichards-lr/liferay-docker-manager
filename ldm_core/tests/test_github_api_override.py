"""`LDM_GITHUB_API_URL` points the quickstart release lookup at a local server (LDM-#2610).

The verify scripts had no way to test `ldm quickstart <repo-url>` without
the public internet (`verify_e2e_refactor.ps1` recorded it as not
assertable), and a verification check must not depend on anything the
script does not control. The override lets a script serve a fake release
from a loopback web server.

Two properties are load-bearing:
- only a loopback address is honoured, so a stray value cannot redirect
  quickstart to another machine;
- a credential is never sent to it -- not on the lookup, not on the asset
  downloads -- even when the user has one and the server answers 404.
"""

import hashlib
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from ldm_core.workspace.importer import (
    GITHUB_API_OVERRIDE_ENV,
    _check_github_release_for_package,
    _download_ldm_package_assets,
    github_api_base,
)

PACKAGE = os.urandom(20000)
SHA = hashlib.sha256(PACKAGE).hexdigest()


class _FakeGitHub:
    """A loopback server answering one repository's latest release."""

    def __init__(self, status=200):
        self.seen_auth: list[str | None] = []
        self.status = status
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_a):
                pass

            def do_GET(self):
                outer.seen_auth.append(self.headers.get("Authorization"))
                base = outer.url
                if self.path == "/repos/acme/demo/releases/latest":
                    if outer.status != 200:
                        self.send_response(outer.status)
                        self.end_headers()
                        return
                    body = json.dumps(
                        {
                            "assets": [
                                {
                                    "name": "demo.ldmp",
                                    "size": len(PACKAGE),
                                    "url": f"{base}/a/demo.ldmp",
                                },
                                {
                                    "name": "demo.ldmp.sha256",
                                    "size": 64,
                                    "url": f"{base}/a/demo.ldmp.sha256",
                                },
                            ]
                        }
                    ).encode()
                elif self.path == "/a/demo.ldmp":
                    body = PACKAGE
                elif self.path == "/a/demo.ldmp.sha256":
                    body = f"{SHA}  demo.ldmp\n".encode()
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class _Case(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def serve(self, status=200):
        server = _FakeGitHub(status)
        self.addCleanup(server.close)
        env = patch.dict(os.environ, {GITHUB_API_OVERRIDE_ENV: server.url})
        env.start()
        self.addCleanup(env.stop)
        # The user HAS a credential; it must still never be sent.
        token = patch("ldm_core.utils.get_github_token", return_value="ghp_secret")
        token.start()
        self.addCleanup(token.stop)
        return server


class QuickstartFromALocalRelease(_Case):
    def test_the_package_is_found_downloaded_and_verified(self):
        server = self.serve()
        has, ldmp, sha, token, unanswered = _check_github_release_for_package(
            None, "acme", "demo", "https://github.com/acme/demo"
        )
        self.assertTrue(has)
        self.assertIsNone(unanswered)
        self.assertIsNone(token)
        path = _download_ldm_package_assets(None, ldmp, sha, token, self.tmp)
        self.assertEqual(PACKAGE, Path(path).read_bytes())
        self.assertEqual([None, None, None], server.seen_auth)

    def test_a_404_is_not_retried_with_the_users_credential(self):
        server = self.serve(status=404)
        has, *_ = _check_github_release_for_package(
            None, "acme", "demo", "https://github.com/acme/demo"
        )
        self.assertFalse(has)
        self.assertTrue(server.seen_auth)
        self.assertTrue(all(a is None for a in server.seen_auth), server.seen_auth)


class OnlyLoopbackIsHonoured(unittest.TestCase):
    def test_unset_is_github(self):
        with patch.dict(os.environ, {GITHUB_API_OVERRIDE_ENV: ""}):
            self.assertEqual(("https://api.github.com", False), github_api_base())

    def test_a_remote_host_is_ignored(self):
        with (
            patch.dict(
                os.environ, {GITHUB_API_OVERRIDE_ENV: "https://evil.example.com"}
            ),
            patch("ldm_core.utils.UI.warning") as warning,
        ):
            self.assertEqual(("https://api.github.com", False), github_api_base())
        self.assertIn("only a loopback address", warning.call_args.args[0])

    def test_localhost_is_honoured(self):
        with patch.dict(
            os.environ, {GITHUB_API_OVERRIDE_ENV: "http://localhost:8123/"}
        ):
            self.assertEqual(("http://localhost:8123", True), github_api_base())


if __name__ == "__main__":
    unittest.main()

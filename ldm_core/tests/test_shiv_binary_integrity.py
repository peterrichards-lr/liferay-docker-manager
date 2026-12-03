"""LDM-#2566: a shiv release binary is checked against checksums.txt.

The Linux and macOS release binaries are shiv zipapps: a
``#!/usr/bin/env python3`` line followed by a zip. The rule that calls a
shebang script "Source" (for pip console-script wrappers) caught them too, so
doctor reported the official binary as a source install, hashed nothing, and
advised activating a virtual environment.

The fixtures here have the real layout -- read from the v2.27.0
``ldm-macos-arm64`` asset: a shebang, then a zip holding ``_bootstrap/``,
``environment.json`` and ``site-packages/ldm_core/constants.py``.
"""

import hashlib
import io
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

from ldm_core.utils import shiv_zipapp_version, verify_executable_checksum

SHEBANG = b"#!/usr/bin/env python3\n"


def _zip(entries):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, text in entries.items():
            archive.writestr(name, text)
    return buf.getvalue()


def shiv_binary(version="2.27.1-pre.3"):
    return SHEBANG + _zip(
        {
            "_bootstrap/__init__.py": "def bootstrap(): pass\n",
            "environment.json": '{"entry_point": "ldm_core.cli:main"}',
            "site-packages/ldm_core/constants.py": (
                f'# LDM_MAGIC_VERSION: {version}\nVERSION = "{version}"\n'
            ),
            "__main__.py": "import _bootstrap\n_bootstrap.bootstrap()\n",
        }
    )


class _Binary:
    """Writes ``content`` as ``ldm`` and runs the check as if it were argv[0]."""

    def __init__(self, content):
        self.content = content
        self.urls = []

    def classify(self, checksums_for=None):
        sha = hashlib.sha256(self.content).hexdigest()
        published = sha if checksums_for is None else checksums_for

        def fake_get(url, **_kwargs):
            self.urls.append(url)
            response = MagicMock()
            response.status_code = 200
            response.text = f"{published}  ldm-linux\n"
            return response

        with tempfile.TemporaryDirectory() as d:
            exe = Path(d) / "ldm"
            exe.write_bytes(self.content)
            with (
                patch.object(sys, "argv", [str(exe)]),
                patch("ldm_core.utils.platform.system", return_value="Linux"),
                patch("ldm_core.utils.requests.get", side_effect=fake_get),
            ):
                return verify_executable_checksum("2.27.0")


class AShivBinaryIsVerified(unittest.TestCase):
    def test_it_is_hashed_and_matched_not_called_source(self):
        label, ok, _ = _Binary(shiv_binary()).classify()
        self.assertTrue(label.startswith("Verified ("), label)
        self.assertIs(ok, True)

    def test_a_modified_shiv_binary_is_reported_as_a_mismatch(self):
        label, ok, _ = _Binary(shiv_binary()).classify(checksums_for="0" * 64)
        self.assertTrue(label.startswith("TAMPERED / MISMATCH"), label)
        self.assertIs(ok, False)

    def test_the_packaged_version_picks_the_checksums_file(self):
        """A pre-release keeps its -pre.N suffix; it has its own checksums.txt."""
        binary = _Binary(shiv_binary("2.27.1-pre.3"))
        _, _, version = binary.classify()
        self.assertEqual(version, "2.27.1-pre.3")
        self.assertEqual(len(binary.urls), 1)
        self.assertIn("/download/v2.27.1-pre.3/checksums.txt", binary.urls[0])


class ShebangScriptsAreStillSource(unittest.TestCase):
    """The console-script rule (#1583) must survive: these are not binaries."""

    def test_a_python_console_script_wrapper(self):
        binary = _Binary(SHEBANG + b"from ldm_core.cli import main\nmain()\n")
        label, ok, _ = binary.classify()
        self.assertEqual(label, "Source")
        self.assertIs(ok, True)
        self.assertEqual(binary.urls, [], "a source install fetches no checksums")

    def test_a_shebang_zip_that_is_not_shiv(self):
        """A zip without shiv's bootstrap is not taken for an LDM binary."""
        content = SHEBANG + _zip({"__main__.py": "print('hi')\n"})
        label, _, _ = _Binary(content).classify()
        self.assertEqual(label, "Source")


class ShivZipappVersion(unittest.TestCase):
    def _version(self, content):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "ldm"
            path.write_bytes(content)
            return shiv_zipapp_version(path)

    def test_reads_the_whole_version_marker(self):
        self.assertEqual(self._version(shiv_binary("2.27.0")), "2.27.0")
        self.assertEqual(self._version(shiv_binary("2.27.1-pre.3")), "2.27.1-pre.3")

    def test_a_shiv_app_without_ldm_constants_is_still_a_shiv_app(self):
        content = SHEBANG + _zip(
            {"_bootstrap/__init__.py": "", "environment.json": "{}"}
        )
        self.assertEqual(self._version(content), "")

    def test_a_plain_script_is_not_a_shiv_app(self):
        self.assertIsNone(self._version(SHEBANG + b"print('x')\n"))


if __name__ == "__main__":
    unittest.main()

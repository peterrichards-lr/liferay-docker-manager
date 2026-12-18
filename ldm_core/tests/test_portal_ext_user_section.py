"""LDM honours a user section in portal-ext.properties (LDM-#2730).

The Liferay Workspace accelerators keep a developer-owned section at the bottom
of `files/portal-ext.properties`. Their `setup/sync-configs.sh` keeps
everything above the marker line, deletes from it any key it is about to set,
and replaces everything below it with the developer's own file. Every
`ldm run` then rewrote `web.server.host` in that section to an empty string.

The marker texts are written out literally here rather than imported, so a
change to the constant cannot quietly change what these tests accept.
"""

import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

ACCELERATOR_MARKER = (
    "# >>> synced from Liferay Workspace configs/ (do not edit below this line) <<<"
)
LDM_MARKER = "# >>> ldm: user section (LDM does not edit below this line) <<<"

#: Deliberately untidy: spacing around `=`, a comment, a continuation, a
#: trailing blank line. The pre-#2730 code normalised every one of them.
USER_SECTION_BODY = (
    "web.server.host = demo.example.com\n"
    "# the developer's own note\n"
    "company.default.name=Demo \\\n"
    "    Company\n"
    "\n"
)


def _config():
    from ldm_core.handlers.config import ConfigService
    from ldm_core.tests.test_workspace import MockWorkspaceManager

    return ConfigService(MockWorkspaceManager())


def _keys(text):
    """Every property key in the file, in order, duplicates included."""
    keys = []
    continuing = False
    for line in text.splitlines():
        stripped = line.strip()
        if continuing:
            continuing = stripped.endswith("\\")
            continue
        if not stripped or stripped.startswith(("#", "!")) or "=" not in line:
            continue
        keys.append(line.split("=", 1)[0].strip())
        continuing = stripped.endswith("\\")
    return keys


def _user_section(data: bytes, marker: str) -> bytes:
    index = data.find(marker.encode())
    assert index >= 0, "marker missing from the file"
    return data[index:]


def sync_configs(pe: Path, local_body: str, marker: str = ACCELERATOR_MARKER):
    """What the accelerators' `setup/sync-configs.sh` does to the file.

    Keep everything above the marker, delete from it every key the local file
    sets, and replace everything below it with the local file.
    """
    text = pe.read_text(encoding="utf-8") if pe.exists() else ""
    head = text.split(marker, 1)[0]
    local_keys = set(_keys(local_body))
    kept = [
        line
        for line in head.splitlines()
        if not ("=" in line and line.split("=", 1)[0].strip() in local_keys)
    ]
    body = "\n".join(kept).rstrip("\n")
    pe.write_text(
        (body + "\n\n" if body else "") + marker + "\n" + local_body,
        encoding="utf-8",
    )


class _TmpFile(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.pe = Path(self.tmp.name) / "portal-ext.properties"

    def tearDown(self):
        self.tmp.cleanup()


class BothMarkersAreRecognised(_TmpFile):
    def _assert_section_kept(self, marker):
        self.pe.write_text(
            "web.server.host=\n" + marker + "\n" + USER_SECTION_BODY,
            encoding="utf-8",
        )
        before = _user_section(self.pe.read_bytes(), marker)

        _config().update_portal_ext(self.pe, {"web.server.host": ""})

        self.assertEqual(_user_section(self.pe.read_bytes(), marker), before)

    def test_the_accelerators_marker(self):
        self._assert_section_kept(ACCELERATOR_MARKER)

    def test_ldms_own_marker(self):
        self._assert_section_kept(LDM_MARKER)

    def test_a_file_with_neither_behaves_as_before(self):
        """Every key LDM sets is rewritten wherever it is; new ones at the end."""
        self.pe.write_text(
            "a.key = old\n# note\nweb.server.host=demo.example.com\n",
            encoding="utf-8",
        )

        _config().update_portal_ext(
            self.pe, {"web.server.host": "", "new.key": "1", "a.key": "new"}
        )

        self.assertEqual(
            self.pe.read_text(encoding="utf-8"),
            "a.key=new\n# note\nweb.server.host=\nnew.key=1\n",
        )


class AUserSectionKeyIsNeverWritten(_TmpFile):
    def test_not_below_the_marker_and_not_above_it(self):
        # LDM's copy above the marker is the one sync-configs.sh deletes; a
        # second copy is the list bug (`http://,<demo host>:8080`).
        self.pe.write_text(
            "web.server.host=\nweb.server.protocol=\n"
            + ACCELERATOR_MARKER
            + "\nweb.server.host=demo.example.com\n",
            encoding="utf-8",
        )

        _config().update_portal_ext(
            self.pe, {"web.server.host": "", "web.server.protocol": "https"}
        )

        text = self.pe.read_text(encoding="utf-8")
        self.assertEqual(_keys(text).count("web.server.host"), 1, text)
        self.assertIn("\nweb.server.host=demo.example.com\n", text)
        self.assertEqual(_keys(text).count("web.server.protocol"), 1, text)
        self.assertIn("web.server.protocol=https", text)

    def test_its_important_comment_above_the_marker_goes_too(self):
        self.pe.write_text(
            "# !important\nweb.server.host=\nother=1\n"
            + LDM_MARKER
            + "\nweb.server.host=demo.example.com\n",
            encoding="utf-8",
        )

        _config().update_portal_ext(self.pe, {"web.server.host": ""})

        head = self.pe.read_text(encoding="utf-8").split(LDM_MARKER)[0]
        self.assertNotIn("web.server.host", head)
        self.assertNotIn("!important", head)
        self.assertIn("other=1", head)


class ANewKeyGoesAboveTheMarker(_TmpFile):
    def test_inserted_above_never_below(self):
        self.pe.write_text(
            "a=1\n\n" + ACCELERATOR_MARKER + "\n" + USER_SECTION_BODY,
            encoding="utf-8",
        )

        _config().update_portal_ext(self.pe, {"new.key": "value"})

        text = self.pe.read_text(encoding="utf-8")
        head, tail = text.split(ACCELERATOR_MARKER)
        self.assertIn("new.key=value", head)
        self.assertNotIn("new.key", tail)
        self.assertEqual(tail, "\n" + USER_SECTION_BODY)

    def test_into_a_file_whose_first_line_is_the_marker(self):
        self.pe.write_text(LDM_MARKER + "\n" + USER_SECTION_BODY, encoding="utf-8")

        _config().update_portal_ext(self.pe, {"new.key": "value"})

        self.assertEqual(
            self.pe.read_text(encoding="utf-8"),
            "new.key=value\n" + LDM_MARKER + "\n" + USER_SECTION_BODY,
        )


class RemovingAKeyLeavesTheUserSectionAlone(_TmpFile):
    def test_remove_portal_ext_only_touches_the_head(self):
        self.pe.write_text(
            "include-and-override=x\n" + LDM_MARKER + "\n"
            "include-and-override = mine\n" + USER_SECTION_BODY,
            encoding="utf-8",
        )
        before = _user_section(self.pe.read_bytes(), LDM_MARKER)

        _config().remove_portal_ext(
            {"files": Path(self.tmp.name)}, ["include-and-override"]
        )

        data = self.pe.read_bytes()
        self.assertEqual(_user_section(data, LDM_MARKER), before)
        self.assertNotIn(b"include-and-override=x", data)


class AClashWithSslOrSharingIsReported(_TmpFile):
    """The warning must reach real stdout at default verbosity."""

    def _compose(self, *, ssl_enabled=False, share=False):
        from ldm_core.handlers.composer import ComposerService
        from ldm_core.ui import UI

        self.assertFalse(UI.INFO_MODE or UI.VERBOSE)
        args = SimpleNamespace(
            share=share,
            share_provider="ngrok" if share else None,
            share_subdomain=None,
            tunnel_managed_cors=False,
        )
        manager = SimpleNamespace(
            args=args,
            config=_config(),
            share=MagicMock(),
            get_resolved_ip=lambda _host: "127.0.0.1",
        )
        manager.config.get_global_config = lambda: {}  # type: ignore[method-assign]
        manager.share.get_known_tunnel_base_domains.return_value = []
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            ComposerService(manager)._inject_liferay_share_env(
                {"files": Path(self.tmp.name), "root": Path(self.tmp.name)},
                {"share": "true" if share else "false"},
                "proj.localhost",
                "proj",
                ssl_enabled,
                8080,
            )
        return out.getvalue()

    def _write_user_host(self):
        self.pe.write_text(
            ACCELERATOR_MARKER + "\nweb.server.host=demo.example.com\n",
            encoding="utf-8",
        )

    def test_ssl_names_the_key_and_both_values(self):
        self._write_user_host()

        output = self._compose(ssl_enabled=True)

        self.assertIn("web.server.host", output)
        self.assertIn("demo.example.com", output)
        self.assertIn("proj.localhost", output)
        # Which value won: the user section's, and it is still there.
        self.assertIn(
            "web.server.host=demo.example.com", self.pe.read_text(encoding="utf-8")
        )

    def test_without_ssl_or_sharing_nothing_is_said(self):
        self._write_user_host()

        output = self._compose()

        self.assertNotIn("web.server.host", output)


class RoundTripWithSyncConfigs(_TmpFile):
    """sync-configs.sh, then `ldm run`'s writes: the user section is unchanged."""

    def test_the_user_section_is_unchanged_byte_for_byte(self):
        from ldm_core.handlers.composer import ComposerService

        root = Path(self.tmp.name)
        files = root / "files"
        files.mkdir()
        self.pe = files / "portal-ext.properties"
        # What an earlier `ldm run` left behind, before any user section.
        self.pe.write_text(
            "web.server.host=\nweb.server.protocol=\nsetup.wizard.enabled=false\n",
            encoding="utf-8",
        )

        sync_configs(self.pe, USER_SECTION_BODY)
        expected = _user_section(self.pe.read_bytes(), ACCELERATOR_MARKER)

        config = _config()
        # 1. The properties cascade (`sync_common_assets`), with a host update.
        config._resolve_properties_cascade(
            {"files": files, "root": root, "common_dirs": []},
            {"web.server.host": "", "company.default.name": "LDM"},
            {},
            False,
        )
        # 2. The compose step's forwarded/web.server props.
        args = SimpleNamespace(
            share=False,
            share_provider=None,
            share_subdomain=None,
            tunnel_managed_cors=False,
        )
        manager = SimpleNamespace(
            args=args,
            config=config,
            share=MagicMock(),
            get_resolved_ip=lambda _host: "127.0.0.1",
        )
        manager.share.get_known_tunnel_base_domains.return_value = []
        config.get_global_config = lambda: {}  # type: ignore[method-assign]
        ComposerService(manager)._inject_liferay_share_env(
            {"files": files, "root": root}, {}, "localhost", "proj", False, 8080
        )

        data = self.pe.read_bytes()
        self.assertEqual(_user_section(data, ACCELERATOR_MARKER), expected)
        keys = _keys(data.decode("utf-8"))
        duplicated = sorted({k for k in keys if keys.count(k) > 1})
        self.assertEqual(duplicated, [], data.decode("utf-8"))

        # And again: the next sync followed by the next run is still a no-op
        # for the section.
        sync_configs(self.pe, USER_SECTION_BODY)
        config.update_portal_ext(self.pe, {"web.server.host": ""})
        self.assertEqual(
            _user_section(self.pe.read_bytes(), ACCELERATOR_MARKER), expected
        )


if __name__ == "__main__":
    unittest.main()

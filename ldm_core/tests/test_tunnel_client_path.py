"""LDM-#2562: a client outside the EDR-excluded path is never run.

Field report: a Windows user's legacy `runningpoc\\bin\\lfr-tunnel.exe` on
PATH won over their good install, and LDM ran it (`-version`) just to read its
version -- which is what SentinelOne blocked. These drive the real resolver
and the real doctor check, with the filesystem and PATH faked so nothing runs.
"""

import unittest
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

from ldm_core.diagnostics import doctor
from ldm_core.handlers import tunnel_client_path as tcp
from ldm_core.handlers.share import ShareService
from ldm_core.tests.test_share import MockManager

HOME = Path("/fake/home")
EXCLUDED = HOME / "liferay" / "lfr-tunnel" / "lfr-tunnel"
STRAY = Path("/Users/x/runningpoc/bin/lfr-tunnel")


class _Faked(unittest.TestCase):
    def setUp(self):
        self.manager = MockManager()
        self.manager.config.get_global_config = MagicMock(  # type: ignore[method-assign]
            return_value={}
        )
        self.ran: list[str] = []
        ShareService._warned_client_paths.clear()

    def fake(self, present, on_path=None):
        """Patch home, PATH and existence; record every executed path."""
        present = {str(p) for p in present}

        def version(_self, path):
            self.ran.append(str(path))
            return "1.52.13"

        stack: list[Any] = [
            patch.object(tcp, "get_actual_home", return_value=HOME),
            patch("shutil.which", return_value=str(on_path) if on_path else None),
            patch.object(Path, "exists", lambda p: str(p) in present),
            patch.object(ShareService, "_get_installed_version", version),
            patch.dict("os.environ", {}, clear=True),
        ]
        for p in stack:
            p.start()
            self.addCleanup(p.stop)


class TheResolver(_Faked):
    def test_a_stray_copy_on_path_is_never_run(self):
        self.fake([STRAY], on_path=STRAY)
        with patch("ldm_core.handlers.share.UI") as ui:
            got = ShareService(self.manager)._resolve_existing_binary()
        self.assertIsNone(got)
        self.assertEqual(self.ran, [], "the stray client was executed")
        said = " ".join(
            str(c) for c in ui.warning.call_args_list + ui.info.call_args_list
        )
        self.assertIn(str(STRAY), said)
        self.assertIn(tcp.install_command(), said)
        self.assertIn(tcp.MOVE_DOC_URL, said)

    def test_the_excluded_install_wins_and_the_stray_one_is_not_run(self):
        self.fake([EXCLUDED, STRAY], on_path=STRAY)
        got = ShareService(self.manager)._resolve_existing_binary()
        self.assertEqual(got, EXCLUDED)
        self.assertEqual(self.ran, [str(EXCLUDED)])

    def test_the_refusal_is_said_once_per_process(self):
        self.fake([STRAY], on_path=STRAY)
        with patch("ldm_core.handlers.share.UI") as ui:
            service = ShareService(self.manager)
            service._resolve_existing_binary()
            service._resolve_existing_binary()
        self.assertEqual(ui.warning.call_count, 1)


class TheDoctorCheck(_Faked):
    def check(self):
        handler = MagicMock()
        handler.manager = self.manager
        return doctor._check_lfr_tunnel(handler)

    def test_a_stray_client_is_reported_not_run(self):
        self.fake([STRAY], on_path=STRAY)
        status, ok = self.check()
        self.assertEqual(ok, "warn")
        self.assertIn("Outside the allowed folder", status)
        self.assertIn(str(STRAY), status)
        self.assertEqual(self.ran, [], "doctor executed the stray client")

    def test_a_shadowing_copy_on_path_is_a_warning_even_with_a_good_install(self):
        """LDM uses the good install, but the user's own `lfr-tunnel -upgrade`
        in a shell would run the stray copy -- and be blocked."""
        self.fake([EXCLUDED, STRAY], on_path=STRAY)
        status, ok = self.check()
        self.assertEqual(ok, "warn")
        self.assertIn("v1.52.13", status)
        self.assertIn(str(STRAY), status)
        self.assertNotIn(str(STRAY), self.ran, "doctor executed the stray client")
        self.assertTrue(self.ran)
        self.assertEqual(set(self.ran), {str(EXCLUDED)})

    def test_the_shadow_is_reported_even_with_the_installers_override(self):
        """The lfr-tunnel installer sets LDM_LFR_TUNNEL_BIN to the good path;
        a stray copy earlier on PATH still shadows it in a shell."""
        self.fake([EXCLUDED, STRAY], on_path=STRAY)
        with patch.dict("os.environ", {"LDM_LFR_TUNNEL_BIN": str(EXCLUDED)}):
            status, ok = self.check()
        self.assertEqual(ok, "warn")
        self.assertIn(str(STRAY), status)
        self.assertNotIn(str(STRAY), self.ran)

    def test_a_good_install_alone_is_clean(self):
        self.fake([EXCLUDED], on_path=EXCLUDED)
        status, ok = self.check()
        self.assertIs(ok, True)
        self.assertNotIn("PATH", status)

    def test_the_hint_names_the_installer_and_the_guide(self):
        self.fake([STRAY], on_path=STRAY)
        hint = doctor.lfr_tunnel_path_hint(self.manager)
        self.assertIsNotNone(hint)
        assert hint is not None
        self.assertIn(tcp.install_command(), hint)
        self.assertIn(tcp.MOVE_DOC_URL, hint)


class ThePathRule(unittest.TestCase):
    def test_windows_paths_compare_case_insensitively(self):
        """NTFS is case-insensitive: C:\\Users\\X\\Liferay\\... is the same file."""
        with patch("os.path.normcase", side_effect=str.lower):
            with patch.object(tcp, "excluded_client_path", return_value=EXCLUDED):
                upper = Path(str(EXCLUDED).replace("liferay", "Liferay"))
                self.assertTrue(tcp.is_excluded(upper))

    def test_the_installer_is_per_platform(self):
        with patch("platform.system", return_value="Windows"):
            self.assertIn("install.ps1", tcp.install_command())
            self.assertEqual(tcp.client_name(), "lfr-tunnel.exe")
        with patch("platform.system", return_value="Darwin"):
            self.assertIn("install.sh", tcp.install_command())


if __name__ == "__main__":
    unittest.main()

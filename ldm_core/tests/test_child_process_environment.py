"""Processes LDM leaves running do not inherit its PyInstaller state (LDM-#2708).

`ldm.exe` is a PyInstaller one-file build. It unpacks into %TEMP%\\_MEI... and
exports `_PYI_*` (and `_MEIPASS2` on older bootloaders) pointing at that folder.
A process that outlives this ldm.exe and later starts ldm.exe again -- the
lfr-tunnel client running `ldm tunnel-event` hooks, a detached dashboard --
handed that state on, so the new ldm.exe looked for python313.dll in a folder
that had been deleted, and failed. LDM-#2411 fixed it for the updater only.

Every test here drives the real launch code and reads the `env` it actually
passed to the process boundary, because a helper that is correct but unused at
a call site is exactly the bug.
"""

import os
import unittest
from pathlib import Path
from typing import Any, ClassVar
from unittest.mock import MagicMock, patch

from ldm_core.tests import test_share
from ldm_core.utils import child_process_environment

INHERITED: dict[str, str] = {
    "_PYI_APPLICATION_HOME_DIR": r"C:\Temp\_MEI000077402",
    "_PYI_ARCHIVE_FILE": r"C:\Users\me\bin\ldm.exe",
    "_PYI_PARENT_PROCESS_LEVEL": "1",
    "_MEIPASS2": r"C:\Temp\_MEI000077402",
    "PATH": r"C:\Windows",
}


class _AssertsCleanEnv(unittest.TestCase):
    def assert_clean(self, env):
        self.assertIsNotNone(env, "no env= was passed; the child inherits ours")
        self.assertEqual(env.get("PYINSTALLER_RESET_ENVIRONMENT"), "1")
        self.assertEqual([k for k in env if k.startswith("_PYI_")], [])
        self.assertNotIn("_MEIPASS2", env)
        self.assertEqual(env.get("PATH"), r"C:\Windows")  # everything else kept


class TheHelper(_AssertsCleanEnv):
    def test_it_drops_pyinstaller_state_and_requests_a_reset(self):
        with patch.dict(os.environ, INHERITED, clear=True):
            self.assert_clean(child_process_environment())

    def test_it_returns_a_copy(self):
        with patch.dict(os.environ, INHERITED, clear=True):
            env = child_process_environment()
            env["EXTRA"] = "x"
            self.assertNotIn("EXTRA", os.environ)

    def test_the_updater_still_gets_exactly_the_same_environment(self):
        from ldm_core.diagnostics.upgrade import _updater_environment

        with patch.dict(os.environ, INHERITED, clear=True):
            self.assertEqual(_updater_environment(), child_process_environment())


class TheNativeTunnelClientGetsACleanEnvironment(_AssertsCleanEnv):
    """The client daemonises and runs `ldm tunnel-event` hooks with this env."""

    service: Any
    mock_manager: Any

    def setUp(self):
        test_share.TestShareService.setUp(self)  # type: ignore[arg-type]
        self.service._ensure_binary = MagicMock(  # type: ignore[method-assign]
            return_value=Path("/fake/bin/lfr-tunnel")
        )
        self.service._get_auth_token = MagicMock(return_value="my-token")  # type: ignore[method-assign]
        self.service._register_tunnel_hooks_once = MagicMock()  # type: ignore[method-assign]

    @patch("subprocess.run")
    def test_the_client_launch_env_is_scrubbed(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")
        with patch.dict(os.environ, INHERITED, clear=True):
            self.service.cmd_start(subdomain="demo", ports="9090")

        (launch,) = [
            c
            for c in mock_run.call_args_list
            if c.args[0][0] == "/fake/bin/lfr-tunnel" and "-background" in c.args[0]
        ]
        env = launch.kwargs.get("env")
        self.assert_clean(env)
        self.assertEqual(env["LFT_CLIENT_TOKEN"], "my-token")


class TheTunnelSidecarComposeGetsACleanEnvironment(_AssertsCleanEnv):
    service: Any
    mock_manager: Any

    def setUp(self):
        test_share.TestShareService.setUp(self)  # type: ignore[arg-type]
        self.service._get_auth_token = MagicMock(return_value="tok")  # type: ignore[method-assign]
        self.mock_manager.detect_project_path = MagicMock(  # type: ignore[method-assign]
            return_value=Path("/fake/myproj")
        )
        self.service._get_docker_installed_version = MagicMock(return_value=None)  # type: ignore[method-assign]
        self.service.resolve_public_tunnel_url = MagicMock(  # type: ignore[method-assign]
            return_value="https://demo.lfr-demo.online"
        )
        self.service._sync_gui_state = MagicMock()  # type: ignore[method-assign]

    @patch("ldm_core.utils.get_compose_cmd", return_value=["docker-compose"])
    @patch("subprocess.run")
    def test_compose_up_env_is_scrubbed(self, mock_run, _compose):
        mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")
        with patch.dict(os.environ, INHERITED, clear=True):
            self.service.cmd_start(
                project_id="myproj", subdomain="demo", provider="lfr-tunnel-docker"
            )

        (up,) = [
            c
            for c in mock_run.call_args_list
            if c.args[0] == ["docker-compose", "up", "-d", "lfr-tunnel"]
        ]
        env = up.kwargs.get("env")
        self.assert_clean(env)
        self.assertEqual(env["LFT_CLIENT_TOKEN"], "tok")


class TheDetachedDashboardGetsACleanEnvironment(_AssertsCleanEnv):
    """`ldm dashboard --background` and the dashboard's own background
    commands start ldm again, detached, and then this process exits."""

    PLATFORMS: ClassVar[tuple[str, ...]] = ("win32", "linux")

    def _popen_env(self, launch, platform):
        with (
            patch.dict(os.environ, INHERITED, clear=True),
            patch("sys.platform", platform),
            patch("subprocess.Popen") as popen,
            patch("subprocess.CREATE_NEW_PROCESS_GROUP", 0x200, create=True),
        ):
            launch()
        popen.assert_called_once()
        return popen.call_args.kwargs.get("env")

    def test_dashboard_background(self):
        from ldm_core.handlers.dashboard import DashboardService

        service = DashboardService(MagicMock())

        def launch():
            with patch("ldm_core.handlers.dashboard.UI"):
                service.cmd_dashboard(port=19000, background=True)

        for platform in self.PLATFORMS:
            with self.subTest(platform=platform):
                self.assert_clean(self._popen_env(launch, platform))

    def test_dashboard_background_commands(self):
        from ldm_core.dashboard.server import run_background_ldm_cmd

        for platform in self.PLATFORMS:
            with self.subTest(platform=platform):
                self.assert_clean(
                    self._popen_env(lambda: run_background_ldm_cmd(["up"]), platform)
                )


if __name__ == "__main__":
    unittest.main()

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from ldm_core.handlers.share import ShareService


class MockConfig:
    def get_global_config(self):
        return {}


class MockManager:
    def __init__(self):
        self.non_interactive = True
        self.verbose = False
        self.config = MockConfig()
        self.args = MagicMock()
        self.runtime = MagicMock()
        self.workspace = MagicMock()

    def detect_project_path(self, project_id=None):
        return None

    def read_meta(self, root):
        return {}

    def write_meta(self, root, meta):
        pass

    def setup_paths(self, root):
        return {"root": Path(root)}

    def get_container_status(self, container_name, target_name=None):
        # LDM-#2009: cmd_start() now refuses a tunnel to a project that is not
        # running, so every test exercising it needs an answer here. "running"
        # is the default because these tests are about what a share does, not
        # about the precondition -- TestRefusesATunnelToAStoppedProject drives
        # the other states.
        return "running"


class TestShareService(unittest.TestCase):
    def setUp(self):
        self.mock_manager = MockManager()
        self.service = ShareService(self.mock_manager)
        # Mock poll health check to prevent real HTTP loops in base cmd_start tests
        self.service._poll_tunnel_health = MagicMock(return_value=(True, None))  # type: ignore[method-assign]
        # Mock resolve existing binary by default to keep unit tests isolated from host environment
        self.service._resolve_existing_binary = MagicMock(return_value=None)  # type: ignore[method-assign]
        # LDM-#1248: cmd_status() queries the live lfr-tunnel client API on
        # http://127.0.0.1:4040 before anything else. Left unmocked these tests
        # issue real HTTP requests, so they passed only while no tunnel happened
        # to be running on the host and failed the moment one was started --
        # blocking every commit for anyone actually using `ldm share`. Default to
        # "no live tunnel"; tests covering the API branch override this.
        self.service._get_tunnel_api_state = MagicMock(return_value={})  # type: ignore[method-assign]

    @patch("ldm_core.handlers.tunnel_client_path.get_actual_home")
    @patch("platform.system")
    def test_get_binary_path(self, mock_system, mock_home):
        mock_home.return_value = Path("/fake/home")

        # LDM-#1576: the notional path is the EDR-whitelisted location, not
        # the legacy ~/.ldm/bin. LDM no longer installs anything, so this is
        # only used for messages and not-found checks -- it names where the
        # binary belongs.
        #
        # Unix
        mock_system.return_value = "Darwin"
        self.assertEqual(
            self.service._get_binary_path(),
            Path("/fake/home/liferay/lfr-tunnel/lfr-tunnel"),
        )

        # Windows
        mock_system.return_value = "Windows"
        self.assertEqual(
            self.service._get_binary_path(),
            Path("/fake/home/liferay/lfr-tunnel/lfr-tunnel.exe"),
        )

    @patch("subprocess.run")
    def test_get_installed_version(self, mock_run):
        mock_bin = MagicMock()
        mock_bin.exists.return_value = True

        # Successful version query
        mock_res = MagicMock()
        mock_res.stdout = "lfr-tunnel version v1.2.3"
        mock_res.stderr = ""
        mock_res.returncode = 0
        mock_run.return_value = mock_res

        ver = self.service._get_installed_version(mock_bin)
        self.assertEqual(ver, "1.2.3")

        # Version query with leading version prefix or raw number
        mock_res.stdout = "0.5.4"
        ver = self.service._get_installed_version(mock_bin)
        self.assertEqual(ver, "0.5.4")

        # Missing binary
        mock_bin.exists.return_value = False
        self.assertIsNone(self.service._get_installed_version(mock_bin))

    # LDM-#1576: test_ensure_binary_download removed. It asserted that
    # _ensure_binary downloaded a client from a GitHub release and chmod'd it
    # executable -- behaviour deliberately deleted, because LDM does not
    # install unsigned binaries. That the fetch is gone (not merely
    # unreachable) is asserted by TestNoDownloadRemains in
    # test_tunnel_not_managed.py.

    @patch("subprocess.run")
    @patch("ldm_core.handlers.share.UI")
    def test_verify_compatibility_below_minimum_warns(self, mock_ui, mock_run):
        mock_bin = MagicMock()
        mock_bin.exists.return_value = True

        mock_res = MagicMock()
        mock_res.returncode = 0
        mock_res.stdout = '{"latest_version": "v1.3.0", "min_version": "v1.0.0"}'
        mock_run.return_value = mock_res

        # LDM-#2504: below min_version warns and continues -- the gateway's
        # grace period decides, not LDM.
        self.service._verify_compatibility([str(mock_bin)], "0.9.0")

        mock_ui.die.assert_not_called()
        mock_ui.warning.assert_called_once()
        message = mock_ui.warning.call_args[0][0]
        self.assertIn("below the gateway's minimum version (v1.0.0)", message)
        self.assertIn("grace period", message)
        self.assertIn("docker pull peterjrichards/lfr-tunnel", message)

    @patch("subprocess.run")
    @patch("ldm_core.handlers.share.UI")
    def test_verify_compatibility_soft_warning(self, mock_ui, mock_run):
        mock_bin = MagicMock()
        mock_bin.exists.return_value = True

        mock_res = MagicMock()
        mock_res.returncode = 0
        mock_res.stdout = '{"latest_version": "v1.3.0", "min_version": "v1.0.0"}'
        mock_run.return_value = mock_res

        # Local version >= min_version but < latest_version -> Soft Warning
        self.service._verify_compatibility([str(mock_bin)], "1.2.0")

        mock_ui.warning.assert_called_once_with(
            "An update is available for lfr-tunnel (Current: v1.2.0, Latest: v1.3.0)"
        )
        mock_ui.die.assert_not_called()

    @patch("subprocess.run")
    @patch("ldm_core.handlers.share.UI")
    def test_verify_compatibility_ok(self, mock_ui, mock_run):
        mock_bin = MagicMock()
        mock_bin.exists.return_value = True

        mock_res = MagicMock()
        mock_res.returncode = 0
        mock_res.stdout = '{"latest_version": "v1.3.0", "min_version": "v1.0.0"}'
        mock_run.return_value = mock_res

        # Local version >= latest_version -> No Warning
        self.service._verify_compatibility([str(mock_bin)], "1.3.0")

        mock_ui.warning.assert_not_called()
        mock_ui.die.assert_not_called()

    @patch("ldm_core.handlers.share.get_actual_home")
    @patch.dict(os.environ, {"LFT_CLIENT_TOKEN": "env-token"})
    def test_get_auth_token_env(self, mock_home):
        # 1. From Env var
        token = self.service._get_auth_token()
        self.assertEqual(token, "env-token")

    # LDM-#2705: the keyring is mocked in every resolution test. The file now
    # outranks it and a differing keyring copy is refreshed from the file, so
    # an unmocked keyring here would WRITE the developer's real vault.
    @patch("ldm_core.utils.set_keyring_token")
    @patch("ldm_core.utils.get_keyring_token", return_value=None)
    @patch("ldm_core.handlers.share.get_actual_home")
    @patch.dict(os.environ, {}, clear=True)
    def test_get_auth_token_file(self, mock_home, _mock_get_kr, _mock_set_kr):
        mock_home.return_value = Path("/fake/home")

        # 2. From file
        with patch("pathlib.Path.exists", return_value=True):
            with patch("pathlib.Path.read_text", return_value="file-token\n"):
                token = self.service._get_auth_token()
                self.assertEqual(token, "file-token")

    @patch("ldm_core.utils.get_keyring_token", return_value=None)
    @patch("ldm_core.handlers.share.get_actual_home")
    @patch.dict(os.environ, {}, clear=True)
    def test_get_auth_token_config(self, mock_home, _mock_get_kr):
        mock_home.return_value = Path("/fake/home")

        # 3. From global config
        with patch("pathlib.Path.exists", return_value=False):
            self.mock_manager.config.get_global_config = MagicMock(  # type: ignore[method-assign]
                return_value={"lfr_tunnel_token": "config-token"}
            )
            token = self.service._get_auth_token()
            self.assertEqual(token, "config-token")

    @patch("ldm_core.handlers.share.get_actual_home")
    @patch("ldm_core.utils.get_keyring_token")
    @patch.dict(os.environ, {}, clear=True)
    def test_get_auth_token_keyring(self, mock_get_keyring, mock_home):
        mock_get_keyring.return_value = "keyring-token"
        # The token file now outranks the keyring (LDM-#2705): make sure there
        # is none, rather than reading the developer's real one.
        mock_home.return_value = Path("/fake/home")

        # OS Keyring, with no ~/.lfr-tunnel/token
        with patch("pathlib.Path.exists", return_value=False):
            token = self.service._get_auth_token()
        self.assertEqual(token, "keyring-token")
        mock_get_keyring.assert_called_with(
            "liferay-docker-manager", "lfr_tunnel_token"
        )

    @patch("ldm_core.handlers.share.get_actual_home")
    @patch("ldm_core.utils.get_keyring_token")
    @patch("ldm_core.utils.set_keyring_token")
    @patch("ldm_core.utils.save_global_config_safe")
    @patch("ldm_core.utils.safe_write_text")
    @patch("ldm_core.ui.UI.ask")
    @patch.dict(os.environ, {}, clear=True)
    def test_get_auth_token_interactive_prompt_keyring(
        self,
        mock_ask,
        mock_safe_write,
        mock_save_config,
        mock_set_keyring,
        mock_get_keyring,
        mock_home,
    ):
        mock_home.return_value = Path("/fake/home")
        mock_get_keyring.return_value = None
        mock_ask.return_value = "user-entered-token"
        self.mock_manager.non_interactive = False
        self.mock_manager.config.get_global_config = MagicMock(return_value={})  # type: ignore[method-assign]

        with (
            patch("pathlib.Path.exists", return_value=False),
            patch("pathlib.Path.mkdir"),
        ):
            token = self.service._get_auth_token()
            self.assertEqual(token, "user-entered-token")
            mock_set_keyring.assert_called_with(
                "liferay-docker-manager", "lfr_tunnel_token", "user-entered-token"
            )
            mock_save_config.assert_called_once()
            mock_safe_write.assert_called_with(
                Path("/fake/home/.lfr-tunnel/token"),
                "user-entered-token",
                mode=0o600,
            )

    @patch("subprocess.run")
    def test_cmd_start(self, mock_run):
        # Mock ensures we have token and binary
        self.service._ensure_binary = MagicMock(  # type: ignore[method-assign]
            return_value=Path("/fake/bin/lfr-tunnel")
        )
        self.service._get_auth_token = MagicMock(return_value="my-token")  # type: ignore[method-assign]

        mock_res = MagicMock()
        mock_res.returncode = 0
        mock_res.stdout = "Tunnel started successfully."
        mock_run.return_value = mock_res

        self.service.cmd_start(subdomain="custom-sub", ports="9090")

        # Verify Popen/run invocation arguments
        mock_run.assert_called_once()
        cmd_args = mock_run.call_args[0][0]
        self.assertEqual(cmd_args[0], "/fake/bin/lfr-tunnel")
        self.assertIn("-background", cmd_args)
        self.assertIn("custom-sub", cmd_args)
        self.assertIn("9090", cmd_args)

        # Check token passed in environment
        env = mock_run.call_args[1]["env"]
        self.assertEqual(env["LFT_CLIENT_TOKEN"], "my-token")
        self.assertEqual(env["LFR_TUNNEL_TOKEN"], "my-token")

    @patch("ldm_core.utils.get_compose_cmd", return_value=["docker-compose"])
    @patch("subprocess.run")
    def test_cmd_start_docker(self, mock_run, mock_get_compose):
        self.service._get_auth_token = MagicMock(return_value="my-token")  # type: ignore[method-assign]
        self.mock_manager.detect_project_path = MagicMock(  # type: ignore[method-assign]
            return_value=Path("/fake/myproj")
        )
        mock_res = MagicMock()
        mock_res.returncode = 0
        mock_run.return_value = mock_res

        self.service.cmd_start(
            project_id="myproj",
            subdomain="custom-sub",
            ports="9090",
            provider="lfr-tunnel-docker",
        )

        # Verify sync_stack call
        self.mock_manager.runtime.cmd_run.assert_called_once()

        # Verify subprocess.run call to start container via docker compose
        # LDM-#2570: the sidecar is asked for its URL after the compose up,
        # so the up is no longer necessarily the last call.
        self.assertTrue(mock_run.call_count >= 1)
        calls = [c[0][0] for c in mock_run.call_args_list]
        self.assertIn(["docker-compose", "up", "-d", "lfr-tunnel"], calls)

    @patch("ldm_core.utils.get_compose_cmd", return_value=["docker-compose"])
    @patch("subprocess.run")
    def test_cmd_start_docker_custom_image(self, mock_run, mock_get_compose):
        self.service._get_auth_token = MagicMock(return_value="my-token")  # type: ignore[method-assign]
        self.mock_manager.detect_project_path = MagicMock(  # type: ignore[method-assign]
            return_value=Path("/fake/myproj")
        )
        self.mock_manager.write_meta = MagicMock()  # type: ignore[method-assign]
        mock_res = MagicMock()
        mock_res.returncode = 0
        mock_run.return_value = mock_res

        self.service.cmd_start(
            project_id="myproj",
            subdomain="custom-sub",
            ports="9090",
            provider="lfr-tunnel-docker",
            image="custom/lfr-tunnel:latest",
        )

        # Verify metadata write contains custom image
        self.mock_manager.write_meta.assert_called_once()
        written_meta = self.mock_manager.write_meta.call_args[0][1]
        self.assertEqual(written_meta["share_image"], "custom/lfr-tunnel:latest")

    @patch("subprocess.run")
    def test_cmd_status(self, mock_run):
        self.service._ensure_binary = MagicMock(  # type: ignore[method-assign]
            return_value=Path("/fake/bin/lfr-tunnel")
        )

        mock_res = MagicMock()
        mock_res.returncode = 0
        mock_res.stdout = "Tunnel is active."
        mock_run.return_value = mock_res

        self.service.cmd_status()
        mock_run.assert_called_once_with(
            ["/fake/bin/lfr-tunnel", "-status"],
            capture_output=True,
            text=True,
            check=False,
        )

    @patch("ldm_core.ui.UI.raw")
    @patch("subprocess.run")
    def test_cmd_status_prefers_live_api_over_binary(self, mock_run, mock_raw):
        """LDM-#1248: when the client API answers, cmd_status must use it and not shell out.

        This branch (share.py:935-973) previously had no coverage at all -- no
        test ever supplied API data -- which is why nobody noticed the four
        sibling tests were reaching the real network to get an empty result.
        """
        self.service._ensure_binary = MagicMock(  # type: ignore[method-assign]
            return_value=Path("/fake/bin/lfr-tunnel")
        )
        self.service._get_tunnel_api_state = MagicMock(  # type: ignore[method-assign]
            return_value={
                "info": {"status": "healthy"},
                "state": {
                    "subdomain": "aica",
                    "connected": True,
                    "connection_state": "connected",
                    "public_urls": ["https://aica.example.dev"],
                },
            }
        )

        self.service.cmd_status()

        mock_run.assert_not_called()
        rendered = " ".join(str(c[0][0]) for c in mock_raw.call_args_list)
        self.assertIn("aica", rendered)
        self.assertIn("healthy", rendered)
        self.assertIn("https://aica.example.dev", rendered)

    @patch("subprocess.run")
    def test_cmd_status_falls_back_to_binary_when_api_silent(self, mock_run):
        """LDM-#1248: with no live tunnel, cmd_status must still query the binary."""
        self.service._ensure_binary = MagicMock(  # type: ignore[method-assign]
            return_value=Path("/fake/bin/lfr-tunnel")
        )
        self.service._get_tunnel_api_state = MagicMock(return_value={})  # type: ignore[method-assign]

        mock_res = MagicMock()
        mock_res.returncode = 0
        mock_res.stdout = "Tunnel is active."
        mock_run.return_value = mock_res

        self.service.cmd_status()

        mock_run.assert_called_once_with(
            ["/fake/bin/lfr-tunnel", "-status"],
            capture_output=True,
            text=True,
            check=False,
        )

    @patch("subprocess.run")
    def test_cmd_stop(self, mock_run):
        self.service._ensure_binary = MagicMock(  # type: ignore[method-assign]
            return_value=Path("/fake/bin/lfr-tunnel")
        )

        mock_res = MagicMock()
        mock_res.returncode = 0
        mock_res.stdout = "Tunnel stopped."
        mock_run.return_value = mock_res

        self.service.cmd_stop()
        mock_run.assert_called_once_with(
            ["/fake/bin/lfr-tunnel", "-stop"],
            capture_output=True,
            text=True,
            check=False,
        )

    @patch("ldm_core.utils.get_compose_cmd", return_value=["docker-compose"])
    @patch("subprocess.run")
    @patch("ldm_core.ui.UI.detail")
    def test_cmd_status_docker_running(self, mock_detail, mock_run, mock_get_compose):
        self.mock_manager.detect_project_path = MagicMock(  # type: ignore[method-assign]
            return_value=Path("/fake/myproj")
        )
        self.mock_manager.read_meta = MagicMock(  # type: ignore[method-assign]
            return_value={"share_provider": "lfr-tunnel-docker"}
        )

        mock_res_ps = MagicMock()
        mock_res_ps.stdout = "Up 2 minutes\n"
        mock_res_json = MagicMock()
        mock_res_json.stdout = "not JSON"  # Fail json check so it falls back to logs
        mock_res_logs = MagicMock()
        mock_res_logs.stdout = "some logs"

        # We need mock_run side effects for three runs: docker compose ps, status-json, then docker compose logs
        mock_run.side_effect = [mock_res_ps, mock_res_json, mock_res_logs]

        self.service.cmd_status(project_id="myproj")

        # Verify docker compose ps args
        ps_args = mock_run.call_args_list[0][0][0]
        self.assertEqual(
            ps_args,
            ["docker-compose", "ps", "lfr-tunnel", "--format", "{{.Status}}"],
        )

        # Verify status-json args
        json_args = mock_run.call_args_list[1][0][0]
        self.assertEqual(
            json_args,
            [
                "docker",
                "exec",
                "myproj-lfr-tunnel",
                "./lfr-tunnel",
                "-status-json",
                "-subdomain",
                "myproj",
            ],
        )

        # Verify docker compose logs args
        logs_args = mock_run.call_args_list[2][0][0]
        self.assertEqual(
            logs_args, ["docker-compose", "logs", "--tail", "10", "lfr-tunnel"]
        )
        mock_detail.assert_called_with("lfr-tunnel container is running: Up 2 minutes")

    @patch("ldm_core.utils.get_compose_cmd", return_value=["docker-compose"])
    @patch("subprocess.run")
    @patch("ldm_core.ui.UI.success")
    def test_cmd_stop_docker(self, mock_success, mock_run, mock_get_compose):
        self.mock_manager.detect_project_path = MagicMock(  # type: ignore[method-assign]
            return_value=Path("/fake/myproj")
        )
        self.mock_manager.read_meta = MagicMock(  # type: ignore[method-assign]
            return_value={"share_provider": "lfr-tunnel-docker"}
        )

        mock_res = MagicMock()
        mock_res.returncode = 0
        mock_run.return_value = mock_res

        self.service.cmd_stop(project_id="myproj")

        mock_run.assert_called_once_with(
            ["docker-compose", "rm", "-fs", "lfr-tunnel"],
            cwd="/fake/myproj",
            capture_output=True,
            text=True,
            check=False,
        )
        mock_success.assert_called_with("Tunnel container stopped and removed.")

    @patch("subprocess.run")
    @patch("requests.get")
    def test_poll_tunnel_health_native_success(self, mock_get, mock_run):
        # Un-mock _poll_tunnel_health for the check test
        self.service._poll_tunnel_health = ShareService._poll_tunnel_health.__get__(  # type: ignore[method-assign]
            self.service, ShareService
        )
        self.service._ensure_binary = MagicMock(  # type: ignore[method-assign]
            return_value=Path("/fake/bin/lfr-tunnel")
        )

        mock_run_res = MagicMock()
        mock_run_res.stdout = ""  # Return empty so it falls back to requests
        mock_run.return_value = mock_run_res

        mock_res = MagicMock()
        mock_res.status_code = 200
        mock_res.json.return_value = {"status": "healthy"}
        mock_get.return_value = mock_res

        success, err = self.service._poll_tunnel_health("custom-sub", timeout=1)
        self.assertTrue(success)
        self.assertIsNone(err)

    @patch("subprocess.run")
    @patch("requests.get")
    def test_poll_tunnel_health_native_legacy_fallback(self, mock_get, mock_run):
        self.service._poll_tunnel_health = ShareService._poll_tunnel_health.__get__(  # type: ignore[method-assign]
            self.service, ShareService
        )
        self.service._ensure_binary = MagicMock(  # type: ignore[method-assign]
            return_value=Path("/fake/bin/lfr-tunnel")
        )

        mock_run_res = MagicMock()
        mock_run_res.stdout = ""  # Return empty so it falls back to requests
        mock_run.return_value = mock_run_res

        mock_res = MagicMock()
        mock_res.status_code = 404
        mock_get.return_value = mock_res

        success, err = self.service._poll_tunnel_health("custom-sub", timeout=1)
        self.assertTrue(success)
        self.assertIsNone(err)

    @patch("subprocess.run")
    def test_poll_tunnel_health_docker_success(self, mock_run):
        self.service._poll_tunnel_health = ShareService._poll_tunnel_health.__get__(  # type: ignore[method-assign]
            self.service, ShareService
        )

        mock_res = MagicMock()
        mock_res.returncode = 0
        mock_res.stdout = "healthy"
        mock_res.stderr = ""
        mock_run.return_value = mock_res

        success, err = self.service._poll_tunnel_health(
            "custom-sub", container_name="myproj-lfr-tunnel", timeout=1
        )
        self.assertTrue(success)
        self.assertIsNone(err)

    @patch("ldm_core.handlers.share.UI")
    def test_resolve_share_config_custom_domain_shows_portal_note(self, mock_ui):
        # LDM-#1038: a vanity domain should get an always-visible note about
        # portal registration -- UI.info, not UI.detail, so it isn't hidden
        # behind --info/--verbose.
        provider, domain = self.service.resolve_share_config(
            provider="lfr-tunnel", domain="dev.solaramoto.com"
        )
        self.assertEqual(domain, "dev.solaramoto.com")
        mock_ui.info.assert_called_once()
        note = mock_ui.info.call_args[0][0]
        self.assertIn("dev.solaramoto.com", note)
        self.assertIn("lfr-demo.online", note)
        self.assertIn("lfr-demo.se", note)

    @patch("ldm_core.handlers.share.UI")
    def test_resolve_share_config_custom_domain_note_shown_only_once(self, mock_ui):
        # LDM-#1075: resolve_share_config() is legitimately called multiple
        # times across a single `ldm run --share` invocation (config
        # resolution, compose-file generation, then cmd_start itself) -- the
        # note must not repeat every time, even though the domain is
        # re-resolved on each call.
        for _ in range(3):
            self.service.resolve_share_config(
                provider="lfr-tunnel", domain="dev.solaramoto.com"
            )
        mock_ui.info.assert_called_once()

    @patch("ldm_core.handlers.share.UI")
    def test_resolve_share_config_known_domain_no_note(self, mock_ui):
        provider, domain = self.service.resolve_share_config(
            provider="lfr-tunnel", domain="lfr-demo.se"
        )
        self.assertEqual(domain, "lfr-demo.se")
        mock_ui.info.assert_not_called()

    @patch("ldm_core.handlers.share.UI")
    def test_resolve_share_config_ngrok_custom_value_no_note(self, mock_ui):
        # Scope constraint: custom-domain guidance is Liferay Tunnel-only.
        provider, domain = self.service.resolve_share_config(
            provider="ngrok", domain="whatever.example.com"
        )
        self.assertEqual(provider, "ngrok")
        mock_ui.info.assert_not_called()

    def test_get_known_tunnel_base_domains_default(self):
        # No ~/.ldmrc override -- falls back to the built-in Liferay
        # Tunnel gateway domains.
        self.assertEqual(
            self.service.get_known_tunnel_base_domains(),
            ["lfr-demo.online", "lfr-demo.se"],
        )

    def test_get_known_tunnel_base_domains_ldmrc_override(self):
        # LDM-#1077: self-hosted Liferay Tunnel deployments run their own
        # gateway on entirely different domain(s) -- a ~/.ldmrc
        # "tunnel_base_domains" list *replaces* the built-in defaults
        # rather than adding to them.
        self.mock_manager.config.get_global_config = MagicMock(  # type: ignore[method-assign]
            return_value={"tunnel_base_domains": ["tunnel.example.internal"]}
        )
        self.assertEqual(
            self.service.get_known_tunnel_base_domains(),
            ["tunnel.example.internal"],
        )

    def test_get_known_tunnel_base_domains_ignores_invalid_override(self):
        # A malformed ~/.ldmrc value (wrong type, or an empty list) should
        # never leave the service with zero known domains -- fall back to
        # the built-in defaults instead.
        bad_values: list[object] = ["not-a-list", [], None, 42]
        for bad_value in bad_values:
            self.mock_manager.config.get_global_config = MagicMock(  # type: ignore[method-assign]
                return_value={"tunnel_base_domains": bad_value}
            )
            self.assertEqual(
                self.service.get_known_tunnel_base_domains(),
                ["lfr-demo.online", "lfr-demo.se"],
            )

    def test_get_default_tunnel_domain_default(self):
        self.assertEqual(self.service.get_default_tunnel_domain(), "lfr-demo.online")

    def test_get_default_tunnel_domain_ldmrc_override(self):
        self.mock_manager.config.get_global_config = MagicMock(  # type: ignore[method-assign]
            return_value={"tunnel_base_domains": ["tunnel.example.internal"]}
        )
        self.assertEqual(
            self.service.get_default_tunnel_domain(), "tunnel.example.internal"
        )

    def test_resolve_tunnel_gateway_url_known_domain(self):
        self.assertEqual(
            self.service.resolve_tunnel_gateway_url("lfr-demo.se"),
            "https://tunnel.lfr-demo.se",
        )

    def test_resolve_tunnel_gateway_url_custom_domain_falls_back_to_default(self):
        # LDM-#1077: the exact bug report -- a custom vanity domain
        # (public-URL-only, #1038) must never be dialed as the gateway
        # itself; it falls back to the default known base domain.
        self.assertEqual(
            self.service.resolve_tunnel_gateway_url("dev.solaramoto.com"),
            "https://tunnel.lfr-demo.online",
        )

    def test_resolve_tunnel_gateway_url_respects_ldmrc_override(self):
        self.mock_manager.config.get_global_config = MagicMock(  # type: ignore[method-assign]
            return_value={"tunnel_base_domains": ["tunnel.example.internal"]}
        )
        # A domain matching the self-hosted override resolves directly...
        self.assertEqual(
            self.service.resolve_tunnel_gateway_url("tunnel.example.internal"),
            "https://tunnel.tunnel.example.internal",
        )
        # ...and anything else still falls back to that override's default,
        # not the built-in Liferay domains.
        self.assertEqual(
            self.service.resolve_tunnel_gateway_url("some-vanity-domain.com"),
            "https://tunnel.tunnel.example.internal",
        )

    def test_diagnose_tunnel_info_auth_failure(self):
        info = {"auth": {"valid": False, "error_message": "Invalid token"}}
        res = self.service._diagnose_tunnel_info(info, "sub")
        self.assertIn("Authentication Failed", res)
        self.assertIn("Invalid token", res)

    def test_diagnose_tunnel_info_conflict(self):
        info = {
            "auth": {"valid": True},
            "subdomain": {"conflict": True, "leased": False},
        }
        res = self.service._diagnose_tunnel_info(info, "sub")
        self.assertIn("Subdomain Conflict", res)

    def test_diagnose_tunnel_info_destination_offline(self):
        info = {
            "auth": {"valid": True},
            "subdomain": {"conflict": False, "leased": True},
            "destination": {"responsive": False, "port": 8080},
        }
        res = self.service._diagnose_tunnel_info(info, "sub")
        self.assertIn("Downstream Offline", res)

    @patch("subprocess.run")
    def test_cmd_inspector_success(self, mock_run):
        self.mock_manager.detect_project_path = MagicMock(  # type: ignore[method-assign]
            return_value=Path("/fake/myproj")
        )
        self.mock_manager.read_meta = MagicMock(  # type: ignore[method-assign]
            return_value={"share_provider": "lfr-tunnel-docker"}
        )

        mock_inspect_res = MagicMock()
        mock_inspect_res.returncode = 0
        mock_inspect_res.stdout = "true"

        mock_rm_res = MagicMock()
        mock_stop_res = MagicMock()

        mock_run.side_effect = [
            mock_inspect_res,
            mock_rm_res,
            KeyboardInterrupt(),
            mock_stop_res,
        ]

        self.service.cmd_inspector("myproj")

        mock_run.assert_any_call(
            ["docker", "inspect", "-f", "{{.State.Running}}", "myproj-lfr-tunnel"],
            capture_output=True,
            text=True,
            check=False,
        )
        mock_run.assert_any_call(
            ["docker", "rm", "-f", "myproj-lfr-tunnel-inspector-proxy"],
            capture_output=True,
            check=False,
        )
        mock_run.assert_any_call(
            [
                "docker",
                "run",
                "--rm",
                "--name",
                "myproj-lfr-tunnel-inspector-proxy",
                "--network",
                "liferay-net",
                "-p",
                "4040:4040",
                "alpine/socat",
                "tcp-listen:4040,fork,reuseaddr",
                "tcp-connect:myproj-lfr-tunnel:4040",
            ],
            check=True,
        )
        mock_run.assert_any_call(
            ["docker", "stop", "myproj-lfr-tunnel-inspector-proxy"],
            capture_output=True,
            check=False,
        )

    @patch("subprocess.run")
    def test_cmd_inspector_custom_port(self, mock_run):
        self.mock_manager.detect_project_path = MagicMock(  # type: ignore[method-assign]
            return_value=Path("/fake/myproj")
        )
        self.mock_manager.read_meta = MagicMock(  # type: ignore[method-assign]
            return_value={"share_provider": "lfr-tunnel-docker"}
        )

        mock_inspect_res = MagicMock()
        mock_inspect_res.returncode = 0
        mock_inspect_res.stdout = "true"

        mock_rm_res = MagicMock()
        mock_stop_res = MagicMock()

        mock_run.side_effect = [
            mock_inspect_res,
            mock_rm_res,
            KeyboardInterrupt(),
            mock_stop_res,
        ]

        self.service.cmd_inspector("myproj", port=4045)

        mock_run.assert_any_call(
            [
                "docker",
                "run",
                "--rm",
                "--name",
                "myproj-lfr-tunnel-inspector-proxy",
                "--network",
                "liferay-net",
                "-p",
                "4045:4040",
                "alpine/socat",
                "tcp-listen:4040,fork,reuseaddr",
                "tcp-connect:myproj-lfr-tunnel:4040",
            ],
            check=True,
        )

    def test_cmd_inspector_native_provider_error(self):
        self.mock_manager.detect_project_path = MagicMock(  # type: ignore[method-assign]
            return_value=Path("/fake/myproj")
        )
        self.mock_manager.read_meta = MagicMock(  # type: ignore[method-assign]
            return_value={"share_provider": "lfr-tunnel"}
        )

        with self.assertRaises(SystemExit):
            self.service.cmd_inspector("myproj")

    @patch("subprocess.run")
    def test_cmd_inspector_not_running_error(self, mock_run):
        self.mock_manager.detect_project_path = MagicMock(  # type: ignore[method-assign]
            return_value=Path("/fake/myproj")
        )
        self.mock_manager.read_meta = MagicMock(  # type: ignore[method-assign]
            return_value={"share_provider": "lfr-tunnel-docker"}
        )

        mock_inspect_res = MagicMock()
        mock_inspect_res.returncode = 1
        mock_inspect_res.stdout = "false"
        mock_run.return_value = mock_inspect_res

        with self.assertRaises(SystemExit):
            self.service.cmd_inspector("myproj")

    @patch("subprocess.run")
    def test_poll_tunnel_health_docker_logs_unauthorized(self, mock_run):
        # Restore actual _poll_tunnel_health method for this test
        self.service._poll_tunnel_health = ShareService._poll_tunnel_health.__get__(  # type: ignore[method-assign]
            self.service, ShareService
        )

        mock_wget = MagicMock()
        mock_wget.returncode = 1
        mock_wget.stderr = "Connection refused"

        mock_inspect = MagicMock()
        mock_inspect.returncode = 0
        mock_inspect.stdout = "false"

        mock_logs = MagicMock()
        mock_logs.returncode = 0
        mock_logs.stdout = (
            "[Error] Failed to register: gateway error (401): unauthorized"
        )
        mock_logs.stderr = ""

        mock_run.side_effect = [mock_wget, mock_inspect, mock_logs]

        success, err = self.service._poll_tunnel_health(
            "custom-sub", container_name="myproj-lfr-tunnel", timeout=0.1
        )
        self.assertFalse(success)
        self.assertIn("Authentication Failed", err)

    @patch("subprocess.run")
    def test_poll_tunnel_health_docker_logs_conflict(self, mock_run):
        self.service._poll_tunnel_health = ShareService._poll_tunnel_health.__get__(  # type: ignore[method-assign]
            self.service, ShareService
        )

        mock_wget = MagicMock()
        mock_wget.returncode = 1
        mock_wget.stderr = "Connection refused"

        mock_inspect = MagicMock()
        mock_inspect.returncode = 0
        mock_inspect.stdout = "false"

        mock_logs = MagicMock()
        mock_logs.returncode = 0
        mock_logs.stdout = "[Error] Failed to register: subdomain conflict"
        mock_logs.stderr = ""

        mock_run.side_effect = [mock_wget, mock_inspect, mock_logs]

        success, err = self.service._poll_tunnel_health(
            "custom-sub", container_name="myproj-lfr-tunnel", timeout=0.1
        )
        self.assertFalse(success)
        self.assertIn("Subdomain Conflict", err)

    @patch("subprocess.run")
    def test_poll_tunnel_health_docker_logs_dns_failure_known_domain(self, mock_run):
        # LDM-#1038: a DNS lookup failure against a *known* base domain is a
        # genuine connectivity problem, not a missing portal registration --
        # the message should not suggest registering a vanity domain.
        self.service._poll_tunnel_health = ShareService._poll_tunnel_health.__get__(  # type: ignore[method-assign]
            self.service, ShareService
        )

        mock_wget_healthz = MagicMock()
        mock_wget_healthz.returncode = 1
        mock_wget_healthz.stderr = "Connection refused"

        mock_inspect = MagicMock()
        mock_inspect.returncode = 0
        mock_inspect.stdout = "true"

        mock_wget_info = MagicMock()
        mock_wget_info.returncode = 1
        mock_wget_info.stderr = "Connection refused"

        mock_logs = MagicMock()
        mock_logs.returncode = 0
        mock_logs.stdout = "dial tcp: lookup tunnel.lfr-demo.online: no such host"
        mock_logs.stderr = ""

        mock_run.side_effect = [
            mock_wget_healthz,
            mock_inspect,
            mock_wget_info,
            mock_logs,
        ]

        success, err = self.service._poll_tunnel_health(
            "custom-sub",
            container_name="myproj-lfr-tunnel",
            timeout=0.1,
            domain="lfr-demo.online",
        )
        self.assertFalse(success)
        self.assertIn("DNS Resolution Failed", err)
        self.assertIn("tunnel.lfr-demo.online", err)
        self.assertNotIn("portal", err.lower())

    @patch("subprocess.run")
    def test_poll_tunnel_health_docker_logs_dns_failure_custom_domain(self, mock_run):
        # LDM-#1038: the exact bug report -- a custom vanity domain that was
        # never registered/approved in the Liferay Tunnel portal fails DNS
        # resolution. The message must point at the portal instead of
        # reading like the gateway itself is down.
        self.service._poll_tunnel_health = ShareService._poll_tunnel_health.__get__(  # type: ignore[method-assign]
            self.service, ShareService
        )

        mock_wget_healthz = MagicMock()
        mock_wget_healthz.returncode = 1
        mock_wget_healthz.stderr = "Connection refused"

        mock_inspect = MagicMock()
        mock_inspect.returncode = 0
        mock_inspect.stdout = "true"

        mock_wget_info = MagicMock()
        mock_wget_info.returncode = 1
        mock_wget_info.stderr = "Connection refused"

        mock_logs = MagicMock()
        mock_logs.returncode = 0
        mock_logs.stdout = "dial tcp: lookup tunnel.dev.solaramoto.com: no such host"
        mock_logs.stderr = ""

        mock_run.side_effect = [
            mock_wget_healthz,
            mock_inspect,
            mock_wget_info,
            mock_logs,
        ]

        success, err = self.service._poll_tunnel_health(
            "custom-sub",
            container_name="myproj-lfr-tunnel",
            timeout=0.1,
            domain="dev.solaramoto.com",
        )
        self.assertFalse(success)
        self.assertIn("DNS Resolution Failed", err)
        self.assertIn("tunnel.dev.solaramoto.com", err)
        self.assertIn("dev.solaramoto.com", err)
        self.assertIn("portal", err.lower())
        self.assertIn("lfr-demo.online", err)

    @patch("subprocess.run")
    def test_poll_tunnel_health_uses_busybox_args(self, mock_run):
        self.service._poll_tunnel_health = ShareService._poll_tunnel_health.__get__(  # type: ignore[method-assign]
            self.service, ShareService
        )

        mock_res = MagicMock()
        mock_res.returncode = 0
        mock_res.stdout = "healthy"
        mock_res.stderr = ""
        mock_run.return_value = mock_res

        success, err = self.service._poll_tunnel_health(
            "custom-sub", container_name="myproj-lfr-tunnel", timeout=0.1
        )
        self.assertTrue(success)
        mock_run.assert_called_with(
            [
                "docker",
                "exec",
                "myproj-lfr-tunnel",
                "wget",
                "-qO-",
                "http://127.0.0.1:4040/api/healthz",
            ],
            capture_output=True,
            text=True,
            check=False,
        )

    @patch("subprocess.run")
    def test_poll_tunnel_health_native_status_json_success(self, mock_run):
        self.service._poll_tunnel_health = ShareService._poll_tunnel_health.__get__(  # type: ignore[method-assign]
            self.service, ShareService
        )
        self.service._ensure_binary = MagicMock(  # type: ignore[method-assign]
            return_value=Path("/fake/bin/lfr-tunnel")
        )

        mock_res = MagicMock()
        mock_res.returncode = 0
        mock_res.stdout = (
            '{"running": true, "status": "healthy", "connection_state": "connected"}'
        )
        mock_run.return_value = mock_res

        success, err = self.service._poll_tunnel_health("custom-sub", timeout=1)
        self.assertTrue(success)
        self.assertIsNone(err)
        mock_run.assert_called_with(
            [
                "/fake/bin/lfr-tunnel",
                "-status-json",
                "-subdomain",
                "custom-sub",
            ],
            capture_output=True,
            text=True,
            check=False,
        )

    @patch("subprocess.run")
    def test_poll_tunnel_health_docker_status_json_success(self, mock_run):
        self.service._poll_tunnel_health = ShareService._poll_tunnel_health.__get__(  # type: ignore[method-assign]
            self.service, ShareService
        )

        mock_res = MagicMock()
        mock_res.returncode = 0
        mock_res.stdout = (
            '{"running": true, "status": "healthy", "connection_state": "connected"}'
        )
        mock_run.return_value = mock_res

        success, err = self.service._poll_tunnel_health(
            "custom-sub", container_name="myproj-lfr-tunnel", timeout=1
        )
        self.assertTrue(success)
        self.assertIsNone(err)
        mock_run.assert_called_with(
            [
                "docker",
                "exec",
                "myproj-lfr-tunnel",
                "./lfr-tunnel",
                "-status-json",
                "-subdomain",
                "custom-sub",
            ],
            capture_output=True,
            text=True,
            check=False,
        )

    @patch("subprocess.run")
    @patch("ldm_core.ui.UI.heading")
    @patch("ldm_core.ui.UI.raw")
    def test_cmd_status_native_status_json_success(
        self, mock_raw, mock_heading, mock_run
    ):
        self.service._ensure_binary = MagicMock(  # type: ignore[method-assign]
            return_value=Path("/fake/bin/lfr-tunnel")
        )
        self.mock_manager.detect_project_path = MagicMock(  # type: ignore[method-assign]
            return_value=Path("/fake/myproj")
        )
        self.mock_manager.read_meta = MagicMock(  # type: ignore[method-assign]
            return_value={
                "share_provider": "lfr-tunnel",
                "share_subdomain": "custom-sub",
            }
        )

        mock_res = MagicMock()
        mock_res.returncode = 0
        mock_res.stdout = '{"running": true, "status": "healthy", "connection_state": "connected", "public_urls": ["https://custom-sub.lfr-demo.online"], "inspector_port": 4041}'
        mock_run.return_value = mock_res

        self.service.cmd_status(project_id="myproj")

        mock_run.assert_called_with(
            ["/fake/bin/lfr-tunnel", "-status-json", "-subdomain", "custom-sub"],
            capture_output=True,
            text=True,
            check=False,
        )
        mock_heading.assert_called_once_with("Liferay Tunnel Status")
        mock_raw.assert_any_call("  ● \x1b[0;37mSubdomain: \x1b[0;36mcustom-sub\x1b[0m")
        mock_raw.assert_any_call("  ● \x1b[0;37mStatus: \x1b[0;32mhealthy\x1b[0m")

    @patch("ldm_core.utils.get_compose_cmd", return_value=["docker-compose"])
    @patch("subprocess.run")
    @patch("ldm_core.ui.UI.heading")
    @patch("ldm_core.ui.UI.raw")
    def test_cmd_status_docker_status_json_success(
        self, mock_raw, mock_heading, mock_run, mock_get_compose
    ):
        self.mock_manager.detect_project_path = MagicMock(  # type: ignore[method-assign]
            return_value=Path("/fake/myproj")
        )
        self.mock_manager.read_meta = MagicMock(  # type: ignore[method-assign]
            return_value={
                "share_provider": "lfr-tunnel-docker",
                "share_subdomain": "custom-sub",
                "tunnel_container_name": "myproj-lfr-tunnel",
            }
        )

        mock_res_ps = MagicMock()
        mock_res_ps.stdout = "Up 2 minutes\n"
        mock_res_json = MagicMock()
        mock_res_json.stdout = '{"running": true, "status": "healthy", "connection_state": "connected", "public_urls": ["https://custom-sub.lfr-demo.online"]}'
        mock_run.side_effect = [mock_res_ps, mock_res_json]

        self.service.cmd_status(project_id="myproj")

        mock_heading.assert_called_once_with("Liferay Tunnel Container Status")
        mock_raw.assert_any_call(
            "  ● \x1b[0;37mContainer Name: \x1b[0;36mmyproj-lfr-tunnel\x1b[0m"
        )
        mock_raw.assert_any_call("  ● \x1b[0;37mStatus: \x1b[0;32mhealthy\x1b[0m")

    @patch("subprocess.run")
    def test_cmd_stop_with_subdomain(self, mock_run):
        self.service._ensure_binary = MagicMock(  # type: ignore[method-assign]
            return_value=Path("/fake/bin/lfr-tunnel")
        )
        self.mock_manager.detect_project_path = MagicMock(  # type: ignore[method-assign]
            return_value=Path("/fake/myproj")
        )
        self.mock_manager.read_meta = MagicMock(  # type: ignore[method-assign]
            return_value={
                "share_provider": "lfr-tunnel",
                "share_subdomain": "custom-sub",
            }
        )

        mock_res = MagicMock()
        mock_res.returncode = 0
        mock_run.return_value = mock_res

        self.service.cmd_stop(project_id="myproj")

        mock_run.assert_called_once_with(
            ["/fake/bin/lfr-tunnel", "-stop", "-subdomain", "custom-sub"],
            capture_output=True,
            text=True,
            check=False,
        )

    @patch("subprocess.run")
    def test_cmd_start_with_custom_host_name(self, mock_run):
        self.service._ensure_binary = MagicMock(  # type: ignore[method-assign]
            return_value=Path("/fake/bin/lfr-tunnel")
        )
        self.service._get_installed_version = MagicMock(return_value="v1.2.3")  # type: ignore[method-assign]
        self.service._verify_compatibility = MagicMock()  # type: ignore[method-assign]
        self.service._get_auth_token = MagicMock(return_value="my-token")  # type: ignore[method-assign]
        self.service._poll_tunnel_health = MagicMock(return_value=(True, None))  # type: ignore[method-assign]

        self.mock_manager.detect_project_path = MagicMock(  # type: ignore[method-assign]
            return_value=Path("/fake/myproj")
        )
        self.mock_manager.read_meta = MagicMock(  # type: ignore[method-assign]
            return_value={
                "share_provider": "lfr-tunnel",
                "host_name": "custom.domain.local",
            }
        )

        mock_res = MagicMock()
        mock_res.returncode = 0
        mock_run.return_value = mock_res

        self.service.cmd_start(project_id="myproj")

        run_args = mock_run.call_args[0][0]
        self.assertIn("-target-host", run_args)
        self.assertIn("custom.domain.local", run_args)

    @patch("subprocess.run")
    def test_resolve_public_tunnel_url_status_json(self, mock_run):
        self.service._get_binary_path = MagicMock(  # type: ignore[method-assign]
            return_value=Path("/fake/bin/lfr-tunnel")
        )

        with patch("os.path.exists", return_value=True):
            mock_res = MagicMock()
            mock_res.returncode = 0
            mock_res.stdout = (
                '{"public_urls": ["https://my-subdomain.custom.server.com"]}'
            )
            mock_run.return_value = mock_res

            url = self.service.resolve_public_tunnel_url(
                "my-subdomain", project_id="myproj"
            )
            self.assertEqual(url, "https://my-subdomain.custom.server.com")
            mock_run.assert_called_with(
                ["/fake/bin/lfr-tunnel", "-status-json", "-subdomain", "my-subdomain"],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )

    @patch.dict(os.environ, {"LDM_LFR_TUNNEL_BIN": "/env/bin/lfr-tunnel"})
    def test_resolve_existing_binary_env_var(self):
        with (
            patch.object(self.service, "_get_installed_version", return_value="1.0.0"),
            patch("pathlib.Path.exists", return_value=True),
        ):
            res = ShareService._resolve_existing_binary(self.service)
            self.assertEqual(res, Path("/env/bin/lfr-tunnel"))

    # LDM-#1856: `_resolve_existing_binary` checks LDM_LFR_TUNNEL_BIN and
    # LFR_TUNNEL_BIN FIRST, before the global config and before `shutil.which`.
    # The three tests below exercise those later steps, so they only hold if
    # neither variable is set -- and a developer who has run the verification
    # suite has LDM_LFR_TUNNEL_BIN exported, which made all three fail with the
    # real path on their machine.
    #
    # Empty rather than deleted: the resolver tests `if env_bin:`, so "" is
    # falsy and skips step 1 without disturbing the rest of os.environ.
    _no_tunnel_env = patch.dict(
        os.environ, {"LDM_LFR_TUNNEL_BIN": "", "LFR_TUNNEL_BIN": ""}
    )

    @_no_tunnel_env
    def test_resolve_existing_binary_config(self):
        self.mock_manager.config.get_global_config = MagicMock(  # type: ignore[method-assign]
            return_value={"lfr_tunnel_bin": "/config/bin/lfr-tunnel"}
        )
        with (
            patch.object(self.service, "_get_installed_version", return_value="1.0.0"),
            patch("pathlib.Path.exists", return_value=True),
        ):
            res = ShareService._resolve_existing_binary(self.service)
            self.assertEqual(res, Path("/config/bin/lfr-tunnel"))

    @_no_tunnel_env
    @patch("shutil.which")
    def test_resolve_existing_binary_path(self, mock_which):
        # LDM-#2562: a PATH copy outside the EDR-excluded location is never
        # run -- not even for -version -- and so never used.
        mock_which.return_value = "/sys/path/bin/lfr-tunnel"
        version = MagicMock(return_value="1.0.0")
        with (
            patch.object(self.service, "_get_installed_version", version),
            patch("ldm_core.handlers.share.UI"),
            patch(
                "pathlib.Path.exists",
                lambda p: str(p) == "/sys/path/bin/lfr-tunnel",
            ),
        ):
            res = ShareService._resolve_existing_binary(self.service)
        self.assertIsNone(res)
        version.assert_not_called()

    @_no_tunnel_env
    @patch("shutil.which")
    @patch("ldm_core.handlers.tunnel_client_path.get_actual_home")
    def test_resolve_existing_binary_fallback(self, mock_home, mock_which):
        mock_which.return_value = None
        mock_home.return_value = Path("/fake/home")
        with patch("pathlib.Path.exists", return_value=True):
            with patch.object(
                self.service, "_get_installed_version", return_value="1.0.0"
            ):
                res = ShareService._resolve_existing_binary(self.service)
                # LDM-#1576: with everything "existing", the whitelisted
                # location is reached before the legacy ~/.ldm/bin. That the
                # legacy path still resolves when it is the only one present
                # is asserted in test_tunnel_not_managed.py.
                self.assertEqual(res, Path("/fake/home/liferay/lfr-tunnel/lfr-tunnel"))

    @patch("ldm_core.handlers.share.UI")
    def test_ensure_binary_non_interactive_no_flag_fails(self, mock_ui):
        mock_ui.die.side_effect = SystemExit("Terminated")
        self.service._get_binary_path = MagicMock(  # type: ignore[method-assign]
            return_value=Path("/fake/bin/lfr-tunnel")
        )
        self.service._get_installed_version = MagicMock(return_value=None)  # type: ignore[method-assign]
        self.mock_manager.non_interactive = True
        self.mock_manager.args.auto_install_lfr_tunnel = False

        with self.assertRaises(SystemExit):
            self.service._ensure_binary()
        mock_ui.die.assert_called_once()

    @patch("ldm_core.handlers.share.run_command")
    @patch("ldm_core.handlers.share.UI")
    def test_ensure_binary_custom_install_cmd(self, mock_ui, mock_run_cmd):
        self.service._get_binary_path = MagicMock(  # type: ignore[method-assign]
            return_value=Path("/fake/bin/lfr-tunnel")
        )
        self.service._get_installed_version = MagicMock(side_effect=[None, "1.0.0"])  # type: ignore[method-assign]
        self.mock_manager.non_interactive = True
        self.mock_manager.args.auto_install_lfr_tunnel = True
        self.mock_manager.config.get_global_config = MagicMock(  # type: ignore[method-assign]
            return_value={"lfr_tunnel_install_cmd": "install.sh"}
        )

        self.service._resolve_existing_binary = MagicMock(  # type: ignore[method-assign]
            return_value=Path("/resolved/lfr-tunnel")
        )

        mock_run_cmd.return_value = "success"

        res = self.service._ensure_binary()
        mock_run_cmd.assert_called_once_with(["install.sh"], check=False)
        self.assertEqual(res, Path("/resolved/lfr-tunnel"))

    @patch("ldm_core.handlers.share.run_command")
    @patch("ldm_core.handlers.share.UI")
    def test_ensure_binary_custom_install_cmd_failure(self, mock_ui, mock_run_cmd):
        self.service._get_binary_path = MagicMock(  # type: ignore[method-assign]
            return_value=Path("/fake/bin/lfr-tunnel")
        )
        self.service._get_installed_version = MagicMock(return_value=None)  # type: ignore[method-assign]
        self.mock_manager.non_interactive = True
        self.mock_manager.args.auto_install_lfr_tunnel = True
        self.mock_manager.config.get_global_config = MagicMock(  # type: ignore[method-assign]
            return_value={"lfr_tunnel_install_cmd": "install.sh"}
        )

        mock_ui.die.side_effect = SystemExit("Terminated")
        mock_run_cmd.return_value = None

        with self.assertRaises(SystemExit):
            self.service._ensure_binary()
        mock_ui.die.assert_called_once_with(
            "Custom installation command failed.", exit_code=3
        )

    @patch("ldm_core.handlers.share.run_command")
    @patch("ldm_core.handlers.share.UI")
    def test_ensure_binary_custom_cmd_safety(self, mock_ui, mock_run_cmd):
        self.service._get_binary_path = MagicMock(  # type: ignore[method-assign]
            return_value=Path("/fake/bin/lfr-tunnel")
        )
        self.service._get_installed_version = MagicMock(side_effect=[None, "1.0.0"])  # type: ignore[method-assign]
        self.mock_manager.non_interactive = True
        self.mock_manager.args.auto_install_lfr_tunnel = True
        self.mock_manager.config.get_global_config = MagicMock(  # type: ignore[method-assign]
            return_value={"lfr_tunnel_install_cmd": "echo pwned; id"}
        )
        self.service._resolve_existing_binary = MagicMock(  # type: ignore[method-assign]
            return_value=Path("/resolved/lfr-tunnel")
        )

        mock_run_cmd.return_value = "success"

        res = self.service._ensure_binary()
        mock_run_cmd.assert_called_once_with(["echo", "pwned;", "id"], check=False)
        self.assertEqual(res, Path("/resolved/lfr-tunnel"))

    @patch("ldm_core.handlers.share.get_actual_home")
    @patch("pathlib.Path.exists")
    @patch("pathlib.Path.read_text")
    @patch("subprocess.run")
    @patch("requests.get")
    def test_poll_tunnel_health_native_log_extraction_reservation_failure(
        self, mock_get, mock_run, mock_read, mock_exists, mock_home
    ):
        # Restore actual _poll_tunnel_health method for this test
        self.service._poll_tunnel_health = ShareService._poll_tunnel_health.__get__(  # type: ignore[method-assign]
            self.service, ShareService
        )
        self.service._ensure_binary = MagicMock(  # type: ignore[method-assign]
            return_value=Path("/fake/bin/lfr-tunnel")
        )

        mock_home.return_value = Path("/fake/home")
        mock_exists.return_value = True

        # mock requests to fail (crashed daemon)
        mock_get.side_effect = Exception("Connection refused")

        # mock subprocess.run for status-json to fail
        status_res = MagicMock()
        status_res.stdout = ""
        mock_run.return_value = status_res

        # mock log file reading
        mock_read.return_value = (
            "[Error] Failed to register: gateway error (403): Custom subdomains must be reserved in the portal prior to connecting.\n"
            "[Client] Subdomain reservation or limit issue detected.\n"
            "[Client] Please visit the User Portal to resolve it:\n"
            "         👉 https://portal.lfr-demo.se (Cmd/Ctrl+Click to open)"
        )

        success, err = self.service._poll_tunnel_health("custom-sub", timeout=0.1)
        self.assertFalse(success)
        self.assertIn("Gateway Registration Failed:", err)
        self.assertIn("Custom subdomains must be reserved", err)
        self.assertIn("👉 https://portal.lfr-demo.se", err)

    @patch("subprocess.run")
    def test_poll_tunnel_health_docker_logs_multiline_reservation_failure(
        self, mock_run
    ):
        # Restore actual _poll_tunnel_health method for this test
        self.service._poll_tunnel_health = ShareService._poll_tunnel_health.__get__(  # type: ignore[method-assign]
            self.service, ShareService
        )

        mock_wget = MagicMock()
        mock_wget.returncode = 1
        mock_wget.stderr = "Connection refused"

        mock_inspect = MagicMock()
        mock_inspect.returncode = 0
        mock_inspect.stdout = "false"

        mock_logs = MagicMock()
        mock_logs.returncode = 0
        mock_logs.stdout = (
            "[Error] Failed to register: gateway error (403): Custom subdomains must be reserved in the portal prior to connecting.\n"
            "[Client] Subdomain reservation or limit issue detected.\n"
            "[Client] Please visit the User Portal to resolve it:\n"
            "         👉 https://portal.lfr-demo.se (Cmd/Ctrl+Click to open)"
        )
        mock_logs.stderr = ""

        mock_run.side_effect = [mock_wget, mock_inspect, mock_logs]

        success, err = self.service._poll_tunnel_health(
            "custom-sub", container_name="myproj-lfr-tunnel", timeout=0.1
        )
        self.assertFalse(success)
        self.assertIn("Gateway Registration Failed:", err)
        self.assertIn("Custom subdomains must be reserved", err)
        self.assertIn("👉 https://portal.lfr-demo.se", err)

    @patch("ldm_core.handlers.share.get_actual_home")
    @patch("pathlib.Path.exists")
    @patch("pathlib.Path.read_text")
    @patch("subprocess.run")
    @patch("ldm_core.handlers.share.UI")
    def test_cmd_start_native_error_handling_prints_logs(
        self, mock_ui, mock_run, mock_read, mock_exists, mock_home
    ):
        mock_home.return_value = Path("/fake/home")
        mock_exists.return_value = True
        mock_read.return_value = (
            "Client Error: Subdomain limit reached.\n👉 https://portal.lfr-demo.se"
        )

        # Mock dependencies in cmd_start
        self.service._ensure_binary = MagicMock(  # type: ignore[method-assign]
            return_value=Path("/fake/bin/lfr-tunnel")
        )
        self.service._get_installed_version = MagicMock(return_value="1.0.0")  # type: ignore[method-assign]
        self.service._verify_compatibility = MagicMock()  # type: ignore[method-assign]
        self.service._get_auth_token = MagicMock(return_value="mock-token")  # type: ignore[method-assign]

        # Process starts but exits with 1 (immediate failure)
        mock_run_res = MagicMock()
        mock_run_res.returncode = 1
        mock_run_res.stderr = "Subprocess immediate crash"
        mock_run.return_value = mock_run_res

        self.service.cmd_start(project_id="demo", subdomain="custom-sub")

        # Verify that UI.error was called for exit failure and logs printed
        mock_ui.error.assert_any_call("Failed to start tunnel (Exit 1)")
        mock_ui.error.assert_any_call("Tunnel Log Output:")

    @patch("subprocess.run")
    def test_share_uses_remote_target_context(self, mock_run):
        """Share operations must honor active target context for docker commands (#1133)."""
        from ldm_core.config import TargetNode

        mock_res = MagicMock()
        mock_res.returncode = 0
        mock_res.stdout = "v1.2.3\ntrue"
        mock_run.return_value = mock_res

        with patch("ldm_core.docker_service.get_active_target") as mock_target:
            mock_target.return_value = TargetNode(name="node-a", host="34.1.1.1")

            self.service._get_docker_installed_version(
                "peterjrichards/lfr-tunnel:latest", target_name="node-a"
            )
            call_cmd = mock_run.call_args[0][0]
            self.assertIn("--context", call_cmd)
            self.assertIn("node-a", call_cmd)

    @patch.dict(
        "os.environ",
        {
            "LFT_EVENT": "warning_received",
            "LFT_NODE_ID": "edge-us",
            "LFT_SECONDS_REMAINING": "300",
            "LFT_FAILOVER_REGION": "central",
        },
    )
    @patch("ldm_core.handlers.share.UI")
    def test_cmd_tunnel_event_warning_received(self, mock_ui):
        """test ldm tunnel-event warning_received handling."""
        self.mock_manager.workspace = MagicMock()
        self.service.cmd_tunnel_event()
        mock_ui.warning.assert_called_once()
        self.assertIn("edge-us", mock_ui.warning.call_args[0][0])
        self.mock_manager.workspace.pause_background_syncs.assert_called_once()

    @patch.dict(
        "os.environ",
        {
            "LFT_EVENT": "started",
            "LFT_NODE_ID": "edge-central",
            "LFT_SUBDOMAIN": "my-dev-sub",
        },
    )
    @patch("ldm_core.handlers.share.UI")
    def test_cmd_tunnel_event_started(self, mock_ui):
        """test ldm tunnel-event started handling."""
        self.mock_manager.workspace = MagicMock()
        self.service.cmd_tunnel_event()
        mock_ui.success.assert_called_once()
        self.assertIn("edge-central", mock_ui.success.call_args[0][0])
        self.mock_manager.workspace.resume_background_syncs.assert_called_once()

    @patch.dict(
        "os.environ",
        {
            "LFT_EVENT": "stopping",
            "LFT_NODE_ID": "edge-eu",
        },
    )
    @patch("ldm_core.handlers.share.UI")
    def test_cmd_tunnel_event_stopping_and_stopped(self, mock_ui):
        """test ldm tunnel-event stopping and stopped state handling."""
        self.service.cmd_tunnel_event()
        mock_ui.warning.assert_called_once()
        self.assertIn("Reconnecting", mock_ui.warning.call_args[0][0])

    @patch.dict(
        "os.environ",
        {
            "LFT_EVENT": "custom_ping",
            "LFT_NODE_ID": "edge-us",
        },
    )
    @patch("ldm_core.handlers.share.UI")
    def test_cmd_tunnel_event_unknown_fallback(self, mock_ui):
        """test ldm tunnel-event fallback for unknown events."""
        self.service.cmd_tunnel_event()
        mock_ui.detail.assert_called_once()
        self.assertIn("custom_ping", mock_ui.detail.call_args[0][0])

    def test_ensure_lfr_tunnel_config_hooks(self):
        """test auto-registration of hooks in ~/.lfr-tunnel/config.yaml."""
        from ldm_core.handlers import share as share_module

        # conftest redirects this seam to a temp directory for every test.
        cfg, _marker = share_module.lfr_tunnel_hook_paths()
        self.service.ensure_lfr_tunnel_config_hooks()
        self.assertTrue(cfg.exists())
        content = cfg.read_text()
        self.assertIn("warning_received", content)
        self.assertIn("ldm tunnel-event", content)


class TestShareTunnelTopology(unittest.TestCase):
    """LDM-#1569: identity is the wrapper's business, topology is the
    client's.

    The lfr-tunnel client reads `-server` / `LFT_SERVER_URL` /
    `LFT_CLIENT_SERVER` / `LFT_SERVER` as an explicit gateway pin and gates
    both region election and failover on `!isExplicitServer`; and with no
    `-ports` it auto-discovers Docker containers, then 8080/13000/3000, then
    the workspace's client-extension ports. LDM used to set the first from a
    domain it merely remembered, and always pass the second, defaulted to
    8080.

    Every test here asserts the argv and the environment actually handed to
    the client -- not that some string appears in a config or in source.
    """

    def setUp(self):
        self.mock_manager = MockManager()
        self.service = ShareService(self.mock_manager)
        self.service._poll_tunnel_health = MagicMock(return_value=(True, None))  # type: ignore[method-assign]
        self.service._resolve_existing_binary = MagicMock(return_value=None)  # type: ignore[method-assign]
        self.service._get_tunnel_api_state = MagicMock(return_value={})  # type: ignore[method-assign]
        self.service._ensure_binary = MagicMock(  # type: ignore[method-assign]
            return_value=Path("/fake/bin/lfr-tunnel")
        )
        self.service._get_installed_version = MagicMock(return_value="1.2.3")  # type: ignore[method-assign]
        self.service._verify_compatibility = MagicMock()  # type: ignore[method-assign]
        self.service._get_auth_token = MagicMock(return_value="my-token")  # type: ignore[method-assign]
        self.service.resolve_public_tunnel_url = MagicMock(  # type: ignore[method-assign]
            return_value="https://demo.lfr-demo.online"
        )
        self.service._sync_gui_state = MagicMock()  # type: ignore[method-assign]
        # argparse leaves unsupplied flags as None; MockManager.args is a
        # MagicMock, whose auto-attributes would otherwise read as "supplied".
        self.mock_manager.args.share_domain = None
        self.mock_manager.args.domain = None

    def _run_start(self, mock_run, stderr="", **kwargs):
        """Starts a native tunnel and returns the (argv, env) the client got."""
        res = MagicMock()
        res.returncode = 0
        res.stdout = ""
        res.stderr = stderr
        mock_run.return_value = res
        self.service.cmd_start(**kwargs)
        return mock_run.call_args[0][0], mock_run.call_args[1]["env"]

    def _set_global_config(self, **values):
        self.mock_manager.config.get_global_config = MagicMock(  # type: ignore[method-assign]
            return_value={"share_provider": "lfr-tunnel", **values}
        )

    # --- gateway pinning -------------------------------------------------

    @patch.dict(os.environ, {}, clear=True)
    @patch("subprocess.run")
    def test_remembered_global_domain_does_not_pin_the_gateway(self, mock_run):
        """A share_domain sitting in ~/.ldmrc is not a gateway request."""
        self._set_global_config(share_domain="lfr-demo.se")

        _cmd, env = self._run_start(mock_run, subdomain="demo")

        for var in ShareService.GATEWAY_PIN_ENV_VARS:
            self.assertNotIn(var, env)

    @patch.dict(os.environ, {}, clear=True)
    @patch("subprocess.run")
    def test_project_meta_domain_does_not_pin_the_gateway(self, mock_run):
        """Nor does one LDM itself wrote into the project's meta last run."""
        self.mock_manager.detect_project_path = MagicMock(  # type: ignore[method-assign]
            return_value=Path("/fake/demo")
        )
        self.mock_manager.read_meta = MagicMock(  # type: ignore[method-assign]
            return_value={"share_provider": "lfr-tunnel", "share_domain": "lfr-demo.se"}
        )

        _cmd, env = self._run_start(mock_run, subdomain="demo")

        self.assertNotIn("LFT_SERVER_URL", env)

    @patch.dict(os.environ, {}, clear=True)
    @patch("ldm_core.handlers.share.UI")
    @patch("subprocess.run")
    def test_domain_flag_pins_the_gateway_and_warns(self, mock_run, mock_ui):
        """`--share-domain lfr-demo.se` names a real gateway: that is explicit."""
        self.mock_manager.args.share_domain = "lfr-demo.se"

        _cmd, env = self._run_start(mock_run, subdomain="demo")

        self.assertEqual(env["LFT_SERVER_URL"], "https://tunnel.lfr-demo.se")
        warned = " ".join(str(c[0][0]) for c in mock_ui.warning.call_args_list)
        self.assertIn("https://tunnel.lfr-demo.se", warned)
        self.assertIn("failover", warned)

    @patch.dict(os.environ, {}, clear=True)
    @patch("ldm_core.handlers.share.UI")
    @patch("subprocess.run")
    def test_share_start_domain_flag_pins_the_gateway(self, mock_run, mock_ui):
        """`ldm share start --domain` lands on args.domain, not share_domain."""
        self.mock_manager.args.domain = "lfr-demo.se"

        _cmd, env = self._run_start(mock_run, subdomain="demo")

        self.assertEqual(env["LFT_SERVER_URL"], "https://tunnel.lfr-demo.se")

    @patch.dict(os.environ, {}, clear=True)
    @patch("subprocess.run")
    def test_custom_vanity_domain_flag_does_not_pin(self, mock_run):
        """A vanity domain is public-URL-only (#1038); it names no gateway, so
        pinning would hand the user the *default* gateway they never asked
        for, minus election and failover."""
        self.mock_manager.args.domain = "my-vanity.example"
        # LDM-#2503: a custom domain needs a client that can report its status.
        self.service._get_installed_version.return_value = "1.52.12"  # type: ignore[attr-defined]

        _cmd, env = self._run_start(mock_run, subdomain="demo")

        self.assertNotIn("LFT_SERVER_URL", env)

    @patch.dict(os.environ, {"LFT_SERVER_URL": "https://tunnel.self-hosted.test"})
    @patch("ldm_core.handlers.share.UI")
    @patch("subprocess.run")
    def test_preset_environment_pin_is_preserved_and_warned(self, mock_run, mock_ui):
        self._set_global_config(share_domain="lfr-demo.se")

        _cmd, env = self._run_start(mock_run, subdomain="demo")

        self.assertEqual(env["LFT_SERVER_URL"], "https://tunnel.self-hosted.test")
        warned = " ".join(str(c[0][0]) for c in mock_ui.warning.call_args_list)
        self.assertIn("https://tunnel.self-hosted.test", warned)

    @patch.dict(os.environ, {"LFT_CLIENT_SERVER": "https://tunnel.self-hosted.test"})
    @patch("ldm_core.handlers.share.UI")
    @patch("subprocess.run")
    def test_alternate_pin_variable_suppresses_ldm_pin(self, mock_run, mock_ui):
        """LFT_CLIENT_SERVER pins the client just as LFT_SERVER_URL does, so
        LDM must not add a second, conflicting one."""
        self.mock_manager.args.domain = "lfr-demo.se"

        _cmd, env = self._run_start(mock_run, subdomain="demo")

        self.assertNotIn("LFT_SERVER_URL", env)
        self.assertEqual(env["LFT_CLIENT_SERVER"], "https://tunnel.self-hosted.test")

    @patch.dict(os.environ, {}, clear=True)
    @patch("builtins.print")
    @patch("subprocess.run")
    def test_client_pinned_warning_is_surfaced_on_success(self, mock_run, mock_print):
        """The client prints its own pinned-shutdown warning to stderr; the
        success path used to drop it, so the one message explaining a tunnel
        that never came back never reached the user."""
        self.mock_manager.args.domain = "lfr-demo.se"

        self._run_start(
            mock_run,
            stderr="WARNING: pinned server will not fail over on shutdown",
            subdomain="demo",
        )

        printed = " ".join(str(c[0][0]) for c in mock_print.call_args_list if c[0])
        self.assertIn("will not fail over on shutdown", printed)

    @patch.dict(os.environ, {}, clear=True)
    @patch("ldm_core.handlers.share.UI")
    @patch("subprocess.run")
    def test_remembered_non_default_gateway_is_not_dropped_silently(
        self, mock_run, mock_ui
    ):
        """Their stored choice stops pinning -- so say so, and say how to pin
        a run that really needs it."""
        self._set_global_config(share_domain="lfr-demo.se")

        self._run_start(mock_run, subdomain="demo")

        noted = " ".join(str(c[0][0]) for c in mock_ui.info.call_args_list)
        self.assertIn("--domain lfr-demo.se", noted)

    # --- port auto-discovery ---------------------------------------------

    @patch.dict(os.environ, {}, clear=True)
    @patch("subprocess.run")
    def test_ports_omitted_when_the_user_named_none(self, mock_run):
        """No -ports and no project, so the client auto-discovers -- including
        the client-extension ports LDM projects routinely expose."""
        cmd, _env = self._run_start(mock_run, subdomain="demo")

        self.assertNotIn("-ports", cmd)
        self.assertNotIn("8080", cmd)

    @patch.dict(os.environ, {}, clear=True)
    @patch("subprocess.run")
    def test_ports_passed_through_when_the_user_named_them(self, mock_run):
        cmd, _env = self._run_start(mock_run, subdomain="demo", ports="9090,3001")

        self.assertIn("-ports", cmd)
        self.assertEqual(cmd[cmd.index("-ports") + 1], "9090,3001")

    def _with_project(self, **meta):
        self.mock_manager.detect_project_path = MagicMock(  # type: ignore[method-assign]
            return_value=Path("/fake/barbara")
        )
        self.mock_manager.read_meta = MagicMock(  # type: ignore[method-assign]
            return_value={"share_provider": "lfr-tunnel", **meta}
        )

    @patch.dict(os.environ, {}, clear=True)
    @patch("subprocess.run")
    def test_a_known_project_shares_its_own_port(self, mock_run):
        """LDM-#2397: discovery only considers host ports 80/443/8080/3000, so
        a project on 8095 is never eligible -- and another project on 8080
        is. When LDM knows the project it must name the project's port."""
        self._with_project(port="8095")

        cmd, _env = self._run_start(mock_run, subdomain="demo")

        self.assertEqual(cmd[cmd.index("-ports") + 1], "8095")

    @patch.dict(os.environ, {}, clear=True)
    @patch("subprocess.run")
    def test_a_known_project_without_a_port_shares_ldm_default(self, mock_run):
        self._with_project()

        cmd, _env = self._run_start(mock_run, subdomain="demo")

        self.assertEqual(cmd[cmd.index("-ports") + 1], "8080")

    @patch.dict(os.environ, {}, clear=True)
    @patch("subprocess.run")
    def test_named_ports_beat_the_project_port(self, mock_run):
        self._with_project(port="8095")

        cmd, _env = self._run_start(mock_run, subdomain="demo", ports="9090,3001")

        self.assertEqual(cmd[cmd.index("-ports") + 1], "9090,3001")

    @patch.dict(os.environ, {}, clear=True)
    @patch("ldm_core.handlers.share.UI")
    @patch("subprocess.run")
    def test_the_shared_port_and_its_source_are_announced(self, mock_run, mock_ui):
        """The reported run printed the project's URL while the client looked
        for 8080; nothing showed which port was being published."""
        self._with_project(port="8095")

        self._run_start(mock_run, subdomain="demo")

        said = " ".join(str(c[0][0]) for c in mock_ui.info.call_args_list)
        self.assertIn("local port 8095 from project 'barbara'", said)

    @patch.dict(os.environ, {}, clear=True)
    @patch("subprocess.run")
    def test_the_incoming_host_header_is_preserved(self, mock_run):
        """LDM-#2398: without -preserve-host the client sends
        Host: 127.0.0.1:<port>, and Liferay redirects sign-in to
        https://127.0.0.1/."""
        cmd, _env = self._run_start(mock_run, subdomain="demo")

        self.assertIn("-preserve-host", cmd)

    # --- identity still ours ---------------------------------------------

    @patch.dict(os.environ, {}, clear=True)
    @patch("subprocess.run")
    def test_identity_arguments_are_still_passed(self, mock_run):
        self.mock_manager.detect_project_path = MagicMock(  # type: ignore[method-assign]
            return_value=Path("/fake/demo")
        )
        self.mock_manager.read_meta = MagicMock(  # type: ignore[method-assign]
            return_value={
                "share_provider": "lfr-tunnel",
                "host_name": "custom.domain.local",
            }
        )

        cmd, env = self._run_start(mock_run, subdomain="demo")

        self.assertEqual(cmd[cmd.index("-subdomain") + 1], "demo")
        self.assertEqual(cmd[cmd.index("-target-host") + 1], "custom.domain.local")
        self.assertEqual(env["LFT_CLIENT_TOKEN"], "my-token")
        self.assertEqual(env["LFR_TUNNEL_TOKEN"], "my-token")


class TestShareHostClassification(unittest.TestCase):
    """One field, three kinds of value (LDM-#2008).

    `share_domain` carries a gateway base domain, a host ON one, or a custom
    vanity domain, and LDM told them apart with a bare membership test. The
    middle case -- the host a user is actually handed -- was therefore read as
    a vanity domain, which doubled the label in the public URL, fired the
    portal-registration warning for a host that needs no registration, and
    declined to pin a gateway it should have recognised.
    """

    def setUp(self):
        self.mock_manager = MockManager()
        self.mock_manager.args = MagicMock()
        self.mock_manager.args.share_domain = None
        self.mock_manager.args.domain = None
        self.mock_manager.args.share_provider = None
        self.mock_manager.args.provider = None
        self.service = ShareService(self.mock_manager)

    # --- the classifier itself -------------------------------------------

    def test_a_known_base_domain_carries_no_subdomain(self):
        self.assertEqual(
            self.service.split_share_host("lfr-demo.se"), (None, "lfr-demo.se")
        )

    def test_a_host_on_a_known_base_is_split(self):
        self.assertEqual(
            self.service.split_share_host("peters.lfr-demo.se"),
            ("peters", "lfr-demo.se"),
        )

    def test_a_vanity_domain_is_left_whole(self):
        self.assertEqual(
            self.service.split_share_host("dev.solaramoto.com"),
            (None, "dev.solaramoto.com"),
        )

    def test_a_pasted_url_is_reduced_to_its_host(self):
        """The form the value actually arrives in."""
        for value in (
            "https://peters.lfr-demo.se/",
            "http://peters.lfr-demo.se",
            "peters.lfr-demo.se:443/whatever",
            "  peters.lfr-demo.se.  ",
            "Peters.LFR-Demo.SE",
        ):
            with self.subTest(value=value):
                self.assertEqual(
                    self.service.split_share_host(value), ("peters", "lfr-demo.se")
                )

    def test_a_multi_label_prefix_stays_whole(self):
        """The gateway owns that namespace; LDM does not get to guess."""
        self.assertEqual(
            self.service.split_share_host("a.b.lfr-demo.online"),
            ("a.b", "lfr-demo.online"),
        )

    def test_nothing_is_invented_from_an_empty_value(self):
        for value in (None, "", "   "):
            with self.subTest(value=value):
                self.assertEqual(self.service.split_share_host(value), (None, value))

    # --- what the classification changes ----------------------------------

    @patch("ldm_core.handlers.share.UI")
    def test_a_host_on_a_known_base_resolves_to_that_base(self, mock_ui):
        _, domain = self.service.resolve_share_config(
            provider="lfr-tunnel", domain="peters.lfr-demo.se"
        )
        self.assertEqual(domain, "lfr-demo.se")
        self.assertEqual(self.service._derived_share_subdomain, "peters")

    @patch("ldm_core.handlers.share.UI")
    def test_a_host_on_a_known_base_is_not_called_a_custom_domain(self, mock_ui):
        """The portal-registration advice is wrong for a leased subdomain."""
        self.service.resolve_share_config(
            provider="lfr-tunnel", domain="peters.lfr-demo.se"
        )
        notes = [str(call[0][0]) for call in mock_ui.info.call_args_list]
        self.assertFalse(
            [n for n in notes if "Custom domains must be registered" in n],
            f"a host on a known base was reported as a vanity domain: {notes}",
        )

    @patch("ldm_core.handlers.share.UI")
    def test_the_split_is_announced_once_not_per_call(self, mock_ui):
        # LDM-#1075: resolve_share_config() runs several times per invocation.
        for _ in range(3):
            self.service.resolve_share_config(
                provider="lfr-tunnel", domain="peters.lfr-demo.se"
            )
        splits = [
            call
            for call in mock_ui.info.call_args_list
            if "as subdomain" in str(call[0][0])
        ]
        self.assertEqual(len(splits), 1)

    def test_a_host_on_a_known_base_still_pins_the_gateway(self):
        """_explicit_gateway_domain() compared before classifying."""
        self.mock_manager.args.domain = "peters.lfr-demo.se"
        self.assertEqual(self.service._explicit_gateway_domain(), "lfr-demo.se")

    def test_a_vanity_domain_still_pins_nothing(self):
        self.mock_manager.args.domain = "dev.solaramoto.com"
        self.assertIsNone(self.service._explicit_gateway_domain())

    def test_the_public_url_does_not_double_the_label(self):
        """The measured symptom: https://peters.peters.lfr-demo.se."""
        self.service.resolve_public_tunnel_urls = MagicMock(return_value=[])  # type: ignore[method-assign]
        url = self.service.resolve_public_tunnel_url("peters")
        self.assertNotIn("peters.peters", url)

    # --- which subdomain gets leased --------------------------------------

    def test_an_explicit_subdomain_is_used(self):
        self.assertEqual(
            self.service._resolve_subdomain("peters", "someproject"), "peters"
        )

    def test_the_derived_subdomain_is_used_when_none_was_asked_for(self):
        self.service._derived_share_subdomain = "peters"
        self.assertEqual(self.service._resolve_subdomain(None, "someproject"), "peters")

    def test_the_project_name_remains_the_last_resort(self):
        self.assertEqual(
            self.service._resolve_subdomain(None, "Some Project"), "some-project"
        )

    @patch("ldm_core.handlers.share.UI.die", side_effect=SystemExit(1))
    def test_two_disagreeing_subdomains_are_refused_not_guessed(self, mock_die):
        self.service._derived_share_subdomain = "peters"
        with self.assertRaises(SystemExit):
            self.service._resolve_subdomain("other", "someproject")
        self.assertIn("Conflicting subdomains", mock_die.call_args[0][0])


class TestDryRunNeedsNoClientOrToken(unittest.TestCase):
    """`--dry-run` resolves; it does not acquire (LDM-#2008).

    The short-circuit used to sit below `_ensure_binary()`,
    `_verify_compatibility()` and `_get_auth_token()`, so a dry run demanded an
    installed client and a gateway token. That made the one code path CI could
    have exercised the one path it could not -- which is why the classification
    bug above reached a user rather than a test.
    """

    def setUp(self):
        self.mock_manager = MockManager()
        self.mock_manager.dry_run = True  # type: ignore[attr-defined]
        self.mock_manager.args = MagicMock()
        self.mock_manager.args.share_domain = None
        self.mock_manager.args.domain = None
        self.mock_manager.args.share_provider = None
        self.mock_manager.args.provider = None
        self.mock_manager.detect_project_path = MagicMock(  # type: ignore[method-assign]
            return_value=Path("/fake/lfr-e2e-share")
        )
        self.mock_manager.read_meta = MagicMock(return_value={})  # type: ignore[method-assign]
        self.mock_manager.write_meta = MagicMock()  # type: ignore[method-assign]
        self.service = ShareService(self.mock_manager)

    def _start(self, **kwargs):
        boom = MagicMock(side_effect=AssertionError("acquired in a dry run"))
        self.service._ensure_binary = boom  # type: ignore[method-assign]
        self.service._get_auth_token = boom  # type: ignore[method-assign]
        self.service._verify_compatibility = boom  # type: ignore[method-assign]
        with patch("ldm_core.handlers.share.UI") as mock_ui:
            self.service.cmd_start(provider="lfr-tunnel", **kwargs)
        return [str(call[0][0]) for call in mock_ui.info.call_args_list]

    def test_no_binary_version_check_or_token_is_needed(self):
        self._start(subdomain="peters", domain="lfr-demo.se")

    def _planned_url_line(self, notes):
        """The "Will share at" note, with UI's mocked colour constants removed.

        LDM-#2552: it read "Public URL" before the tunnel existed."""
        lines = [n for n in notes if "Will share at" in n]
        self.assertEqual(len(lines), 1, f"expected one planned-URL line: {notes}")
        return lines[0]

    def test_the_planned_url_is_stated(self):
        line = self._planned_url_line(
            self._start(subdomain="peters", domain="lfr-demo.se")
        )
        self.assertIn("https://peters.lfr-demo.se", line)
        self.assertNotIn("peters.peters", line)

    def test_a_pasted_url_reaches_the_same_address(self):
        line = self._planned_url_line(self._start(url="https://peters.lfr-demo.se/"))
        self.assertIn("https://peters.lfr-demo.se", line)
        self.assertNotIn("peters.peters", line)

    def test_a_dry_run_does_not_write_the_project_meta(self):
        """It did, which made --dry-run a way to pin a project's domain."""
        self._start(subdomain="peters", domain="lfr-demo.se")
        self.mock_manager.write_meta.assert_not_called()  # type: ignore[attr-defined]


class TestRefusesATunnelToAStoppedProject(unittest.TestCase):
    """LDM-#2009: establish locally what the gateway would tell you late.

    The reported run resolved a domain, ensured a binary, checked its version
    against the gateway, fetched a token, leased a subdomain and started a
    background process -- and only then learned, from the gateway, that
    nothing was listening on 8080. The project had no containers at all.
    """

    def setUp(self):
        self.mock_manager = MockManager()
        self.mock_manager.args = MagicMock()
        self.mock_manager.args.share_domain = None
        self.mock_manager.args.domain = None
        self.mock_manager.args.share_provider = None
        self.mock_manager.args.provider = None
        self.service = ShareService(self.mock_manager)

    def _assert_with_status(self, status):
        self.mock_manager.get_container_status = MagicMock(  # type: ignore[method-assign]
            return_value=status
        )
        self.service._assert_target_is_running(
            "lfr-tunnel", {"container_name": "demo"}, "demo"
        )

    @patch("ldm_core.handlers.share.UI.die", side_effect=SystemExit(3))
    def test_a_project_with_no_containers_is_refused(self, mock_die):
        """'unknown' is what get_container_status() reports for a missing one."""
        with self.assertRaises(SystemExit):
            self._assert_with_status("unknown")
        self.assertIn("is not running", mock_die.call_args[0][0])
        self.assertIn("no containers", mock_die.call_args.kwargs["details"])

    @patch("ldm_core.handlers.share.UI.die", side_effect=SystemExit(3))
    def test_the_refusal_names_the_command_that_fixes_it(self, mock_die):
        with self.assertRaises(SystemExit):
            self._assert_with_status("exited")
        self.assertIn("ldm start demo", mock_die.call_args.kwargs["tip"])
        self.assertEqual(mock_die.call_args.kwargs["exit_code"], 3)

    @patch("ldm_core.handlers.share.UI.die", side_effect=SystemExit(3))
    def test_a_stopped_container_reports_its_own_state(self, mock_die):
        with self.assertRaises(SystemExit):
            self._assert_with_status("exited")
        self.assertIn("'exited'", mock_die.call_args.kwargs["details"])

    @patch("ldm_core.handlers.share.UI.die", side_effect=SystemExit(3))
    def test_a_running_project_is_allowed(self, mock_die):
        for status in ("running", "healthy", "starting", "unhealthy", "restarting"):
            with self.subTest(status=status):
                self._assert_with_status(status)
        mock_die.assert_not_called()

    @patch("ldm_core.handlers.share.UI.die", side_effect=SystemExit(3))
    def test_the_docker_provider_is_not_subject_to_this(self, mock_die):
        """It creates its sidecar through the project's own compose run, so a
        stopped project is a normal starting point rather than an error."""
        self.mock_manager.get_container_status = MagicMock(return_value="unknown")  # type: ignore[method-assign]
        self.service._assert_target_is_running(
            "lfr-tunnel-docker", {"container_name": "demo"}, "demo"
        )
        mock_die.assert_not_called()

    @patch("ldm_core.handlers.share.UI.die", side_effect=SystemExit(3))
    def test_a_dry_run_is_not_subject_to_this(self, mock_die):
        """A dry run never connects, so nothing can be downstream of it -- and
        the E2E section that exercises --dry-run must not need containers."""
        self.mock_manager.dry_run = True  # type: ignore[attr-defined]
        self.mock_manager.get_container_status = MagicMock(return_value="unknown")  # type: ignore[method-assign]
        self.service._assert_target_is_running(
            "lfr-tunnel", {"container_name": "demo"}, "demo"
        )
        mock_die.assert_not_called()

    @patch("ldm_core.handlers.share.UI.die", side_effect=SystemExit(3))
    def test_the_check_runs_before_any_binary_or_token(self, mock_die):
        """Placement is the point: the refusal must cost nothing.

        Anything acquired before this check is work done for a tunnel that was
        never going to serve -- and on a machine with no client installed, the
        user would meet a missing-binary error instead of the real reason.
        """
        boom = MagicMock(side_effect=AssertionError("acquired before the check"))
        self.service._ensure_binary = boom  # type: ignore[method-assign]
        self.service._get_auth_token = boom  # type: ignore[method-assign]
        self.service._verify_compatibility = boom  # type: ignore[method-assign]
        self.mock_manager.detect_project_path = MagicMock(  # type: ignore[method-assign]
            return_value=Path("/fake/demo")
        )
        self.mock_manager.read_meta = MagicMock(  # type: ignore[method-assign]
            return_value={"container_name": "demo", "share_provider": "lfr-tunnel"}
        )
        self.mock_manager.get_container_status = MagicMock(return_value="unknown")  # type: ignore[method-assign]

        with self.assertRaises(SystemExit):
            self.service.cmd_start(project_id="demo", provider="lfr-tunnel")
        boom.assert_not_called()


class _FakeResponse:
    """Minimal stand-in for urlopen's context manager."""

    def __init__(self, payload, status=200):
        self.status = status
        self._payload = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


class TestGatewayAdvertisedDomains(unittest.TestCase):
    """The base-domain list stops being correct by luck (LDM-#2015).

    `get_known_tunnel_base_domains()` was a hardcoded pair. That pair is right
    for today's hosted gateways and wrong for anything else, and a gateway
    domain LDM has not been told about is read as a custom vanity domain --
    never split, never pinned, and warned about as needing portal
    registration it does not need.

    The gateway already answers this, unauthenticated, on the `/api/version`
    endpoint `-check-version` calls: `supported_domains`.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.mock_manager = MockManager()
        self.mock_manager.args = MagicMock()
        self.service = ShareService(self.mock_manager)
        patcher = patch(
            "ldm_core.handlers.share.get_actual_home", return_value=self.home
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def _seed(self):
        return list(ShareService.DEFAULT_TUNNEL_BASE_DOMAINS)

    def _write_cache(self, domains, age_seconds=0):
        url = self.service._supported_domains_gateway_url()
        path = self.service._supported_domains_cache_path(url)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(domains), encoding="utf-8")
        if age_seconds:
            stamp = time.time() - age_seconds
            os.utime(path, (stamp, stamp))
        return path

    # --- the property everything else depends on -------------------------

    def test_the_accessor_never_reaches_the_network(self):
        """It runs everywhere -- under --dry-run, and in every test.

        An accessor that fetches implicitly makes every caller depend on the
        internet. Putting the fetch inside it made five existing tests dial a
        live gateway, which is why the refresh is a separate, explicit call.
        """

        # Asserted by observing the call, NOT by raising from a fake urlopen:
        # _fetch_supported_domains catches bare Exception, so an exception
        # raised there is swallowed and the test can never fail. The first
        # version of this test did exactly that and was inert -- caught by
        # deliberately moving the fetch into the accessor and watching it
        # still pass.
        with patch("ldm_core.handlers.share.urllib.request.urlopen") as spy:
            self.assertEqual(self.service.get_known_tunnel_base_domains(), self._seed())
        spy.assert_not_called()

    def test_a_dry_run_never_refreshes(self):
        """--dry-run resolves and prints; it must need no network at all."""
        self.mock_manager.dry_run = True  # type: ignore[attr-defined]

        with patch("ldm_core.handlers.share.urllib.request.urlopen") as spy:
            self.service.refresh_supported_domains()
        spy.assert_not_called()

    # --- merging, not replacing ------------------------------------------

    def test_the_seed_order_survives_a_gateway_that_disagrees(self):
        """Measured: the live gateways advertise the seed's pair REVERSED.

        `get_default_tunnel_domain()` returns element 0, so position encodes
        which gateway LDM defaults to. The advertised list carries no such
        preference. Substituting it would silently change the default
        gateway from lfr-demo.online to lfr-demo.se.
        """
        self._write_cache(list(reversed(self._seed())))
        self.assertEqual(
            self.service.get_known_tunnel_base_domains()[0], self._seed()[0]
        )
        self.assertEqual(self.service.get_default_tunnel_domain(), self._seed()[0])

    def test_an_advertised_domain_extends_the_seed(self):
        self._write_cache([*self._seed(), "lfr-demo.dev"])
        known = self.service.get_known_tunnel_base_domains()
        self.assertIn("lfr-demo.dev", known)
        self.assertEqual(known[: len(self._seed())], self._seed())

    def test_a_host_on_an_advertised_domain_is_split(self):
        """The point of the exercise: a domain LDM was never told about."""
        self._write_cache([*self._seed(), "lfr-demo.dev"])
        self.assertEqual(
            self.service.split_share_host("peters.lfr-demo.dev"),
            ("peters", "lfr-demo.dev"),
        )

    def test_an_unknown_domain_is_still_a_vanity_domain(self):
        self._write_cache([*self._seed(), "lfr-demo.dev"])
        self.assertEqual(
            self.service.split_share_host("dev.example.com"),
            (None, "dev.example.com"),
        )

    # --- the fallback that must not be got wrong -------------------------

    def test_a_payload_without_supported_domains_falls_back(self):
        """Absent means "fall back", never "this gateway serves nothing".

        The latter would classify every host as a vanity domain against every
        gateway that predates the field or has declined to advertise -- the
        failure most likely to ship unnoticed, because it needs such a
        gateway to reproduce.
        """
        older_gateway = {"latest_version": "1.49.1", "min_version": "1.40.0"}
        with patch(
            "ldm_core.handlers.share.urllib.request.urlopen",
            return_value=_FakeResponse(older_gateway),
        ):
            self.assertIsNone(self.service._fetch_supported_domains("https://gw"))
            self.service.refresh_supported_domains()
        self.assertEqual(self.service.get_known_tunnel_base_domains(), self._seed())

    def test_a_failed_fetch_leaves_the_seed_intact(self):
        with patch(
            "ldm_core.handlers.share.urllib.request.urlopen",
            side_effect=OSError("no route to host"),
        ):
            self.service.refresh_supported_domains()
        self.assertEqual(self.service.get_known_tunnel_base_domains(), self._seed())

    def test_a_stale_cache_is_still_better_than_none(self):
        self._write_cache([*self._seed(), "lfr-demo.dev"], age_seconds=90 * 86400)
        self.assertIn("lfr-demo.dev", self.service.get_known_tunnel_base_domains())

    # --- the operator's own choice ---------------------------------------

    def test_an_override_wins_outright_and_suppresses_the_fetch(self):
        """A self-hosted gateway's operator has said what the answer is."""
        self.mock_manager.config.get_global_config = lambda: {  # type: ignore[method-assign]
            "tunnel_base_domains": ["tunnel.internal.example"]
        }
        # Deliberately STALE. With a fresh cache the refresh short-circuits
        # before it ever consults the override, so the assertion below could
        # not fail however the override was handled -- the first version of
        # this test had exactly that hole.
        self._write_cache([*self._seed(), "lfr-demo.dev"], age_seconds=90 * 86400)

        with patch("ldm_core.handlers.share.urllib.request.urlopen") as spy:
            self.service.refresh_supported_domains()
        spy.assert_not_called()
        self.assertEqual(
            self.service.get_known_tunnel_base_domains(), ["tunnel.internal.example"]
        )

    # --- cache identity ---------------------------------------------------

    def test_the_cache_is_keyed_on_the_gateway_not_the_domain(self):
        """Two gateways sharing a seed domain must not overwrite each other."""
        a = self.service._supported_domains_cache_path("https://tunnel.a.example")
        b = self.service._supported_domains_cache_path("https://tunnel.b.example")
        self.assertNotEqual(a, b)

    def test_an_explicit_gateway_pin_is_what_gets_asked(self):
        with patch.dict(os.environ, {"LFT_SERVER_URL": "https://gw.internal/"}):
            self.assertEqual(
                self.service._supported_domains_gateway_url(), "https://gw.internal"
            )


class TestAddressProvenance(unittest.TestCase):
    """Say where each half of the address came from (LDM-#2019).

    The reported symptom was "share start is ignoring my subdomain". It was
    not: the subdomain was honoured and the DOMAIN came from `~/.ldmrc`, which
    nothing said. Establishing that took a read across `resolve_share_config`,
    the project meta and the global config.

    LDM-#2008 added the resolved address, which answers "what" and leaves
    "why that one?" unanswered. This answers it.
    """

    def setUp(self):
        self.mock_manager = MockManager()
        self.mock_manager.args = MagicMock()
        self.mock_manager.args.share_domain = None
        self.mock_manager.args.domain = None
        self.mock_manager.args.share_provider = None
        self.mock_manager.args.provider = None
        self.service = ShareService(self.mock_manager)

    def _resolve(self, **kwargs):
        with patch("ldm_core.handlers.share.UI"):
            return self.service.resolve_share_config(provider="lfr-tunnel", **kwargs)

    # --- where the domain came from ---------------------------------------

    def test_a_domain_flag_is_named_as_the_flag(self):
        self._resolve(domain="lfr-demo.se", domain_source="--domain")
        self.assertEqual(self.service._share_domain_source, "--domain")

    def test_a_url_flag_is_distinguished_from_a_domain_flag(self):
        """Different answers to "why this address?", so not both "a flag"."""
        self._resolve(domain="https://peters.lfr-demo.se", domain_source="--url")
        self.assertEqual(self.service._share_domain_source, "--url")

    def test_a_domain_from_the_project_meta_says_so(self):
        self._resolve(project_meta={"share_domain": "lfr-demo.se"})
        self.assertEqual(self.service._share_domain_source, "this project's meta")

    def test_a_domain_from_the_global_config_says_so(self):
        """The reported case: a machine-wide pin nobody remembered setting.

        A gateway domain since LDM-#2503: a custom one in ~/.ldmrc is no longer
        used at all (TestACustomDomainIsPerProject)."""
        self.mock_manager.config.get_global_config = lambda: {  # type: ignore[method-assign]
            "share_domain": "lfr-demo.se"
        }
        _, domain = self._resolve()
        self.assertEqual(domain, "lfr-demo.se")
        self.assertEqual(self.service._share_domain_source, "~/.ldmrc")

    def test_the_built_in_default_says_so(self):
        _, domain = self._resolve()
        self.assertEqual(domain, ShareService.DEFAULT_TUNNEL_BASE_DOMAINS[0])
        self.assertEqual(self.service._share_domain_source, "LDM's default")

    # --- where the subdomain came from ------------------------------------

    def test_an_explicit_subdomain_is_named_as_the_command_line(self):
        self._resolve(domain="lfr-demo.se", domain_source="--domain")
        self.service._resolve_subdomain("peters", "someproject")
        self.assertEqual(self.service._subdomain_source, "the command line")

    def test_a_subdomain_split_from_a_flag_names_that_flag(self):
        """'from --url' beats 'from the share domain, from --url'."""
        self._resolve(domain="https://peters.lfr-demo.se", domain_source="--url")
        self.service._resolve_subdomain(None, "someproject")
        self.assertEqual(self.service._subdomain_source, "--url")

    def test_a_subdomain_split_from_stored_config_names_where_it_is_stored(self):
        """A stored value is what surprises people, so it is the visible part."""
        self.mock_manager.config.get_global_config = lambda: {  # type: ignore[method-assign]
            "share_domain": "peters.lfr-demo.se"
        }
        self._resolve()
        self.service._resolve_subdomain(None, "someproject")
        self.assertEqual(self.service._subdomain_source, "the share domain in ~/.ldmrc")

    def test_a_fallback_subdomain_names_the_project(self):
        self._resolve(domain="lfr-demo.se", domain_source="--domain")
        self.service._resolve_subdomain(None, "someproject")
        self.assertEqual(self.service._subdomain_source, "the project name")

    # --- the line itself ---------------------------------------------------

    def test_the_line_names_both_halves_and_both_sources(self):
        self.mock_manager.config.get_global_config = lambda: {  # type: ignore[method-assign]
            "share_domain": "lfr-demo.se"
        }
        _, domain = self._resolve()
        self.service._resolve_subdomain("peters", "someproject")
        line = self.service._describe_address_sources("peters", domain)
        self.assertIn("subdomain 'peters' from the command line", line)
        self.assertIn("domain 'lfr-demo.se' from ~/.ldmrc", line)

    def test_nothing_is_emitted_when_no_source_is_known(self):
        """So a caller can print it unconditionally without a bare fragment."""
        self.assertEqual(
            self.service._describe_address_sources("peters", "x.example"), ""
        )

    def _dry_start_notes(self, **kwargs):
        self.mock_manager.dry_run = True  # type: ignore[attr-defined]
        self.mock_manager.detect_project_path = MagicMock(  # type: ignore[method-assign]
            return_value=Path("/fake/lfr-prov")
        )
        self.mock_manager.read_meta = MagicMock(return_value={})  # type: ignore[method-assign]
        self.mock_manager.write_meta = MagicMock()  # type: ignore[method-assign]
        with patch("ldm_core.handlers.share.UI") as mock_ui:
            self.service.cmd_start(provider="lfr-tunnel", **kwargs)
        return "\n".join(str(c[0][0]) for c in mock_ui.info.call_args_list)

    def test_cmd_start_decides_between_url_and_domain_itself(self):
        """Crosses the seam the two tests above only bracket.

        Those pass `domain_source` in ready-made, so they pin the recording
        and never the code that DERIVES it. Collapsing cmd_start's
        `"--url" if url else "--domain"` into a single label left all of them
        green -- which is what this exists to stop.
        """
        notes = self._dry_start_notes(url="https://peters.lfr-demo.se")
        self.assertIn("from --url", notes)
        self.assertNotIn("from --domain", notes)

    def test_cmd_start_prints_it_beside_the_public_url(self):
        self.mock_manager.dry_run = True  # type: ignore[attr-defined]
        self.mock_manager.detect_project_path = MagicMock(  # type: ignore[method-assign]
            return_value=Path("/fake/lfr-prov")
        )
        self.mock_manager.read_meta = MagicMock(return_value={})  # type: ignore[method-assign]
        self.mock_manager.write_meta = MagicMock()  # type: ignore[method-assign]
        with patch("ldm_core.handlers.share.UI") as mock_ui:
            self.service.cmd_start(
                provider="lfr-tunnel", subdomain="peters", domain="lfr-demo.se"
            )
        notes = "\n".join(str(c[0][0]) for c in mock_ui.info.call_args_list)
        self.assertIn("Will share at", notes)
        self.assertIn("subdomain 'peters' from the command line", notes)
        self.assertIn("domain 'lfr-demo.se' from --domain", notes)


class TestStatusSaysWhereTheAddressCameFrom(unittest.TestCase):
    """LDM-#2019, the half `share start` did not cover.

    `share status` is where someone looks when an address has already
    surprised them, so reporting one without its origin leaves exactly the
    gap the issue was raised about.

    It cannot reuse `resolve_share_config()`: that prompts when nothing is
    configured, and persists the answer machine-wide. A read-only status
    command must do neither.
    """

    def setUp(self):
        self.mock_manager = MockManager()
        self.mock_manager.args = MagicMock()
        self.mock_manager.args.share_domain = None
        self.mock_manager.args.domain = None
        self.service = ShareService(self.mock_manager)

    def test_a_domain_from_the_project_meta_is_named(self):
        domain, source = self.service.configured_domain_source(
            {"share_domain": "lfr-demo.se"}
        )
        self.assertEqual((domain, source), ("lfr-demo.se", "this project's meta"))

    def test_a_domain_from_the_global_config_is_named(self):
        """The reported case -- a machine-wide pin nobody remembers setting."""
        self.mock_manager.config.get_global_config = lambda: {  # type: ignore[method-assign]
            "share_domain": "lfr-demo.se"
        }
        domain, source = self.service.configured_domain_source({})
        self.assertEqual((domain, source), ("lfr-demo.se", "~/.ldmrc"))

    def test_a_custom_domain_in_the_global_config_is_not_reported_as_used(self):
        """LDM-#2503: status follows resolution, which does not use it."""
        self.mock_manager.config.get_global_config = lambda: {  # type: ignore[method-assign]
            "share_domain": "dev.solaramoto.com"
        }
        domain, source = self.service.configured_domain_source({})
        self.assertEqual(
            (domain, source),
            (ShareService.DEFAULT_TUNNEL_BASE_DOMAINS[0], "LDM's default"),
        )

    def test_the_projects_own_custom_domain_is_reported(self):
        domain, source = self.service.configured_domain_source(
            {"share_custom_domain": "dev.solaramoto.com", "share_domain": "x"}
        )
        self.assertEqual(
            (domain, source), ("dev.solaramoto.com", "this project's meta")
        )

    def test_the_project_meta_beats_the_global_config(self):
        """Same precedence as resolution, so status cannot disagree with it."""
        self.mock_manager.config.get_global_config = lambda: {  # type: ignore[method-assign]
            "share_domain": "dev.solaramoto.com"
        }
        domain, source = self.service.configured_domain_source(
            {"share_domain": "lfr-demo.se"}
        )
        self.assertEqual((domain, source), ("lfr-demo.se", "this project's meta"))

    def test_a_stored_host_is_reduced_to_its_base(self):
        domain, _ = self.service.configured_domain_source(
            {"share_domain": "peters.lfr-demo.se"}
        )
        self.assertEqual(domain, "lfr-demo.se")

    def test_nothing_configured_names_the_default_without_choosing_it(self):
        domain, source = self.service.configured_domain_source({})
        self.assertEqual(domain, ShareService.DEFAULT_TUNNEL_BASE_DOMAINS[0])
        self.assertEqual(source, "LDM's default")

    def test_it_never_prompts(self):
        """A status command that asks a question is worse than one that says
        less -- and `resolve_share_config()` also writes the answer to
        ~/.ldmrc for every project on the machine."""
        self.mock_manager.non_interactive = False
        with (
            patch("ldm_core.handlers.share.UI.ask") as ask,
            # create=True: the double does not define it, which is itself
            # evidence the method is unreachable here -- but an explicit
            # assertion beats an incidental AttributeError, which a richer
            # double would silently remove.
            patch.object(
                self.mock_manager.config, "set_global_config", create=True
            ) as persisted,
        ):
            self.service.configured_domain_source({})
        ask.assert_not_called()
        persisted.assert_not_called()

    def test_the_line_names_both_halves(self):
        line = self.service.describe_status_sources(
            {"share_domain": "lfr-demo.se"}, "peters", "the live tunnel"
        )
        self.assertIn("subdomain 'peters' from the live tunnel", line)
        self.assertIn("domain 'lfr-demo.se' from this project's meta", line)

    def test_nothing_is_emitted_without_a_subdomain(self):
        line = self.service.describe_status_sources({}, None, None)
        self.assertNotIn("subdomain", line)

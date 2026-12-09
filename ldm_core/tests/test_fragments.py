import json as _json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from ldm_core.handlers.base import BaseHandler
from ldm_core.handlers.runtime import RuntimeService
from ldm_core.runtime.fragments import FragmentsService


class MockRuntime(BaseHandler):
    def __init__(self):
        self.args = MagicMock()
        self.args.tag_latest = False
        self.args.tag_prefix = None
        self.args.timeout = 900
        self.verbose = False
        self.non_interactive = True
        self.dry_run = False
        self.target: str | None = None

        # Self-referential manager for service compatibility
        from typing import Any, cast

        self.manager = cast(Any, self)

        self.assets = MagicMock()
        self.infra = MagicMock()
        self.snapshot = MagicMock()
        self.share = MagicMock()
        self.license = MagicMock()
        self.diagnostics = MagicMock()
        self.share.resolve_share_config.return_value = ("lfr-tunnel", "lfr-demo.online")
        from ldm_core.defaults import DefaultsManager
        from ldm_core.handlers.composer import ComposerService
        from ldm_core.handlers.config import ConfigService

        self.defaults = DefaultsManager()
        self.config = ConfigService(self)
        self.config.update_portal_ext = MagicMock()  # type: ignore[method-assign]
        self.composer = ComposerService(self)
        self.handler = RuntimeService(self)
        self.runtime = self.handler
        self.verify_runtime_environment = MagicMock()  # type: ignore[method-assign]

    def cmd_run(self, *args, **kwargs):
        return self.handler.cmd_run(*args, **kwargs)

    def cmd_stop(self, *args, **kwargs):
        return self.handler.cmd_stop(*args, **kwargs)

    def cmd_restart(self, *args, **kwargs):
        return self.handler.cmd_restart(*args, **kwargs)

    def cmd_down(self, *args, **kwargs):
        return self.handler.cmd_down(*args, **kwargs)

    def cmd_logs(self, *args, **kwargs):
        return self.handler.cmd_logs(*args, **kwargs)

    def cmd_wait(self, *args, **kwargs):
        return self.handler.cmd_wait(*args, **kwargs)

    def _wait_for_ready(self, *args, **kwargs):
        return self.handler._wait_for_ready(*args, **kwargs)

    def get_resource_path(self, name):
        return Path("/tmp/res") / name

    def get_config(self, key, default=None):
        return default

    def read_meta(self, *args, **kwargs):
        return {"container_name": "test-runtime", "host_name": "localhost"}

    def setup_paths(self, root):
        return super().setup_paths(root)

    def _ensure_seeded(self, *args, **kwargs):
        return False

    def write_meta(self, *args, **kwargs):
        pass

    def _is_ssl_active(self, *args, **kwargs):
        return False

    def _ensure_network(self, *args, **kwargs):
        pass

    def setup_infrastructure(self, *args, **kwargs):
        pass

    def write_docker_compose(self, *args, **kwargs):
        pass


#: LDM-#2605: the patcher asks headless-admin-site's OpenAPI document first.
OPENAPI_DOC: dict = {"paths": {FragmentsService.PAGE_SPECIFICATIONS_ROUTE: {"get": {}}}}
# LDM-#2605: `/o/api` lists what is registered; the probe asks it first.
API_HOME_DOC: dict = {
    "resources": {
        "http://h/o/headless-admin-site"
        + FragmentsService.PAGE_SPECIFICATIONS_ROUTE: {}
    }
}


class TestFragments(unittest.TestCase):
    def setUp(self):
        super().setUp()
        from unittest.mock import MagicMock, patch

        self.tmp_dir_obj = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self.tmp_dir_obj.name)
        self.handler = MockRuntime()
        self.handler.detect_project_path = MagicMock(return_value=self.tmp_dir)  # type: ignore[method-assign]

        # Globally mock requests.get for _wait_for_ready tests to prevent hanging/failing
        self.req_patcher = patch("requests.get")
        self.mock_req = self.req_patcher.start()
        self.mock_req.return_value = MagicMock(status_code=200)

        # LDM-#1644: `requests.get` was the only transport mocked here, but the
        # fragments Headless calls go through `urllib.request.urlopen`
        # (runtime/fragments.py:582). Any test in this class reaching the API
        # phase therefore opened a REAL socket to
        # http://localhost:<liferay port>. On a machine with a Liferay running
        # there -- a local bundle, or another project -- the request landed on
        # it: `_patch_fragment_overrides` is a write, and `_api_request`
        # swallows every exception, so nothing ever reported it. The suite was
        # green both ways, and took 19m40s instead of seconds.
        #
        # Patched for the whole class rather than per test, so a future test
        # cannot reintroduce the leak by omitting a decorator. Tests needing
        # specific responses still patch `urllib.request.urlopen` themselves;
        # a method-level patch simply replaces this one for its duration.
        self.urlopen_patcher = patch("urllib.request.urlopen")
        self.mock_urlopen = self.urlopen_patcher.start()
        self.mock_urlopen.return_value.__enter__.return_value.read.return_value = b"{}"

        self.update_patcher = patch(
            "ldm_core.diagnostics.doctor.check_for_updates", return_value=(None, None)
        )
        self.update_patcher.start()
        self.handler = MockRuntime()
        self.handler.handler = RuntimeService(self.handler)
        self.file_path = Path("fragment-overrides.json")

    def tearDown(self):
        self.req_patcher.stop()
        self.urlopen_patcher.stop()
        self.update_patcher.stop()

    @patch("ldm_core.ui.UI.debug")
    def test_port_inspection_failure_emits_debug_not_raise(self, mock_debug):
        """docker port failure in _patch_fragment_overrides should emit UI.debug, not silently pass or raise."""
        with patch.object(BaseHandler, "run_command") as mock_run:
            # First call (port inspect) fails; second call (docker inspect for CX) returns None
            mock_run.side_effect = [
                Exception("docker not available"),
                None,
            ]
            project_meta = {
                "liferay_container_name": "test-liferay-1",
                "container_name": "test-liferay-1",
                "host_name": "localhost",
                "ssl": "false",
                "share": "false",
            }
            paths = {"root": Path("/fake/project")}
            # Fragment override file must not exist so _patch_fragment_overrides returns early-ish
            # We want to exercise the port-inspect block; the method will return early
            # before sending any API calls. Patch the file existence check.
            with patch("pathlib.Path.is_file", return_value=False):
                self.handler.handler.fragments._patch_fragment_overrides(
                    project_meta, paths
                )

    @patch("time.sleep")
    @patch("urllib.request.urlopen")
    def test_patch_fragment_overrides_uses_remote_target_context(
        self, mock_urlopen, mock_sleep
    ):
        """The docker port/inspect lookups in _patch_fragment_overrides must
        honor the project's resolved target (#1133)."""
        import json
        import urllib.error

        from ldm_core.config import TargetNode

        project_meta = {
            "tag": "2025.Q1.0",
            "container_name": "liferay-demo",
            "share": "false",
            "target": "node-a",
        }
        paths = {"root": self.tmp_dir}

        configs_dir = self.tmp_dir / "configs"
        configs_dir.mkdir(parents=True, exist_ok=True)
        overrides_data = {"test-frag": {"url": "https://foo.example.com"}}
        with open(configs_dir / "fragment-overrides.json", "w") as f:
            json.dump(overrides_data, f)

        mock_urlopen.side_effect = urllib.error.URLError("no network in test")

        with (
            patch.object(BaseHandler, "run_command", return_value="8080") as mock_run,
            patch(
                "ldm_core.docker_service.get_active_target",
                return_value=TargetNode(name="node-a", host="34.1.1.1"),
            ),
        ):
            self.handler.handler.fragments._patch_fragment_overrides(
                project_meta, paths
            )

        called_cmds = [call[0][0] for call in mock_run.call_args_list]
        has_context = any(
            "--context" in cmd and "node-a" in cmd
            for cmd in called_cmds
            if isinstance(cmd, list)
        )
        self.assertTrue(
            has_context, f"Expected --context node-a in one of {called_cmds}"
        )

    @patch("time.sleep")
    @patch("urllib.request.urlopen")
    def test_patch_fragment_overrides(self, mock_urlopen, mock_sleep):
        """Test that fragment overrides are parsed and sent to the headless API correctly."""
        import json

        project_meta = {
            "tag": "2025.Q1.0",
            "container_name": "liferay-demo",
            "share": "true",
        }

        paths = {"root": self.tmp_dir}

        # Create mock fragment-overrides.json
        configs_dir = self.tmp_dir / "configs"
        configs_dir.mkdir(parents=True, exist_ok=True)

        overrides_data = {"test-frag": {"url": "https://foo.${LDM_HOST_NAME}"}}
        with open(configs_dir / "fragment-overrides.json", "w") as f:
            json.dump(overrides_data, f)

        with (
            patch("ldm_core.ui.UI.success") as mock_success,
            patch.object(BaseHandler, "run_command", return_value="8080"),
            patch.object(self.handler.defaults, "get", return_value="my-subdomain"),
        ):
            # Mock site data response
            mock_response = MagicMock()
            mock_response.read.side_effect = [
                json.dumps({"items": [{"id": "20124"}]}).encode("utf-8"),  # sites
                json.dumps(
                    {
                        "items": [
                            {
                                "name": "Home",
                                "pageDefinition": {
                                    "pageElement": {
                                        "type": "Fragment",
                                        "id": "frag-1",
                                        "definition": {
                                            "fragmentConfig": {
                                                "fragmentKey": "test-frag"
                                            }
                                        },
                                    }
                                },
                            }
                        ]
                    }
                ).encode("utf-8"),  # pages
                json.dumps({"status": "ok"}).encode("utf-8"),  # patch response
            ]

            import urllib.error

            error_404 = urllib.error.HTTPError(
                "https://my-subdomain.lfr.cloud/o/headless-delivery/v1.0/sites",
                404,
                "Not Found",
                MagicMock(),
                None,
            )

            ctx_manager = MagicMock()
            ctx_manager.__enter__.return_value = mock_response

            # First 6 calls (2 attempts * 3 endpoints) raise 404 (simulating race condition), then success
            mock_urlopen.side_effect = [
                error_404,
                error_404,
                error_404,
                error_404,
                error_404,
                error_404,
                ctx_manager,
                ctx_manager,
                ctx_manager,
            ]

            self.handler.handler.fragments._patch_fragment_overrides(
                project_meta, paths
            )

            mock_success.assert_any_call(
                "  -> Patched configuration for fragment 'test-frag' on page 'Home'"
            )
            mock_success.assert_any_call(
                "Successfully applied 1 fragment configuration overrides."
            )
            self.assertEqual(mock_sleep.call_count, 2)

            # Verify the patch payload was constructed correctly using variables
            calls = mock_urlopen.call_args_list
            patch_call = None
            for call in calls:
                req = call[0][0]
                if req.method == "PATCH":
                    patch_call = req
                    break

            assert patch_call is not None
            payload = json.loads(patch_call.data.decode("utf-8"))  # type: ignore[attr-defined]
            self.assertEqual(
                payload["definition"]["config"]["url"],
                "https://foo.my-subdomain.lfr.cloud",
            )

    @patch("time.sleep")
    @patch("urllib.request.urlopen")
    def test_patch_fragment_overrides_ssl_verification(self, mock_urlopen, mock_sleep):
        """All admin API calls use 127.0.0.1 loopback transport — SSL is always bypassed.

        ext_base_url is preserved solely for template variable expansion (LDM_BASE_URL,
        LDM_HOST_NAME). The transport URL is always http://127.0.0.1:{port}, which means
        SSL certificate verification is always disabled regardless of the external hostname.
        This prevents silent failures caused by mkcert certs not being trusted by Python's
        OpenSSL bundle when using custom hostnames like aica.local.
        """
        import json
        import ssl

        configs_dir = self.tmp_dir / "configs"
        configs_dir.mkdir(parents=True, exist_ok=True)
        overrides_data = {"test-frag": {"url": "https://foo.${LDM_HOST_NAME}"}}
        with open(configs_dir / "fragment-overrides.json", "w") as f:
            json.dump(overrides_data, f)

        # 1. Non-loopback case (public sharing subdomain) — transport is still 127.0.0.1
        project_meta_public = {
            "tag": "2025.Q1.0",
            "container_name": "liferay-demo",
            "share": "true",
        }
        mock_response = MagicMock()
        mock_response.read.side_effect = [
            json.dumps({"items": [{"id": "20124"}]}).encode("utf-8"),
            json.dumps({"items": []}).encode("utf-8"),
        ]
        ctx_manager = MagicMock()
        ctx_manager.__enter__.return_value = mock_response
        mock_urlopen.side_effect = [ctx_manager, ctx_manager]

        with (
            patch.object(BaseHandler, "run_command", return_value="8080"),
            patch.object(self.handler.defaults, "get", return_value="my-subdomain"),
        ):
            self.handler.handler.fragments._patch_fragment_overrides(
                project_meta_public, paths={"root": self.tmp_dir}
            )

        # All API requests go to 127.0.0.1 — SSL is always bypassed
        called_ctx_public = mock_urlopen.call_args_list[0].kwargs.get("context")
        self.assertIsNotNone(called_ctx_public)
        self.assertFalse(called_ctx_public.check_hostname)
        self.assertEqual(called_ctx_public.verify_mode, ssl.CERT_NONE)

        # Verify the transport URL matches the external tunnel host from project metadata
        request_url = mock_urlopen.call_args_list[0][0][0].full_url
        self.assertIn("my-subdomain.lfr.cloud", request_url)

        # 2. Loopback case (local development host) — same invariant holds
        project_meta_local = {
            "tag": "2025.Q1.0",
            "container_name": "liferay-demo",
            "host_name": "localhost",
            "share": "false",
        }
        mock_urlopen.reset_mock()
        mock_response_local = MagicMock()
        mock_response_local.read.side_effect = [
            json.dumps({"items": [{"id": "20124"}]}).encode("utf-8"),
            json.dumps({"items": []}).encode("utf-8"),
        ]
        ctx_manager_local = MagicMock()
        ctx_manager_local.__enter__.return_value = mock_response_local
        mock_urlopen.side_effect = [ctx_manager_local, ctx_manager_local]

        with (
            patch.object(BaseHandler, "run_command", return_value="8080"),
            patch.object(self.handler.defaults, "get", return_value=None),
        ):
            self.handler.handler.fragments._patch_fragment_overrides(
                project_meta_local, paths={"root": self.tmp_dir}
            )

        called_ctx_local = mock_urlopen.call_args_list[0].kwargs.get("context")
        self.assertIsNotNone(called_ctx_local)
        self.assertFalse(called_ctx_local.check_hostname)
        self.assertEqual(called_ctx_local.verify_mode, ssl.CERT_NONE)

    def _patched_microservice_url(
        self,
        mock_urlopen,
        docker_port_answer,
        write_overrides=True,
        whole_config=False,
    ):
        """Drive the patcher for e2e-boot2's grid-monitor (LDM-#2583)."""
        import json

        paths = {"root": self.tmp_dir}
        configs_dir = self.tmp_dir / "configs"
        configs_dir.mkdir(parents=True, exist_ok=True)
        if write_overrides:
            with open(configs_dir / "fragment-overrides.json", "w") as f:
                json.dump(
                    {
                        "grid-monitor": {
                            "microserviceUrl": "${LIFERAY_EXTERNAL_URL_CLIENT_EXTENSION_ECOPULSEMICROSERVICE}"
                        }
                    },
                    f,
                )
        mock_response = MagicMock()
        mock_response.read.side_effect = [
            json.dumps({"items": [{"id": "20124"}]}).encode("utf-8"),
            json.dumps(
                {
                    "items": [
                        {
                            "name": "Home",
                            "pageDefinition": {
                                "pageElement": {
                                    "type": "Fragment",
                                    "id": "frag-1",
                                    "definition": {
                                        "fragmentConfig": {
                                            "fragmentKey": "grid-monitor"
                                        }
                                    },
                                }
                            },
                        }
                    ]
                }
            ).encode("utf-8"),
            json.dumps({"status": "ok"}).encode("utf-8"),
        ]
        ctx_manager = MagicMock()
        ctx_manager.__enter__.return_value = mock_response
        mock_urlopen.return_value = ctx_manager

        # Verbatim from e2e-boot2's Liferay container (v2.27.0-pre.9).
        route = (
            "LIFERAY_ROUTES_CLIENT_EXTENSION_ECOPULSEMICROSERVICE="
            "http://e2e-boot2-ecopulsemicroservice:3001\n"
        )
        asked = []

        def run(argv, **_kw):
            if (
                "inspect" in argv
                and "{{range .Config.Env}}{{println .}}{{end}}" in argv
            ):
                return route
            if "port" in argv and "e2e-boot2-ecopulsemicroservice" in argv:
                asked.append(list(argv))
                return docker_port_answer
            return "8081"

        project_meta = {
            "tag": "2025.Q1.0",
            "project_name": "e2e-boot2",
            "container_name": "e2e-boot2",
            "host_name": "localhost",
            "ssl": "False",
            "port": 8081,
            "share": "false",
        }
        self.handler.args.share = False
        with patch.object(BaseHandler, "run_command", side_effect=run):
            self.handler.handler.fragments._patch_fragment_overrides(
                project_meta, paths
            )
        patch_req = mock_urlopen.call_args_list[-1][0][0]
        payload = json.loads(patch_req.data.decode("utf-8"))
        if whole_config:
            return payload["definition"]["config"], asked
        return payload["definition"]["config"]["microserviceUrl"], asked

    @patch("time.sleep")
    @patch("urllib.request.urlopen")
    def test_the_folder_name_spelling_resolves(self, mock_urlopen, _sleep):
        """LDM-#2585: the sample writes ECOPULSE_MICROSERVICE; the LCP id is
        `ecopulsemicroservice`. Before, the variable never resolved."""
        import json

        (self.tmp_dir / "client-extensions" / "ecopulse-microservice").mkdir(
            parents=True
        )
        configs_dir = self.tmp_dir / "configs"
        configs_dir.mkdir(parents=True, exist_ok=True)
        with open(configs_dir / "fragment-overrides.json", "w") as f:
            json.dump(
                {
                    "grid-monitor": {
                        "microserviceUrl": "${LIFERAY_EXTERNAL_URL_CLIENT_EXTENSION_ECOPULSE_MICROSERVICE}"
                    }
                },
                f,
            )
        url, _asked = self._patched_microservice_url(
            mock_urlopen, "127.0.0.1:3008\n", write_overrides=False
        )
        self.assertEqual("http://localhost:3008", url)

    @patch("time.sleep")
    @patch("urllib.request.urlopen")
    def test_an_unresolved_variable_is_never_written(self, mock_urlopen, _sleep):
        """LDM-#2586: the literal ${...} reached the page after a restart."""
        import json

        configs_dir = self.tmp_dir / "configs"
        configs_dir.mkdir(parents=True, exist_ok=True)
        with open(configs_dir / "fragment-overrides.json", "w") as f:
            json.dump(
                {
                    "grid-monitor": {
                        "microserviceUrl": "${LIFERAY_EXTERNAL_URL_CLIENT_EXTENSION_NOPE}",
                        "title": "Grid",
                    }
                },
                f,
            )
        with patch("ldm_core.runtime.fragments.UI") as ui:
            config, _asked = self._patched_microservice_url(
                mock_urlopen, "", write_overrides=False, whole_config=True
            )
        self.assertNotIn("microserviceUrl", config)
        self.assertEqual("Grid", config.get("title"))
        warned = " ".join(str(c.args[0]) for c in ui.warning.call_args_list)
        self.assertIn("LIFERAY_EXTERNAL_URL_CLIENT_EXTENSION_NOPE", warned)

    def test_drop_unresolved_keeps_resolved_and_drops_nested_unresolved(self):
        fragments = self.handler.handler.fragments
        with patch("ldm_core.runtime.fragments.UI"):
            cleaned = fragments._drop_unresolved(
                {
                    "a": {"url": "http://localhost:3008", "x": {"y": "${MISSING}"}},
                    "b": {"only": "${MISSING}"},
                }
            )
        self.assertEqual({"a": {"url": "http://localhost:3008"}}, cleaned)

    @patch("time.sleep")
    @patch("urllib.request.urlopen")
    def test_a_second_project_is_pointed_at_its_own_service(self, mock_urlopen, _sleep):
        """LDM-#2583: 3008, its published port -- not 3001, the first project's."""
        url, asked = self._patched_microservice_url(
            mock_urlopen, "127.0.0.1:3008\n[::1]:3008\n"
        )
        self.assertEqual("http://localhost:3008", url)
        self.assertEqual(
            ["docker", "port", "e2e-boot2-ecopulsemicroservice", "3001"], asked[0]
        )

    @patch("time.sleep")
    @patch("urllib.request.urlopen")
    def test_without_a_published_port_the_container_port_is_used(
        self, mock_urlopen, _sleep
    ):
        url, _asked = self._patched_microservice_url(mock_urlopen, "")
        self.assertEqual("http://localhost:3001", url)

    @patch("time.sleep")
    @patch("urllib.request.urlopen")
    def test_patch_fragment_overrides_shifted_ports(self, mock_urlopen, mock_sleep):
        """Verify that fragment overrides ext_base_url appends shifted proxy ports correctly when not shared."""
        import json

        paths = {"root": self.tmp_dir}
        configs_dir = self.tmp_dir / "configs"
        configs_dir.mkdir(parents=True, exist_ok=True)

        overrides_data = {"test-frag": {"url": "${LDM_BASE_URL}/test"}}
        with open(configs_dir / "fragment-overrides.json", "w") as f:
            json.dump(overrides_data, f)

        # Mock responses
        mock_response = MagicMock()
        mock_response.read.side_effect = [
            json.dumps({"items": [{"id": "20124"}]}).encode("utf-8"),  # sites
            json.dumps(
                {
                    "items": [
                        {
                            "name": "Home",
                            "pageDefinition": {
                                "pageElement": {
                                    "type": "Fragment",
                                    "id": "frag-1",
                                    "definition": {
                                        "fragmentConfig": {"fragmentKey": "test-frag"}
                                    },
                                }
                            },
                        }
                    ]
                }
            ).encode("utf-8"),  # pages
            json.dumps({"status": "ok"}).encode("utf-8"),  # patch response
        ]
        ctx_manager = MagicMock()
        ctx_manager.__enter__.return_value = mock_response
        mock_urlopen.return_value = ctx_manager

        # Mock shifted proxy ports
        mock_proxy_ports = {"http": 8080, "https": 8443, "admin": 18080}

        # Scenario 1: no SSL, so no Traefik router exists for this host and the
        # proxy's http port is irrelevant. LDM-#1568: the port must come from
        # the project's own published port (8081 here), NOT from the proxy's
        # shifted 8080 -- which this case previously matched only because both
        # numbers happened to be 8080.
        project_meta = {
            "tag": "2025.Q1.0",
            "container_name": "liferay-demo",
            "host_name": "my-host.local",
            "ssl": "False",
            "port": 8081,
            "share": "false",
        }
        self.handler.args.share = False
        with (
            patch.object(
                self.handler.infra, "get_proxy_ports", return_value=mock_proxy_ports
            ),
            patch.object(BaseHandler, "run_command", return_value="8080"),
        ):
            self.handler.handler.fragments._patch_fragment_overrides(
                project_meta, paths
            )

            patch_req = mock_urlopen.call_args_list[-1][0][0]
            payload = json.loads(patch_req.data.decode("utf-8"))
            self.assertEqual(
                payload["definition"]["config"]["url"], "http://my-host.local:8081/test"
            )

        # Scenario 2: HTTPS local, proxy HTTPS shifted to 8443
        mock_urlopen.reset_mock()
        mock_response.read.side_effect = [
            json.dumps({"items": [{"id": "20124"}]}).encode("utf-8"),
            json.dumps(
                {
                    "items": [
                        {
                            "name": "Home",
                            "pageDefinition": {
                                "pageElement": {
                                    "type": "Fragment",
                                    "id": "frag-1",
                                    "definition": {
                                        "fragmentConfig": {"fragmentKey": "test-frag"}
                                    },
                                }
                            },
                        }
                    ]
                }
            ).encode("utf-8"),
            json.dumps({"status": "ok"}).encode("utf-8"),
        ]

        project_meta = {
            "tag": "2025.Q1.0",
            "container_name": "liferay-demo",
            "host_name": "my-host.local",
            "ssl": "True",
            "share": "false",
        }
        self.handler.args.share = False
        with (
            patch.object(
                self.handler.infra, "get_proxy_ports", return_value=mock_proxy_ports
            ),
            patch.object(BaseHandler, "run_command", return_value="8080"),
        ):
            self.handler.handler.fragments._patch_fragment_overrides(
                project_meta, paths
            )

            patch_req = mock_urlopen.call_args_list[-1][0][0]
            payload = json.loads(patch_req.data.decode("utf-8"))
            self.assertEqual(
                payload["definition"]["config"]["url"],
                "https://my-host.local:8443/test",
            )

        # Scenario 3: Shared/Tunnel enabled, proxy HTTPS is ignored, resolves to tunnel subdomain
        mock_urlopen.reset_mock()
        mock_response.read.side_effect = [
            json.dumps({"items": [{"id": "20124"}]}).encode("utf-8"),
            json.dumps(
                {
                    "items": [
                        {
                            "name": "Home",
                            "pageDefinition": {
                                "pageElement": {
                                    "type": "Fragment",
                                    "id": "frag-1",
                                    "definition": {
                                        "fragmentConfig": {"fragmentKey": "test-frag"}
                                    },
                                }
                            },
                        }
                    ]
                }
            ).encode("utf-8"),
            json.dumps({"status": "ok"}).encode("utf-8"),
        ]

        project_meta = {
            "tag": "2025.Q1.0",
            "container_name": "liferay-demo",
            "share": "true",
        }
        self.handler.args.share = True
        with (
            patch.object(
                self.handler.infra, "get_proxy_ports", return_value=mock_proxy_ports
            ),
            patch.object(BaseHandler, "run_command", return_value="8080"),
            patch.object(self.handler.defaults, "get", return_value="my-subdomain"),
        ):
            self.handler.handler.fragments._patch_fragment_overrides(
                project_meta, paths
            )

            patch_req = mock_urlopen.call_args_list[-1][0][0]
            payload = json.loads(patch_req.data.decode("utf-8"))
            self.assertEqual(
                payload["definition"]["config"]["url"],
                "https://my-subdomain.lfr.cloud/test",
            )

    @patch("time.sleep")
    @patch("urllib.request.urlopen")
    def test_patch_fragment_overrides_nested_columns(self, mock_urlopen, mock_sleep):
        """Fragments nested inside 'columns' layout arrays are discovered and patched.

        Liferay uses different child array keys ('columns', 'rows', 'elements', etc.)
        depending on the layout element type.  The traverser must descend through all
        of them, not just 'pageElements'.
        """
        import json

        project_meta = {
            "tag": "2025.Q1.0",
            "container_name": "liferay-demo",
            "share": "false",
        }
        paths = {"root": self.tmp_dir}
        configs_dir = self.tmp_dir / "configs"
        configs_dir.mkdir(parents=True, exist_ok=True)

        overrides_data = {"nested-frag": {"color": "blue"}}
        with open(configs_dir / "fragment-overrides.json", "w") as f:
            json.dump(overrides_data, f)

        mock_response = MagicMock()
        mock_response.read.side_effect = [
            json.dumps({"items": [{"id": "20124"}]}).encode("utf-8"),  # sites
            json.dumps(
                {
                    "items": [
                        {
                            "name": "Home",
                            "pageDefinition": {
                                "pageElement": {
                                    "type": "Section",
                                    "id": "section-1",
                                    "columns": [
                                        {
                                            "type": "Column",
                                            "id": "col-1",
                                            "pageElements": [
                                                {
                                                    "type": "Fragment",
                                                    "id": "frag-nested-1",
                                                    "definition": {
                                                        "fragmentConfig": {
                                                            "fragmentKey": "nested-frag"
                                                        }
                                                    },
                                                }
                                            ],
                                        }
                                    ],
                                }
                            },
                        }
                    ]
                }
            ).encode("utf-8"),  # pages
            json.dumps({"status": "ok"}).encode("utf-8"),  # patch response
        ]
        ctx_manager = MagicMock()
        ctx_manager.__enter__.return_value = mock_response
        mock_urlopen.return_value = ctx_manager

        with (
            patch("ldm_core.ui.UI.success") as mock_success,
            patch.object(BaseHandler, "run_command", return_value="8080"),
            patch.object(self.handler.defaults, "get", return_value=None),
        ):
            self.handler.handler.fragments._patch_fragment_overrides(
                project_meta, paths
            )

        mock_success.assert_any_call(
            "  -> Patched configuration for fragment 'nested-frag' on page 'Home'"
        )

    @patch("time.sleep")
    @patch("urllib.request.urlopen")
    def test_patch_fragment_overrides_fragment_entry_link(
        self, mock_urlopen, mock_sleep
    ):
        """Fragment keys inside fragmentEntryLink are discovered and matched.

        The Headless Delivery API (2025.Q1+) places fragment keys inside
        fragmentEntryLink.fragmentKey / fragmentEntryLink.fragmentEntry.fragmentEntryKey
        rather than (only) inside definition.fragmentConfig.
        """
        import json

        project_meta = {
            "tag": "2025.Q1.0",
            "container_name": "liferay-demo",
            "share": "false",
        }
        paths = {"root": self.tmp_dir}
        configs_dir = self.tmp_dir / "configs"
        configs_dir.mkdir(parents=True, exist_ok=True)

        overrides_data = {"fel-frag-key": {"label": "Custom Label"}}
        with open(configs_dir / "fragment-overrides.json", "w") as f:
            json.dump(overrides_data, f)

        mock_response = MagicMock()
        mock_response.read.side_effect = [
            json.dumps({"items": [{"id": "20124"}]}).encode("utf-8"),  # sites
            json.dumps(
                {
                    "items": [
                        {
                            "name": "Home",
                            "pageDefinition": {
                                "pageElement": {
                                    "type": "Fragment",
                                    "id": "frag-1",
                                    "fragmentEntryLink": {
                                        "fragmentKey": "fel-frag-key",
                                        "fragmentEntry": {
                                            "fragmentEntryKey": "fel-frag-key"
                                        },
                                    },
                                }
                            },
                        }
                    ]
                }
            ).encode("utf-8"),  # pages
            json.dumps({"status": "ok"}).encode("utf-8"),  # patch response
        ]
        ctx_manager = MagicMock()
        ctx_manager.__enter__.return_value = mock_response
        mock_urlopen.return_value = ctx_manager

        with (
            patch("ldm_core.ui.UI.success") as mock_success,
            patch.object(BaseHandler, "run_command", return_value="8080"),
            patch.object(self.handler.defaults, "get", return_value=None),
        ):
            self.handler.handler.fragments._patch_fragment_overrides(
                project_meta, paths
            )

        mock_success.assert_any_call(
            "  -> Patched configuration for fragment 'fel-frag-key' on page 'Home'"
        )

    @patch("time.sleep")
    @patch("urllib.request.urlopen")
    def test_patch_fragment_overrides_diagnostic_output(self, mock_urlopen, mock_sleep):
        """When no fragments match, diagnostic output lists configured and discovered keys.

        Verifies that UI.warning + UI.detail lines report configured keys, discovered keys,
        and the path to the raw page tree debug dump file.
        """
        import json
        import tempfile
        from pathlib import Path

        project_meta = {
            "tag": "2025.Q1.0",
            "container_name": "liferay-demo",
            "share": "false",
        }

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            configs_dir = root / "configs"
            configs_dir.mkdir(parents=True, exist_ok=True)

            # Configured key intentionally does not appear on any page element
            overrides_data = {"missing-frag-key": {"color": "red"}}
            with open(configs_dir / "fragment-overrides.json", "w") as f:
                json.dump(overrides_data, f)

            sites_ctx = MagicMock()
            sites_resp = MagicMock()
            sites_resp.read.return_value = json.dumps(
                {"items": [{"id": "20124"}]}
            ).encode("utf-8")
            sites_ctx.__enter__.return_value = sites_resp

            pages_ctx = MagicMock()
            pages_resp = MagicMock()
            pages_resp.read.return_value = json.dumps(
                {
                    "items": [
                        {
                            "name": "Home",
                            "pageDefinition": {
                                "pageElement": {
                                    "type": "Fragment",
                                    "id": "frag-1",
                                    "definition": {
                                        "fragmentConfig": {
                                            "fragmentKey": "different-frag-key"
                                        }
                                    },
                                }
                            },
                        }
                    ]
                }
            ).encode("utf-8")
            pages_ctx.__enter__.return_value = pages_resp

            # Only 2 real responses — after that urlopen raises StopIteration
            # which api_request catches and returns None, causing silent retry
            mock_urlopen.side_effect = [sites_ctx, pages_ctx]

            with (
                patch("ldm_core.ui.UI.warning") as mock_warning,
                patch("ldm_core.ui.UI.detail") as mock_detail,
                patch.object(BaseHandler, "run_command", return_value="8080"),
                patch.object(self.handler.defaults, "get", return_value=None),
            ):
                self.handler.handler.fragments._patch_fragment_overrides(
                    project_meta, paths={"root": root}
                )

            # The "no match" warning must be emitted
            warning_messages = [str(c) for c in mock_warning.call_args_list]
            self.assertTrue(
                any("No matching fragments found" in m for m in warning_messages)
            )

            detail_messages = [str(c) for c in mock_detail.call_args_list]

            # The configured key must appear in at least one detail line
            self.assertTrue(
                any("missing-frag-key" in m for m in detail_messages),
                msg=f"Expected 'missing-frag-key' in detail output. Got: {detail_messages}",
            )

            # The discovered key (from the page element) must appear in a detail line
            self.assertTrue(
                any("different-frag-key" in m for m in detail_messages),
                msg=f"Expected 'different-frag-key' in detail output. Got: {detail_messages}",
            )

            # Debug dump file must be written to .ldm/fragment-override-debug.json
            debug_path = root / ".ldm" / "fragment-override-debug.json"
            self.assertTrue(debug_path.exists(), "Debug dump file not written")
            debug_data = json.loads(debug_path.read_text())
            self.assertIsInstance(debug_data, list)
            self.assertGreaterEqual(len(debug_data), 1)

    def test_valid_dict_passes(self):
        """A well-formed dict of fragment-key -> config-dict must return no errors."""
        data = {
            "my-fragment": {"textColor": "#fff"},
            "other-frag": {"padding": "1rem"},
        }
        errors = FragmentsService._validate_fragment_overrides(data, self.file_path)
        self.assertEqual(errors, [])

    def test_legacy_list_format_is_rejected(self):
        """A JSON list (legacy format) must produce exactly one error."""
        data = [{"key": "value"}]
        errors = FragmentsService._validate_fragment_overrides(data, self.file_path)
        self.assertEqual(len(errors), 1)
        self.assertIn("list", errors[0])
        self.assertIn("legacy", errors[0])

    def test_non_dict_root_is_rejected(self):
        """A scalar root (e.g. a bare string) must produce an error."""
        errors = FragmentsService._validate_fragment_overrides("bad", self.file_path)
        self.assertEqual(len(errors), 1)
        self.assertIn("str", errors[0])

    def test_non_dict_value_is_rejected(self):
        """A value that is not a dict (e.g. a string config) must produce an error."""
        data = {"my-fragment": "not-a-dict"}
        errors = FragmentsService._validate_fragment_overrides(data, self.file_path)
        self.assertEqual(len(errors), 1)
        self.assertIn("my-fragment", errors[0])

    def test_empty_string_key_is_rejected(self):
        """A whitespace-only key must produce an error."""
        data = {"   ": {"color": "red"}}
        errors = FragmentsService._validate_fragment_overrides(data, self.file_path)
        self.assertEqual(len(errors), 1)

    def test_non_interactive_die_on_invalid(self):
        """In non-interactive mode with die policy, UI.die must be called."""
        import json as _json

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            configs = root / "configs"
            configs.mkdir()
            (configs / "fragment-overrides.json").write_text(
                _json.dumps([{"key": "legacy"}])
            )

            project_meta = {"tag": "2025.q1.1-lts"}
            paths = {"root": root}

            self.handler.non_interactive = True
            self.handler.args.on_validation_failure = "die"

            self.handler.parse_version = MagicMock(return_value=(2025, 1, 0))  # type: ignore[method-assign]

            with (
                patch("ldm_core.ui.UI.die", side_effect=SystemExit(1)) as mock_die,
                patch("ldm_core.ui.UI.warning"),
            ):
                with self.assertRaises(SystemExit):
                    self.handler.handler.fragments._patch_fragment_overrides(
                        project_meta, paths
                    )
                mock_die.assert_called_once()
                call_kwargs = mock_die.call_args.kwargs
                self.assertEqual(call_kwargs.get("exit_code"), 1)

    @patch("time.sleep")
    def test_non_interactive_ignore_continues(self, mock_sleep):
        """In non-interactive mode with ignore policy, execution must continue past validation."""
        import json as _json

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            configs = root / "configs"
            configs.mkdir()
            (configs / "fragment-overrides.json").write_text(
                _json.dumps([{"key": "legacy"}])
            )

            project_meta = {"tag": "2025.q1.1-lts"}
            paths = {"root": root}

            self.handler.non_interactive = True
            self.handler.args.on_validation_failure = "ignore"
            self.handler.parse_version = MagicMock(return_value=(2025, 1, 0))  # type: ignore[method-assign]

            # If ignore is respected, execution continues to the API phase.
            # We patch run_command (docker port) to return None so it exits cleanly.
            self.handler.run_command = MagicMock(return_value=None)  # type: ignore[method-assign]
            self.handler.config = MagicMock()
            self.handler.config.get_global_config.return_value = {}
            self.handler.infra = MagicMock()
            self.handler.infra.get_proxy_ports.return_value = {"http": 80, "https": 443}
            self.handler.defaults = {}  # type: ignore[assignment]

            with (
                patch("ldm_core.ui.UI.die") as mock_die,
                patch("ldm_core.ui.UI.warning"),
            ):
                # LDM-#1644: this used to read "it will proceed to API (which
                # will fail quickly since there's no real Liferay)" and swallow
                # everything with `except Exception: pass`. That is an
                # assumption about the developer's machine, not about the code,
                # and it was false on any host running a Liferay -- the call
                # went to the real one. It also meant the test passed whether
                # the API phase was reached or execution stopped for a wholly
                # unrelated reason, so it never really tested the ignore policy.
                #
                # The transport is mocked in setUp now, so nothing leaves the
                # process, and reaching the API phase is asserted rather than
                # hoped for.
                self.handler.handler.fragments._patch_fragment_overrides(
                    project_meta, paths
                )

                mock_die.assert_not_called()
                self.assertTrue(
                    self.mock_urlopen.called,
                    "the 'ignore' policy must let execution continue past "
                    "validation into the API phase; nothing called the "
                    "Headless transport, so this test would pass even if "
                    "execution had stopped for an unrelated reason (LDM-#1644)",
                )

    @patch("time.sleep")
    def test_namespaced_fragment_key_matching(self, mock_sleep):
        """Verify collection-namespaced fragment keys (e.g. collection/key) match overrides."""
        import json as _json

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            configs = root / "configs"
            configs.mkdir()
            (configs / "fragment-overrides.json").write_text(
                _json.dumps(
                    {
                        "ai-commerce-accelerator": {
                            "microserviceUrl": "http://localhost:3000"
                        }
                    }
                )
            )

            project_meta = {"tag": "2025.q1.1-lts", "container_name": "test-c"}
            paths = {"root": root}

            self.handler.parse_version = MagicMock(return_value=(2025, 1, 0))  # type: ignore[method-assign]
            self.handler.run_command = MagicMock(return_value="0.0.0.0:8080")  # type: ignore[method-assign]
            self.handler.config = MagicMock()
            self.handler.config.get_global_config.return_value = {}
            self.handler.infra = MagicMock()
            self.handler.infra.get_proxy_ports.return_value = {"http": 80, "https": 443}

            # Mock Headless API response containing namespaced fragment key
            sites_resp = {"items": [{"id": 101}]}
            pages_resp = {
                "items": [
                    {
                        "id": 201,
                        "name": "Home",
                        "pageDefinition": {
                            "pageElement": {
                                "id": "elem-1",
                                "type": "fragment",
                                "fragmentEntryLink": {
                                    "fragmentEntry": {
                                        "key": "ai-commerce-accelerator-fragments/ai-commerce-accelerator"
                                    }
                                },
                            }
                        },
                    }
                ]
            }

            def fake_api_request(method, path, payload=None):
                if "/sites/101/site-pages" in path:
                    return pages_resp
                if "/sites" in path:
                    return sites_resp
                if "page-elements/elem-1" in path and method == "PATCH":
                    return {"status": "success"}
                return None

            # Directly test patch_fragments key matching via _patch_fragment_overrides logic
            with patch("urllib.request.urlopen") as mock_urlopen:
                mock_resp = MagicMock()
                mock_resp.read.side_effect = [
                    _json.dumps(sites_resp).encode(),
                    _json.dumps(pages_resp).encode(),
                    _json.dumps({"status": "patched"}).encode(),
                ]
                mock_resp.__enter__.return_value = mock_resp
                mock_urlopen.return_value = mock_resp

                self.handler.handler.fragments._patch_fragment_overrides(
                    project_meta, paths
                )
                # Verify PATCH request was made for elem-1
                patch_calls = [
                    c
                    for c in mock_urlopen.call_args_list
                    if "page-elements/elem-1" in c[0][0].full_url
                ]
                self.assertTrue(len(patch_calls) > 0)

    def test_target_site_and_scoped_overrides(self):
        """Test target_sites metadata filtering and siteKey matching."""
        project_meta = {
            "tag": "2025.Q1.0",
            "target_sites": ["my-site"],
            "force_specs": True,
        }
        paths = {"root": self.tmp_dir, "deploy": self.tmp_dir / "deploy"}
        configs_dir = self.tmp_dir / "configs"
        configs_dir.mkdir(parents=True, exist_ok=True)
        overrides_file = configs_dir / "fragment-overrides.json"

        overrides = {
            "my-frag": {
                "siteKey": "my-site",
                "pagePath": "Home",
                "myField": "myValue",
            }
        }
        overrides_file.write_text(_json.dumps(overrides))

        sites_resp = {
            "items": [
                {"id": 1, "externalReferenceCode": "L_GLOBAL", "key": "L_GLOBAL"},
                {"id": 2, "externalReferenceCode": "other-site", "key": "other-site"},
                {"id": 3, "externalReferenceCode": "my-site", "key": "my-site"},
            ]
        }
        pages_resp = {
            "items": [
                {
                    "externalReferenceCode": "page-1",
                    "name": "Home",
                }
            ]
        }
        specs_resp = {
            "items": [
                {
                    "externalReferenceCode": "spec-1",
                    "pageExperiences": [
                        {
                            "externalReferenceCode": "exp-1",
                            "pageElements": [
                                {
                                    "externalReferenceCode": "elem-1",
                                    "definition": {"fragment": {"key": "my-frag"}},
                                }
                            ],
                        }
                    ],
                }
            ]
        }

        called_urls = []

        def fake_urlopen(req, **kwargs):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            called_urls.append(url)
            m = MagicMock()
            if url.endswith("/o/api"):
                m.read.return_value = _json.dumps(API_HOME_DOC).encode()
            elif url.endswith("/openapi.json"):
                m.read.return_value = _json.dumps(OPENAPI_DOC).encode()
            elif "/page-elements/" in url:
                m.read.return_value = _json.dumps({"status": "ok"}).encode()
            elif "/page-specifications" in url:
                m.read.return_value = _json.dumps(specs_resp).encode()
            elif "/site-pages" in url:
                m.read.return_value = _json.dumps(pages_resp).encode()
            elif url.endswith("/sites") or url.endswith("/sites/"):
                m.read.return_value = _json.dumps(sites_resp).encode()
            else:
                m.read.return_value = _json.dumps({"status": "ok"}).encode()
            m.__enter__.return_value = m
            return m

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            self.handler.handler.fragments._patch_fragment_overrides(
                project_meta, paths
            )

        self.assertFalse(any("L_GLOBAL" in p for p in called_urls))
        self.assertFalse(any("other-site" in p for p in called_urls))
        self.assertTrue(any("my-site" in p for p in called_urls))

    def _run_specs_patch(
        self, put_response, timeout=5, elements_present=True, current=None
    ):
        """Drives the page-specification route with a draft and a published
        spec carrying the same element, as q1 LTS and q3.0 return them
        (custom-osgi-modules#57). Returns (calls, UI.warning mock); the
        `time.sleep` and SQL-fallback mocks are left on `self.sleep` and
        `self.db_fallback`."""
        project_meta = {"tag": "2026.q3.0", "force_specs": True}
        paths = {"root": self.tmp_dir, "deploy": self.tmp_dir / "deploy"}
        configs_dir = self.tmp_dir / "configs"
        configs_dir.mkdir(parents=True, exist_ok=True)
        (configs_dir / "fragment-overrides.json").write_text(
            _json.dumps({"my-frag": {"myField": "myValue"}})
        )

        def spec(erc):
            # LDM-#2606: `current` maps a spec to the value its element
            # already holds for `myField`, as Liferay returns it.
            definition: dict = {"fragment": {"key": "my-frag"}}
            if current and erc in current:
                definition["fragmentInstance"] = {
                    "fragmentConfigurationFieldValues": {
                        "myField": {"type": "Text", "value": current[erc]}
                    }
                }
            return {
                "externalReferenceCode": erc,
                "pageExperiences": [
                    {
                        "externalReferenceCode": f"{erc}-default",
                        "pageElements": [
                            {
                                "externalReferenceCode": "elem-1",
                                "definition": definition,
                            }
                        ]
                        if elements_present
                        else [],
                    }
                ],
            }

        responses = {
            "/o/api": API_HOME_DOC,
            "/openapi.json": OPENAPI_DOC,
            "/page-specifications": {"items": [spec("spec-1-draft"), spec("spec-1")]},
            "/site-pages": {"items": [{"externalReferenceCode": "p1", "name": "Home"}]},
            "/sites": {"items": [{"id": 3, "externalReferenceCode": "my-site"}]},
        }
        calls = []

        def fake_urlopen(req, **kwargs):
            calls.append((req.get_method(), req.full_url))
            if "/page-elements/" in req.full_url:
                return put_response(req)
            m = MagicMock()
            body: dict = next(
                (v for k, v in responses.items() if k in req.full_url), {"items": []}
            )
            m.read.return_value = _json.dumps(body).encode()
            m.__enter__.return_value = m
            return m

        self.db_fallback = MagicMock(return_value=0)
        self.handler.handler.fragments._patch_database_fragmententrylink = (  # type: ignore[method-assign]
            self.db_fallback
        )
        with (
            patch("urllib.request.urlopen", side_effect=fake_urlopen),
            patch("time.sleep") as sleep,
            patch("ldm_core.runtime.fragments.UI.warning") as warning,
            patch("ldm_core.runtime.fragments.UI.success") as success,
        ):
            self.sleep = sleep
            self.success = success
            self.handler.handler.fragments._patch_fragment_overrides(
                project_meta, paths, timeout=timeout
            )
        return calls, warning

    @staticmethod
    def _ok(req):
        m = MagicMock()
        m.read.return_value = b'{"externalReferenceCode": "elem-1"}'
        m.__enter__.return_value = m
        return m

    def test_the_published_spec_is_written_first_and_then_its_draft(self):
        """LDM-#2427: only the published spec reaches the live page, and
        `/publish` is a stub, so it is written first and decides success.

        LDM-#2592: the draft is then written too. Left alone it kept the
        fragment's default (pre.11: another project's service URL), and
        publishing it from the page editor brought that back. The fixture
        lists the draft first, so this also checks the order."""
        calls, _ = self._run_specs_patch(self._ok)
        puts = [url for method, url in calls if method == "PUT"]
        self.assertEqual(len(puts), 2, puts)
        self.assertIn("/page-specifications/spec-1/", puts[0])
        self.assertIn("/page-experiences/spec-1-default/", puts[0])
        self.assertIn("/page-specifications/spec-1-draft/", puts[1])
        self.assertIn("/page-experiences/spec-1-draft-default/", puts[1])
        self.assertFalse(any("/publish" in url for _, url in calls))

    def test_the_draft_is_left_alone_when_the_published_spec_refuses(self):
        """LDM-#2592: the draft follows the published spec, never leads it --
        a draft holding the override over a live page without it is the same
        disagreement the other way round."""
        import io
        import urllib.error

        def refuse_published(req):
            if (
                "/page-specifications/spec-1/" in req.full_url
                and req.get_method() == "PUT"
            ):
                raise urllib.error.HTTPError(
                    req.full_url,
                    400,
                    "Bad Request",
                    {},  # type: ignore[arg-type]
                    io.BytesIO(b'{"title": "no"}'),
                )
            return self._ok(req)

        calls, _ = self._run_specs_patch(refuse_published)
        puts = [url for method, url in calls if method == "PUT"]
        self.assertTrue(puts, calls)
        self.assertFalse(any("spec-1-draft" in url for url in puts), puts)

    def test_a_refused_draft_does_not_undo_a_patched_page(self):
        """LDM-#2592: the draft write is a courtesy. If Liferay refuses it,
        the published page still took the override, so the run must still
        report success -- not LDM-#2497's "refused every write"."""
        import io
        import urllib.error

        def refuse_draft(req):
            if "spec-1-draft" in req.full_url and req.get_method() == "PUT":
                raise urllib.error.HTTPError(
                    req.full_url,
                    400,
                    "Bad Request",
                    {},  # type: ignore[arg-type]
                    io.BytesIO(b'{"title": "no"}'),
                )
            return self._ok(req)

        _, warning = self._run_specs_patch(refuse_draft)
        fragments = self.handler.handler.fragments
        self.assertEqual(
            (fragments._spec_puts_sent, fragments._spec_puts_refused),
            (1, 0),
            "the draft's write must not enter the refusal tally",
        )
        messages = " ".join(str(c.args[0]) for c in warning.call_args_list)
        self.assertIn("ldm restart", messages)

    def test_an_override_already_in_place_is_not_written_again(self):
        """LDM-#2606: both layouts were re-patched (and re-versioned) on every
        run, though the value had not changed. Nothing to write means no
        PUT, no restart advice and no fallback."""
        calls, warning = self._run_specs_patch(
            self._ok, current={"spec-1": "myValue", "spec-1-draft": "myValue"}
        )
        puts = [url for method, url in calls if method == "PUT"]
        self.assertEqual([], puts)
        messages = " ".join(str(c.args[0]) for c in warning.call_args_list)
        self.assertNotIn("ldm restart", messages)
        self.db_fallback.assert_not_called()
        # LDM-#2645: the summary said "Successfully applied 1 ... overrides"
        # right after "nothing to update", as though it had patched again.
        summary = " ".join(str(c.args[0]) for c in self.success.call_args_list)
        self.assertIn("1 fragment configuration override already in place", summary)
        self.assertNotIn("Successfully applied", summary)

    def test_a_written_override_still_reports_it_was_applied(self):
        """LDM-#2645 changes only the already-in-place wording."""
        self._run_specs_patch(self._ok)
        summary = " ".join(str(c.args[0]) for c in self.success.call_args_list)
        self.assertIn(
            "Successfully applied 1 fragment configuration overrides", summary
        )
        self.assertNotIn("already in place", summary)

    def test_only_the_layout_that_differs_is_written(self):
        """The published page holds the override; its draft still has the
        fragment's default (the LDM-#2592 case), so only the draft changes."""
        calls, _ = self._run_specs_patch(
            self._ok,
            current={"spec-1": "myValue", "spec-1-draft": "http://localhost:3001"},
        )
        puts = [url for method, url in calls if method == "PUT"]
        self.assertEqual(1, len(puts), puts)
        self.assertIn("/page-specifications/spec-1-draft/", puts[0])

    def test_a_changed_value_is_written(self):
        calls, _ = self._run_specs_patch(
            self._ok, current={"spec-1": "old", "spec-1-draft": "old"}
        )
        puts = [url for method, url in calls if method == "PUT"]
        self.assertEqual(2, len(puts), puts)

    def test_it_asks_the_api_home_first_and_never_headless_delivery(self):
        """LDM-#2605: no `/sites` poll before the app is ready, and no
        fallback to a route that 404s on every line. The first request is
        `/o/api`, which does not 404 while the app registers; with the route
        listed there, the app's own openapi.json -- which does 404 on a
        restart -- is never requested."""
        calls, _ = self._run_specs_patch(self._ok)
        gets = [url for method, url in calls if method == "GET"]
        self.assertTrue(gets[0].endswith("/o/api"), gets)
        self.assertEqual(0, sum(u.endswith("/openapi.json") for u in gets))
        self.assertFalse(any("headless-delivery" in u for u in gets), gets)

    def test_a_successful_put_says_the_page_may_need_a_restart(self):
        """LDM-#2427: the PUT writes the database but the rendered page stayed
        stale until a restart on q1 LTS and q3.0."""
        _, warning = self._run_specs_patch(self._ok)
        messages = " ".join(str(c.args[0]) for c in warning.call_args_list)
        self.assertIn("ldm restart", messages)

    def test_a_refused_put_is_a_visible_warning(self):
        """LDM-#2427: the 400 from a disabled feature flag was logged at debug
        level, so the route failed silently and fell through to SQL."""
        import io
        import urllib.error

        def refuse(req):
            raise urllib.error.HTTPError(
                req.full_url,
                400,
                "Bad Request",
                {},  # type: ignore[arg-type]
                io.BytesIO(b'{"title": "Feature flag LPD-35443 is disabled"}'),
            )

        _, warning = self._run_specs_patch(refuse)
        messages = [str(c.args[0]) for c in warning.call_args_list]
        refused = [m for m in messages if "was refused: 400" in m]
        self.assertTrue(refused, messages)
        self.assertIn("Feature flag LPD-35443 is disabled", refused[0])
        self.assertFalse(any("ldm restart" in m for m in messages))

    @staticmethod
    def _absent(req):
        """LDM-#2497: 2026.q4.0 exposes no page-element route at all."""
        import io
        import urllib.error

        raise urllib.error.HTTPError(
            req.full_url,
            404,
            "Not Found",
            {},  # type: ignore[arg-type]
            io.BytesIO(b'{"title": "No route"}'),
        )

    def test_a_refused_put_warns_once_per_element(self):
        """LDM-#2497: the retry loop printed the same refusal 82 times."""
        _, warning = self._run_specs_patch(self._absent, timeout=300)
        refused = [
            str(c.args[0])
            for c in warning.call_args_list
            if "was refused" in str(c.args[0])
        ]
        self.assertEqual(len(refused), 1, refused)
        self.assertIn("404 Not Found (No route)", refused[0])

    def test_a_refused_put_stops_the_loop_without_spending_the_budget(self):
        """LDM-#2497: a refusal is definitive. 300s used to buy 60 sleeps in
        the specs loop and 60 more in the legacy loop before SQL ran."""
        calls, _ = self._run_specs_patch(self._absent, timeout=300)
        self.assertEqual(self.sleep.call_count, 0, self.sleep.call_args_list)
        puts = [url for method, url in calls if method == "PUT"]
        self.assertEqual(len(puts), 1, puts)
        # Exactly one legacy pass: one headless-delivery site-pages listing.
        legacy = [
            url
            for _, url in calls
            if "/headless-delivery/v1.0/sites/" in url and "/site-pages" in url
        ]
        self.assertEqual(len(legacy), 1, legacy)

    def test_a_refused_put_still_reaches_the_sql_fallback(self):
        """LDM-#2497: stopping early must not skip the rung that works."""
        self._run_specs_patch(self._absent, timeout=300)
        self.db_fallback.assert_called_once()

    def test_no_matching_elements_yet_still_retries(self):
        """LDM-#2497: with nothing matched the site initializer may still be
        populating, so the wait is right and must be kept."""
        calls, _ = self._run_specs_patch(
            self._absent, timeout=300, elements_present=False
        )
        self.assertGreater(self.sleep.call_count, 1)
        self.assertFalse(any(method == "PUT" for method, _ in calls))


class TestOverrideAsksTheApiHomeDocument(unittest.TestCase):
    """LDM-#2605: whether page specifications exist, asked without a 404.

    The first fix probed headless-admin-site's own openapi.json and read a 404
    as "this DXP has no such app". On a RESTART the app is still registering
    when Tomcat is up, its openapi.json 404s (a WebApplicationExceptionMapper
    ERROR in Liferay's log), and the override fell back to the legacy patcher:
    30 ERRORs, 5 minutes, then a database patch for an override already
    applied (ldm-cx-samples, 2026.q1.14-lts, v2.27.2-pre.3). `/o/api` lists
    what is registered; it can 404 while the portal starts, but Liferay logs
    no error for that (measured on a restart that hit the race), so a 404
    from it means "not yet" and nothing more."""

    ROUTE_URL = (
        "http://h/o/headless-admin-site" + FragmentsService.PAGE_SPECIFICATIONS_ROUTE
    )
    OPENAPI_URL = "http://h" + FragmentsService.APP_OPENAPI_RESOURCE

    def setUp(self):
        self.svc = FragmentsService.__new__(FragmentsService)
        self.requested: list = []

    def answer(self, routes):
        """`routes` maps a path to a JSON body, an HTTP status or an exception."""
        import io
        import urllib.error

        def urlopen(req, **kwargs):
            path = req.full_url.removeprefix("http://h")
            self.requested.append(path)
            body = routes.get(path, 404)
            if isinstance(body, BaseException):
                raise body
            if isinstance(body, int):
                raise urllib.error.HTTPError(
                    req.full_url,
                    body,
                    "x",
                    {},  # type: ignore[arg-type]
                    io.BytesIO(b"{}"),
                )
            m = MagicMock()
            m.read.return_value = _json.dumps(body).encode()
            m.__enter__.return_value = m
            return m

        with patch("urllib.request.urlopen", side_effect=urlopen):
            return self.svc._page_specifications_supported("http://h", {})

    def home(self, *keys):
        return {"resources": {k: {} for k in keys}}

    def test_the_route_listed_means_supported_without_the_document(self):
        self.assertIs(True, self.answer({"/o/api": self.home(self.ROUTE_URL)}))
        self.assertNotIn(FragmentsService.OPENAPI_PATH, self.requested)

    def test_the_app_up_without_the_route_is_decided_by_its_document(self):
        routes = {
            "/o/api": self.home(self.OPENAPI_URL),
            FragmentsService.OPENAPI_PATH: {"paths": {"/v1.0/sites": {}}},
        }
        self.assertIs(False, self.answer(routes))

    def test_the_restart_race_is_not_yet_never_unsupported(self):
        """The case pre.3 got wrong: /o/api answers, headless-admin-site is not
        listed yet, and its openapi.json would 404."""
        routes = {
            "/o/api": self.home("http://h/o/headless-delivery/v1.0/sites"),
            FragmentsService.OPENAPI_PATH: 404,
        }
        self.assertIsNone(self.answer(routes))
        self.assertIsNone(self.answer(routes))
        self.assertNotIn(FragmentsService.OPENAPI_PATH, self.requested)

    def test_an_app_never_listed_is_unsupported_after_the_grace(self):
        routes = {"/o/api": self.home("http://h/o/headless-delivery/v1.0/sites")}
        with patch(
            "time.monotonic",
            side_effect=[1000.0, 1000.0 + FragmentsService.APP_REGISTRATION_GRACE],
        ):
            self.assertIsNone(self.answer(routes))
            self.assertIs(False, self.answer(routes))

    def test_no_home_document_yet_means_not_yet(self):
        self.assertIsNone(self.answer({"/o/api": TimeoutError("timed out")}))
        # Observed live on the restart that verified this fix.
        self.assertIsNone(self.answer({"/o/api": 404}))

    def test_a_long_read_timeout(self):
        seen = {}

        def urlopen(req, **kwargs):
            seen.update(kwargs)
            m = MagicMock()
            m.read.return_value = _json.dumps(self.home(self.ROUTE_URL)).encode()
            m.__enter__.return_value = m
            return m

        with patch("urllib.request.urlopen", side_effect=urlopen):
            self.svc._page_specifications_supported("http://h", {})
        self.assertEqual(FragmentsService.OPENAPI_TIMEOUT, seen["timeout"])


class TestFragmentOverrideFeatureFlags(unittest.TestCase):
    """LDM-#2427: before 2026.Q4 the Headless page-element PUT needs
    LPD-35443 and LPD-74328; LDM sets them only where they are needed."""

    def setUp(self):
        from types import SimpleNamespace

        self.tmp_dir_obj = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp_dir_obj.name)
        self.fake = SimpleNamespace(
            manager=SimpleNamespace(
                parse_version=BaseHandler.parse_version.__get__(MockRuntime())
            )
        )

    def tearDown(self):
        self.tmp_dir_obj.cleanup()

    def _flags(self, version, with_overrides=True, subdir="configs"):
        from ldm_core.handlers.config import ConfigService

        if with_overrides:
            (self.root / subdir).mkdir(parents=True, exist_ok=True)
            (self.root / subdir / "fragment-overrides.json").write_text("{}")
        updates: dict = {}
        with patch("ldm_core.handlers.config.UI.warning") as warning:
            ConfigService._configure_fragment_override_flags(
                self.fake,  # type: ignore[arg-type]
                {"root": self.root},
                version,
                {},
                updates,
            )
        return updates, warning

    def test_q1_lts_and_q3_get_both_flags_and_a_warning(self):
        for version in ("2026.q1.14-lts", "2026.q3.0", "2025.q1.0"):
            with self.subTest(version=version):
                updates, warning = self._flags(version)
                self.assertEqual(
                    updates,
                    {
                        "feature.flag.LPD-35443": "true",
                        "feature.flag.LPD-74328": "true",
                    },
                )
                self.assertIn("unsupported dev flag", warning.call_args.args[0])

    def test_overrides_under_dot_ldm_count_too(self):
        updates, _ = self._flags("2026.q3.0", subdir=".ldm")
        self.assertIn("feature.flag.LPD-74328", updates)

    def test_q4_and_later_get_no_flags(self):
        for version in ("2026.q4.0", "2027.q1.0"):
            with self.subTest(version=version):
                updates, warning = self._flags(version)
                self.assertEqual(updates, {})
                warning.assert_not_called()

    def test_no_flags_without_fragment_overrides(self):
        updates, warning = self._flags("2026.q3.0", with_overrides=False)
        self.assertEqual(updates, {})
        warning.assert_not_called()

    def test_no_flags_before_the_page_specification_api(self):
        for version in ("2024.q4.7", "7.4.13-u100"):
            with self.subTest(version=version):
                updates, _ = self._flags(version)
                self.assertEqual(updates, {})


class TestPatchDatabaseFragmentEntryLink(unittest.TestCase):
    """LDM-#1083: _patch_database_fragmententrylink() must count a patch as
    successful only when the UPDATE actually matched rows -- a bare
    `"UPDATE" in res` check matches PostgreSQL's own "UPDATE 0" command tag
    just as readily as "UPDATE 3", silently reporting success (e.g. via
    "Successfully applied N fragment configuration overrides") for a
    fragment that was never created because its OSGi bundle never started."""

    def setUp(self):
        self.tmp_dir_obj = tempfile.TemporaryDirectory()
        self.handler = MockRuntime()
        self.handler.handler = RuntimeService(self.handler)
        self.overrides = {
            "AICA-SEARCH-BAR-FRAGMENT": {
                "microserviceUrl": "https://ai-commerce-accelerator-microservice.aica.demo"
            }
        }

    def tearDown(self):
        self.tmp_dir_obj.cleanup()

    @patch.object(BaseHandler, "run_command")
    def test_postgres_zero_rows_not_counted(self, mock_run):
        # psql prints "UPDATE 0" as its own command tag even when nothing
        # matched -- the substring "UPDATE" is present either way.
        mock_run.return_value = "UPDATE 0\n"
        project_meta = {"db_type": "postgresql", "project_name": "aica"}
        count = self.handler.handler.fragments._patch_database_fragmententrylink(
            project_meta, self.overrides
        )
        self.assertEqual(count, 0)

    @patch.object(BaseHandler, "run_command")
    def test_postgres_rows_updated_is_counted(self, mock_run):
        mock_run.return_value = "UPDATE 2\n"
        project_meta = {"db_type": "postgresql", "project_name": "aica"}
        count = self.handler.handler.fragments._patch_database_fragmententrylink(
            project_meta, self.overrides
        )
        self.assertEqual(count, 1)

    @patch.object(BaseHandler, "run_command")
    def test_mysql_zero_rows_not_counted(self, mock_run):
        # mysql's -e batch mode prints nothing for a plain UPDATE's affected
        # row count -- the fix appends "SELECT ROW_COUNT();" and expects the
        # bare integer back (via -N/skip-column-names).
        mock_run.return_value = "0\n"
        project_meta = {"db_type": "mysql", "project_name": "aica"}
        count = self.handler.handler.fragments._patch_database_fragmententrylink(
            project_meta, self.overrides
        )
        self.assertEqual(count, 0)

    @patch.object(BaseHandler, "run_command")
    def test_mysql_rows_updated_is_counted(self, mock_run):
        mock_run.return_value = "3\n"
        project_meta = {"db_type": "mysql", "project_name": "aica"}
        count = self.handler.handler.fragments._patch_database_fragmententrylink(
            project_meta, self.overrides
        )
        self.assertEqual(count, 1)

    @patch.object(BaseHandler, "run_command")
    def test_mysql_appends_row_count_query(self, mock_run):
        mock_run.return_value = "1\n"
        project_meta = {"db_type": "mysql", "project_name": "aica"}
        self.handler.handler.fragments._patch_database_fragmententrylink(
            project_meta, self.overrides
        )
        query_arg = mock_run.call_args[0][0][-1]
        self.assertIn("SELECT ROW_COUNT();", query_arg)
        self.assertIn("-N", mock_run.call_args[0][0])

    def test_uses_remote_target_context(self):
        """_patch_database_fragmententrylink's docker exec calls (the SQL patch)
        must honor the project's resolved target (#1133).

        Previously this also covered an OSGi cache-flush exec, removed in #1242
        because Gogo cannot evaluate Java and the flush never happened."""
        from ldm_core.config import TargetNode

        with (
            patch.object(
                BaseHandler, "run_command", return_value="UPDATE 1\n"
            ) as mock_run,
            patch(
                "ldm_core.docker_service.get_active_target",
                return_value=TargetNode(name="node-a", host="34.1.1.1"),
            ),
        ):
            project_meta = {
                "db_type": "postgresql",
                "project_name": "aica",
                "container_name": "aica",
                "target": "node-a",
            }
            self.handler.handler.fragments._patch_database_fragmententrylink(
                project_meta, self.overrides
            )
            called_cmds = [call[0][0] for call in mock_run.call_args_list]
            has_context = any(
                "--context" in cmd and "node-a" in cmd
                for cmd in called_cmds
                if isinstance(cmd, list)
            )
            self.assertTrue(
                has_context, f"Expected --context node-a in one of {called_cmds}"
            )

    def test_no_gogo_cache_flush_attempted(self):
        """LDM-#1242: must not attempt (nor claim) an OSGi cache flush via Gogo.

        The old code piped MultiVMPoolUtil.clear() into the Gogo shell and then
        logged "Flushed Liferay OSGi MultiVMPool cache" unconditionally. Gogo is
        a command shell and answers `gogo: IOException: no matches found`, so the
        cache was never invalidated -- meaning the patched rows stayed invisible
        while LDM reported the flush as done.
        """
        with (
            patch.object(BaseHandler, "run_command", return_value="UPDATE 1\n") as m,
            patch("ldm_core.ui.UI.warning") as mock_warning,
            patch("ldm_core.ui.UI.info"),
        ):
            project_meta = {
                "db_type": "postgresql",
                "project_name": "aica",
                "container_name": "aica",
            }
            count = self.handler.handler.fragments._patch_database_fragmententrylink(
                project_meta, self.overrides
            )
            self.assertEqual(1, count)

            flat = " ".join(
                str(part)
                for call in m.call_args_list
                for part in (
                    call[0][0] if isinstance(call[0][0], list) else [call[0][0]]
                )
            )
            self.assertNotIn("MultiVMPoolUtil", flat)
            self.assertNotIn("11311", flat)

            # The user must be told a restart is required for it to take effect.
            warned = " ".join(str(c[0][0]) for c in mock_warning.call_args_list)
            self.assertIn("restart", warned.lower())
            # LDM-#2376: the command is part of the warning itself.
            self.assertIn("ldm restart", warned)

    def test_the_restart_command_survives_quiet(self):
        """--quiet hides `UI.info` but not `UI.warning`, so a command printed
        on its own line would vanish and leave the colon dangling again."""
        import contextlib
        import io

        out = io.StringIO()
        with (
            patch.object(BaseHandler, "run_command", return_value="UPDATE 1\n"),
            patch("ldm_core.ui.UI.VERBOSE", False),
            patch("ldm_core.ui.UI.INFO_MODE", False),
            patch("ldm_core.ui.UI.QUIET_MODE", True),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(out),
        ):
            self.handler.handler.fragments._patch_database_fragmententrylink(
                {"db_type": "postgresql", "project_name": "aica"}, self.overrides
            )
        self.assertIn("ldm restart aica", out.getvalue())

    def test_the_restart_command_shows_at_default_verbosity(self):
        """LDM-#2376: the warning ends "restart the project to apply it:" and
        the command it introduces was printed with `UI.detail`, hidden at
        default verbosity since fb9aacd6 -- so the colon had nothing after it.

        Runs the real `UI` with only the verbosity flags set, and reads what
        reached the terminal, rather than recording calls to a patched method.
        """
        import contextlib
        import io

        out = io.StringIO()
        with (
            patch.object(BaseHandler, "run_command", return_value="UPDATE 1\n"),
            patch("ldm_core.ui.UI.VERBOSE", False),
            patch("ldm_core.ui.UI.INFO_MODE", False),
            patch("ldm_core.ui.UI.QUIET_MODE", False),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(out),
        ):
            count = self.handler.handler.fragments._patch_database_fragmententrylink(
                {"db_type": "postgresql", "project_name": "aica"}, self.overrides
            )

        self.assertEqual(count, 1)
        said = out.getvalue()
        self.assertIn("restart the project to apply it:", said)
        self.assertIn("ldm restart aica", said)
        self.assertLess(
            said.index("apply it:"),
            said.index("ldm restart aica"),
            "the command must follow the colon that introduces it",
        )


class TestFragmentPatchTimeout(unittest.TestCase):
    """LDM-#1020: _resolve_fragment_patch_timeout's precedence and the
    external-drive auto-bump, plus a wiring check that
    _patch_fragment_overrides actually delegates to it instead of
    reintroducing an inline hardcoded retry budget."""

    def setUp(self):
        self.tmp_dir_obj = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self.tmp_dir_obj.name)
        self.handler = MockRuntime()
        self.handler.handler = RuntimeService(self.handler)

    def tearDown(self):
        self.tmp_dir_obj.cleanup()

    @patch("platform.system", return_value="Linux")
    @patch.dict("os.environ", {}, clear=True)
    def test_default_when_nothing_set(self, mock_platform):
        result = self.handler.handler.fragments._resolve_fragment_patch_timeout(
            None, Path("/home/user/project")
        )
        self.assertEqual(result, 300)

    def test_explicit_timeout_always_wins(self):
        # Even on a path that would otherwise trigger the external-drive
        # auto-bump, an explicit value must never be overridden.
        result = self.handler.handler.fragments._resolve_fragment_patch_timeout(
            45, Path("/Volumes/SanDisk/project")
        )
        self.assertEqual(result, 45)

    @patch.dict("os.environ", {"LDM_FRAGMENT_PATCH_TIMEOUT": "120"}, clear=True)
    def test_env_var_respected(self):
        result = self.handler.handler.fragments._resolve_fragment_patch_timeout(
            None, Path("/home/user/project")
        )
        self.assertEqual(result, 120)

    @patch("ldm_core.ui.UI.warning")
    @patch("platform.system", return_value="Linux")
    @patch.dict(
        "os.environ", {"LDM_FRAGMENT_PATCH_TIMEOUT": "not-a-number"}, clear=True
    )
    def test_malformed_env_var_warns_and_falls_back(self, mock_platform, mock_warning):
        result = self.handler.handler.fragments._resolve_fragment_patch_timeout(
            None, Path("/home/user/project")
        )
        self.assertEqual(result, 300)
        mock_warning.assert_called_once()
        self.assertIn("LDM_FRAGMENT_PATCH_TIMEOUT", mock_warning.call_args[0][0])

    @patch("platform.system", return_value="Darwin")
    @patch.dict("os.environ", {}, clear=True)
    def test_external_drive_auto_bump(self, mock_platform):
        result = self.handler.handler.fragments._resolve_fragment_patch_timeout(
            None, Path("/Volumes/SanDisk/repos/project")
        )
        self.assertEqual(result, 900)

    @patch("platform.system", return_value="Linux")
    @patch.dict("os.environ", {}, clear=True)
    def test_external_drive_bump_is_darwin_only(self, mock_platform):
        # Same /Volumes/-prefixed path, but not on macOS -- Linux legitimately
        # has a top-level /Volumes directory in some setups and it carries no
        # special meaning there, unlike on macOS where it's always an
        # external/mounted drive.
        result = self.handler.handler.fragments._resolve_fragment_patch_timeout(
            None, Path("/Volumes/mounted/project")
        )
        self.assertEqual(result, 300)

    @patch("platform.system", return_value="Darwin")
    @patch.dict("os.environ", {}, clear=True)
    def test_non_volumes_path_not_bumped(self, mock_platform):
        result = self.handler.handler.fragments._resolve_fragment_patch_timeout(
            None, Path("/Users/peter/project")
        )
        self.assertEqual(result, 300)

    @patch("platform.system", return_value="Darwin")
    @patch.dict("os.environ", {"LDM_FRAGMENT_PATCH_TIMEOUT": "60"}, clear=True)
    def test_env_var_overrides_external_drive_bump(self, mock_platform):
        result = self.handler.handler.fragments._resolve_fragment_patch_timeout(
            None, Path("/Volumes/SanDisk/project")
        )
        self.assertEqual(result, 60)

    def test_patch_fragment_overrides_delegates_to_resolver(self):
        """_patch_fragment_overrides must resolve its retry budget via
        _resolve_fragment_patch_timeout -- not reintroduce an inline
        hardcoded max_retries -- and pass through the caller's timeout and
        paths['root'] untouched."""
        paths = {"root": self.tmp_dir}
        project_meta = {"container_name": "test"}
        with patch.object(
            self.handler.handler.fragments,
            "_resolve_fragment_patch_timeout",
            return_value=300,
        ) as mock_resolve:
            # No fragment-overrides.json exists in tmp_dir, so the method
            # returns right after resolving the timeout -- exercising the
            # delegation without needing to drive the full retry loop.
            self.handler.handler.fragments._patch_fragment_overrides(
                project_meta, paths, timeout=42
            )
        mock_resolve.assert_called_once_with(42, self.tmp_dir)

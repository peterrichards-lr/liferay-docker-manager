import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from ldm_core.handlers.composer import ComposerService
from ldm_core.tests.tmproot import TEST_TMP_ROOT


class MockComposerManager:
    def __init__(self):
        from argparse import Namespace

        self.args = Namespace(
            database_mode=None,
            search_mode=None,
            ssl=None,
            lean=False,
            tunnel_managed_cors=False,
        )
        self.verbose = False
        self.non_interactive = True
        self.workspace = MagicMock()
        self.config = MagicMock()
        self.config.get_global_config.return_value = {}
        self.share = MagicMock()
        self.share.resolve_share_config.return_value = (None, None)
        # LDM-#1077: mirror ShareService's real defaults so composer tests
        # that don't care about custom-domain/self-hosted-override behavior
        # don't have to configure these individually -- tests exercising
        # that behavior can still override any of these per-test.
        self.share.get_known_tunnel_base_domains.return_value = [
            "lfr-demo.online",
            "lfr-demo.se",
        ]
        self.share.get_default_tunnel_domain.return_value = "lfr-demo.online"
        # LDM-#2505 / #2503: unpinned, no vanity domain -- the ordinary share.
        # The real decisions are driven against a real ShareService in
        # test_share_tunnel_audit.py.
        self.share.sidecar_gateway_pin.return_value = None
        self.share.project_custom_domain.return_value = None
        self.share.resolve_tunnel_gateway_url.side_effect = lambda share_domain: (
            "https://tunnel."
            + (
                share_domain
                if share_domain in ("lfr-demo.online", "lfr-demo.se")
                else "lfr-demo.online"
            )
        )
        self.defaults = MagicMock()
        self.get_resolved_ip = MagicMock(return_value="127.0.0.1")
        self.run_command = MagicMock(return_value="")
        self.parse_version = MagicMock(return_value=(2024, 1, 0))


class TestComposerService(unittest.TestCase):
    def setUp(self):
        self.manager = MockComposerManager()
        self.composer = ComposerService(self.manager)
        # Ensure GITHUB_ACTIONS is not "true" during testing so that adaptive tier tests pass
        self.environ_patcher = patch.dict("os.environ", {"GITHUB_ACTIONS": "false"})
        self.environ_patcher.start()
        # Isolate every write_docker_compose() call in this class from
        # whatever persisted default target a *real* ~/.ldmrc on the
        # machine running the tests happens to have -- write_docker_compose
        # now always resolves via resolve_target_context()/get_active_target()
        # when no target_context is passed in, and most of these tests
        # don't care about target resolution at all. Without this, an
        # unmocked call could resolve to a real remote host and attempt a
        # real SSH round trip (via get_remote_project_root) purely to build
        # a compose file in a unit test. Tests that DO care about target
        # resolution (e.g. test_write_docker_compose_uses_persisted_default_target)
        # override this with their own nested patch.
        from ldm_core.config import TargetNode

        self.target_patcher = patch(
            "ldm_core.config.get_active_target",
            return_value=TargetNode(name="local", host="localhost", is_default=True),
        )
        self.target_patcher.start()

    def tearDown(self):
        self.environ_patcher.stop()
        self.target_patcher.stop()

    def test_a_microservice_image_is_lowercase_for_an_uppercase_project(self):
        """LDM-#2653: Docker refuses an image reference with uppercase in it.

        `ldm run LdaUpper` with a microservice wrote
        `image: LdaUpper-acmeclaimsactions:latest`, and `docker compose up`
        failed with "repository name must be lowercase", so Liferay never
        started. The service id keeps the project's case.
        """
        paths = {"root": Path("/tmp"), "cx": Path("/tmp/cx"), "ce_dir": Path("/tmp/ce")}
        self.manager.workspace.scan_client_extensions.return_value = [
            {
                "id": "acmeClaimsActions",
                "deploy": True,
                "is_service": True,
                "path": "/tmp/acme",
            }
        ]

        services = self.composer._build_extensions_services(
            paths, {}, "localhost", "LdaUpper", False
        )

        self.assertIn("LdaUpper-acmeClaimsActions", services)
        image = services["LdaUpper-acmeClaimsActions"]["image"]
        self.assertEqual("ldaupper-acmeclaimsactions:latest", image)
        self.assertEqual(image, image.lower())

    def test_build_extensions_services_basic(self):
        paths = {"root": Path("/tmp"), "cx": Path("/tmp/cx"), "ce_dir": Path("/tmp/ce")}
        meta: dict[str, str] = {}
        # Mock workspace scan
        self.manager.workspace.scan_client_extensions.return_value = [
            {"id": "ms1", "deploy": True, "is_service": True, "path": "/tmp/ms1"}
        ]

        services = self.composer._build_extensions_services(
            paths, meta, "localhost", "proj", False
        )
        self.assertIn("proj-ms1", services)
        self.assertEqual(services["proj-ms1"]["image"], "proj-ms1:latest")
        self.assertIn("com.liferay.ldm.project=proj", services["proj-ms1"]["labels"])
        # This assertion has now been wrong FOUR times: /workspace/routes (the
        # original regression, defended for ~25 releases), then
        # /opt/liferay/routes (LDM-#1918, right for the LIFERAY container but
        # it shadows a node-runner extension's own application code), then the
        # two leaf mounts at the paths the extension's image declares
        # (LDM-#1911), and now the anchored mount (LDM-#1944).
        #
        # Each correction was made by assuming the two containers share a
        # filesystem convention. They do not. The fourth was different in kind:
        # the leaf mounts were at the right PATHS and still failed, because a
        # bind mount resolves its source inode once and cannot survive that
        # directory being replaced.
        self.assertTrue(
            any(
                v.startswith(f"{Path('/tmp/routes/default').as_posix()}:")
                and ":/etc/liferay/lxc/routes" in v
                for v in services["proj-ms1"]["volumes"]
            ),
            services["proj-ms1"]["volumes"],
        )
        # The trees are now addressed through the variables rather than by
        # separate mounts, so the pairing has to be checked on both sides.
        # The `pragma`s are for detect-secrets, which reads a `KEY=value` with
        # no spaces as a high-entropy string. These are filesystem paths.
        env = services["proj-ms1"]["environment"]
        self.assertIn(
            "LIFERAY_ROUTES_DXP=/etc/liferay/lxc/routes/dxp",  # pragma: allowlist secret
            env,
        )
        self.assertIn(
            "LIFERAY_ROUTES_CLIENT_EXTENSION=/etc/liferay/lxc/routes/ms1",  # pragma: allowlist secret
            env,
        )

    def test_a_non_ssl_client_extension_publishes_its_resolved_port(self):
        """LDM-#1985. This assertion has been inverted twice; read the reason.

        Originally it expected `0.0.0.0:8083:8080` from `meta["port_ms1"]`.
        LDM-#1973 changed it to expect NO port, on the grounds that Traefik
        routes the extension by subdomain so the mapping was redundant. That
        holds only where a proxy EXISTS, and `setup_infrastructure` returns
        without provisioning one unless SSL is on -- so a non-SSL project got
        an extension with routing labels, no proxy to read them, and no port.

        The port is published again, and the value is now the resolved one
        VERBATIM. The `8080 -> 28080` rewrite that used to sit between them is
        gone: 28080 was a constant, so the first extension in every project
        that resolved to 8080 landed on it and at most one on the whole host
        could bind it. That was LDM-#1969, and it was never a deduplication
        failure -- the rewrite discarded the deduplicated answer.
        """
        paths = {"root": Path("/tmp"), "cx": Path("/tmp/cx"), "ce_dir": Path("/tmp/ce")}
        meta = {"port_ms1": "8083"}
        self.manager.workspace.scan_client_extensions.return_value = [
            {
                "id": "ms1",
                "deploy": True,
                "is_service": True,
                "path": "/tmp/ms1",
                "ports": [{"port": 8080}],
            }
        ]

        services = self.composer._build_extensions_services(
            paths, meta, "localhost", "proj", False
        )
        # LDM-#2581: on loopback, like Liferay's own port -- not 0.0.0.0.
        self.assertEqual(["127.0.0.1:8083:8080"], services["proj-ms1"]["ports"])

    def _published(self, meta, host_name="localhost", resolved=None):
        paths = {"root": Path("/tmp"), "cx": Path("/tmp/cx"), "ce_dir": Path("/tmp/ce")}
        self.manager.get_resolved_ip.return_value = resolved
        self.manager.workspace.scan_client_extensions.return_value = [
            {
                "id": "ms1",
                "deploy": True,
                "is_service": True,
                "path": "/tmp/ms1",
                "ports": [{"port": 3001}],
                "host_port": "3001",
            }
        ]
        services = self.composer._build_extensions_services(
            paths, meta, host_name, "proj", False
        )
        # The bind address and host port only; the container side is not
        # what this pins.
        return [p.rsplit(":", 1)[0] for p in services["proj-ms1"]["ports"]]

    def test_a_client_extension_is_never_published_on_every_interface(self):
        """LDM-#2581: 0.0.0.0 exposed the extensions to the whole network."""
        for ports in (
            self._published({}),
            self._published({}, "aica-e2e.demo", resolved=None),
        ):
            self.assertFalse(any(p.startswith("0.0.0.0:") for p in ports), ports)
            self.assertEqual(["127.0.0.1:3001"], ports)

    def test_a_custom_host_uses_the_address_it_resolves_to(self):
        """The same address Liferay's port is published on (`get_resolved_ip`)."""
        ports = self._published({}, "aica-e2e.demo", resolved="127.0.0.2")
        self.assertEqual(["127.0.0.2:3001"], ports)

    def test_an_explicit_bind_ip_is_the_opt_in_for_remote_access(self):
        ports = self._published({"bind_ip": "0.0.0.0"}, resolved="127.0.0.1")  # nosec B104
        self.assertEqual(["0.0.0.0:3001"], ports)

    def test_the_resolved_port_is_published_unrewritten(self):
        """The LDM-#1969 fix, asserted at the value rather than the symptom.

        8080 must publish as 8080. If it becomes 28080 the deduplication is
        being discarded and two projects collide on a shared constant.
        """
        paths = {"root": Path("/tmp"), "cx": Path("/tmp/cx"), "ce_dir": Path("/tmp/ce")}
        for resolved in ("8080", "80", "443"):
            with self.subTest(resolved=resolved):
                self.manager.workspace.scan_client_extensions.return_value = [
                    {
                        "id": "ms1",
                        "deploy": True,
                        "is_service": True,
                        "path": "/tmp/ms1",
                        "ports": [{"port": 8080}],
                    }
                ]
                services = self.composer._build_extensions_services(
                    paths, {"port_ms1": resolved}, "localhost", "proj", False
                )
                published = services["proj-ms1"]["ports"][0].split(":")[1]
                self.assertEqual(
                    resolved,
                    published,
                    f"resolved {resolved} was rewritten to {published}; the "
                    f"rewrite is a shared constant and collides across "
                    f"projects (LDM-#1969/#1985)",
                )

    def test_an_ssl_client_extension_publishes_nothing(self):
        """LDM-#1973's valid half, kept.

        With SSL the global proxy exists and fronts the extension on its
        subdomain, so a host port is genuinely redundant. This is also why the
        original block was `if not ssl_enabled` -- that condition IS "no proxy
        will front this".
        """
        paths = {"root": Path("/tmp"), "cx": Path("/tmp/cx"), "ce_dir": Path("/tmp/ce")}
        self.manager.workspace.scan_client_extensions.return_value = [
            {"id": "ms1", "deploy": True, "is_service": True, "path": "/tmp/ms1"}
        ]
        services = self.composer._build_extensions_services(
            paths, {"port_ms1": "8080"}, "h.test", "proj", True
        )
        self.assertFalse(services["proj-ms1"].get("ports"))

    def test_the_traefik_route_is_present_either_way(self):
        """The subdomain is the access path wherever a proxy exists, and the
        labels are emitted regardless of SSL -- unlike the Liferay service's,
        which are gated on it (`composer.py`, the `if ssl_enabled` block).
        """
        paths = {"root": Path("/tmp"), "cx": Path("/tmp/cx"), "ce_dir": Path("/tmp/ce")}
        for ssl_enabled in (False, True):
            with self.subTest(ssl=ssl_enabled):
                self.manager.workspace.scan_client_extensions.return_value = [
                    {
                        "id": "ms1",
                        "deploy": True,
                        "is_service": True,
                        "path": "/tmp/ms1",
                        "ports": [{"port": 8080}],
                    }
                ]
                services = self.composer._build_extensions_services(
                    paths, {}, "example.test", "proj", ssl_enabled
                )
                labels = services["proj-ms1"]["labels"]
                self.assertIn("traefik.enable=true", labels)
                self.assertTrue(
                    [lb for lb in labels if "rule=Host(`ms1.example.test`)" in lb],
                    f"no subdomain router: {labels}",
                )

    def test_build_liferay_service_volumes_and_jvm(self):
        paths = {
            "root": Path(f"{TEST_TMP_ROOT}/proj"),
            "deploy": Path(f"{TEST_TMP_ROOT}/proj/deploy"),
            "files": Path(f"{TEST_TMP_ROOT}/proj/files"),
            "data": Path(f"{TEST_TMP_ROOT}/proj/data"),
            "configs": Path(f"{TEST_TMP_ROOT}/proj/osgi/configs"),
            "modules": Path(f"{TEST_TMP_ROOT}/proj/osgi/modules"),
            "cx": Path(f"{TEST_TMP_ROOT}/proj/osgi/client-extensions"),
            "scripts": Path(f"{TEST_TMP_ROOT}/proj/scripts"),
            "state": Path(f"{TEST_TMP_ROOT}/proj/osgi/state"),
            "logs": Path(f"{TEST_TMP_ROOT}/proj/logs"),
            "portal_log4j": Path(f"{TEST_TMP_ROOT}/proj/osgi/log4j"),
        }
        meta = {"tag": "2026.q1.7-lts", "container_name": "proj"}

        service = self.composer._build_liferay_service(
            paths, meta, "localhost", "proj", False, None
        )

        # Verify volume mapping
        volumes = service["volumes"]
        # Use startswith to handle potential :z label on Linux, but check for named volumes now
        self.assertTrue(
            any(v.startswith("proj-data:/opt/liferay/data") for v in volumes)
        )
        self.assertTrue(
            any(v.startswith("proj-state:/opt/liferay/osgi/state") for v in volumes)
        )
        # LDM-#1918: /opt/liferay/routes is where Liferay READS AND WRITES its
        # config trees -- verified on a live boot with a deployed
        # oAuthApplicationHeadlessServer extension. The previous
        # /workspace/routes assertion was introduced by the same commit that
        # introduced the wrong mount.
        self.assertTrue(
            any(
                v.startswith(
                    f"{Path(f'{TEST_TMP_ROOT}/proj/routes').as_posix()}:/opt/liferay/routes"
                )
                for v in volumes
            ),
            volumes,
        )
        self.assertFalse(any("/storage/liferay/data" in v for v in volumes))

        # Verify JVM opts
        env = service["environment"]
        jvm_opts = next(
            (e.split("=", 1)[1] for e in env if e.startswith("LIFERAY_JVM_OPTS=")), ""
        )
        self.assertIn("-Djdk.util.zip.disableZip64ExtraFieldValidation=true", jvm_opts)

    def _rendered_jvm_opts(self, system, tiered, meta_extra=None):
        """`LIFERAY_JVM_OPTS` for a meta whose `jvm_args` is what
        `_render_jvm_args` writes, on the given `platform.system()`."""
        from ldm_core.handlers.composer import ComposerService

        jvm_args = ComposerService._render_jvm_args(
            {
                "heap_min_mb": 2048,
                "heap_max_mb": 3072,
                "metaspace": "512m",
                "new_size_mb": 1013,
                "tiered_stop_at_level": tiered,
            }
        )
        meta = {"tag": "2026.q3.5", "container_name": "proj", "jvm_args": jvm_args}
        meta.update(meta_extra or {})
        paths = {
            key: Path(f"{TEST_TMP_ROOT}/proj/{key}")
            for key in [
                "root",
                "deploy",
                "files",
                "data",
                "configs",
                "modules",
                "cx",
                "scripts",
                "state",
                "logs",
                "portal_log4j",
            ]
        }
        with patch("ldm_core.handlers.composer.platform.system", return_value=system):
            service = self.composer._build_liferay_service(
                paths, meta, "localhost", "proj", False, None
            )
        return next(
            e.split("=", 1)[1]
            for e in service["environment"]
            if e.startswith("LIFERAY_JVM_OPTS=")
        )

    def test_tiered_stop_at_level_false_is_honoured_on_macos_and_windows(self):
        """LDM-#2308: the compose step re-added the flag after the cascade had
        resolved it off, so `jvm_tiered_stop_at_level=false` did nothing."""
        for system in ("Darwin", "Windows", "Linux"):
            with self.subTest(system=system):
                self.assertNotIn(
                    "TieredStopAtLevel",
                    self._rendered_jvm_opts(system, tiered=False),
                )

    def test_tiered_stop_at_level_true_still_applies(self):
        for system in ("Darwin", "Linux"):
            with self.subTest(system=system):
                self.assertEqual(
                    self._rendered_jvm_opts(system, tiered=True).count(
                        "-XX:TieredStopAtLevel=1"
                    ),
                    1,
                )

    def test_a_pending_reindex_still_strips_it(self):
        opts = self._rendered_jvm_opts(
            "Darwin", tiered=True, meta_extra={"reindex_required": "true"}
        )

        self.assertNotIn("TieredStopAtLevel", opts)
        self.assertIn("-XX:ReservedCodeCacheSize=512m", opts)

    def test_is_ssl_active_meta(self):
        self.manager.args.ssl = None
        # Use a non-localhost host name
        self.assertTrue(self.composer._is_ssl_active("myhost.local", {"ssl": "true"}))
        self.assertFalse(self.composer._is_ssl_active("myhost.local", {"ssl": "false"}))

    def test_tag_sanitization_and_image_determination(self):
        paths = {
            "root": Path(f"{TEST_TMP_ROOT}/proj"),
            "deploy": Path(f"{TEST_TMP_ROOT}/proj/deploy"),
            "files": Path(f"{TEST_TMP_ROOT}/proj/files"),
            "data": Path(f"{TEST_TMP_ROOT}/proj/data"),
            "configs": Path(f"{TEST_TMP_ROOT}/proj/osgi/configs"),
            "modules": Path(f"{TEST_TMP_ROOT}/proj/osgi/modules"),
            "cx": Path(f"{TEST_TMP_ROOT}/proj/osgi/client-extensions"),
            "scripts": Path(f"{TEST_TMP_ROOT}/proj/scripts"),
            "state": Path(f"{TEST_TMP_ROOT}/proj/osgi/state"),
            "logs": Path(f"{TEST_TMP_ROOT}/proj/logs"),
            "portal_log4j": Path(f"{TEST_TMP_ROOT}/proj/osgi/log4j"),
        }

        # Case 1: DXP prefix
        meta = {"tag": "dxp-2026.q1.7-lts", "container_name": "proj"}
        service = self.composer._build_liferay_service(
            paths, meta, "localhost", "proj", False, None
        )
        self.assertEqual(service["image"], "liferay/dxp:2026.q1.7-lts")

        # Case 2: Portal prefix
        meta = {"tag": "portal-7.4.13-u102", "container_name": "proj"}
        service = self.composer._build_liferay_service(
            paths, meta, "localhost", "proj", False, None
        )
        self.assertEqual(service["image"], "liferay/portal:7.4.13-u102")

        # Case 3: Legacy portal u-tag without prefix
        meta = {"tag": "7.4.13-u102", "container_name": "proj"}
        service = self.composer._build_liferay_service(
            paths, meta, "localhost", "proj", False, None
        )
        self.assertEqual(service["image"], "liferay/portal:7.4.13-u102")

        # Case 4: Modern tag without prefix (defaults to DXP)
        meta = {"tag": "2026.q1.4-lts", "container_name": "proj"}
        service = self.composer._build_liferay_service(
            paths, meta, "localhost", "proj", False, None
        )
        self.assertEqual(service["image"], "liferay/dxp:2026.q1.4-lts")

    def test_write_docker_compose_uses_persisted_default_target(self):
        """LDM-#1135: even with no explicit target on manager/meta, a
        persisted default target (set via `ldm target use`) must still be
        consulted -- get_active_target() must never be skipped just
        because target_name starts out falsy (self.manager has no
        `.target` attribute here, and meta has no "target" key -- exactly
        the "no explicit override, rely on the persisted default" case)."""
        paths = {
            "root": Path(f"{TEST_TMP_ROOT}/proj"),
            "compose": Path(f"{TEST_TMP_ROOT}/proj/compose.yml"),
        }
        meta = {"container_name": "proj"}

        from ldm_core.config import TargetNode

        remote_target = TargetNode(name="node-a", host="1.2.3.4", user="ec2-user")

        with (
            patch("ldm_core.handlers.composer.dict_to_yaml", return_value="yaml"),
            patch("ldm_core.utils.safe_write_text"),
            patch(
                "ldm_core.config.get_active_target", return_value=remote_target
            ) as mock_get_active,
            patch(
                "ldm_core.config.get_remote_project_root",
                return_value="/home/ec2-user/.liferay-docker/projects/proj",
            ),
            patch.object(
                self.composer, "_build_liferay_service", return_value={}
            ) as mock_build,
            patch.object(self.composer, "_build_db_service", return_value={}),
            patch.object(self.composer, "_build_search_service", return_value={}),
            patch.object(self.composer, "_build_extensions_services", return_value={}),
        ):
            self.composer.write_docker_compose(paths, meta)

            # get_active_target must have been called even though neither
            # self.manager.target nor meta["target"] provided a value --
            # now routed through resolve_target_context(), which passes
            # config_path through explicitly.
            mock_get_active.assert_called_once_with(None, config_path=None)

            mount_paths_arg = mock_build.call_args[0][6]
            self.assertEqual(
                str(mount_paths_arg["root"]),
                "/home/ec2-user/.liferay-docker/projects/proj",
            )

    def test_explicit_volume_naming(self):
        """Verify that named volumes have an explicit 'name' property to prevent prefixing."""
        paths = {
            "root": Path(f"{TEST_TMP_ROOT}/proj"),
            "compose": Path(f"{TEST_TMP_ROOT}/proj/compose.yml"),
        }
        meta = {"container_name": "proj"}

        with (
            patch(
                "ldm_core.handlers.composer.dict_to_yaml", return_value="yaml"
            ) as mock_yaml,
            patch("ldm_core.utils.safe_write_text"),
            patch.object(
                self.composer,
                "_build_liferay_service",
                return_value={
                    "volumes": [
                        "proj-data:/opt/liferay/data",
                        "proj-state:/opt/liferay/osgi/state",
                    ]
                },
            ),
            patch.object(self.composer, "_build_db_service", return_value={}),
            patch.object(self.composer, "_build_search_service", return_value={}),
            patch.object(self.composer, "_build_extensions_services", return_value={}),
        ):
            self.composer.write_docker_compose(paths, meta)

            compose_dict = mock_yaml.call_args[0][0]
            self.assertIn("volumes", compose_dict)
            self.assertEqual(compose_dict["volumes"]["proj-data"]["name"], "proj-data")
            self.assertEqual(
                compose_dict["volumes"]["proj-state"]["name"], "proj-state"
            )

    def test_windows_drive_letter_volumes_not_named(self):
        """Verify that Windows drive letter paths are not incorrectly classified as named volume C."""
        paths = {
            "root": Path(f"{TEST_TMP_ROOT}/proj"),
            "compose": Path(f"{TEST_TMP_ROOT}/proj/compose.yml"),
        }
        meta = {"container_name": "proj"}

        with (
            patch(
                "ldm_core.handlers.composer.dict_to_yaml", return_value="yaml"
            ) as mock_yaml,
            patch("ldm_core.utils.safe_write_text"),
            patch.object(
                self.composer,
                "_build_liferay_service",
                return_value={
                    "volumes": [
                        "C:/Liferay/Projects/Zukunft Digital/deploy:/mnt/liferay/deploy",
                        "proj-data:/opt/liferay/data",
                    ]
                },
            ),
            patch.object(self.composer, "_build_db_service", return_value={}),
            patch.object(self.composer, "_build_search_service", return_value={}),
            patch.object(self.composer, "_build_extensions_services", return_value={}),
        ):
            self.composer.write_docker_compose(paths, meta)

            compose_dict = mock_yaml.call_args[0][0]
            self.assertIn("volumes", compose_dict)
            self.assertNotIn("C", compose_dict["volumes"])
            self.assertIn("proj-data", compose_dict["volumes"])

    def test_spaces_in_volume_names_are_sanitized(self):
        """Verify that projects with spaces in their name do not generate named volumes with spaces."""
        paths = {
            "root": Path("/tmp/Zukunft Digital"),
            "deploy": Path("/tmp/Zukunft Digital/deploy"),
            "files": Path("/tmp/Zukunft Digital/files"),
            "scripts": Path("/tmp/Zukunft Digital/scripts"),
            "modules": Path("/tmp/Zukunft Digital/modules"),
            "cx": Path("/tmp/Zukunft Digital/cx"),
            "portal_log4j": Path("/tmp/Zukunft Digital/portal_log4j"),
            "state": Path("/tmp/Zukunft Digital/state"),
            "logs": Path("/tmp/Zukunft Digital/logs"),
        }
        meta = {"container_name": "Zukunft Digital"}

        service = self.composer._build_liferay_service(
            paths, meta, "localhost", "Zukunft-Digital", False, None
        )
        volumes = service["volumes"]
        self.assertTrue(
            any(
                v.startswith("Zukunft-Digital-state:/opt/liferay/osgi/state")
                for v in volumes
            ),
            f"State mapping was: {volumes}",
        )

    def test_spaces_in_container_names_are_sanitized(self):
        """Verify that Liferay, DB, and Tunnel container names with spaces are sanitized to use hyphens."""
        paths = {
            "root": Path("/tmp/Zukunft Digital"),
            "deploy": Path("/tmp/Zukunft Digital/deploy"),
            "files": Path("/tmp/Zukunft Digital/files"),
            "scripts": Path("/tmp/Zukunft Digital/scripts"),
            "modules": Path("/tmp/Zukunft Digital/modules"),
            "cx": Path("/tmp/Zukunft Digital/cx"),
            "portal_log4j": Path("/tmp/Zukunft Digital/portal_log4j"),
            "state": Path("/tmp/Zukunft Digital/state"),
            "logs": Path("/tmp/Zukunft Digital/logs"),
            "compose": Path("/tmp/Zukunft Digital/docker-compose.yml"),
        }

        # 1. Custom container names in metadata containing spaces
        meta_explicit = {
            "tag": "2026.q1.7-lts",
            "liferay_container_name": "Zukunft Digital Liferay",
            "db_container_name": "Zukunft Digital Database",
            "tunnel_container_name": "Zukunft Digital Tunnel",
            "db": "postgresql",
        }

        liferay_service = self.composer._build_liferay_service(
            paths, meta_explicit, "localhost", "Zukunft Digital", False, None
        )
        self.assertEqual(liferay_service["container_name"], "Zukunft-Digital-Liferay")

        db_service = self.composer._build_db_service(meta_explicit, "Zukunft Digital")
        self.assertEqual(db_service["container_name"], "Zukunft-Digital-Database")
        self.assertEqual(
            db_service["volumes"],
            ["Zukunft-Digital-Database-db-data:/var/lib/postgresql/data"],
        )

        # 2. Fallbacks when container names are omitted in metadata but project name has spaces
        meta_fallback = {
            "tag": "2026.q1.7-lts",
            "db": "postgresql",
        }

        liferay_service_fb = self.composer._build_liferay_service(
            paths, meta_fallback, "localhost", "Zukunft Digital", False, None
        )
        self.assertEqual(liferay_service_fb["container_name"], "Zukunft-Digital")

        db_service_fb = self.composer._build_db_service(
            meta_fallback, "Zukunft Digital"
        )
        self.assertEqual(db_service_fb["container_name"], "Zukunft-Digital-db")
        self.assertEqual(
            db_service_fb["volumes"],
            ["Zukunft-Digital-db-db-data:/var/lib/postgresql/data"],
        )

        # 3. Tunnel sidecar container names (both explicit and fallback)
        self.manager.args.expose = False
        self.manager.args.share = True
        self.manager.args.share_provider = "lfr-tunnel-docker"
        self.manager.args.share_subdomain = "my-sub"
        self.manager.args.share_image = "custom/lfr-tunnel:latest"
        self.manager.share._get_auth_token.return_value = "my-token"
        import os

        with patch.dict(os.environ, {"LFT_SERVER_URL": "https://tunnel.lfr-demo.se"}):
            with patch("ldm_core.handlers.composer.dict_to_yaml") as mock_yaml:
                with patch("ldm_core.utils.safe_write_text"):
                    with (
                        patch.object(
                            self.composer,
                            "_build_liferay_service",
                            return_value={"volumes": []},
                        ),
                        patch.object(
                            self.composer, "_build_db_service", return_value=None
                        ),
                        patch.object(
                            self.composer, "_build_search_service", return_value=None
                        ),
                        patch.object(
                            self.composer, "_build_extensions_services", return_value={}
                        ),
                    ):
                        # 3a. Explicit Tunnel Container Name
                        self.composer.write_docker_compose(paths, meta_explicit)
                        self.assertTrue(mock_yaml.called)
                        compose_explicit = mock_yaml.call_args[0][0]
                        tunnel_explicit = compose_explicit["services"]["lfr-tunnel"]
                        self.assertEqual(
                            tunnel_explicit["container_name"], "Zukunft-Digital-Tunnel"
                        )

                        # Reset mock and test fallback
                        mock_yaml.reset_mock()
                        self.composer.write_docker_compose(paths, meta_fallback)
                        self.assertTrue(mock_yaml.called)
                        compose_fallback = mock_yaml.call_args[0][0]
                        tunnel_fallback = compose_fallback["services"]["lfr-tunnel"]
                        self.assertEqual(
                            tunnel_fallback["container_name"],
                            "Zukunft-Digital-lfr-tunnel",
                        )

    @patch("ldm_core.handlers.composer.dict_to_yaml")
    @patch("ldm_core.utils.safe_write_text")
    def test_generate_compose_with_ngrok(self, mock_write, mock_yaml):
        paths = {
            "root": Path(f"{TEST_TMP_ROOT}/proj"),
            "deploy": Path(f"{TEST_TMP_ROOT}/proj/deploy"),
            "files": Path(f"{TEST_TMP_ROOT}/proj/files"),
            "data": Path(f"{TEST_TMP_ROOT}/proj/data"),
            "configs": Path(f"{TEST_TMP_ROOT}/proj/osgi/configs"),
            "modules": Path(f"{TEST_TMP_ROOT}/proj/osgi/modules"),
            "cx": Path(f"{TEST_TMP_ROOT}/proj/osgi/client-extensions"),
            "scripts": Path(f"{TEST_TMP_ROOT}/proj/scripts"),
            "state": Path(f"{TEST_TMP_ROOT}/proj/osgi/state"),
            "logs": Path(f"{TEST_TMP_ROOT}/proj/logs"),
            "portal_log4j": Path(f"{TEST_TMP_ROOT}/proj/osgi/log4j"),
            "compose": Path(f"{TEST_TMP_ROOT}/proj/docker-compose.yml"),
        }
        meta = {"tag": "2026.q1.7-lts", "container_name": "proj", "expose": "true"}

        self.manager.args.expose = True
        self.manager.config.get_ngrok_auth_token.return_value = "my-token"

        with (
            patch.object(
                self.composer, "_build_liferay_service", return_value={"volumes": []}
            ),
            patch.object(self.composer, "_build_db_service", return_value=None),
            patch.object(self.composer, "_build_search_service", return_value=None),
            patch.object(self.composer, "_build_extensions_services", return_value={}),
        ):
            self.composer.write_docker_compose(paths, meta)
            self.assertTrue(mock_yaml.called)
            compose = mock_yaml.call_args[0][0]
            self.assertIn("ngrok", compose["services"])
            ngrok_service = compose["services"]["ngrok"]
            self.assertEqual(ngrok_service["image"], "ngrok/ngrok:latest")
            self.assertIn("NGROK_AUTHTOKEN=my-token", ngrok_service["environment"])

    @patch("ldm_core.handlers.composer.dict_to_yaml")
    @patch("ldm_core.utils.safe_write_text")
    def test_generate_compose_with_ngrok_missing_token(self, mock_write, mock_yaml):
        paths = {
            "root": Path(f"{TEST_TMP_ROOT}/proj"),
            "deploy": Path(f"{TEST_TMP_ROOT}/proj/deploy"),
            "files": Path(f"{TEST_TMP_ROOT}/proj/files"),
            "data": Path(f"{TEST_TMP_ROOT}/proj/data"),
            "configs": Path(f"{TEST_TMP_ROOT}/proj/osgi/configs"),
            "modules": Path(f"{TEST_TMP_ROOT}/proj/osgi/modules"),
            "cx": Path(f"{TEST_TMP_ROOT}/proj/osgi/client-extensions"),
            "scripts": Path(f"{TEST_TMP_ROOT}/proj/scripts"),
            "state": Path(f"{TEST_TMP_ROOT}/proj/osgi/state"),
            "logs": Path(f"{TEST_TMP_ROOT}/proj/logs"),
            "portal_log4j": Path(f"{TEST_TMP_ROOT}/proj/osgi/log4j"),
            "compose": Path(f"{TEST_TMP_ROOT}/proj/docker-compose.yml"),
        }
        meta = {"tag": "2026.q1.7-lts", "container_name": "proj"}

        self.manager.args.expose = True
        self.manager.config.get_ngrok_auth_token.return_value = None

        with (
            patch.object(
                self.composer, "_build_liferay_service", return_value={"volumes": []}
            ),
            patch.object(self.composer, "_build_db_service", return_value=None),
            patch.object(self.composer, "_build_search_service", return_value=None),
            patch.object(self.composer, "_build_extensions_services", return_value={}),
            patch("ldm_core.ui.UI.warning") as mock_warning,
        ):
            self.composer.write_docker_compose(paths, meta)
            self.assertTrue(mock_yaml.called)
            compose = mock_yaml.call_args[0][0]
            self.assertNotIn("ngrok", compose["services"])
            mock_warning.assert_called_once()

    @patch("ldm_core.handlers.composer.dict_to_yaml")
    @patch("ldm_core.utils.safe_write_text")
    def test_generate_compose_with_lfr_tunnel_docker(self, mock_write, mock_yaml):
        paths = {
            "root": Path(f"{TEST_TMP_ROOT}/proj"),
            "deploy": Path(f"{TEST_TMP_ROOT}/proj/deploy"),
            "files": Path(f"{TEST_TMP_ROOT}/proj/files"),
            "data": Path(f"{TEST_TMP_ROOT}/proj/data"),
            "configs": Path(f"{TEST_TMP_ROOT}/proj/osgi/configs"),
            "modules": Path(f"{TEST_TMP_ROOT}/proj/osgi/modules"),
            "cx": Path(f"{TEST_TMP_ROOT}/proj/osgi/client-extensions"),
            "scripts": Path(f"{TEST_TMP_ROOT}/proj/scripts"),
            "state": Path(f"{TEST_TMP_ROOT}/proj/osgi/state"),
            "logs": Path(f"{TEST_TMP_ROOT}/proj/logs"),
            "portal_log4j": Path(f"{TEST_TMP_ROOT}/proj/osgi/log4j"),
            "compose": Path(f"{TEST_TMP_ROOT}/proj/docker-compose.yml"),
        }
        meta = {
            "tag": "2026.q1.7-lts",
            "container_name": "proj",
            "share": "true",
            "share_provider": "lfr-tunnel-docker",
        }

        self.manager.args.expose = False
        self.manager.args.share = True
        self.manager.args.share_provider = "lfr-tunnel-docker"
        self.manager.args.share_subdomain = "my-sub"
        self.manager.args.share_image = "custom/lfr-tunnel:latest"
        self.manager.share._get_auth_token.return_value = "my-token"
        # LDM-#2505: the user asked for this gateway (preset env / --share-domain).
        self.manager.share.sidecar_gateway_pin.return_value = (
            "https://tunnel.lfr-demo.se"
        )

        import os

        with patch.dict(os.environ, {"LFT_SERVER_URL": "https://tunnel.lfr-demo.se"}):
            with (
                patch.object(
                    self.composer,
                    "_build_liferay_service",
                    return_value={"volumes": []},
                ),
                patch.object(self.composer, "_build_db_service", return_value=None),
                patch.object(self.composer, "_build_search_service", return_value=None),
                patch.object(
                    self.composer, "_build_extensions_services", return_value={}
                ),
            ):
                self.composer.write_docker_compose(paths, meta)
                self.assertTrue(mock_yaml.called)
                compose = mock_yaml.call_args[0][0]
                self.assertIn("lfr-tunnel", compose["services"])
                tunnel_service = compose["services"]["lfr-tunnel"]
                self.assertEqual(tunnel_service["image"], "custom/lfr-tunnel:latest")
                self.assertEqual(tunnel_service.get("pull_policy"), "always")
                self.assertEqual(tunnel_service["container_name"], "proj-lfr-tunnel")
                self.assertEqual(
                    tunnel_service.get("volumes"),
                    [f"{TEST_TMP_ROOT}/proj/logs:/opt/liferay/logs"],
                )
                self.assertEqual(
                    tunnel_service.get("entrypoint"),
                    [
                        "/bin/sh",
                        "-c",
                        "./lfr-tunnel -ports 8080 2>&1 | tee /opt/liferay/logs/lfr-tunnel.log",
                    ],
                )
                # LDM-#2505: named, never valued -- Compose reads it from the
                # environment LDM exports it into.
                self.assertIn("LFT_CLIENT_TOKEN", tunnel_service["environment"])
                self.assertNotIn(
                    "my-token", " ".join(map(str, tunnel_service["environment"]))
                )
                self.manager.share.export_sidecar_token.assert_called_with("my-token")
                self.assertIn("LFT_TARGET_HOST=liferay", tunnel_service["environment"])
                self.assertIn("LFT_PRESERVE_HOST=true", tunnel_service["environment"])
                self.assertIn(
                    "LFT_CLIENT_SUBDOMAIN=${LFT_SUBDOMAIN:-my-sub}",
                    tunnel_service["environment"],
                )
                self.assertIn(
                    "LFT_CLIENT_SERVER=https://tunnel.lfr-demo.se",
                    tunnel_service["environment"],
                )
                self.assertNotIn("ports", tunnel_service)
                self.assertIn(
                    "LFT_INSPECTOR_BIND=${LFT_INSPECTOR_BIND:-0.0.0.0}",
                    tunnel_service["environment"],
                )
                self.assertEqual(
                    tunnel_service["deploy"]["resources"]["limits"]["cpus"], "0.10"
                )
                self.assertEqual(
                    tunnel_service["deploy"]["resources"]["limits"]["memory"], "50M"
                )

    @patch("ldm_core.handlers.composer.dict_to_yaml")
    @patch("ldm_core.utils.safe_write_text")
    def test_generate_compose_with_lfr_tunnel_docker_missing_token(
        self, mock_write, mock_yaml
    ):
        paths = {
            "root": Path(f"{TEST_TMP_ROOT}/proj"),
            "deploy": Path(f"{TEST_TMP_ROOT}/proj/deploy"),
            "files": Path(f"{TEST_TMP_ROOT}/proj/files"),
            "data": Path(f"{TEST_TMP_ROOT}/proj/data"),
            "configs": Path(f"{TEST_TMP_ROOT}/proj/osgi/configs"),
            "modules": Path(f"{TEST_TMP_ROOT}/proj/osgi/modules"),
            "cx": Path(f"{TEST_TMP_ROOT}/proj/osgi/client-extensions"),
            "scripts": Path(f"{TEST_TMP_ROOT}/proj/scripts"),
            "state": Path(f"{TEST_TMP_ROOT}/proj/osgi/state"),
            "logs": Path(f"{TEST_TMP_ROOT}/proj/logs"),
            "portal_log4j": Path(f"{TEST_TMP_ROOT}/proj/osgi/log4j"),
            "compose": Path(f"{TEST_TMP_ROOT}/proj/docker-compose.yml"),
        }
        meta = {
            "tag": "2026.q1.7-lts",
            "container_name": "proj",
            "share": "true",
            "share_provider": "lfr-tunnel-docker",
        }

        self.manager.args.expose = False
        self.manager.args.share = True
        self.manager.args.share_provider = "lfr-tunnel-docker"
        self.manager.share._get_auth_token.return_value = None

        with (
            patch.object(
                self.composer, "_build_liferay_service", return_value={"volumes": []}
            ),
            patch.object(self.composer, "_build_db_service", return_value=None),
            patch.object(self.composer, "_build_search_service", return_value=None),
            patch.object(self.composer, "_build_extensions_services", return_value={}),
            patch("ldm_core.ui.UI.warning") as mock_warning,
        ):
            self.composer.write_docker_compose(paths, meta)
            self.assertTrue(mock_yaml.called)
            compose = mock_yaml.call_args[0][0]
            self.assertNotIn("lfr-tunnel", compose["services"])
            mock_warning.assert_called_once()

    @patch("ldm_core.handlers.composer.dict_to_yaml")
    @patch("ldm_core.utils.safe_write_text")
    def test_generate_compose_with_lfr_tunnel_docker_opt_in_inspector(
        self, mock_write, mock_yaml
    ):
        paths = {
            "root": Path(f"{TEST_TMP_ROOT}/proj"),
            "deploy": Path(f"{TEST_TMP_ROOT}/proj/deploy"),
            "files": Path(f"{TEST_TMP_ROOT}/proj/files"),
            "data": Path(f"{TEST_TMP_ROOT}/proj/data"),
            "configs": Path(f"{TEST_TMP_ROOT}/proj/osgi/configs"),
            "modules": Path(f"{TEST_TMP_ROOT}/proj/osgi/modules"),
            "cx": Path(f"{TEST_TMP_ROOT}/proj/osgi/client-extensions"),
            "scripts": Path(f"{TEST_TMP_ROOT}/proj/scripts"),
            "state": Path(f"{TEST_TMP_ROOT}/proj/osgi/state"),
            "logs": Path(f"{TEST_TMP_ROOT}/proj/logs"),
            "portal_log4j": Path(f"{TEST_TMP_ROOT}/proj/osgi/log4j"),
            "compose": Path(f"{TEST_TMP_ROOT}/proj/docker-compose.yml"),
        }
        meta = {
            "tag": "2026.q1.7-lts",
            "container_name": "proj",
            "share": "true",
            "share_provider": "lfr-tunnel-docker",
            "share_inspector": "true",
        }

        self.manager.args.expose = False
        self.manager.args.share = True
        self.manager.args.share_provider = "lfr-tunnel-docker"
        self.manager.args.share_subdomain = "my-sub"
        self.manager.args.share_image = "custom/lfr-tunnel:latest"
        self.manager.share._get_auth_token.return_value = "my-token"

        import os

        with patch.dict(os.environ, {"LFT_SERVER_URL": "https://tunnel.lfr-demo.se"}):
            with (
                patch.object(
                    self.composer,
                    "_build_liferay_service",
                    return_value={"volumes": []},
                ),
                patch.object(self.composer, "_build_db_service", return_value=None),
                patch.object(self.composer, "_build_search_service", return_value=None),
                patch.object(
                    self.composer, "_build_extensions_services", return_value={}
                ),
            ):
                self.composer.write_docker_compose(paths, meta)
                self.assertTrue(mock_yaml.called)
                compose = mock_yaml.call_args[0][0]
                self.assertIn("lfr-tunnel", compose["services"])
                tunnel_service = compose["services"]["lfr-tunnel"]
                self.assertEqual(tunnel_service["image"], "custom/lfr-tunnel:latest")
                self.assertEqual(tunnel_service.get("pull_policy"), "always")
                self.assertEqual(tunnel_service["container_name"], "proj-lfr-tunnel")
                self.assertEqual(
                    tunnel_service.get("volumes"),
                    [f"{TEST_TMP_ROOT}/proj/logs:/opt/liferay/logs"],
                )
                self.assertEqual(
                    tunnel_service.get("entrypoint"),
                    [
                        "/bin/sh",
                        "-c",
                        "./lfr-tunnel -ports 8080 2>&1 | tee /opt/liferay/logs/lfr-tunnel.log",
                    ],
                )
                self.assertEqual(tunnel_service.get("ports"), ["4040:4040"])
                self.assertIn(
                    "LFT_INSPECTOR_BIND=${LFT_INSPECTOR_BIND:-0.0.0.0}",
                    tunnel_service["environment"],
                )

    def test_build_liferay_service_with_share_host(self):
        paths = {
            "root": Path(f"{TEST_TMP_ROOT}/proj"),
            "deploy": Path(f"{TEST_TMP_ROOT}/proj/deploy"),
            "files": Path(f"{TEST_TMP_ROOT}/proj/files"),
            "data": Path(f"{TEST_TMP_ROOT}/proj/data"),
            "configs": Path(f"{TEST_TMP_ROOT}/proj/osgi/configs"),
            "modules": Path(f"{TEST_TMP_ROOT}/proj/osgi/modules"),
            "cx": Path(f"{TEST_TMP_ROOT}/proj/osgi/client-extensions"),
            "scripts": Path(f"{TEST_TMP_ROOT}/proj/scripts"),
            "state": Path(f"{TEST_TMP_ROOT}/proj/osgi/state"),
            "logs": Path(f"{TEST_TMP_ROOT}/proj/logs"),
            "portal_log4j": Path(f"{TEST_TMP_ROOT}/proj/osgi/log4j"),
        }
        meta = {"tag": "2026.q1.7-lts", "container_name": "proj"}

        self.manager.args.share = True
        self.manager.args.share_provider = "lfr-tunnel"
        self.manager.args.share_subdomain = "my-sub"
        self.manager.share.resolve_public_tunnel_url.return_value = (
            "https://my-sub.lfr-demo.se"
        )

        self.composer._build_liferay_service(
            paths, meta, "localhost", "proj", False, None
        )

        self.manager.config.update_portal_ext.assert_any_call(
            paths,
            {
                "web.server.forwarded.host.header": "X-Forwarded-Host",
                "web.server.forwarded.port.header": "X-Forwarded-Port",
                "web.server.forwarded.protocol.header": "X-Forwarded-Proto",
                "web.server.forwarded.protocol.enabled": "true",
                "web.server.forwarded.port.enabled": "true",
                "virtual.hosts.valid.hosts": "localhost,127.0.0.1,localhost,liferay,proj,*.lfr-demo.online,*.lfr-demo.se",
                "web.server.host": "my-sub.lfr-demo.se",
                "web.server.https.port": "443",
                "web.server.protocol": "https",
            },
        )

    def test_build_liferay_service_cleanup_portal_ext(self):
        paths = {
            "root": Path(f"{TEST_TMP_ROOT}/proj"),
            "deploy": Path(f"{TEST_TMP_ROOT}/proj/deploy"),
            "files": Path(f"{TEST_TMP_ROOT}/proj/files"),
            "data": Path(f"{TEST_TMP_ROOT}/proj/data"),
            "configs": Path(f"{TEST_TMP_ROOT}/proj/osgi/configs"),
            "modules": Path(f"{TEST_TMP_ROOT}/proj/osgi/modules"),
            "cx": Path(f"{TEST_TMP_ROOT}/proj/osgi/client-extensions"),
            "scripts": Path(f"{TEST_TMP_ROOT}/proj/scripts"),
            "state": Path(f"{TEST_TMP_ROOT}/proj/osgi/state"),
            "logs": Path(f"{TEST_TMP_ROOT}/proj/logs"),
            "portal_log4j": Path(f"{TEST_TMP_ROOT}/proj/osgi/log4j"),
        }
        meta = {"tag": "2026.q1.7-lts", "container_name": "proj"}

        self.manager.args.share = False

        self.composer._build_liferay_service(
            paths, meta, "localhost", "proj", False, None
        )

        self.manager.config.update_portal_ext.assert_any_call(
            paths,
            {
                "web.server.forwarded.host.header": "X-Forwarded-Host",
                "web.server.forwarded.port.header": "X-Forwarded-Port",
                "web.server.forwarded.protocol.header": "X-Forwarded-Proto",
                "web.server.forwarded.protocol.enabled": "true",
                "web.server.forwarded.port.enabled": "true",
                "virtual.hosts.valid.hosts": "localhost,127.0.0.1,localhost,liferay,proj,*.lfr-demo.online,*.lfr-demo.se",
                "web.server.host": "",
                "web.server.https.port": "",
                "web.server.protocol": "",
            },
        )

    @patch("ldm_core.handlers.composer.dict_to_yaml")
    @patch("ldm_core.utils.safe_write_text")
    def test_generate_compose_with_lfr_tunnel_docker_custom_domain(
        self, mock_write, mock_yaml
    ):
        paths = {
            "root": Path(f"{TEST_TMP_ROOT}/proj"),
            "deploy": Path(f"{TEST_TMP_ROOT}/proj/deploy"),
            "files": Path(f"{TEST_TMP_ROOT}/proj/files"),
            "data": Path(f"{TEST_TMP_ROOT}/proj/data"),
            "configs": Path(f"{TEST_TMP_ROOT}/proj/osgi/configs"),
            "modules": Path(f"{TEST_TMP_ROOT}/proj/osgi/modules"),
            "cx": Path(f"{TEST_TMP_ROOT}/proj/osgi/client-extensions"),
            "scripts": Path(f"{TEST_TMP_ROOT}/proj/scripts"),
            "state": Path(f"{TEST_TMP_ROOT}/proj/osgi/state"),
            "logs": Path(f"{TEST_TMP_ROOT}/proj/logs"),
            "portal_log4j": Path(f"{TEST_TMP_ROOT}/proj/osgi/log4j"),
            "compose": Path(f"{TEST_TMP_ROOT}/proj/docker-compose.yml"),
        }
        meta = {"tag": "2026.q1.9-lts", "container_name": "proj"}

        self.manager.args.share = True
        self.manager.args.share_provider = "lfr-tunnel-docker"
        self.manager.args.share_subdomain = "my-sub"
        self.manager.args.share_domain = "lfr-demo.se"
        self.manager.share._get_auth_token.return_value = "my-token"
        # LDM-#2505: the user asked for this gateway (preset env / --share-domain).
        self.manager.share.sidecar_gateway_pin.return_value = (
            "https://tunnel.lfr-demo.se"
        )

        with (
            patch.object(
                self.composer,
                "_build_liferay_service",
                return_value={"volumes": []},
            ),
            patch.object(self.composer, "_build_db_service", return_value=None),
            patch.object(self.composer, "_build_search_service", return_value=None),
            patch.object(self.composer, "_build_extensions_services", return_value={}),
        ):
            self.composer.write_docker_compose(paths, meta)
            self.assertTrue(mock_yaml.called)
            compose = mock_yaml.call_args[0][0]
            self.assertIn("lfr-tunnel", compose["services"])
            tunnel_service = compose["services"]["lfr-tunnel"]
            self.assertIn(
                "LFT_CLIENT_SERVER=https://tunnel.lfr-demo.se",
                tunnel_service["environment"],
            )

    @patch("ldm_core.handlers.composer.ComposerService.get_physical_host_memory_bytes")
    def test_get_default_jvm_args_low_memory_4gb(self, mock_host_mem):
        # Simulated host memory 4 GB (in bytes)
        mock_host_mem.return_value = 4 * 1024 * 1024 * 1024
        self.manager.run_command.return_value = ""  # No docker info
        args = self.composer.get_default_jvm_args()
        self.assertIn("-Xmx2048m", args)
        self.assertIn("-Xms1024m", args)
        self.assertIn("-XX:MaxMetaspaceSize=384m", args)
        self.assertNotIn("MaxMetadataSize", args)

    @patch("ldm_core.handlers.composer.ComposerService.get_physical_host_memory_bytes")
    def test_get_default_jvm_args_low_memory_8gb(self, mock_host_mem):
        # Simulated host memory 8 GB
        mock_host_mem.return_value = 8 * 1024 * 1024 * 1024
        self.manager.run_command.return_value = ""  # No docker info
        args = self.composer.get_default_jvm_args()
        self.assertIn("-Xmx3072m", args)
        self.assertIn("-Xms2048m", args)
        self.assertIn("-XX:MaxMetaspaceSize=512m", args)
        self.assertNotIn("MaxMetadataSize", args)

    @patch("ldm_core.handlers.composer.ComposerService.get_physical_host_memory_bytes")
    def test_get_default_jvm_args_high_memory_32gb(self, mock_host_mem):
        # Simulated host memory 32 GB
        mock_host_mem.return_value = 32 * 1024 * 1024 * 1024
        self.manager.run_command.return_value = ""  # No docker info
        args = self.composer.get_default_jvm_args()
        self.assertIn("-Xmx16384m", args)
        self.assertIn("-Xms4096m", args)
        self.assertIn("-XX:MaxMetaspaceSize=1024m", args)
        self.assertNotIn("MaxMetadataSize", args)

    @patch("ldm_core.handlers.composer.ComposerService.get_physical_host_memory_bytes")
    def test_get_default_jvm_args_min_logic(self, mock_host_mem):
        # Simulated host memory is 32 GB, but Docker memory limit is 8 GB
        mock_host_mem.return_value = 32 * 1024 * 1024 * 1024
        self.manager.run_command.return_value = json.dumps(
            {"MemTotal": 8 * 1024 * 1024 * 1024}
        )
        args = self.composer.get_default_jvm_args()
        # Effective memory should be min(32, 8) = 8 GB, which lands in the 8GB tier.
        self.assertIn("-Xmx3072m", args)
        self.assertIn("-Xms2048m", args)
        self.assertIn("-XX:MaxMetaspaceSize=512m", args)

    def test_get_physical_host_memory_bytes_execution(self):
        mem = self.composer.get_physical_host_memory_bytes()
        self.assertGreater(mem, 0)
        self.assertIsInstance(mem, int)

    def test_get_default_jvm_args_lean_profile(self):
        # 1. Test when manager.args.lean is True
        self.manager.args.lean = True
        args = self.composer.get_default_jvm_args()
        self.assertIn("-Xmx2048m", args)
        self.assertIn("-Xms1536m", args)

        # 2. Test when GITHUB_ACTIONS env var is "true"
        self.manager.args.lean = False
        with patch.dict("os.environ", {"GITHUB_ACTIONS": "true"}):
            args_ga = self.composer.get_default_jvm_args()
            self.assertIn("-Xmx2048m", args_ga)
            self.assertIn("-Xms1536m", args_ga)

    def test_composer_shared_database_mode(self):
        paths = {
            "root": Path(f"{TEST_TMP_ROOT}/proj"),
            "deploy": Path(f"{TEST_TMP_ROOT}/proj/deploy"),
            "files": Path(f"{TEST_TMP_ROOT}/proj/files"),
            "data": Path(f"{TEST_TMP_ROOT}/proj/data"),
            "configs": Path(f"{TEST_TMP_ROOT}/proj/osgi/configs"),
            "modules": Path(f"{TEST_TMP_ROOT}/proj/osgi/modules"),
            "cx": Path(f"{TEST_TMP_ROOT}/proj/osgi/client-extensions"),
            "scripts": Path(f"{TEST_TMP_ROOT}/proj/scripts"),
            "state": Path(f"{TEST_TMP_ROOT}/proj/osgi/state"),
            "logs": Path(f"{TEST_TMP_ROOT}/proj/logs"),
            "portal_log4j": Path(f"{TEST_TMP_ROOT}/proj/osgi/log4j"),
            "ce_dir": Path(f"{TEST_TMP_ROOT}/proj/client-extensions"),
        }
        meta = {
            "tag": "2026.q1.7-lts",
            "container_name": "test-project",
            "db_type": "postgresql",
            "database_mode": "shared",
        }
        self.manager.defaults.get.side_effect = lambda _key, default=None: default

        # 1. Build DB service should be None
        db_service = self.composer._build_db_service(meta, "test-project")
        self.assertIsNone(db_service)

        # 2. Build Liferay service should have URL pointing to global DB
        self.composer._build_liferay_service(
            paths, meta, "localhost", "test-project", False, None
        )

        self.assertTrue(self.manager.config.update_portal_ext.called)
        db_call = next(
            (
                call
                for call in self.manager.config.update_portal_ext.call_args_list
                if "jdbc.default.url" in call[0][1]
            ),
            None,
        )
        self.assertIsNotNone(db_call)
        assert db_call is not None
        db_updates = db_call[0][1]
        assert isinstance(db_updates, dict)
        self.assertEqual(
            db_updates["jdbc.default.url"],
            "jdbc:postgresql://liferay-db-global:5432/lportal_test_project",
        )

    def test_composer_db_pool_limits(self):
        paths = {
            "root": Path(f"{TEST_TMP_ROOT}/proj"),
            "deploy": Path(f"{TEST_TMP_ROOT}/proj/deploy"),
            "files": Path(f"{TEST_TMP_ROOT}/proj/files"),
            "data": Path(f"{TEST_TMP_ROOT}/proj/data"),
            "configs": Path(f"{TEST_TMP_ROOT}/proj/osgi/configs"),
            "modules": Path(f"{TEST_TMP_ROOT}/proj/osgi/modules"),
            "cx": Path(f"{TEST_TMP_ROOT}/proj/osgi/client-extensions"),
            "scripts": Path(f"{TEST_TMP_ROOT}/proj/scripts"),
            "state": Path(f"{TEST_TMP_ROOT}/proj/osgi/state"),
            "logs": Path(f"{TEST_TMP_ROOT}/proj/logs"),
            "portal_log4j": Path(f"{TEST_TMP_ROOT}/proj/osgi/log4j"),
            "ce_dir": Path(f"{TEST_TMP_ROOT}/proj/client-extensions"),
        }
        meta = {
            "tag": "2026.q1.7-lts",
            "container_name": "test-project",
            "db_type": "postgresql",
        }
        self.manager.defaults.get.side_effect = lambda _key, default=None: default
        self.composer._build_liferay_service(
            paths, meta, "localhost", "test-project", False, None
        )

        self.assertTrue(self.manager.config.update_portal_ext.called)
        db_updates = None
        for call in self.manager.config.update_portal_ext.call_args_list:
            args = call[0]
            if "jdbc.default.url" in args[1]:
                db_updates = args[1]
                break
        self.assertIsNotNone(db_updates)
        assert isinstance(db_updates, dict)
        # LDM-#1454: HikariCP names. These used to assert maxActive/minIdle/
        # maxIdle -- DBCP names that Liferay does not read, so the test was
        # codifying settings that never reached the running portal.
        self.assertEqual(db_updates["jdbc.default.maximumPoolSize"], "15")
        self.assertEqual(db_updates["jdbc.default.minimumIdle"], "2")
        self.assertEqual(db_updates["jdbc.default.idleTimeout"], "600000")
        for dead in ("maxActive", "minIdle", "maxIdle"):
            self.assertNotIn(f"jdbc.default.{dead}", db_updates)

    def test_composer_db_pool_limits_custom_overrides(self):
        paths = {
            "root": Path(f"{TEST_TMP_ROOT}/proj"),
            "deploy": Path(f"{TEST_TMP_ROOT}/proj/deploy"),
            "files": Path(f"{TEST_TMP_ROOT}/proj/files"),
            "data": Path(f"{TEST_TMP_ROOT}/proj/data"),
            "configs": Path(f"{TEST_TMP_ROOT}/proj/osgi/configs"),
            "modules": Path(f"{TEST_TMP_ROOT}/proj/osgi/modules"),
            "cx": Path(f"{TEST_TMP_ROOT}/proj/osgi/client-extensions"),
            "scripts": Path(f"{TEST_TMP_ROOT}/proj/scripts"),
            "state": Path(f"{TEST_TMP_ROOT}/proj/osgi/state"),
            "logs": Path(f"{TEST_TMP_ROOT}/proj/logs"),
            "portal_log4j": Path(f"{TEST_TMP_ROOT}/proj/osgi/log4j"),
            "ce_dir": Path(f"{TEST_TMP_ROOT}/proj/client-extensions"),
        }
        meta = {
            "tag": "2026.q1.7-lts",
            "container_name": "test-project",
            "db_type": "postgresql",
        }
        with patch.object(
            self.manager.defaults,
            "get",
            side_effect=lambda _key, default=None: {
                "db_max_active": "35",
                "db_min_idle": "8",
                "db_max_idle": "12",
            }.get(_key, default),
        ):
            self.composer._build_liferay_service(
                paths, meta, "localhost", "test-project", False, None
            )

        self.assertTrue(self.manager.config.update_portal_ext.called)
        db_updates = None
        for call in self.manager.config.update_portal_ext.call_args_list:
            args = call[0]
            if "jdbc.default.url" in args[1]:
                db_updates = args[1]
                break
        self.assertIsNotNone(db_updates)
        assert isinstance(db_updates, dict)
        self.assertEqual(db_updates["jdbc.default.maximumPoolSize"], "35")
        self.assertEqual(db_updates["jdbc.default.minimumIdle"], "8")
        # `db_max_idle` is superseded; the override supplies no db_idle_timeout,
        # so the default stands. LDM-#1454.
        self.assertEqual(db_updates["jdbc.default.idleTimeout"], "600000")

    @patch("ldm_core.utils.safe_write_text")
    def test_composer_logging_limits(self, mock_write):
        paths = {
            "root": Path(f"{TEST_TMP_ROOT}/proj"),
            "compose": Path(f"{TEST_TMP_ROOT}/proj/docker-compose.yml"),
            "deploy": Path(f"{TEST_TMP_ROOT}/proj/deploy"),
            "files": Path(f"{TEST_TMP_ROOT}/proj/files"),
            "data": Path(f"{TEST_TMP_ROOT}/proj/data"),
            "configs": Path(f"{TEST_TMP_ROOT}/proj/osgi/configs"),
            "modules": Path(f"{TEST_TMP_ROOT}/proj/osgi/modules"),
            "cx": Path(f"{TEST_TMP_ROOT}/proj/osgi/client-extensions"),
            "scripts": Path(f"{TEST_TMP_ROOT}/proj/scripts"),
            "state": Path(f"{TEST_TMP_ROOT}/proj/osgi/state"),
            "logs": Path(f"{TEST_TMP_ROOT}/proj/logs"),
            "portal_log4j": Path(f"{TEST_TMP_ROOT}/proj/osgi/log4j"),
            "ce_dir": Path(f"{TEST_TMP_ROOT}/proj/client-extensions"),
        }
        meta = {"container_name": "test-project", "db_type": "postgresql"}
        self.manager.defaults.get.side_effect = lambda _key, default=None: default
        self.composer.write_docker_compose(paths, meta)
        self.assertTrue(mock_write.called)

        # Verify the content written contains logging config
        written_content = mock_write.call_args[0][1]
        import yaml

        data = yaml.safe_load(written_content)

        self.assertIn("services", data)
        for svc_conf in data["services"].values():
            self.assertIn("logging", svc_conf)
            self.assertEqual(svc_conf["logging"]["driver"], "json-file")
            self.assertEqual(svc_conf["logging"]["options"]["max-size"], "10m")
            self.assertEqual(svc_conf["logging"]["options"]["max-file"], "3")

    @patch("ldm_core.utils.safe_write_text")
    def test_composer_logging_limits_custom_overrides(self, mock_write):
        paths = {
            "root": Path(f"{TEST_TMP_ROOT}/proj"),
            "compose": Path(f"{TEST_TMP_ROOT}/proj/docker-compose.yml"),
            "deploy": Path(f"{TEST_TMP_ROOT}/proj/deploy"),
            "files": Path(f"{TEST_TMP_ROOT}/proj/files"),
            "data": Path(f"{TEST_TMP_ROOT}/proj/data"),
            "configs": Path(f"{TEST_TMP_ROOT}/proj/osgi/configs"),
            "modules": Path(f"{TEST_TMP_ROOT}/proj/osgi/modules"),
            "cx": Path(f"{TEST_TMP_ROOT}/proj/osgi/client-extensions"),
            "scripts": Path(f"{TEST_TMP_ROOT}/proj/scripts"),
            "state": Path(f"{TEST_TMP_ROOT}/proj/osgi/state"),
            "logs": Path(f"{TEST_TMP_ROOT}/proj/logs"),
            "portal_log4j": Path(f"{TEST_TMP_ROOT}/proj/osgi/log4j"),
            "ce_dir": Path(f"{TEST_TMP_ROOT}/proj/client-extensions"),
        }
        meta = {"container_name": "test-project", "db_type": "postgresql"}
        with patch.object(
            self.manager.defaults,
            "get",
            side_effect=lambda _key, default=None: {
                "log_max_size": "25m",
                "log_max_file": "5",
            }.get(_key, default),
        ):
            self.composer.write_docker_compose(paths, meta)

        written_content = mock_write.call_args[0][1]
        import yaml

        data = yaml.safe_load(written_content)

        for svc_conf in data["services"].values():
            self.assertEqual(svc_conf["logging"]["options"]["max-size"], "25m")
            self.assertEqual(svc_conf["logging"]["options"]["max-file"], "5")

    @patch("ldm_core.handlers.composer.UI")
    def test_shared_infra_ux_warning(self, mock_ui):
        """Verify UI.detail is called when shared mode is evaluated for search or db."""
        meta = {
            "database_mode": "shared",
            "search_mode": "shared",
            "tag": "2026.q1.7-lts",
        }
        paths = {
            "root": Path(f"{TEST_TMP_ROOT}/proj"),
            "deploy": Path(f"{TEST_TMP_ROOT}/proj/deploy"),
            "files": Path(f"{TEST_TMP_ROOT}/proj/files"),
            "scripts": Path(f"{TEST_TMP_ROOT}/proj/scripts"),
            "modules": Path(f"{TEST_TMP_ROOT}/proj/osgi/modules"),
            "cx": Path(f"{TEST_TMP_ROOT}/proj/osgi/client-extensions"),
            "portal_log4j": Path(f"{TEST_TMP_ROOT}/proj/osgi/log4j"),
            "data": Path(f"{TEST_TMP_ROOT}/proj/data"),
            "state": Path(f"{TEST_TMP_ROOT}/proj/osgi/state"),
            "logs": Path(f"{TEST_TMP_ROOT}/proj/logs"),
        }
        project_name = "test-project"

        self.composer._build_liferay_service(
            paths, meta, "localhost", project_name, False, []
        )
        mock_ui.detail.assert_any_call("Utilizing Global Shared Infrastructure")

        mock_ui.reset_mock()
        self.composer._build_db_service(meta, project_name)
        mock_ui.detail.assert_any_call("Utilizing Global Shared Infrastructure")

    @patch("ldm_core.handlers.composer.dict_to_yaml")
    @patch("ldm_core.utils.safe_write_text")
    def test_search_kibana_enabled_isolated(self, mock_write, mock_yaml):
        paths = {
            "root": Path(f"{TEST_TMP_ROOT}/proj"),
            "deploy": Path(f"{TEST_TMP_ROOT}/proj/deploy"),
            "files": Path(f"{TEST_TMP_ROOT}/proj/files"),
            "data": Path(f"{TEST_TMP_ROOT}/proj/data"),
            "configs": Path(f"{TEST_TMP_ROOT}/proj/osgi/configs"),
            "modules": Path(f"{TEST_TMP_ROOT}/proj/osgi/modules"),
            "cx": Path(f"{TEST_TMP_ROOT}/proj/osgi/client-extensions"),
            "scripts": Path(f"{TEST_TMP_ROOT}/proj/scripts"),
            "state": Path(f"{TEST_TMP_ROOT}/proj/osgi/state"),
            "logs": Path(f"{TEST_TMP_ROOT}/proj/logs"),
            "portal_log4j": Path(f"{TEST_TMP_ROOT}/proj/osgi/log4j"),
            "compose": Path(f"{TEST_TMP_ROOT}/proj/docker-compose.yml"),
        }
        meta = {
            "tag": "2026.q1.7-lts",
            "container_name": "proj",
            "search_kibana_enabled": "true",
            "search_mode": "isolated",
        }

        with (
            patch.object(
                self.composer, "_build_liferay_service", return_value={"volumes": []}
            ),
            patch.object(self.composer, "_build_db_service", return_value=None),
            patch.object(self.composer, "_build_search_service", return_value=None),
            patch.object(self.composer, "_build_extensions_services", return_value={}),
        ):
            self.composer.write_docker_compose(paths, meta)
            self.assertTrue(mock_yaml.called)
            compose = mock_yaml.call_args[0][0]
            self.assertIn("kibana", compose["services"])
            kibana_service = compose["services"]["kibana"]
            self.assertTrue(kibana_service["image"].startswith("kibana:"))
            self.assertIn(
                "ELASTICSEARCH_HOSTS=http://proj-liferay:9200",
                kibana_service["environment"],
            )
            self.assertIn("5601:5601", kibana_service["ports"])

    @patch("ldm_core.handlers.composer.dict_to_yaml")
    @patch("ldm_core.utils.safe_write_text")
    def test_search_kibana_enabled_shared(self, mock_write, mock_yaml):
        paths = {
            "root": Path(f"{TEST_TMP_ROOT}/proj"),
            "deploy": Path(f"{TEST_TMP_ROOT}/proj/deploy"),
            "files": Path(f"{TEST_TMP_ROOT}/proj/files"),
            "data": Path(f"{TEST_TMP_ROOT}/proj/data"),
            "configs": Path(f"{TEST_TMP_ROOT}/proj/osgi/configs"),
            "modules": Path(f"{TEST_TMP_ROOT}/proj/osgi/modules"),
            "cx": Path(f"{TEST_TMP_ROOT}/proj/osgi/client-extensions"),
            "scripts": Path(f"{TEST_TMP_ROOT}/proj/scripts"),
            "state": Path(f"{TEST_TMP_ROOT}/proj/osgi/state"),
            "logs": Path(f"{TEST_TMP_ROOT}/proj/logs"),
            "portal_log4j": Path(f"{TEST_TMP_ROOT}/proj/osgi/log4j"),
            "compose": Path(f"{TEST_TMP_ROOT}/proj/docker-compose.yml"),
        }
        meta = {
            "tag": "2026.q1.7-lts",
            "container_name": "proj",
            "search_kibana_enabled": "true",
            "search_mode": "shared",
        }

        with (
            patch.object(
                self.composer, "_build_liferay_service", return_value={"volumes": []}
            ),
            patch.object(self.composer, "_build_db_service", return_value=None),
            patch.object(self.composer, "_build_search_service", return_value=None),
            patch.object(self.composer, "_build_extensions_services", return_value={}),
        ):
            self.composer.write_docker_compose(paths, meta)
            self.assertTrue(mock_yaml.called)
            compose = mock_yaml.call_args[0][0]
            self.assertIn("kibana", compose["services"])
            kibana_service = compose["services"]["kibana"]
            self.assertIn(
                "ELASTICSEARCH_HOSTS=http://liferay-search-global:9200",
                kibana_service["environment"],
            )

    @patch("ldm_core.handlers.composer.dict_to_yaml")
    @patch("ldm_core.utils.safe_write_text")
    def test_search_kibana_disabled(self, mock_write, mock_yaml):
        paths = {
            "root": Path(f"{TEST_TMP_ROOT}/proj"),
            "deploy": Path(f"{TEST_TMP_ROOT}/proj/deploy"),
            "files": Path(f"{TEST_TMP_ROOT}/proj/files"),
            "data": Path(f"{TEST_TMP_ROOT}/proj/data"),
            "configs": Path(f"{TEST_TMP_ROOT}/proj/osgi/configs"),
            "modules": Path(f"{TEST_TMP_ROOT}/proj/osgi/modules"),
            "cx": Path(f"{TEST_TMP_ROOT}/proj/osgi/client-extensions"),
            "scripts": Path(f"{TEST_TMP_ROOT}/proj/scripts"),
            "state": Path(f"{TEST_TMP_ROOT}/proj/osgi/state"),
            "logs": Path(f"{TEST_TMP_ROOT}/proj/logs"),
            "portal_log4j": Path(f"{TEST_TMP_ROOT}/proj/osgi/log4j"),
            "compose": Path(f"{TEST_TMP_ROOT}/proj/docker-compose.yml"),
        }
        meta = {
            "tag": "2026.q1.7-lts",
            "container_name": "proj",
            "search_kibana_enabled": "false",
        }

        with (
            patch.object(
                self.composer, "_build_liferay_service", return_value={"volumes": []}
            ),
            patch.object(self.composer, "_build_db_service", return_value=None),
            patch.object(self.composer, "_build_search_service", return_value=None),
            patch.object(self.composer, "_build_extensions_services", return_value={}),
        ):
            self.composer.write_docker_compose(paths, meta)
            self.assertTrue(mock_yaml.called)
            compose = mock_yaml.call_args[0][0]
            self.assertNotIn("kibana", compose["services"])

    def test_custom_env_dict_and_string_support(self):
        paths = {
            "root": Path(f"{TEST_TMP_ROOT}/proj"),
            "deploy": Path(f"{TEST_TMP_ROOT}/proj/deploy"),
            "files": Path(f"{TEST_TMP_ROOT}/proj/files"),
            "data": Path(f"{TEST_TMP_ROOT}/proj/data"),
            "configs": Path(f"{TEST_TMP_ROOT}/proj/osgi/configs"),
            "modules": Path(f"{TEST_TMP_ROOT}/proj/osgi/modules"),
            "cx": Path(f"{TEST_TMP_ROOT}/proj/osgi/client-extensions"),
            "scripts": Path(f"{TEST_TMP_ROOT}/proj/scripts"),
            "state": Path(f"{TEST_TMP_ROOT}/proj/osgi/state"),
            "logs": Path(f"{TEST_TMP_ROOT}/proj/logs"),
            "portal_log4j": Path(f"{TEST_TMP_ROOT}/proj/osgi/log4j"),
            "compose": Path(f"{TEST_TMP_ROOT}/proj/docker-compose.yml"),
        }

        # Test Case 1: dictionary value
        meta_dict = {
            "tag": "2026.q1.7-lts",
            "container_name": "proj",
            "custom_env": {"MY_VAR": "dict_val", "OTHER": "xyz"},
            "db_type": "postgresql",
        }
        with patch.object(
            self.composer,
            "_inject_liferay_db_env",
            return_value=("postgresql", "isolated"),
        ):
            service = self.composer._build_liferay_service(
                paths, meta_dict, "proj.local", "proj", False, []
            )
        self.assertIn("MY_VAR=dict_val", service["environment"])
        self.assertIn("OTHER=xyz", service["environment"])

        # Test Case 2: string fallback
        meta_str = {
            "tag": "2026.q1.7-lts",
            "container_name": "proj",
            "custom_env": "MY_VAR=str_val,OTHER=abc",
            "db_type": "postgresql",
        }
        with patch.object(
            self.composer,
            "_inject_liferay_db_env",
            return_value=("postgresql", "isolated"),
        ):
            service_str = self.composer._build_liferay_service(
                paths, meta_str, "proj.local", "proj", False, []
            )
        self.assertIn("MY_VAR=str_val", service_str["environment"])
        self.assertIn("OTHER=abc", service_str["environment"])

    def test_rafa_project_custom_containers(self):
        import yaml

        self.manager.defaults.get.side_effect = lambda _key, default=None: default
        self.manager.args = MagicMock()
        self.manager.args.verbose = False
        paths = {
            "root": Path(f"{TEST_TMP_ROOT}/proj"),
            "deploy": Path(f"{TEST_TMP_ROOT}/proj/deploy"),
            "files": Path(f"{TEST_TMP_ROOT}/proj/files"),
            "data": Path(f"{TEST_TMP_ROOT}/proj/data"),
            "configs": Path(f"{TEST_TMP_ROOT}/proj/osgi/configs"),
            "modules": Path(f"{TEST_TMP_ROOT}/proj/osgi/modules"),
            "cx": Path(f"{TEST_TMP_ROOT}/proj/osgi/client-extensions"),
            "scripts": Path(f"{TEST_TMP_ROOT}/proj/scripts"),
            "state": Path(f"{TEST_TMP_ROOT}/proj/osgi/state"),
            "logs": Path(f"{TEST_TMP_ROOT}/proj/logs"),
            "portal_log4j": Path(f"{TEST_TMP_ROOT}/proj/osgi/log4j"),
            "compose": Path(f"{TEST_TMP_ROOT}/proj/docker-compose.yml"),
        }
        config = {
            "container_name": "ldm-rafa-project",
            "tag": "2025.q1.0-lts",
            "db_type": "postgresql",
            "host_name": "rafa-project.localhost",
            "ssl": True,
            "search_kibana_enabled": True,
            "custom_containers": [
                {
                    "service_name": "wp-db",
                    "image": "mysql:8.0",
                    "environment": [
                        "MYSQL_ROOT_PASSWORD=wordpress_root_password",
                        "MYSQL_DATABASE=wordpress",
                        "MYSQL_USER=wordpress_user",
                        "MYSQL_PASSWORD=wordpress_password",
                    ],
                    "volumes": ["wp_db_data:/var/lib/mysql"],
                },
                {
                    "service_name": "wordpress",
                    "image": "wordpress:latest",
                    "depends_on": ["wp-db"],
                    "ports": ["8090:80"],
                    "environment": [
                        "WORDPRESS_DB_HOST=wp-db:3306",
                        "WORDPRESS_DB_USER=wordpress_user",
                        "WORDPRESS_DB_PASSWORD=wordpress_password",
                        "WORDPRESS_DB_NAME=wordpress",
                    ],
                    "subdomain": "wordpress",
                    "volumes": ["wp_data:/var/www/html"],
                },
                {
                    "service_name": "cx-spring-boot",
                    "image": "liferay-cx-crawler:latest",
                    "depends_on": ["wordpress"],
                    "ports": ["58081:58081"],
                    "environment": [
                        "COM_LIFERAY_LXC_DXP_DOMAINS=liferay:8080",
                        "COM_LIFERAY_LXC_DXP_MAINDOMAIN=liferay:8080",
                        "ELASTICSEARCH_HOSTS=http://liferay-search-global:9200",
                    ],
                },
            ],
        }

        with patch("ldm_core.utils.safe_write_text") as mock_write:
            self.composer.write_docker_compose(paths, config)
            compose_data = yaml.safe_load(mock_write.call_args[0][1])
            services = compose_data["services"]

            # 1. Assert namespaced DB service and dependency mapping
            self.assertIn("ldm-rafa-project-db", services)
            self.assertEqual(services["ldm-rafa-project-db"]["image"], "postgres:13.10")
            self.assertIn("ldm-rafa-project-db", services["liferay"]["depends_on"])

            # 2. Assert Liferay JDBC connection URL points directly to namespaced DB host in portal-ext.properties
            db_call = next(
                call
                for call in self.manager.config.update_portal_ext.call_args_list
                if "jdbc.default.url" in call[0][1]
            )
            db_updates = db_call[0][1]
            self.assertEqual(
                db_updates["jdbc.default.url"],
                "jdbc:postgresql://ldm-rafa-project-db:5432/lportal",
            )

            # 3. Assert Custom Containers are successfully generated
            self.assertIn("wp-db", services)
            self.assertEqual(services["wp-db"]["image"], "mysql:8.0")

            self.assertIn("wordpress", services)
            self.assertEqual(services["wordpress"]["image"], "wordpress:latest")
            self.assertEqual(services["wordpress"]["ports"], ["8090:80"])
            self.assertIn("wp-db", services["wordpress"]["depends_on"])

            self.assertIn("cx-spring-boot", services)
            self.assertEqual(
                services["cx-spring-boot"]["image"], "liferay-cx-crawler:latest"
            )
            self.assertEqual(services["cx-spring-boot"]["ports"], ["58081:58081"])
            self.assertIn("wordpress", services["cx-spring-boot"]["depends_on"])

            # 4. Assert Kibana is enabled
            self.assertIn("kibana", services)
            self.assertEqual(services["kibana"]["image"], "kibana:7.17.24")


if __name__ == "__main__":
    unittest.main()


class TestVolumeOwnershipLabels(unittest.TestCase):
    """LDM-#1267: named volumes must carry ownership labels.

    Without them a volume is anonymous as to origin, so nothing can tell an
    abandoned LDM volume from a third-party one -- which is why `ldm prune`
    had no safe way to reclaim them and fell back to a no-op (#1266).
    """

    def test_role_classifies_by_destructiveness(self):
        from ldm_core.handlers.composer import _volume_role

        self.assertEqual("data", _volume_role("proj-data"))
        self.assertEqual("state", _volume_role("proj-state"))
        # `<project>-db-db-data` ends in -data and must classify as the
        # destructive role, not fall through to something sweepable.
        self.assertEqual("data", _volume_role("proj-db-db-data"))

    def test_unrecognised_volume_is_not_treated_as_disposable(self):
        """A new suffix must default to the safe side, never to 'state'."""
        from ldm_core.handlers.composer import _volume_role

        for name in ("proj-logs", "proj-cache", "something-else", ""):
            self.assertEqual(
                "unknown",
                _volume_role(name),
                f"{name!r} must not be classified as disposable by omission",
            )

    def test_volume_definition_carries_ownership_labels(self):
        from ldm_core.handlers.composer import _named_volume_definition

        spec = _named_volume_definition("proj-data", "proj")

        # LDM-424: explicit name must survive alongside the new labels.
        self.assertEqual("proj-data", spec["name"])
        self.assertEqual(
            {
                "com.liferay.ldm.project": "proj",
                "com.liferay.ldm.managed": "true",
                "com.liferay.ldm.role": "data",
            },
            spec["labels"],
        )

    def test_volume_definition_matches_service_label_convention(self):
        """Volume labels must use the same keys services already get."""
        from ldm_core.handlers.composer import _named_volume_definition

        labels = _named_volume_definition("proj-state", "proj")["labels"]
        self.assertEqual("proj", labels["com.liferay.ldm.project"])
        self.assertEqual("true", labels["com.liferay.ldm.managed"])
        self.assertEqual("state", labels["com.liferay.ldm.role"])


class TestSharedDatabaseNameCasing(unittest.TestCase):
    """LDM-#1354: a capitalised project must get a lowercase shared database.

    PostgreSQL folds an unquoted `CREATE DATABASE`, so a mixed-case JDBC URL
    named a database that could not exist -- `FATAL: database
    "lportal_MyProject" does not exist` -- while the existence check compared a
    quoted literal that never matched, making every run re-attempt the create
    and the second run die.
    """

    PATHS_KEYS = (
        "deploy",
        "files",
        "data",
        "configs",
        "modules",
        "cx",
        "scripts",
        "state",
        "logs",
        "portal_log4j",
        "ce_dir",
    )

    def setUp(self):
        self.manager = MockComposerManager()
        from ldm_core.handlers.composer import ComposerService

        self.composer = ComposerService(self.manager)
        self.manager.defaults.get.side_effect = lambda _key, default=None: default

    def _paths(self):
        root = Path("/tmp/MyProject")
        paths = {"root": root}
        paths.update({k: root / k for k in self.PATHS_KEYS})
        return paths

    def _jdbc_url(self, db_type, project_name="MyProject"):
        meta = {
            "tag": "2026.q1.7-lts",
            "container_name": project_name,
            "db_type": db_type,
            "database_mode": "shared",
        }
        self.composer._build_liferay_service(
            self._paths(), meta, "localhost", project_name, False, None
        )
        for call in self.manager.config.update_portal_ext.call_args_list:
            args = call[0]
            if (
                len(args) > 1
                and isinstance(args[1], dict)
                and "jdbc.default.url" in args[1]
            ):
                return args[1]["jdbc.default.url"]
        self.fail("no jdbc.default.url was written")
        return ""

    def test_postgresql_shared_url_is_lowercase(self):
        url = self._jdbc_url("postgresql")
        self.assertIn("/lportal_myproject", url)
        self.assertNotIn("MyProject", url)

    def test_mariadb_shared_url_is_lowercase(self):
        url = self._jdbc_url("mysql")
        self.assertIn("/lportal_myproject", url)
        self.assertNotIn("MyProject", url)

    def test_a_transcoded_name_is_lowercased_in_the_url(self):
        url = self._jdbc_url("postgresql", project_name="Saarbrücken")
        self.assertIn("/lportal_saarbruecken", url)

    def test_isolated_mode_still_uses_the_constant(self):
        """The project name must not leak into the isolated database name."""
        meta = {
            "tag": "2026.q1.7-lts",
            "container_name": "MyProject",
            "db_type": "postgresql",
        }
        self.composer._build_liferay_service(
            self._paths(), meta, "localhost", "MyProject", False, None
        )
        url = None
        for call in self.manager.config.update_portal_ext.call_args_list:
            args = call[0]
            if (
                len(args) > 1
                and isinstance(args[1], dict)
                and "jdbc.default.url" in args[1]
            ):
                url = args[1]["jdbc.default.url"]
                break
        self.assertIsNotNone(url)
        assert url is not None
        self.assertIn("/lportal", url)
        self.assertNotIn("lportal_", url)


class TestSharedDbModeFromCliFlag(unittest.TestCase):
    """LDM-#1359: the CLI flag path, which no test covered.

    Existing tests set `database_mode` in **meta**, which both call sites read,
    so they passed while the flag was broken. The flag lands in **args**, and
    only `_build_db_service` consulted it -- `_inject_liferay_db_env` did not.
    The two then disagreed within one run: no database service was emitted, yet
    `depends_on: <project>-db` remained and the isolated JDBC URL was written,
    so `docker compose config` rejected the file for every project.
    """

    PATHS_KEYS = (
        "deploy",
        "files",
        "data",
        "configs",
        "modules",
        "cx",
        "scripts",
        "state",
        "logs",
        "portal_log4j",
        "ce_dir",
    )

    def setUp(self):
        self.manager = MockComposerManager()
        from ldm_core.handlers.composer import ComposerService

        self.composer = ComposerService(self.manager)
        self.manager.defaults.get.side_effect = lambda _key, default=None: default
        # The flag, on args only -- deliberately NOT in meta.
        self.manager.args.database_mode = "shared"

    def _paths(self):
        root = Path("/tmp/MixedCase")
        paths = {"root": root}
        paths.update({k: root / k for k in self.PATHS_KEYS})
        return paths

    def _meta(self):
        return {
            "tag": "2026.q1.7-lts",
            "container_name": "MixedCase",
            "db_type": "postgresql",
        }

    def test_no_service_is_depended_on_that_does_not_exist(self):
        """The #1359 failure exactly: 'depends on undefined service'."""
        service = self.composer._build_liferay_service(
            self._paths(), self._meta(), "localhost", "MixedCase", False, None
        )
        db_service = self.composer._build_db_service(self._meta(), "MixedCase")

        defined = {"liferay"}
        if db_service:
            defined.add("MixedCase-db")

        for dep in service.get("depends_on") or []:
            self.assertIn(
                dep,
                defined,
                f"liferay depends on undefined service {dep!r} -- compose will refuse the file",
            )

    def test_the_jdbc_url_is_the_shared_one(self):
        """The flag must reach the URL, not just the service list."""
        self.composer._build_liferay_service(
            self._paths(), self._meta(), "localhost", "MixedCase", False, None
        )
        url = None
        for call in self.manager.config.update_portal_ext.call_args_list:
            args = call[0]
            if (
                len(args) > 1
                and isinstance(args[1], dict)
                and "jdbc.default.url" in args[1]
            ):
                url = args[1]["jdbc.default.url"]
                break
        self.assertIsNotNone(url)
        assert url is not None
        self.assertIn("liferay-db-global", url)
        self.assertIn("lportal_mixedcase", url)
        self.assertNotIn("MixedCase-db", url)

    def test_meta_still_wins_when_args_are_absent(self):
        """The pre-existing meta path must keep working."""
        self.manager.args.database_mode = None
        meta = self._meta()
        meta["database_mode"] = "shared"
        self.assertIsNone(self.composer._build_db_service(meta, "MixedCase"))

    def test_isolated_still_emits_the_database_service_and_its_dependency(self):
        """Guard against over-reach: the isolated path must be untouched."""
        self.manager.args.database_mode = "isolated"
        service = self.composer._build_liferay_service(
            self._paths(), self._meta(), "localhost", "MixedCase", False, None
        )
        self.assertIsNotNone(self.composer._build_db_service(self._meta(), "MixedCase"))
        self.assertIn("MixedCase-db", service.get("depends_on") or [])


class TestSharedDbModeWithMysql(unittest.TestCase):
    """LDM-#1361: shared mode with MySQL/MariaDB.

    Between #1360 and #1361 this combination was refused outright, because
    `_inject_liferay_db_env` emitted `jdbc:mariadb://liferay-db-global:3306/`
    -- the MySQL port of a PostgreSQL container -- so it could never connect
    (#1357). The engine now resolves its own global container.
    """

    PATHS_KEYS = TestSharedDbModeFromCliFlag.PATHS_KEYS

    def setUp(self):
        self.manager = MockComposerManager()
        from ldm_core.handlers.composer import ComposerService

        self.composer = ComposerService(self.manager)
        self.manager.defaults.get.side_effect = lambda _key, default=None: default
        self.manager.args.database_mode = "shared"

    def _paths(self):
        root = Path("/tmp/MixedCase")
        paths = {"root": root}
        paths.update({k: root / k for k in self.PATHS_KEYS})
        return paths

    def _meta(self, db_type="mysql"):
        return {
            "tag": "2026.q1.7-lts",
            "container_name": "MixedCase",
            "db_type": db_type,
        }

    def _url(self, db_type="mysql"):
        self.composer._build_liferay_service(
            self._paths(), self._meta(db_type), "localhost", "MixedCase", False, None
        )
        for call in self.manager.config.update_portal_ext.call_args_list:
            args = call[0]
            if (
                len(args) > 1
                and isinstance(args[1], dict)
                and "jdbc.default.url" in args[1]
            ):
                return args[1]["jdbc.default.url"]
        return None

    def test_the_url_targets_the_mysql_global_not_the_postgres_one(self):
        """The #1357 defect, asserted directly."""
        url = self._url("mysql")
        self.assertIsNotNone(url)
        assert url is not None
        self.assertIn("liferay-db-mysql-global:3306", url)
        self.assertNotIn("liferay-db-global:", url)

    def test_mariadb_resolves_the_same_global(self):
        url = self._url("mariadb")
        self.assertIsNotNone(url)
        assert url is not None
        self.assertIn("liferay-db-mysql-global:3306", url)

    def test_the_derived_database_name_is_lowercase(self):
        """MySQL is case-sensitive on Linux, so #1354's contract matters here too."""
        url = self._url("mysql")
        assert url is not None
        db_part = url.split("/")[-1].split("?")[0]
        self.assertEqual("lportal_mixedcase", db_part)

    def test_no_database_service_is_emitted_and_nothing_depends_on_one(self):
        """The #1359 signature: compose refuses a dangling depends_on."""
        meta = self._meta("mysql")
        self.assertIsNone(self.composer._build_db_service(meta, "MixedCase"))
        service = self.composer._build_liferay_service(
            self._paths(), meta, "localhost", "MixedCase", False, None
        )
        for dep in service.get("depends_on") or []:
            self.assertEqual("liferay", dep)

    def test_isolated_mysql_is_untouched(self):
        """Guard against over-reach: isolated MySQL already worked."""
        self.manager.args.database_mode = "isolated"
        url = self._url("mysql")
        assert url is not None
        self.assertIn("MixedCase-db:3306/lportal", url)
        self.assertNotIn("global", url)


class TestOsgiConfigsMount(unittest.TestCase):
    """LDM-#1364: <project>/osgi/configs must reach /opt/liferay/osgi/configs.

    `df59dea6` ("isolate configuration volumes", v2.7.2) removed both this and
    the osgi/modules mount; `57fd4b9f` restored modules and this was
    overlooked. Nothing a user placed in `osgi/configs` reached Liferay from
    v2.7.2 onwards -- invisible because seven code paths still read the
    directory and branch on it, including `run.py`'s "Custom Elasticsearch OSGi
    configs detected" message.
    """

    PATHS_KEYS = (
        "deploy",
        "files",
        "data",
        "configs",
        "modules",
        "cx",
        "scripts",
        "state",
        "logs",
        "portal_log4j",
        "ce_dir",
        "routes",
    )

    def setUp(self):
        self.manager = MockComposerManager()
        from ldm_core.handlers.composer import ComposerService

        self.composer = ComposerService(self.manager)
        self.manager.defaults.get.side_effect = lambda _key, default=None: default

    def _volumes(self):
        root = Path(f"{TEST_TMP_ROOT}/proj")
        paths = {"root": root}
        paths.update({k: root / k for k in self.PATHS_KEYS})
        meta = {
            "tag": "2026.q1.7-lts",
            "container_name": "proj",
            "db_type": "postgresql",
        }
        service = self.composer._build_liferay_service(
            paths, meta, "localhost", "proj", False, None
        )
        return service.get("volumes") or []

    def test_osgi_configs_is_mounted(self):
        targets = [v.split(":")[1] for v in self._volumes() if ":" in v]
        self.assertIn(
            "/opt/liferay/osgi/configs",
            targets,
            "osgi/configs is not mounted, so OSGi .config files never reach Liferay",
        )

    def test_it_maps_the_projects_own_configs_directory(self):
        mount = next(
            v for v in self._volumes() if v.split(":")[1] == "/opt/liferay/osgi/configs"
        )
        self.assertTrue(
            mount.startswith(f"{TEST_TMP_ROOT}/proj/configs:"),
            f"osgi/configs maps from {mount.split(':')[0]!r}, expected the project's configs path",
        )

    def test_the_sibling_osgi_mounts_are_still_present(self):
        """Guard: the same commit removed modules too. Do not lose one again."""
        targets = [v.split(":")[1] for v in self._volumes() if ":" in v]
        for expected in (
            "/opt/liferay/osgi/modules",
            "/opt/liferay/osgi/client-extensions",
            "/mnt/liferay/files",
        ):
            self.assertIn(expected, targets)


class TestSharedSearchOsgiConfig(unittest.TestCase):
    """LDM-#1353: shared search is configured by an OSGi .config, not env vars.

    The `LIFERAY_ELASTICSEARCH*` variables LDM emits do not reach Liferay:
    `indexNamePrefix`, `productionModeEnabled` and the sidecar toggle are OSGi
    configuration on
    `com.liferay.portal.search.elasticsearch{N}.configuration.ElasticsearchConfiguration`,
    while `LIFERAY_*` maps to portal properties. Measured on a running project:
    env vars alone left the global cluster empty for 360s and Liferay started
    its embedded sidecar; the same values in a .config produced indices
    immediately with no sidecar.
    """

    PATHS_KEYS = (
        "deploy",
        "files",
        "data",
        "configs",
        "modules",
        "cx",
        "scripts",
        "state",
        "logs",
        "portal_log4j",
        "ce_dir",
        "routes",
    )

    def setUp(self):
        self.manager = MockComposerManager()
        from ldm_core.handlers.composer import ComposerService

        self.composer = ComposerService(self.manager)
        self.manager.defaults.get.side_effect = lambda _key, default=None: default
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "proj"
        self.root.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def _paths(self):
        paths = {"root": self.root}
        paths.update({k: self.root / k for k in self.PATHS_KEYS})
        return paths

    def _build(self, project_name="MixedCase", tag="2026.q1.12-lts"):
        meta = {
            "tag": tag,
            "container_name": project_name,
            "db_type": "postgresql",
            "use_shared_search": "true",
        }
        self.composer._build_liferay_service(
            self._paths(), meta, "localhost", project_name, False, None
        )
        return self.root / "configs"

    def test_the_config_is_written_for_shared_search(self):
        configs = self._build()
        written = list(configs.glob("*.config"))
        self.assertEqual(1, len(written), f"expected one .config, got {written}")
        self.assertIn("elasticsearch8", written[0].name)

    def test_it_carries_the_cluster_and_prefix(self):
        configs = self._build()
        body = next(configs.glob("*.config")).read_text()
        self.assertIn('productionModeEnabled=B"true"', body)
        self.assertIn(
            'networkHostAddresses=["http://liferay-search-global:9200"]', body
        )
        # Lowercased at source by `search_index_prefix` -- Liferay lowercases it
        # anyway, and writing it lowercase keeps what LDM records identical to
        # what Liferay uses.
        self.assertIn('indexNamePrefix="ldm-mixedcase-"', body)

    def test_an_older_tag_gets_the_es7_pid(self):
        """The filename is the PID; ES7 and ES8 are different services.

        `parse_version` is pinned explicitly: the mock manager's default returns
        a MagicMock, which compares truthy against the (2024, 1, 0) threshold
        and would make this assert the mock rather than the branch.
        """
        self.manager.parse_version = MagicMock(return_value=(7, 4, 13))
        configs = self._build(tag="7.4.13-u108")
        self.assertIn("elasticsearch7", next(configs.glob("*.config")).name)

    def test_nothing_is_written_when_search_is_not_shared(self):
        """Guard against over-reach -- and against clobbering a user's own
        config on the `--search-mode remote` path, where that file IS the
        mechanism."""
        meta = {
            "tag": "2026.q1.12-lts",
            "container_name": "proj",
            "db_type": "postgresql",
            "use_shared_search": "false",
        }
        self.composer._build_liferay_service(
            self._paths(), meta, "localhost", "proj", False, None
        )
        configs = self.root / "configs"
        self.assertEqual([], list(configs.glob("*.config")) if configs.exists() else [])


class TestProjectUuidLabels(unittest.TestCase):
    """LDM-#1395: Docker ownership labels carry the project UUID.

    The name label is only as stable as the name: two projects sharing a name
    share the label entirely, and a renamed project's resources keep the old one
    and belong to nothing.
    """

    UUID = "1234abcd-0000-4444-8888-99990000ffff"

    def _compose(self, with_uuid=True):
        import yaml

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for d in ("files", "deploy", "data", "logs", "osgi/configs", "osgi/state"):
                (root / d).mkdir(parents=True, exist_ok=True)
            from ldm_core.manager import LiferayManager

            manager = LiferayManager(MagicMock())
            paths = manager.setup_paths(root)
            meta = {
                "container_name": "labeltest",
                "tag": "2026.q1.4",
                "host_name": "localhost",
                "db_type": "postgresql",
                "port": 8080,
            }
            if with_uuid:
                meta["uuid"] = self.UUID
            with patch.object(manager, "run_command"):
                manager.composer.write_docker_compose(paths, meta)
            return yaml.safe_load(paths["compose"].read_text())

    def test_every_service_is_labelled_with_the_uuid(self):
        compose = self._compose()
        self.assertTrue(compose["services"], "expected at least one service")
        for name, svc in compose["services"].items():
            labels = [str(x) for x in svc.get("labels", [])]
            self.assertIn(
                f"com.liferay.ldm.project.uuid={self.UUID}",
                labels,
                f"service '{name}' is not labelled with the project UUID",
            )

    def test_every_named_volume_is_labelled_with_the_uuid(self):
        compose = self._compose()
        volumes = compose.get("volumes") or {}
        self.assertTrue(volumes, "expected at least one named volume")
        for vol_name, vol in volumes.items():
            self.assertEqual(
                self.UUID,
                (vol or {}).get("labels", {}).get("com.liferay.ldm.project.uuid"),
                f"volume '{vol_name}' is not labelled with the project UUID",
            )

    def test_the_name_label_is_kept(self):
        """It is what a human reads in `docker ps`; removing it would also break
        anything filtering on it today."""
        compose = self._compose()
        for svc in compose["services"].values():
            labels = [str(x) for x in svc.get("labels", [])]
            self.assertTrue(
                any(x.startswith("com.liferay.ldm.project=") for x in labels)
            )

    def test_a_project_without_a_uuid_emits_no_uuid_label(self):
        """Pre-#1395 projects must not gain an empty label."""
        compose = self._compose(with_uuid=False)
        for svc in compose["services"].values():
            labels = [str(x) for x in svc.get("labels", [])]
            self.assertFalse([x for x in labels if "project.uuid" in x])
        for vol in (compose.get("volumes") or {}).values():
            self.assertNotIn(
                "com.liferay.ldm.project.uuid", (vol or {}).get("labels", {})
            )


class TestSharedDatabaseJdbcResolution(unittest.TestCase):
    """Driver and dialect must both track the tag (LDM-#1361).

    The PostgreSQL branch resolved both from `compatibility.json`. The MySQL
    branch resolved the driver but hardcoded
    `org.hibernate.dialect.MariaDB103Dialect`, while the mapping returns
    `MySQL8Dialect` for older tag ranges -- pairing a MySQL driver with a
    MariaDB dialect.

    A project pointed at the shared database must be configured for the engine
    actually running it, and "actually" is decided by the tag.
    """

    def test_mysql_driver_and_dialect_agree_across_tag_ranges(self):
        from ldm_core.utils import resolve_dependency_version

        cases = {
            "2026.q1.7-lts": (
                "org.mariadb.jdbc.Driver",
                "org.hibernate.dialect.MariaDB103Dialect",
            ),
            "2024.q1.1": (
                "com.mysql.cj.jdbc.Driver",
                "org.hibernate.dialect.MySQL8Dialect",
            ),
        }
        for tag, (want_driver, want_dialect) in cases.items():
            self.assertEqual(
                want_driver, resolve_dependency_version(tag, "jdbc_driver_mysql")
            )
            self.assertEqual(
                want_dialect,
                resolve_dependency_version(tag, "jdbc_dialect_mysql"),
                f"{tag}: the mapping and the driver must describe the same engine",
            )

    def test_the_composer_reads_the_dialect_rather_than_hardcoding_it(self):
        """Guards the fix itself, not just the mapping."""
        from pathlib import Path

        src = Path(__file__).resolve().parents[1] / "handlers" / "composer.py"
        text = src.read_text()
        self.assertIn(
            'resolve_dependency_version(tag, "jdbc_dialect_mysql")',
            text,
            "the MySQL dialect is hardcoded again; an older tag would then be "
            "given a MariaDB dialect alongside a MySQL driver (LDM-#1361).",
        )


class TestTheLiferayHealthcheckIsPatientEnough(unittest.TestCase):
    """LDM-#2050: compose was killing a Liferay that was still working.

    LDM wrote no healthcheck for the liferay service, so it inherited the
    `liferay/dxp` image's: `StartPeriod 10s`, `Interval 4s`, and no `Retries`
    -- so Docker's default of 3 applies and **twelve seconds of
    unresponsiveness marks the container unhealthy**.

    A portal that is busy is not a portal that is dead. Site initialisation
    blocks request serving for longer than that routinely: a reported run was
    killed twenty seconds after logging `addLayoutPageTemplates took 7156 ms`,
    with no errors in its console at all. `depends_on: service_healthy` aborts
    on unhealthy, so compose took the stack down and the message blamed
    Liferay.

    The numbers are asserted against the things they were DERIVED from rather
    than written out as literals, so the derivation cannot quietly rot into a
    magic constant:

    * `start_period` must match `_wait_for_ready`'s own boot budget. A
      healthcheck declaring death at 22s contradicts the thing LDM itself
      waits 600s for.
    * `retries` must match what LDM already writes for the database
      healthcheck -- the same patience, chosen once.

    `start_period` is not a timeout: a failure during it does not count toward
    retries, and a success marks the container healthy immediately, so this
    costs a fast boot nothing.
    """

    def setUp(self):
        self.manager = MockComposerManager()
        self.composer = ComposerService(self.manager)
        self.environ_patcher = patch.dict("os.environ", {"GITHUB_ACTIONS": "false"})
        self.environ_patcher.start()
        self.addCleanup(self.environ_patcher.stop)
        # Without this, target resolution reaches a real ~/.ldmrc and can try
        # a real SSH round trip to build a compose file in a unit test -- the
        # same reason the class above patches it.
        from ldm_core.config import TargetNode

        self.target_patcher = patch(
            "ldm_core.config.get_active_target",
            return_value=TargetNode(name="local", host="localhost", is_default=True),
        )
        self.target_patcher.start()
        self.addCleanup(self.target_patcher.stop)
        # A bare MagicMock scan puts un-serialisable objects in the compose.
        # This class is about the liferay service, so: no extensions.
        self.manager.workspace.scan_client_extensions.return_value = []
        self.manager.workspace.scan_custom_containers.return_value = []
        # The log-rotation size comes from config and would otherwise land in
        # the compose as a MagicMock, which yaml cannot serialise.
        self.manager.defaults.get.return_value = "10m"

    def _liferay_service(self):
        return self._compose()["services"]["liferay"]

    def _compose(self):
        import yaml

        # The same paths/config shape the passing compose tests in this module
        # use. A hand-rolled subset leaves the mock manager filling gaps with
        # MagicMocks, which yaml cannot serialise.
        paths = {
            "root": Path(f"{TEST_TMP_ROOT}/hc"),
            "deploy": Path(f"{TEST_TMP_ROOT}/hc/deploy"),
            "files": Path(f"{TEST_TMP_ROOT}/hc/files"),
            "data": Path(f"{TEST_TMP_ROOT}/hc/data"),
            "configs": Path(f"{TEST_TMP_ROOT}/hc/osgi/configs"),
            "modules": Path(f"{TEST_TMP_ROOT}/hc/osgi/modules"),
            "cx": Path(f"{TEST_TMP_ROOT}/hc/osgi/client-extensions"),
            "scripts": Path(f"{TEST_TMP_ROOT}/hc/scripts"),
            "state": Path(f"{TEST_TMP_ROOT}/hc/osgi/state"),
            "logs": Path(f"{TEST_TMP_ROOT}/hc/logs"),
            "portal_log4j": Path(f"{TEST_TMP_ROOT}/hc/osgi/log4j"),
            "compose": Path(f"{TEST_TMP_ROOT}/hc/docker-compose.yml"),
        }
        config = {
            "container_name": "ldm-hc-test",
            "tag": "2025.q1.0-lts",
            "db_type": "postgresql",
            "host_name": "hc-test.localhost",
        }
        with patch("ldm_core.utils.safe_write_text") as mock_write:
            self.composer.write_docker_compose(paths, config)
            return yaml.safe_load(mock_write.call_args[0][1])

    def test_the_liferay_service_has_a_healthcheck_at_all(self):
        self.assertIn(
            "healthcheck",
            self._liferay_service(),
            "the liferay service inherits the image's 10s start period and "
            "3 retries, which kills a working portal (LDM-#2050)",
        )

    def test_the_start_period_matches_ldms_own_boot_budget(self):
        import inspect

        from ldm_core.runtime.readiness import ReadinessService

        budget = (
            inspect.signature(ReadinessService._wait_for_ready)
            .parameters["timeout"]
            .default
        )
        self.assertEqual(
            f"{budget}s",
            self._liferay_service()["healthcheck"]["start_period"],
            "the healthcheck's patience must match the budget _wait_for_ready "
            "already allows; a healthcheck that gives up first contradicts it",
        )

    def test_retries_match_the_database_healthcheck(self):
        """The same patience, chosen once rather than twice."""
        compose = self._compose()
        db = next(
            svc
            for name, svc in compose["services"].items()
            if name != "liferay" and "healthcheck" in svc and "db" in name
        )
        self.assertEqual(
            db["healthcheck"]["retries"],
            compose["services"]["liferay"]["healthcheck"]["retries"],
        )

    def test_healthy_still_means_what_liferay_says_it_means(self):
        """Only the patience is ours. Redefining the probe would be us
        deciding what a working portal is, which is not our call."""
        test = self._liferay_service()["healthcheck"]["test"]
        self.assertIn("/c/portal/layout", " ".join(test))

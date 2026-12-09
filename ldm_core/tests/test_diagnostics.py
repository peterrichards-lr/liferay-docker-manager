import json
import typing
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

from ldm_core.constants import VERSION
from ldm_core.diagnostics.doctor import (
    DoctorRunner,
    _check_container_health_logs,
    _check_docker_creds,
    _check_docker_resources,
    _check_elasticsearch_watermarks,
    _check_lcp_cli,
    _check_liferay_health_logs,
    _check_openssl,
    _verify_dependency_integrity,
    check_mkcert,
    validate_lcp_json,
    validate_properties_file,
)
from ldm_core.handlers.base import BaseHandler
from ldm_core.handlers.composer import ComposerService
from ldm_core.handlers.diagnostics import DiagnosticsService
from ldm_core.tests.tmproot import TEST_TMP_ROOT


class MockArgs:
    def __init__(self):
        self.project = None
        self.search = False
        self.all = False
        self.bundle = False
        self.fix = False
        self.detailed = False
        self.clean_hosts = False
        self.seeds = False
        self.samples = False
        self.slug = False
        self.skip_project = False


class MockDiagManager(BaseHandler):
    def __init__(self):
        self.verbose = False
        self.non_interactive = True
        self.dry_run = False
        self.target: str | None = None
        self.args = MockArgs()
        self.diagnostics = DiagnosticsService(self)
        self.cloud = MagicMock()
        self.assets = MagicMock()
        self.config = MagicMock()
        self.license = MagicMock()
        self.license.check_license_health = MagicMock(return_value=("OK", True, []))
        # The doctor licence check resolves the image as the composer does
        # (LDM-#2443), so a CE project with a bare tag is not reported Missing.
        self.composer = ComposerService(self)

    def detect_project_path(
        self, project_id=None, for_init=False, fatal=True, interactive=True
    ):
        return Path(f"/tmp/{project_id}") if project_id else Path("/tmp/default")

    def read_meta(self, *args, **kwargs):
        return {"tag": "2026.q1.4-lts", "env_args": []}

    def find_dxp_roots(self, *args, **kwargs):
        return [{"path": Path("/tmp/p1")}, {"path": Path("/tmp/p2")}]

    def require_compose(self, *args, **kwargs):
        return True

    def parse_version(self, tag):
        return (2024, 1, 0)

    def get_common_dir(self, project_path=None):
        return Path("/tmp/common")

    def setup_paths(self, project_path):
        return {"root": project_path}

    def run_command(self, cmd, *args, **kwargs):
        return ""

    def safe_rmtree(self, path):
        pass

    def check_docker(self):
        return True


class TestDiagnostics(unittest.TestCase):
    def setUp(self):
        self.manager = MockDiagManager()

        # Isolate every test in this class from the tester's REAL ~/.ldmrc
        # persisted default target -- get_docker_cmd_prefix() always calls
        # get_active_target() even for a falsy target_name (see PR #1150).
        from ldm_core.config import TargetNode

        self.active_target_patcher = patch("ldm_core.docker_service.get_active_target")
        self.mock_active_target = self.active_target_patcher.start()
        self.mock_active_target.return_value = TargetNode(
            name="local", host="localhost", is_default=True
        )
        self.addCleanup(self.active_target_patcher.stop)

    @patch("ldm_core.diagnostics.doctor._get_env_info")
    @patch("ldm_core.diagnostics.doctor.DoctorRunner")
    def test_cmd_doctor_calls_runner(self, mock_runner, mock_env):
        mock_env.return_value = ("arch", "os", "provider", "mount")
        self.manager.diagnostics.cmd_doctor()
        self.assertTrue(mock_runner.called)

    def test_doctor_runner_add_hint(self):
        runner = DoctorRunner(self.manager.diagnostics)
        runner.add_hint("test hint", "http://doc")
        self.assertEqual(len(runner.hints), 1)
        self.assertEqual(runner.hints[0]["text"], "test hint")

    def test_doctor_runner_check_openssl(self):
        with patch("ldm_core.diagnostics.doctor.run_command") as mock_run:
            mock_run.return_value = "OpenSSL 3.0.0"
            res, ok = _check_openssl(
                self.manager.diagnostics,
            )
            self.assertTrue(ok)
            self.assertEqual(res, "OpenSSL 3.0.0")

    def test_doctor_runner_check_lcp_cli(self):
        with (
            patch("shutil.which", return_value="/usr/bin/lcp"),
            patch.object(
                self.manager.cloud, "_is_cloud_authenticated", return_value=(True, "OK")
            ),
        ):
            res, ok = _check_lcp_cli(
                self.manager.diagnostics,
            )
            self.assertTrue(ok)
            self.assertEqual(res, "Logged In")

    def test_doctor_runner_check_docker_resources(self):
        docker_info_raw = '{"NCPU": 8, "MemTotal": 17179869184}'
        results = _check_docker_resources(self.manager.diagnostics, docker_info_raw)
        self.assertTrue(any("Docker CPUs" in r[0] for r in results))
        self.assertTrue(any("Docker Memory" in r[0] for r in results))

    @patch("ldm_core.diagnostics.doctor.run_command")
    @patch("subprocess.run")
    @patch("shutil.which")
    @patch("ldm_core.utils.get_compose_cmd", return_value="/usr/bin/docker-compose")
    def test_check_docker_runtime(self, mock_comp, mock_which, mock_sub_run, mock_run):
        mock_which.side_effect = lambda x: "/usr/bin/" + x

        mock_res = MagicMock()
        mock_res.returncode = 0
        mock_res.stdout = "24.0.0"
        mock_sub_run.return_value = mock_res

        mock_run.side_effect = [
            "default",  # docker context show
            "docker-compose version 2.20.0",  # docker-compose version (if called)
            '{"NCPU": 4, "MemTotal": 8589934592}',  # docker info
        ]

        runner = DoctorRunner(self.manager.diagnostics)
        runner._check_docker_runtime()
        self.assertTrue(any("Docker Engine" in r[0] for r in runner.results))
        self.assertTrue(any("Docker Compose" in r[0] for r in runner.results))

    @patch("ldm_core.config.get_active_target")
    @patch("subprocess.run")
    @patch("shutil.which")
    def test_check_docker_runtime_redirects_to_remote_node(
        self, mock_which, mock_sub_run, mock_target
    ):
        """LDM-#1090: 'ldm system doctor --node node-a' used to report this
        machine's local Docker/Colima info, ignoring --node entirely. The
        Docker Engine/Context/Provider lines must reflect the resolved
        remote target instead."""
        from ldm_core.config import TargetNode

        mock_which.side_effect = lambda x: "/usr/bin/" + x
        mock_target.return_value = TargetNode(name="node-a", host="34.1.1.1")

        mock_res = MagicMock()
        mock_res.returncode = 0
        mock_res.stdout = "24.0.0"
        mock_sub_run.return_value = mock_res

        self.manager.target = "node-a"
        with patch.object(self.manager, "run_command", return_value=""):
            runner = DoctorRunner(self.manager.diagnostics)
            runner._check_docker_runtime()

        # The remote-context subprocess call must have been made.
        call_args = mock_sub_run.call_args[0][0]
        self.assertIn("--context", call_args)
        self.assertIn("node-a", call_args)

        self.assertTrue(any("Docker Engine (node-a)" in r[0] for r in runner.results))
        self.assertTrue(
            any(r[0] == "Docker Context" and r[1] == "node-a" for r in runner.results)
        )
        self.assertTrue(
            any(
                r[0] == "Docker Provider" and "34.1.1.1" in str(r[1])
                for r in runner.results
            )
        )
        # None of the local-machine-only provider heuristics should fire.
        self.assertFalse(any("Colima" in str(r) for r in runner.results))
        self.assertFalse(any("OrbStack" in str(r) for r in runner.results))

    @patch("ldm_core.diagnostics.doctor.DoctorRunner.add_hint")
    @patch("ldm_core.diagnostics.doctor.run_command")
    def test_check_elasticsearch_watermarks_blocked(self, mock_run, mock_hint):
        runner = DoctorRunner(self.manager.diagnostics)
        explain_json = json.dumps(
            {
                "node_allocation_decisions": [
                    {
                        "deciders": [
                            {
                                "decider": "disk_threshold",
                                "decision": "NO",
                                "explanation": "disk watermark exceeded",
                            }
                        ]
                    }
                ]
            }
        )
        mock_run.side_effect = [
            explain_json,  # allocation explain
            "index.blocks.read_only_allow_delete: true",  # settings
        ]
        res = _check_elasticsearch_watermarks(self.manager.diagnostics, runner.add_hint)
        self.assertEqual(res, "Disk Watermark Exceeded (Blocked)")
        self.assertTrue(mock_hint.called)

    @patch("ldm_core.diagnostics.doctor.DoctorRunner.add_hint")
    @patch("ldm_core.diagnostics.doctor.run_command")
    def test_check_elasticsearch_watermarks_uses_docker_prefix(
        self, mock_run, mock_hint
    ):
        """LDM-#1090/#1133/#1165: shared search's health check must ask the
        same engine setup_global_search() actually provisioned it on, not
        always the local daemon."""
        mock_run.return_value = ""
        _check_elasticsearch_watermarks(
            self.manager.diagnostics,
            mock_hint,
            docker_prefix=["docker", "--context", "node-a"],
        )
        for call in mock_run.call_args_list:
            self.assertIn("--context", call.args[0])
            self.assertIn("node-a", call.args[0])

    @patch("ldm_core.diagnostics.doctor.DoctorRunner.add_hint")
    @patch("ldm_core.diagnostics.doctor.run_command")
    def test_check_elasticsearch_watermarks_flood(self, mock_run, mock_hint):
        runner = DoctorRunner(self.manager.diagnostics)
        mock_run.side_effect = [
            '{"node_allocation_decisions": []}',  # allocation explain OK
            "index.blocks.read_only_allow_delete: true",  # but read-only blocks exist
        ]
        res = _check_elasticsearch_watermarks(self.manager.diagnostics, runner.add_hint)
        self.assertEqual(res, "Read-Only (Flood Stage)")

    @patch("ldm_core.diagnostics.doctor.check_for_updates", return_value=(None, None))
    @patch(
        "ldm_core.diagnostics.doctor.verify_executable_checksum",
        return_value=("Valid", True, "2.5.0"),
    )
    @patch(
        "ldm_core.diagnostics.completions.is_completion_enabled",
        return_value=True,
    )
    def test_check_tooling_and_integrity(self, mock_comp, mock_verify, mock_updates):
        runner = DoctorRunner(self.manager.diagnostics)
        runner._check_tooling_and_integrity()
        self.assertTrue(any("LDM Version" in r[0] for r in runner.results))
        self.assertTrue(any("Executable Integrity" in r[0] for r in runner.results))

    # LDM-#1402: this must stay the parent of the project path set below --
    # _check_global_config_and_network does
    # `test_path.relative_to(get_actual_home())` and skips the whole volume
    # check when the project is not under the home. Pinning the home to /tmp
    # while the project moved to the per-process root silently removed the
    # "Volume Permissions" result this test asserts on.
    # LDM-#1899: `share.py` does `from ldm_core.utils import
    # get_actual_home`, binding the function BY VALUE into its own
    # namespace, so patching `ldm_core.utils.get_actual_home` above does
    # not reach it. `_check_lfr_tunnel` resolves through
    # ShareService._resolve_existing_binary(), which then found the
    # developer's real ~/liferay/lfr-tunnel/lfr-tunnel and EXECUTED it to
    # read its version -- on every suite run. Same trap as the two notes
    # above, one import deeper.
    @patch("ldm_core.handlers.tunnel_client_path.shutil.which", return_value=None)
    @patch(
        "ldm_core.handlers.share.get_actual_home",
        return_value=Path(TEST_TMP_ROOT),
    )
    @patch("ldm_core.utils.get_actual_home", return_value=Path(TEST_TMP_ROOT))
    @patch(
        "ldm_core.diagnostics.doctor.check_mkcert",
        return_value=("OK", True, "/root"),
    )
    @patch.object(MockDiagManager, "run_command", return_value="OK")
    def test_check_global_config_and_network(
        self, mock_run, mock_mkcert, mock_home, mock_share_home, mock_which
    ):
        runner = DoctorRunner(self.manager.diagnostics)
        runner.docker_version = "24.0.0"
        runner.project_paths = [Path(f"{TEST_TMP_ROOT}/proj1")]
        # LDM-#1409: the network check calls the module-scope run_command in
        # doctor.py (`docker network inspect liferay-net`), which patching the
        # manager's own run_command does not reach.
        with patch("ldm_core.diagnostics.doctor.run_command", return_value=""):
            runner._check_global_config_and_network()
        self.assertTrue(any("mkcert" in r[0] for r in runner.results))
        self.assertTrue(any("Volume Permissions" in r[0] for r in runner.results))

    @patch("ldm_core.docker_service.get_active_target")
    @patch("ldm_core.diagnostics.doctor.run_command", return_value="")
    @patch(
        "ldm_core.diagnostics.doctor.validate_lcp_json",
        return_value=("Valid", True, []),
    )
    def test_check_project_specific(self, mock_lcp, mock_run, mock_target):
        # Isolate from whatever persisted default target a real ~/.ldmrc on
        # the machine running the tests happens to have -- _check_project_
        # specific now resolves each project's own target via
        # DockerService.get_docker_cmd_prefix(), which always consults
        # get_active_target().
        from ldm_core.config import TargetNode

        mock_target.return_value = TargetNode(
            name="local", host="localhost", is_default=True
        )
        runner = DoctorRunner(self.manager.diagnostics)
        runner.project_paths = [Path(f"{TEST_TMP_ROOT}/proj1")]
        runner._check_project_specific()
        self.assertTrue(any("[proj1] Metadata" in r[0] for r in runner.results))
        self.assertTrue(any("[proj1] Config" in r[0] for r in runner.results))

    @patch("ldm_core.docker_service.get_active_target")
    @patch("ldm_core.diagnostics.doctor.run_command")
    @patch(
        "ldm_core.diagnostics.doctor.validate_lcp_json",
        return_value=("Valid", True, []),
    )
    def test_check_project_specific_uses_project_target(
        self, mock_lcp, mock_run, mock_target
    ):
        """LDM-#1090/#1133: a project's own containers may be running on a
        remote target -- the container-discovery docker ps call must use
        that target, not always the local daemon."""
        from ldm_core.config import TargetNode

        mock_target.return_value = TargetNode(name="node-a", host="34.1.1.1")
        mock_run.return_value = ""

        with patch.object(
            self.manager,
            "read_meta",
            return_value={"tag": "2026.q1.4-lts", "env_args": [], "target": "node-a"},
        ):
            runner = DoctorRunner(self.manager.diagnostics)
            runner.project_paths = [Path(f"{TEST_TMP_ROOT}/proj1")]
            runner._check_project_specific()

        ps_calls = [
            c.args[0]
            for c in mock_run.call_args_list
            if isinstance(c.args[0], list) and "ps" in c.args[0]
        ]
        self.assertTrue(ps_calls, "Expected at least one docker ps call")
        for call_args in ps_calls:
            self.assertIn("--context", call_args)
            self.assertIn("node-a", call_args)

    def test_check_dangling_and_print(self):
        runner = DoctorRunner(self.manager.diagnostics)
        # Add a warning to avoid clean exit
        runner.results.append(("Test", "Warning", "warn"))
        with (
            patch("ldm_core.diagnostics.doctor.run_command", return_value=""),
            patch("sys.exit") as mock_exit,
        ):
            self.manager.args.bundle = False
            runner._check_dangling_and_print()
            self.assertTrue(mock_exit.called)

    @patch("ldm_core.docker_service.get_active_target")
    def test_check_dangling_and_print_redirects_to_remote_node(self, mock_target):
        """LDM-#1090/#1133: disk space/reclaimable-resources are properties
        of whichever Docker engine you ask -- with an explicit --node, both
        the 'docker system df' call and _check_absolute_disk_space's own
        'docker run ... df' must reflect the resolved remote engine, not
        always the local daemon."""
        from ldm_core.config import TargetNode

        mock_target.return_value = TargetNode(name="node-a", host="34.1.1.1")
        self.manager.target = "node-a"
        runner = DoctorRunner(self.manager.diagnostics)
        runner.results.append(("Test", "Warning", "warn"))

        with (
            patch(
                "ldm_core.diagnostics.doctor.run_command", return_value=""
            ) as mock_run,
            patch("sys.exit"),
        ):
            self.manager.args.bundle = False
            runner._check_dangling_and_print()

        calls_with_context = [
            c for c in mock_run.call_args_list if "--context" in c.args[0]
        ]
        self.assertTrue(calls_with_context, "No run_command call used --context node-a")
        for c in calls_with_context:
            self.assertIn("node-a", c.args[0])

    def test_check_absolute_disk_space_warns_below_threshold(self):
        # LDM-#1095: docker system df's "Reclaimable" figure says nothing
        # when the disk is genuinely running out (nothing reclaimable, it's
        # just full) -- this is the separate, absolute-free-space check.
        runner = DoctorRunner(self.manager.diagnostics)
        # 2GB free (2 * 1024 * 1024 KB), below the 3GB threshold.
        df_output = (
            "Filesystem           1024-blocks    Used Available Capacity Mounted on\n"
            "overlay               8000000  5900000   2097152      21% /"
        )
        with patch("ldm_core.diagnostics.doctor.run_command", return_value=df_output):
            runner._check_absolute_disk_space()

        matches = [r for r in runner.results if r[0] == "Disk Space (Available)"]
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0][2], "warn")
        self.assertTrue(
            any("2.0GB of absolute free space" in h["text"] for h in runner.hints),
            runner.hints,
        )

    def test_check_absolute_disk_space_ok_above_threshold(self):
        runner = DoctorRunner(self.manager.diagnostics)
        # 76GB free, comfortably above the 3GB threshold.
        df_output = (
            "Filesystem           1024-blocks    Used Available Capacity Mounted on\n"
            "overlay             102624184 20469644  76895380      21% /"
        )
        with patch("ldm_core.diagnostics.doctor.run_command", return_value=df_output):
            runner._check_absolute_disk_space()

        matches = [r for r in runner.results if r[0] == "Disk Space (Available)"]
        self.assertEqual(len(matches), 1)
        self.assertIs(matches[0][2], True)
        self.assertEqual(len(runner.hints), 0)

    def test_check_absolute_disk_space_noop_on_docker_failure(self):
        # A throwaway `docker run` failing (Docker not available, image pull
        # failure, etc.) must not itself surface as a false "disk full"
        # warning -- it just skips the check silently.
        runner = DoctorRunner(self.manager.diagnostics)
        with patch("ldm_core.diagnostics.doctor.run_command", return_value=""):
            runner._check_absolute_disk_space()
        self.assertEqual(
            [r for r in runner.results if r[0] == "Disk Space (Available)"], []
        )

    def test_check_absolute_disk_space_uses_remote_docker_prefix(self):
        """LDM-#1090/#1133: disk space is a property of whichever engine
        you ask -- with docker_prefix given (from an explicit --node), the
        throwaway 'df' container must run there, not always locally."""
        runner = DoctorRunner(self.manager.diagnostics)
        df_output = (
            "Filesystem           1024-blocks    Used Available Capacity Mounted on\n"
            "overlay             102624184 20469644  76895380      21% /"
        )
        with patch(
            "ldm_core.diagnostics.doctor.run_command", return_value=df_output
        ) as mock_run:
            runner._check_absolute_disk_space(
                docker_prefix=["docker", "--context", "node-a"]
            )

        call_args = mock_run.call_args[0][0]
        self.assertIn("--context", call_args)
        self.assertIn("node-a", call_args)

    @patch("ldm_core.diagnostics.doctor.get_actual_home", return_value=Path("/tmp"))
    @patch("pathlib.Path.exists", return_value=True)
    @patch("shutil.which", return_value="/usr/bin/helper")
    def test_check_docker_creds(self, mock_which, mock_exists, mock_home):
        with patch(
            "builtins.open",
            unittest.mock.mock_open(read_data='{"credsStore": "osxkeychain"}'),
        ):
            status, ok = _check_docker_creds(
                self.manager.diagnostics,
            )
            self.assertTrue(ok)
            self.assertIn("osxkeychain", status)

    @patch("ldm_core.docker_service.DockerService.get_logs")
    def test_check_container_health_logs(self, mock_logs):
        mock_logs.return_value = "health: starting\nERROR: something broke"
        status, ok = _check_container_health_logs(self.manager.diagnostics, "test-c")
        self.assertFalse(ok)
        self.assertIn("Error in logs", status)

    @patch("ldm_core.docker_service.DockerService.get_logs")
    def test_check_liferay_health_logs(self, mock_logs):
        mock_logs.return_value = "Liferay(TM) Portal 7.4 GA 100\nSTARTED in 100s"
        status, ok = _check_liferay_health_logs(
            self.manager.diagnostics, "test-liferay"
        )
        self.assertTrue(ok)
        self.assertIn("Ready", status)

    @patch("ldm_core.diagnostics.info.run_command")
    def test_cmd_list(self, mock_run):
        # 1. Setup mocks
        with (
            patch.object(
                self.manager,
                "find_dxp_roots",
                return_value=[
                    {"path": Path(f"{TEST_TMP_ROOT}/proj1"), "version": "2024.q1.0"}
                ],
            ),
            patch.object(
                self.manager,
                "read_meta",
                return_value={
                    "container_name": "proj1",
                    "port": 8080,
                    "host_name": "localhost",
                },
            ),
        ):
            mock_run.return_value = "running"

            # 2. Capture output
            import io
            from contextlib import redirect_stdout

            f = io.StringIO()
            with redirect_stdout(f):
                self.manager.diagnostics.cmd_list()

            output = f.getvalue()

            # 3. Verify
            self.assertIn("Project", output)
            self.assertIn("proj1", output)
            self.assertIn("2024.q1.0", output)
            self.assertIn("Running", output)
            self.assertIn("http://localhost:8080", output)

    @patch("ldm_core.config.get_active_target")
    @patch("ldm_core.diagnostics.info.run_command")
    def test_cmd_list_json(self, mock_run, mock_get_active_target):
        # LDM-#1093: --json must emit a stable, parseable array instead of
        # the color-coded table -- this is what a caller reported having to
        # fragile-parse before this existed.
        #
        # LDM-#1135: get_active_target() is mocked here (rather than left
        # to read the real ~/.ldmrc) since this test isn't about target
        # resolution and must not depend on whether the machine running it
        # happens to have a persisted default target configured.
        from ldm_core.config import TargetNode

        mock_get_active_target.return_value = TargetNode(name="local", host="localhost")
        with (
            patch.object(
                self.manager,
                "find_dxp_roots",
                return_value=[
                    {
                        "path": Path(f"{TEST_TMP_ROOT}/proj1"),
                        "version": "2024.q1.0",
                        "last_seen": None,
                    }
                ],
            ),
            patch.object(
                self.manager,
                "read_meta",
                return_value={
                    "container_name": "proj1",
                    "port": 8080,
                    "host_name": "localhost",
                    "seeded": "true",
                },
            ),
        ):
            mock_run.return_value = "running"

            import io
            from contextlib import redirect_stdout

            f = io.StringIO()
            with redirect_stdout(f):
                self.manager.diagnostics.cmd_list(as_json=True)

            parsed = json.loads(f.getvalue())
            self.assertEqual(len(parsed), 1)
            entry = parsed[0]
            self.assertEqual(entry["project"], "proj1")
            self.assertEqual(entry["version"], "2024.q1.0")
            self.assertEqual(entry["target"], "local")
            self.assertEqual(entry["status"], "Running")
            self.assertEqual(entry["running_containers"], 1)
            self.assertEqual(entry["total_containers"], 1)
            self.assertEqual(entry["url"], "http://localhost:8080")
            self.assertTrue(entry["seeded"])
            self.assertEqual(entry["path"], str(Path(f"{TEST_TMP_ROOT}/proj1")))
            self.assertIn("http_ready", entry)
            self.assertIn("http_status", entry)
            # No ANSI color codes should ever leak into JSON output.
            self.assertNotIn("\x1b[", f.getvalue())

    @patch("ldm_core.diagnostics.info.run_command")
    def test_cmd_list_reports_unhealthy_app_container(self, mock_run):
        # LDM-#1091: a container can stay "running" while its own
        # HEALTHCHECK has failed (e.g. Postgres crash-looping after
        # ENOSPC) -- `ldm list` must not report that as plain "Running".
        def side_effect(cmd, **kwargs):
            if "ps" in cmd:
                return "running"
            if "inspect" in cmd and cmd[-1] == "proj1":
                return "unhealthy"
            return "healthy"

        mock_run.side_effect = side_effect

        with (
            patch.object(
                self.manager,
                "find_dxp_roots",
                return_value=[
                    {
                        "path": Path(f"{TEST_TMP_ROOT}/proj1"),
                        "version": "2024.q1.0",
                        "last_seen": None,
                    }
                ],
            ),
            patch.object(
                self.manager,
                "read_meta",
                return_value={
                    "container_name": "proj1",
                    "port": 8080,
                    "host_name": "localhost",
                },
            ),
        ):
            import io
            from contextlib import redirect_stdout

            f = io.StringIO()
            with redirect_stdout(f):
                self.manager.diagnostics.cmd_list(as_json=True)

            entry = json.loads(f.getvalue())[0]
            self.assertEqual(entry["status"], "Unhealthy")

    @patch("ldm_core.diagnostics.info.run_command")
    def test_cmd_list_reports_unhealthy_db_container(self, mock_run):
        # LDM-#1091: the app container itself can be perfectly healthy
        # while its DB has failed its HEALTHCHECK -- this must be
        # surfaced too, since it's exactly the failure mode reported
        # (Postgres PANIC, stack reported green for hours).
        def side_effect(cmd, **kwargs):
            if "ps" in cmd:
                return "running"
            if "inspect" in cmd and cmd[-1] == "proj1-db":
                return "unhealthy"
            return "healthy"

        mock_run.side_effect = side_effect

        with (
            patch.object(
                self.manager,
                "find_dxp_roots",
                return_value=[
                    {
                        "path": Path(f"{TEST_TMP_ROOT}/proj1"),
                        "version": "2024.q1.0",
                        "last_seen": None,
                    }
                ],
            ),
            patch.object(
                self.manager,
                "read_meta",
                return_value={
                    "container_name": "proj1",
                    "port": 8080,
                    "host_name": "localhost",
                },
            ),
        ):
            import io
            from contextlib import redirect_stdout

            f = io.StringIO()
            with redirect_stdout(f):
                self.manager.diagnostics.cmd_list(as_json=True)

            entry = json.loads(f.getvalue())[0]
            self.assertIn("DB unhealthy", entry["status"])
            self.assertTrue(entry["db_unhealthy"])

    @patch("ldm_core.diagnostics.info.run_command")
    def test_cmd_list_json_empty(self, mock_run):
        with patch.object(self.manager, "find_dxp_roots", return_value=[]):
            import io
            from contextlib import redirect_stdout

            f = io.StringIO()
            with redirect_stdout(f):
                self.manager.diagnostics.cmd_list(as_json=True)

            self.assertEqual(json.loads(f.getvalue()), [])

    @patch("ldm_core.config.get_active_target")
    @patch("ldm_core.diagnostics.info.run_command")
    def test_cmd_list_reports_not_created_when_containers_absent(
        self, mock_run, mock_get_active_target
    ):
        """LDM-#1870: a project whose containers were `docker rm`-ed (but
        whose meta/volumes survive) must be reported as a distinct state
        from "Stopped" -- `docker ps -a --filter name=^<name>$` matches
        nothing at all in that case, which is empirically what an absent
        container looks like (as opposed to an exited one, which still
        matches and reports its own state)."""
        from ldm_core.config import TargetNode

        mock_get_active_target.return_value = TargetNode(name="local", host="localhost")
        # Empty string: exactly what `docker ps -a --filter name=... --format
        # {{.State}}` returns on stdout when no container matches at all.
        mock_run.return_value = ""

        with (
            patch.object(
                self.manager,
                "find_dxp_roots",
                return_value=[
                    {
                        "path": Path(f"{TEST_TMP_ROOT}/modtest"),
                        "version": "2026.q3.0",
                        "last_seen": None,
                    }
                ],
            ),
            patch.object(
                self.manager,
                "read_meta",
                return_value={
                    "container_name": "modtest",
                    "port": 8080,
                    "host_name": "localhost",
                },
            ),
        ):
            import io
            from contextlib import redirect_stdout

            f = io.StringIO()
            with redirect_stdout(f):
                self.manager.diagnostics.cmd_list(as_json=True)

            entry = json.loads(f.getvalue())[0]
            self.assertEqual(entry["status"], "Not Created")
            self.assertEqual(entry["running_containers"], 0)
            self.assertEqual(entry["total_containers"], 0)

            f2 = io.StringIO()
            with redirect_stdout(f2):
                self.manager.diagnostics.cmd_list(as_json=False)
            table_output = f2.getvalue()
            self.assertIn("Not Created", table_output)
            self.assertNotIn("Stopped", table_output)

    @patch("ldm_core.diagnostics.prune.run_command")
    @patch.object(
        MockDiagManager, "find_dxp_roots", return_value=[{"path": Path("/tmp/p1")}]
    )
    @patch("ldm_core.docker_service.DockerService.is_running", return_value=False)
    def test_cmd_prune(self, mock_running, mock_roots, mock_run):
        mock_run.return_value = "orphan-container|deleted-project"
        with patch("ldm_core.docker_service.DockerService.rm") as mock_rm:
            self.manager.diagnostics.cmd_prune()
            self.assertTrue(mock_rm.called)

    @patch("ldm_core.diagnostics.prune.run_command")
    @patch.object(
        MockDiagManager, "find_dxp_roots", return_value=[{"path": Path("/tmp/p1")}]
    )
    @patch("ldm_core.docker_service.DockerService.is_running", return_value=False)
    def test_cmd_prune_dry_run(self, mock_running, mock_roots, mock_run):
        mock_run.return_value = "orphan-container|deleted-project"
        self.manager.dry_run = True
        with patch("ldm_core.docker_service.DockerService.rm") as mock_rm:
            self.manager.diagnostics.cmd_prune()
            self.assertFalse(mock_rm.called)

    @patch("ldm_core.diagnostics.prune.run_command")
    @patch.object(
        MockDiagManager, "find_dxp_roots", return_value=[{"path": Path("/tmp/p1")}]
    )
    @patch("ldm_core.docker_service.DockerService.is_running", return_value=False)
    def test_cmd_prune_images_runs_docker_image_and_builder_prune(
        self, mock_running, mock_roots, mock_run
    ):
        # LDM-#1086: --images (or --all) must actually reclaim unused Docker
        # images and build cache, not just print a hint pointing the user at
        # a raw docker command themselves -- this is almost always the real
        # disk hog on a long-lived dev machine, unlike the few-MB orphaned
        # containers/certs/volumes the rest of prune already handles.
        self.manager.args.images = True
        mock_run.side_effect = [
            "",  # orphaned containers query -> none found
            "",  # fallback all containers query -> none found
            "",  # LDM-#1266: docker volume prune (now captured to report honestly)
            "",  # LDM-#1266: docker volume ls --filter label= -> no LDM volumes
            "Total reclaimed space: 1.5GB",  # docker image prune
            "Total reclaimed space: 500MB",  # docker builder prune
        ]
        with patch("builtins.print"):
            self.manager.diagnostics.cmd_prune()

        commands = [c.args[0] for c in mock_run.call_args_list]
        self.assertIn(["docker", "image", "prune", "-af"], commands)
        self.assertIn(["docker", "builder", "prune", "-af"], commands)

    @patch("ldm_core.diagnostics.prune.run_command")
    @patch.object(
        MockDiagManager, "find_dxp_roots", return_value=[{"path": Path("/tmp/p1")}]
    )
    @patch("ldm_core.docker_service.DockerService.is_running", return_value=False)
    def test_cmd_prune_images_dry_run_does_not_execute(
        self, mock_running, mock_roots, mock_run
    ):
        self.manager.args.images = True
        self.manager.dry_run = True
        mock_run.return_value = ""
        with patch("builtins.print"):
            self.manager.diagnostics.cmd_prune()

        commands = [c.args[0] for c in mock_run.call_args_list]
        self.assertNotIn(["docker", "image", "prune", "-af"], commands)
        self.assertNotIn(["docker", "builder", "prune", "-af"], commands)

    @patch("ldm_core.diagnostics.prune.run_command")
    @patch.object(
        MockDiagManager, "find_dxp_roots", return_value=[{"path": Path("/tmp/p1")}]
    )
    @patch("ldm_core.docker_service.DockerService.is_running", return_value=False)
    def test_cmd_prune_uses_remote_target_context(
        self, mock_running, mock_roots, mock_run
    ):
        """ldm system prune --node <target> must honor the explicit
        override for every docker call (#1133) -- it inherits --node via
        base_sub_parent, but every prune.py docker invocation previously
        hardcoded "docker" regardless."""
        from ldm_core.config import TargetNode

        self.mock_active_target.return_value = TargetNode(
            name="node-a", host="34.1.1.1"
        )
        self.manager.target = "node-a"
        self.manager.args.images = True
        # LDM-#2459: no orphaned-container queries on a remote target.
        mock_run.side_effect = [
            "",  # LDM-#1266: docker volume prune (now captured to report honestly)
            "",  # LDM-#1266: docker volume ls --filter label= -> no LDM volumes
            "Total reclaimed space: 1.5GB",  # docker image prune
            "Total reclaimed space: 500MB",  # docker builder prune
        ]
        with patch("builtins.print"):
            self.manager.diagnostics.cmd_prune()

        commands = [c.args[0] for c in mock_run.call_args_list]
        has_context = any("--context" in cmd and "node-a" in cmd for cmd in commands)
        self.assertTrue(has_context, f"Expected --context node-a in {commands}")

    @patch("ldm_core.diagnostics.info.run_command")
    def test_cmd_status_global_infra_uses_explicit_node_override(self, mock_run):
        """The global-infra status block (liferay-proxy-global/
        liferay-search-global/liferay-docker-proxy) has no per-project meta
        to resolve a target from -- it must honor an explicit --node
        override instead (#1133), matching the doctor.py precedent for
        shared-infra health checks."""
        from ldm_core.config import TargetNode

        self.mock_active_target.return_value = TargetNode(
            name="node-a", host="34.1.1.1"
        )
        self.manager.target = "node-a"
        mock_run.side_effect = [
            "container-id\n",  # liferay-proxy-global ps
            "running liferay/proxy:latest",  # liferay-proxy-global inspect
            "",  # liferay-search-global ps (not running)
            "",  # liferay-docker-proxy ps (not running)
        ]
        with patch.object(self.manager, "find_dxp_roots", return_value=[]):
            with self.assertRaises(SystemExit):
                self.manager.diagnostics.cmd_status()

        called_cmds = [c.args[0] for c in mock_run.call_args_list]
        has_context = any(
            "--context" in cmd and "node-a" in cmd
            for cmd in called_cmds
            if isinstance(cmd, list)
        )
        self.assertTrue(has_context, f"Expected --context node-a in {called_cmds}")

    def test_sum_reclaimed_space_parses_and_combines_units(self):
        from ldm_core.diagnostics.prune import _sum_reclaimed_space

        self.assertEqual(_sum_reclaimed_space(None), 0)
        self.assertEqual(_sum_reclaimed_space("Total reclaimed space: 0B"), 0)
        self.assertEqual(
            _sum_reclaimed_space("Total reclaimed space: 1.5GB"), 1.5 * 1024**3
        )
        combined = _sum_reclaimed_space(
            "Total reclaimed space: 1.5GB"
        ) + _sum_reclaimed_space("Total reclaimed space: 500MB")
        self.assertAlmostEqual(combined, 1.5 * 1024**3 + 500 * 1024**2)

    @patch("ldm_core.diagnostics.prune.get_actual_home", return_value=Path("/tmp"))
    @patch("pathlib.Path.exists", return_value=True)
    @patch("os.remove")
    def test_cmd_cache_tags(self, mock_remove, mock_exists, mock_home):
        self.manager.diagnostics.cmd_cache("tags")
        mock_remove.assert_called_with(Path("/tmp/.liferay_docker_cache.json"))

    @patch("shutil.which", return_value="/usr/bin/mkcert")
    @patch("ldm_core.diagnostics.doctor.run_command", return_value="/tmp/ca")
    @patch("os.path.exists", return_value=True)
    @patch("os.listdir", return_value=["ca.pem"])
    @patch("ldm_core.diagnostics.doctor.get_actual_home", return_value=Path("/tmp"))
    @patch("os.access", return_value=True)
    def test_check_mkcert(
        self, mock_access, mock_home, mock_listdir, mock_exists, mock_run, mock_which
    ):
        status, ok, ca_root = check_mkcert(
            self.manager.diagnostics,
        )
        self.assertTrue(ok)
        self.assertIn("Trusted", status)

    @patch(
        "ldm_core.diagnostics.doctor._get_env_info",
        return_value=("arch", "os", "provider", "mount"),
    )
    def test_doctor_slug(self, mock_env):
        self.manager.args.slug = True
        with patch("builtins.print") as mock_print:
            runner = DoctorRunner(self.manager.diagnostics)
            runner.run()
            mock_print.assert_any_call("arch-os-provider")

    def test_validate_properties_file_duplicates(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp_dir:
            f = Path(tmp_dir) / "pe.properties"
            f.write_text("key1=v1\nkey1=v2")
            status, ok, errors = validate_properties_file(self.manager.diagnostics, f)
            self.assertEqual(ok, "warn")
            self.assertTrue(any("Duplicate key 'key1'" in e for e in errors))

    def test_validate_lcp_json_missing_id(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp_dir:
            f = Path(tmp_dir) / "LCP.json"
            f.write_text(json.dumps({"type": "service"}))
            status, ok, errors = validate_lcp_json(self.manager.diagnostics, f)
            self.assertEqual(ok, "warn")
            self.assertIn("Missing mandatory 'id' field.", errors)

    @patch(
        "ldm_core.diagnostics.doctor._get_env_info",
        return_value=("arch", "os", "provider", "mount"),
    )
    def test_doctor_runner_all_projects(self, mock_env):
        # Use a more manual approach to avoid complex run() logic
        runner = DoctorRunner(self.manager.diagnostics, all_projects=True)
        # Explicitly set the path for test resolution
        runner.all_projects = True
        # Mock what run() would do
        roots = self.manager.find_dxp_roots()
        runner.project_paths = [r["path"] for r in roots]
        self.assertEqual(len(runner.project_paths), 2)

    @patch("ldm_core.diagnostics.doctor.verify_executable_checksum")
    def test_check_tooling_integrity_shadowed(self, mock_verify):
        # Return a version different from current VERSION
        mock_verify.return_value = ("Shadowed", True, "1.0.0")
        runner = DoctorRunner(self.manager.diagnostics)
        with patch(
            "ldm_core.diagnostics.doctor.check_for_updates", return_value=(None, None)
        ):
            runner._check_tooling_and_integrity()
            self.assertTrue(any("(Shadowed by" in str(r[1]) for r in runner.results))

    def test_check_global_config_and_network_ro(self):
        runner = DoctorRunner(self.manager.diagnostics)
        runner.docker_version = "24.0.0"
        runner.project_paths = [Path(f"{TEST_TMP_ROOT}/proj1")]
        runner.provider = "Colima"
        # Patch ldm_core.utils.get_actual_home directly
        with (
            # LDM-#1402: as above -- must be the parent of runner.project_paths
            # or the volume check is skipped entirely.
            patch("ldm_core.utils.get_actual_home", return_value=Path(TEST_TMP_ROOT)),
            # LDM-#1899: share.py imported get_actual_home by value, so the
            # patch above never reached it and _check_lfr_tunnel executed
            # the developer's real binary. See the note on the test above.
            patch(
                "ldm_core.handlers.share.get_actual_home",
                return_value=Path(TEST_TMP_ROOT),
            ),
            patch(
                "ldm_core.handlers.tunnel_client_path.shutil.which", return_value=None
            ),
            patch.object(self.manager, "run_command", return_value="Permission denied"),
            # LDM-#1409: as above -- the manager's run_command is a different
            # function from the module-scope one the network check uses.
            patch("ldm_core.diagnostics.doctor.run_command", return_value=""),
        ):
            runner._check_global_config_and_network()
            self.assertTrue(any("Read-Only" in str(r[1]) for r in runner.results))

    def test_check_tooling_and_integrity_venv_active(self):
        runner = DoctorRunner(self.manager.diagnostics)
        with (
            patch("sys.prefix", "dummy_venv"),
            patch("sys.base_prefix", "dummy_base"),
            patch.dict("os.environ", {}, clear=True),
        ):
            runner._check_tooling_and_integrity()
            venv_result = next(
                r for r in runner.results if r[0] == "Virtual Environment"
            )
            self.assertEqual(venv_result[1], "Active (.venv)")
            self.assertTrue(venv_result[2])

    @patch("ldm_core.diagnostics.doctor.verify_executable_checksum")
    def test_check_tooling_and_integrity_venv_inactive(self, mock_verify):
        mock_verify.return_value = ("Source", True, "2.11.7")
        runner = DoctorRunner(self.manager.diagnostics)
        with (
            patch("sys.prefix", "dummy_base"),
            patch("sys.base_prefix", "dummy_base"),
            patch.dict("os.environ", {}, clear=True),
        ):
            runner._check_tooling_and_integrity()
            venv_result = next(
                r for r in runner.results if r[0] == "Virtual Environment"
            )
            self.assertEqual(venv_result[1], "Not Activated")
            self.assertEqual(venv_result[2], "warn")
            self.assertTrue(any("globally" in h["text"] for h in runner.hints))

    @patch("ldm_core.diagnostics.doctor.verify_executable_checksum")
    def test_check_tooling_and_integrity_venv_inactive_binary(self, mock_verify):
        mock_verify.return_value = ("Binary Checksum Valid", True, "2.11.7")
        runner = DoctorRunner(self.manager.diagnostics)
        with (
            patch("sys.prefix", "dummy_base"),
            patch("sys.base_prefix", "dummy_base"),
            patch.dict("os.environ", {}, clear=True),
        ):
            runner._check_tooling_and_integrity()
            venv_result = next(
                r for r in runner.results if r[0] == "Virtual Environment"
            )
            self.assertEqual(venv_result[1], "Not Required (Binary)")
            self.assertTrue(venv_result[2])
            self.assertFalse(any("globally" in h["text"] for h in runner.hints))

    @patch("ldm_core.diagnostics.doctor.verify_executable_checksum")
    def test_check_tooling_and_integrity_dependency_failure(self, mock_verify):
        mock_verify.return_value = ("Source", True, VERSION)
        runner = DoctorRunner(self.manager.diagnostics)
        with (
            patch("sys.prefix", "dummy_venv"),
            patch("sys.base_prefix", "dummy_base"),
            patch.dict("os.environ", {}, clear=True),
            patch(
                "ldm_core.diagnostics.doctor._verify_dependency_integrity"
            ) as mock_verify_dep,
        ):
            mock_verify_dep.return_value = ("Tampered: pkg/__init__.py", "error")
            runner._check_tooling_and_integrity()
            dep_result = next(
                r for r in runner.results if r[0] == "Dependency Integrity"
            )
            self.assertTrue(dep_result[1].startswith("Failed"))
            self.assertEqual(dep_result[2], "error")
            self.assertTrue(
                any("failed integrity verification" in h["text"] for h in runner.hints)
            )

    def test_doctor_runner_dashboard_view(self):
        runner = DoctorRunner(self.manager.diagnostics)
        runner.results = [
            ("Python Version", "3.10.0", True),
            ("Docker Engine", "24.0.0", True),
            ("Project Initialization", "Vanilla", "warn"),
        ]
        self.manager.args.system = False
        self.manager.args.docker = False
        self.manager.args.project = False
        self.manager.args.detailed = False
        self.manager.args.verbose = False

        import io
        from contextlib import redirect_stdout

        f = io.StringIO()
        # LDM-#1409: _check_dangling_and_print calls _check_absolute_disk_space,
        # which runs `docker run --rm alpine df -P -k /` -- a real container, on
        # a machine these tests only want to render a table on. It is also the
        # call that hangs indefinitely on a stalled Docker socket (#1410), since
        # it passes no timeout. Neither test asserts anything about disk space.
        with (
            redirect_stdout(f),
            patch("sys.exit"),
            patch.object(runner, "_check_absolute_disk_space"),
            # ...and the dangling-resource scan itself runs
            # `docker system df --format {{json .}}` through the module-scope
            # run_command. Both tests only assert on which section headings the
            # rendered table contains.
            patch("ldm_core.diagnostics.doctor.run_command", return_value=""),
        ):
            runner._check_dangling_and_print()
            output = f.getvalue()
            self.assertIn("System (Python, Executable, Venv)", output)
            self.assertIn("Docker (Engine, Compose, Resources)", output)
            self.assertIn("Project (Metadata, DNS, Mounts, SSL)", output)
            self.assertIn("Project Initialization", output)
            self.assertNotIn("Docker Engine", output)
            self.assertNotIn("Python Version", output)

    def test_doctor_runner_subsystem_filter(self):
        runner = DoctorRunner(self.manager.diagnostics)
        runner.results = [
            ("Python Version", "3.10.0", True),
            ("Docker Engine", "24.0.0", True),
            ("Project Initialization", "Vanilla", "warn"),
        ]
        self.manager.args.system = True
        self.manager.args.docker = False
        self.manager.args.project = False
        self.manager.args.detailed = False
        self.manager.args.verbose = False

        import io
        from contextlib import redirect_stdout

        f = io.StringIO()
        # LDM-#1409: _check_dangling_and_print calls _check_absolute_disk_space,
        # which runs `docker run --rm alpine df -P -k /` -- a real container, on
        # a machine these tests only want to render a table on. It is also the
        # call that hangs indefinitely on a stalled Docker socket (#1410), since
        # it passes no timeout. Neither test asserts anything about disk space.
        with (
            redirect_stdout(f),
            patch("sys.exit"),
            patch.object(runner, "_check_absolute_disk_space"),
            # ...and the dangling-resource scan itself runs
            # `docker system df --format {{json .}}` through the module-scope
            # run_command. Both tests only assert on which section headings the
            # rendered table contains.
            patch("ldm_core.diagnostics.doctor.run_command", return_value=""),
        ):
            runner._check_dangling_and_print()
            output = f.getvalue()
            self.assertIn("Python Version", output)
            self.assertNotIn("Docker Engine", output)
            self.assertNotIn("Project Initialization", output)

    @patch("ldm_core.diagnostics.upgrade.UI.die", side_effect=SystemExit)
    def test_upgrade_version_and_repair_conflict(self, mock_die):
        self.manager.args.repair = True
        self.manager.args.version = "v2.11.53"
        with self.assertRaises(SystemExit):
            self.manager.diagnostics.cmd_upgrade()
        mock_die.assert_called_once_with(
            "Cannot specify both --repair and --version. Please choose one."
        )

    @patch("ldm_core.diagnostics.upgrade.UI.die", side_effect=SystemExit)
    def test_upgrade_invalid_version_format(self, mock_die):
        self.manager.args.repair = False
        self.manager.args.version = "invalid.1.0"
        with self.assertRaises(SystemExit):
            self.manager.diagnostics.cmd_upgrade()
        mock_die.assert_called_once()
        self.assertIn("Invalid version format", mock_die.call_args[0][0])

    @patch("ldm_core.diagnostics.upgrade.check_for_updates", return_value=(None, None))
    @patch("ldm_core.diagnostics.upgrade.UI.die", side_effect=SystemExit)
    def test_upgrade_version_not_found(self, mock_die, mock_updates):
        self.manager.args.repair = False
        self.manager.args.version = "v2.11.99"
        with self.assertRaises(SystemExit):
            self.manager.diagnostics.cmd_upgrade()
        mock_updates.assert_called_once_with(
            mock_updates.call_args[0][0], force=True, tag="v2.11.99"
        )
        # The message still names the version the user typed, and now also
        # says where the real list is -- a rejected version with no pointer
        # left the user guessing at valid tags.
        self.assertEqual(
            mock_die.call_args[0][0],
            "Version 'v2.11.99' not found on GitHub Releases.",
        )
        self.assertIn("releases", mock_die.call_args.kwargs.get("tip", ""))

    @patch("ldm_core.diagnostics.upgrade.check_for_updates")
    @patch("ldm_core.diagnostics.upgrade.UI.die", side_effect=SystemExit)
    def test_upgrade_downgrade_non_interactive_no_force(self, mock_die, mock_updates):
        mock_updates.return_value = (
            "2.11.53",
            "https://github.com/releases/download/v2.11.53/ldm-macos",
        )
        self.manager.args.repair = False
        self.manager.args.version = "v2.11.53"
        self.manager.non_interactive = True
        self.manager.args.force = False

        with self.assertRaises(SystemExit):
            self.manager.diagnostics.cmd_upgrade()

        self.assertEqual(
            mock_die.call_args[0][0],
            "Downgrade aborted: --force is required in non-interactive mode.",
        )
        # Naming the concept is not naming the action: the tip gives the flag.
        self.assertIn("-f", mock_die.call_args.kwargs.get("tip", ""))

    @patch("sys.argv", ["liferay_docker.py"])
    @patch("ldm_core.diagnostics.upgrade.check_for_updates")
    @patch("ldm_core.diagnostics.upgrade.UI.die", side_effect=SystemExit)
    def test_upgrade_downgrade_non_interactive_with_force(self, mock_die, mock_updates):
        mock_updates.return_value = (
            "2.11.53",
            "https://github.com/releases/download/v2.11.53/ldm-macos",
        )
        self.manager.args.repair = False
        self.manager.args.version = "v2.11.53"
        self.manager.non_interactive = True
        self.manager.args.force = True

        with self.assertRaises(SystemExit):
            self.manager.diagnostics.cmd_upgrade()

        # Verify it passed the downgrade check and hit the standalone binary safeguard
        mock_die.assert_called_once_with(
            "Self-upgrade is only supported for standalone binaries. Please use 'git pull' for source installations."
        )

    @patch("ldm_core.diagnostics.upgrade.check_for_updates")
    @patch("ldm_core.diagnostics.upgrade.UI.confirm", return_value=False)
    @patch("ldm_core.diagnostics.upgrade.UI.die", side_effect=SystemExit)
    def test_upgrade_downgrade_interactive_reject(
        self, mock_die, mock_confirm, mock_updates
    ):
        mock_updates.return_value = (
            "2.11.53",
            "https://github.com/releases/download/v2.11.53/ldm-macos",
        )
        self.manager.args.repair = False
        self.manager.args.version = "v2.11.53"
        self.manager.non_interactive = False

        # In interactive mode, if confirm returns False, it prints "Operation aborted." and returns (no die)
        self.manager.diagnostics.cmd_upgrade()

        mock_confirm.assert_called_once()
        self.assertIn(
            "Are you sure you want to proceed with the downgrade?",
            mock_confirm.call_args[0][0],
        )
        mock_die.assert_not_called()

    @patch("sys.argv", ["liferay_docker.py"])
    @patch("ldm_core.diagnostics.upgrade.check_for_updates")
    @patch("ldm_core.diagnostics.upgrade.UI.confirm", return_value=True)
    @patch("ldm_core.diagnostics.upgrade.UI.die", side_effect=SystemExit)
    def test_upgrade_downgrade_interactive_confirm(
        self, mock_die, mock_confirm, mock_updates
    ):
        mock_updates.return_value = (
            "2.11.53",
            "https://github.com/releases/download/v2.11.53/ldm-macos",
        )
        self.manager.args.repair = False
        self.manager.args.version = "v2.11.53"
        self.manager.non_interactive = False

        with self.assertRaises(SystemExit):
            self.manager.diagnostics.cmd_upgrade()

        mock_confirm.assert_called_once()
        # Verify it got past the confirm and hit the standalone binary check
        mock_die.assert_called_once_with(
            "Self-upgrade is only supported for standalone binaries. Please use 'git pull' for source installations."
        )

    @patch("ldm_core.diagnostics.doctor.distribution")
    def test_verify_dependency_integrity_all_ok(self, mock_distribution):
        mock_dist = MagicMock()
        mock_dist.version = "1.0.0"
        mock_dist.read_text.return_value = (
            "pkg/__init__.py,sha256=47DEQpj8HBSa-_TImW-5JCeuQeRkm5NMpJWZG3hSuFU,0\n"
        )
        mock_file = MagicMock()
        mock_file.exists.return_value = True
        mock_file.read_bytes.return_value = b""
        mock_dist.locate_file.return_value = mock_file
        mock_distribution.return_value = mock_dist

        res, status = _verify_dependency_integrity(self.manager.diagnostics, "some-pkg")
        self.assertEqual(res, "OK")
        self.assertTrue(status)

    @patch(
        "ldm_core.diagnostics.doctor.distribution", side_effect=Exception("Not found")
    )
    def test_verify_dependency_integrity_missing_package(self, mock_distribution):
        res, status = _verify_dependency_integrity(self.manager.diagnostics, "some-pkg")
        self.assertEqual(res, "Missing")
        self.assertEqual(status, "error")

    @patch("ldm_core.diagnostics.doctor.distribution")
    def test_verify_dependency_integrity_hash_mismatch(self, mock_distribution):
        mock_dist = MagicMock()
        mock_dist.version = "1.0.0"
        mock_dist.read_text.return_value = (
            "pkg/__init__.py,sha256=expected_hash_value,0\n"
        )
        mock_file = MagicMock()
        mock_file.exists.return_value = True
        mock_file.read_bytes.return_value = b"modified content"
        mock_dist.locate_file.return_value = mock_file
        mock_distribution.return_value = mock_dist

        res, status = _verify_dependency_integrity(self.manager.diagnostics, "some-pkg")
        self.assertTrue(res.startswith("Tampered"))
        self.assertEqual(status, "error")

    @patch("ldm_core.diagnostics.doctor.distribution")
    def test_verify_dependency_integrity_missing_critical_file(self, mock_distribution):
        mock_dist = MagicMock()
        mock_dist.version = "1.0.0"
        mock_dist.read_text.return_value = (
            "pkg/__init__.py,sha256=expected_hash_value,0\n"
        )
        mock_file = MagicMock()
        mock_file.exists.return_value = False
        mock_dist.locate_file.return_value = mock_file
        mock_distribution.return_value = mock_dist

        res, status = _verify_dependency_integrity(self.manager.diagnostics, "some-pkg")
        self.assertTrue(res.startswith("Corrupted"))
        self.assertEqual(status, "error")

    @patch("ldm_core.diagnostics.doctor.distribution")
    def test_verify_dependency_integrity_missing_non_critical_file(
        self, mock_distribution
    ):
        mock_dist = MagicMock()
        mock_dist.version = "1.0.0"
        mock_dist.read_text.return_value = (
            "../../../bin/pytest,sha256=expected_hash_value,0\n"
        )
        mock_file = MagicMock()
        mock_file.exists.return_value = False
        mock_dist.locate_file.return_value = mock_file
        mock_distribution.return_value = mock_dist

        res, status = _verify_dependency_integrity(self.manager.diagnostics, "some-pkg")
        self.assertEqual(res, "OK")
        self.assertTrue(status)


class TestDiagnosticsCompletion(unittest.TestCase):
    def setUp(self):
        self.manager = MockDiagManager()
        self.test_home = Path("/tmp/home-test")
        self.test_home.mkdir(parents=True, exist_ok=True)

    @patch("ldm_core.diagnostics.completions.get_actual_home")
    def test_cmd_completion_bash(self, mock_home):
        mock_home.return_value = self.test_home
        with patch("builtins.print") as mock_print:
            self.manager.diagnostics.cmd_completion("bash")
            self.assertTrue(mock_print.called)

    @patch("ldm_core.diagnostics.completions.get_actual_home")
    def test_cmd_completion_zsh(self, mock_home):
        mock_home.return_value = self.test_home
        with patch("builtins.print") as mock_print:
            self.manager.diagnostics.cmd_completion("zsh")
            self.assertTrue(mock_print.called)


class TestDiagnosticsSetupCompletion(unittest.TestCase):
    def setUp(self):
        self.manager = MockDiagManager()
        import tempfile

        self.temp_dir = tempfile.TemporaryDirectory()
        self.test_home = Path(self.temp_dir.name)

    def tearDown(self):
        self.temp_dir.cleanup()

    @patch("ldm_core.diagnostics.completions.get_actual_home")
    @patch.dict("os.environ", {"SHELL": "/bin/zsh"})
    def test_cmd_setup_completion_zsh(self, mock_home):
        mock_home.return_value = self.test_home

        # 1. Run first time (profile does not exist)
        self.manager.diagnostics.cmd_setup_completion("zsh")
        zshrc = self.test_home / ".zshrc"
        self.assertTrue(zshrc.exists())
        content = zshrc.read_text(encoding="utf-8")
        self.assertIn("# >>> LDM CLI AUTOCOMPLETE >>>", content)
        self.assertIn('eval "$(ldm completion zsh)"', content)
        self.assertIn("# <<< LDM CLI AUTOCOMPLETE <<<", content)

        # 2. Run second time (profile exists, should backup and update)
        zshrc.write_text(content + "\n# dummy comment\n", encoding="utf-8")
        self.manager.diagnostics.cmd_setup_completion("zsh")

        bak_file = self.test_home / ".zshrc.bak"
        self.assertTrue(bak_file.exists())
        self.assertIn("# dummy comment", bak_file.read_text(encoding="utf-8"))

        new_content = zshrc.read_text(encoding="utf-8")
        self.assertIn("# >>> LDM CLI AUTOCOMPLETE >>>", new_content)

    @patch("ldm_core.diagnostics.completions.get_actual_home")
    def test_cmd_setup_completion_bash(self, mock_home):
        mock_home.return_value = self.test_home

        # If .bash_profile exists but .bashrc does not, it should write to .bash_profile
        bash_profile = self.test_home / ".bash_profile"
        bash_profile.write_text("# existing profile", encoding="utf-8")

        self.manager.diagnostics.cmd_setup_completion("bash")
        self.assertTrue(bash_profile.exists())
        content = bash_profile.read_text(encoding="utf-8")
        self.assertIn('eval "$(ldm completion bash)"', content)
        self.assertFalse((self.test_home / ".bashrc").exists())

    @patch("ldm_core.diagnostics.completions.get_actual_home")
    def test_cmd_setup_completion_fish(self, mock_home):
        mock_home.return_value = self.test_home
        self.manager.diagnostics.cmd_setup_completion("fish")
        fish_config = self.test_home / ".config" / "fish" / "config.fish"
        self.assertTrue(fish_config.exists())
        content = fish_config.read_text(encoding="utf-8")
        self.assertIn("ldm completion fish | source", content)

    @patch("ldm_core.diagnostics.completions.get_actual_home")
    @patch("subprocess.run")
    def test_cmd_setup_completion_powershell(self, mock_run, mock_home):
        mock_home.return_value = self.test_home
        mock_run.side_effect = Exception("failed")

        self.manager.diagnostics.cmd_setup_completion("powershell")
        import sys

        if sys.platform == "win32":
            ps_profile = (
                self.test_home
                / "Documents"
                / "PowerShell"
                / "Microsoft.PowerShell_profile.ps1"
            )
        else:
            ps_profile = (
                self.test_home
                / ".config"
                / "powershell"
                / "Microsoft.PowerShell_profile.ps1"
            )

        self.assertTrue(ps_profile.exists())
        content = ps_profile.read_text(encoding="utf-8")
        self.assertIn(
            "ldm completion powershell | Out-String | Invoke-Expression", content
        )

    @patch("ldm_core.diagnostics.completions.get_actual_home")
    @patch("subprocess.run")
    def test_cmd_setup_completion_argcomplete_fallback(self, mock_run, mock_home):
        mock_home.return_value = self.test_home

        with patch.dict("sys.modules", {"argcomplete": None}):
            self.manager.diagnostics.cmd_setup_completion("zsh")

        called_args = [call[0][0] for call in mock_run.call_args_list]
        install_calls = [
            arg
            for arg in called_args
            if "pip" in arg and "install" in arg and "argcomplete" in arg
        ]
        self.assertTrue(len(install_calls) > 0)

    @patch("ldm_core.diagnostics.info.run_command")
    def test_cmd_status_project_not_found(self, mock_run):
        mock_run.return_value = ""
        with patch.object(self.manager, "detect_project_path", return_value=None):
            with self.assertRaises(SystemExit) as cm:
                self.manager.diagnostics.cmd_status(project_id="nonexistent")
            self.assertEqual(cm.exception.code, 1)

    @patch("ldm_core.diagnostics.info.run_command")
    def test_cmd_status_running_standard(self, mock_run):
        mock_run.side_effect = [
            "",  # liferay-proxy-global
            "",  # liferay-search-global
            "",  # liferay-docker-proxy
            "running\n",  # project running check (docker ps -a --format {{.State}})
        ]
        with patch.object(
            self.manager, "detect_project_path", return_value=Path("/tmp/myproj")
        ):
            with patch.object(
                self.manager,
                "read_meta",
                return_value={"tag": "2024.q1.3", "container_name": "myproj"},
            ):
                with self.assertRaises(SystemExit) as cm:
                    self.manager.diagnostics.cmd_status(project_id="myproj")
                self.assertEqual(cm.exception.code, 0)

    @patch("ldm_core.diagnostics.info.run_command")
    def test_cmd_status_stopped_standard(self, mock_run):
        mock_run.return_value = ""
        with patch.object(
            self.manager, "detect_project_path", return_value=Path("/tmp/myproj")
        ):
            with patch.object(
                self.manager,
                "read_meta",
                return_value={"tag": "2024.q1.3", "container_name": "myproj"},
            ):
                with self.assertRaises(SystemExit) as cm:
                    self.manager.diagnostics.cmd_status(project_id="myproj")
                self.assertEqual(cm.exception.code, 1)

    @patch("ldm_core.diagnostics.info.run_command")
    def test_cmd_status_detailed_running(self, mock_run):
        # We query container list: Name, Status, Image, Ports, Service
        mock_run.return_value = (
            "myproj-liferay-1\tUp 5 minutes (healthy)\tliferay/portal\t0.0.0.0:8080->8080/tcp, :::8080->8080/tcp\tliferay\n"
            "myproj-db-1\tUp 5 minutes\tpostgres:15\t0.0.0.0:5432->5432/tcp\tdb\n"
        )
        with patch.object(
            self.manager, "detect_project_path", return_value=Path("/tmp/myproj")
        ):
            with patch.object(
                self.manager,
                "read_meta",
                return_value={"tag": "2024.q1.3", "container_name": "myproj"},
            ):
                with self.assertRaises(SystemExit) as cm:
                    self.manager.diagnostics.cmd_status(
                        project_id="myproj", detailed=True
                    )
                self.assertEqual(cm.exception.code, 0)

    @patch("ldm_core.diagnostics.info.run_command")
    def test_cmd_status_custom_containers(self, mock_run):
        # Verify that custom containers are successfully parsed in the status table
        mock_run.return_value = (
            "myproj-liferay-1\tUp 5 minutes (healthy)\tliferay/portal\t0.0.0.0:8080->8080/tcp, :::8080->8080/tcp\tliferay\n"
            "myproj-db-1\tUp 5 minutes\tpostgres:15\t0.0.0.0:5432->5432/tcp\tdb\n"
            "myproj-wordpress\tUp 5 minutes\twordpress:latest\t0.0.0.0:9000->80/tcp\twordpress\n"
        )
        with patch.object(
            self.manager, "detect_project_path", return_value=Path("/tmp/myproj")
        ):
            with patch.object(
                self.manager,
                "read_meta",
                return_value={"tag": "2024.q1.3", "container_name": "myproj"},
            ):
                with self.assertRaises(SystemExit) as cm:
                    self.manager.diagnostics.cmd_status(
                        project_id="myproj", detailed=True
                    )
                self.assertEqual(cm.exception.code, 0)

    @patch("ldm_core.diagnostics.info.run_command")
    def test_cmd_status_json_standard(self, mock_run):
        # LDM-#1093: --json for status/ps -- same underlying data, no
        # table/color formatting, exit codes unchanged.
        mock_run.side_effect = [
            "",  # liferay-proxy-global
            "",  # liferay-search-global
            "",  # liferay-docker-proxy
            "running\n",  # project running check (docker ps -a --format {{.State}})
        ]
        with (
            patch.object(
                self.manager, "detect_project_path", return_value=Path("/tmp/myproj")
            ),
            patch.object(
                self.manager,
                "read_meta",
                return_value={"tag": "2024.q1.3", "container_name": "myproj"},
            ),
        ):
            import io
            from contextlib import redirect_stdout

            f = io.StringIO()
            with self.assertRaises(SystemExit) as cm, redirect_stdout(f):
                self.manager.diagnostics.cmd_status(project_id="myproj", as_json=True)
            self.assertEqual(cm.exception.code, 0)

        parsed = json.loads(f.getvalue())
        self.assertIn("infrastructure", parsed)
        self.assertIn("projects", parsed)
        self.assertEqual(len(parsed["projects"]), 1)
        entry = parsed["projects"][0]
        self.assertEqual(entry["project"], "myproj")
        self.assertTrue(entry["running"])
        self.assertIn("http_ready", entry)
        self.assertIn("http_status", entry)
        self.assertNotIn("\x1b[", f.getvalue())

    @patch("ldm_core.diagnostics.info.run_command")
    def test_cmd_status_json_detailed(self, mock_run):
        mock_run.return_value = "myproj-liferay-1\tUp 5 minutes (healthy)\tliferay/portal\t0.0.0.0:8080->8080/tcp, :::8080->8080/tcp\tliferay\n"
        with (
            patch.object(
                self.manager, "detect_project_path", return_value=Path("/tmp/myproj")
            ),
            patch.object(
                self.manager,
                "read_meta",
                return_value={"tag": "2024.q1.3", "container_name": "myproj"},
            ),
        ):
            import io
            from contextlib import redirect_stdout

            f = io.StringIO()
            with self.assertRaises(SystemExit) as cm, redirect_stdout(f):
                self.manager.diagnostics.cmd_status(
                    project_id="myproj", detailed=True, as_json=True
                )
            self.assertEqual(cm.exception.code, 0)

        parsed = json.loads(f.getvalue())
        entry = parsed["projects"][0]
        self.assertEqual(entry["project"], "myproj")
        self.assertTrue(entry["running"])
        self.assertIn("http_ready", entry)
        self.assertIn("http_status", entry)
        self.assertEqual(len(entry["containers"]), 1)
        self.assertEqual(entry["containers"][0]["service"], "liferay")
        self.assertNotIn("\x1b[", f.getvalue())

    @patch("ldm_core.diagnostics.info.run_command")
    def test_cmd_status_reports_not_created_when_containers_absent(self, mock_run):
        """LDM-#1872: `ldm status` had the identical defect fixed in `ldm
        list` (LDM-#1870, #1876) -- a project whose containers were removed
        entirely (e.g. `docker rm`) queried `docker ps -q --filter
        status=running`, which returns empty output both when nothing
        matches at all AND when a matched container simply isn't running,
        so both cases fell through to the same bare "Stopped" label. The
        fixed query is `docker ps -a --filter label=... --format
        {{.State}}`, which returns truly empty stdout only when nothing
        matches -- that must now report "Not Created" instead."""
        mock_run.side_effect = [
            "",  # liferay-proxy-global
            "",  # liferay-search-global
            "",  # liferay-docker-proxy
            "",  # project container state check -- nothing matches at all
        ]
        with (
            patch.object(
                self.manager, "detect_project_path", return_value=Path("/tmp/myproj")
            ),
            patch.object(
                self.manager,
                "read_meta",
                return_value={"tag": "2024.q1.3", "container_name": "myproj"},
            ),
        ):
            import io
            from contextlib import redirect_stdout

            f = io.StringIO()
            with self.assertRaises(SystemExit) as cm, redirect_stdout(f):
                self.manager.diagnostics.cmd_status(project_id="myproj", as_json=True)
            self.assertEqual(cm.exception.code, 1)

        entry = json.loads(f.getvalue())["projects"][0]
        self.assertEqual(entry["status"], "Not Created")
        self.assertFalse(entry["running"])

        mock_run.side_effect = [
            "",
            "",
            "",
            "",
        ]
        f2 = io.StringIO()
        with (
            patch.object(
                self.manager, "detect_project_path", return_value=Path("/tmp/myproj")
            ),
            patch.object(
                self.manager,
                "read_meta",
                return_value={"tag": "2024.q1.3", "container_name": "myproj"},
            ),
            self.assertRaises(SystemExit),
            redirect_stdout(f2),
        ):
            self.manager.diagnostics.cmd_status(project_id="myproj")
        table_output = f2.getvalue()
        self.assertIn("Not Created", table_output)
        self.assertNotIn("Stopped", table_output)

    @patch("ldm_core.diagnostics.info.run_command")
    def test_cmd_status_still_reports_stopped_when_container_present(self, mock_run):
        """A project whose container genuinely exists but is exited (as
        opposed to entirely absent) must still be reported "Stopped", not
        "Not Created" -- the fix must not conflate the two."""
        mock_run.side_effect = [
            "",  # liferay-proxy-global
            "",  # liferay-search-global
            "",  # liferay-docker-proxy
            "exited\n",  # project container state check -- one exited container
        ]
        with (
            patch.object(
                self.manager, "detect_project_path", return_value=Path("/tmp/myproj")
            ),
            patch.object(
                self.manager,
                "read_meta",
                return_value={"tag": "2024.q1.3", "container_name": "myproj"},
            ),
        ):
            import io
            from contextlib import redirect_stdout

            f = io.StringIO()
            with self.assertRaises(SystemExit) as cm, redirect_stdout(f):
                self.manager.diagnostics.cmd_status(project_id="myproj", as_json=True)
            self.assertEqual(cm.exception.code, 1)

        entry = json.loads(f.getvalue())["projects"][0]
        self.assertEqual(entry["status"], "Stopped")
        self.assertFalse(entry["running"])

    @patch("ldm_core.diagnostics.info.run_command")
    def test_cmd_status_detailed_reports_not_created_when_containers_absent(
        self, mock_run
    ):
        """LDM-#1872: same distinction as above, applied to the --detailed
        branch and its --json shape."""
        mock_run.return_value = ""
        with (
            patch.object(
                self.manager, "detect_project_path", return_value=Path("/tmp/myproj")
            ),
            patch.object(
                self.manager,
                "read_meta",
                return_value={"tag": "2024.q1.3", "container_name": "myproj"},
            ),
        ):
            import io
            from contextlib import redirect_stdout

            f = io.StringIO()
            with self.assertRaises(SystemExit) as cm, redirect_stdout(f):
                self.manager.diagnostics.cmd_status(
                    project_id="myproj", detailed=True, as_json=True
                )
            self.assertEqual(cm.exception.code, 1)

        entry = json.loads(f.getvalue())["projects"][0]
        self.assertEqual(entry["status"], "Not Created")
        self.assertFalse(entry["running"])
        self.assertEqual(entry["containers"], [])

        f2 = io.StringIO()
        with (
            patch.object(
                self.manager, "detect_project_path", return_value=Path("/tmp/myproj")
            ),
            patch.object(
                self.manager,
                "read_meta",
                return_value={"tag": "2024.q1.3", "container_name": "myproj"},
            ),
            self.assertRaises(SystemExit),
            redirect_stdout(f2),
        ):
            self.manager.diagnostics.cmd_status(project_id="myproj", detailed=True)
        self.assertIn("Not Created", f2.getvalue())

    @patch("ldm_core.docker_service.get_active_target")
    @patch("ldm_core.diagnostics.info.run_command")
    def test_cmd_status_standard_uses_remote_context(self, mock_run, mock_target):
        # LDM-#1090: the standard (non-detailed) status view built a bare
        # ["docker", "ps", ...] command, silently querying the local Docker
        # daemon even for a project running on a remote --node target.
        from ldm_core.config import TargetNode

        mock_target.return_value = TargetNode(name="node-a", host="10.0.0.5")
        mock_run.side_effect = [
            "",  # liferay-proxy-global
            "",  # liferay-search-global
            "",  # liferay-docker-proxy
            "running\n",  # project running check (docker ps -a --format {{.State}})
        ]
        with (
            patch.object(
                self.manager, "detect_project_path", return_value=Path("/tmp/myproj")
            ),
            patch.object(
                self.manager,
                "read_meta",
                return_value={
                    "tag": "2024.q1.3",
                    "container_name": "myproj",
                    "target": "node-a",
                },
            ),
        ):
            with self.assertRaises(SystemExit):
                self.manager.diagnostics.cmd_status(project_id="myproj")

        project_ps_call = mock_run.call_args_list[-1]
        cmd = project_ps_call[0][0]
        self.assertIn("--context", cmd)
        self.assertIn("node-a", cmd)

    @patch("ldm_core.docker_service.get_active_target")
    @patch("ldm_core.diagnostics.info.run_command")
    def test_cmd_status_detailed_uses_remote_context(self, mock_run, mock_target):
        from ldm_core.config import TargetNode

        mock_target.return_value = TargetNode(name="node-a", host="10.0.0.5")
        mock_run.return_value = "myproj-liferay-1\tUp 5 minutes (healthy)\tliferay/portal\t0.0.0.0:8080->8080/tcp\tliferay\n"
        with (
            patch.object(
                self.manager, "detect_project_path", return_value=Path("/tmp/myproj")
            ),
            patch.object(
                self.manager,
                "read_meta",
                return_value={
                    "tag": "2024.q1.3",
                    "container_name": "myproj",
                    "target": "node-a",
                },
            ),
        ):
            with self.assertRaises(SystemExit):
                self.manager.diagnostics.cmd_status(project_id="myproj", detailed=True)

        cmd = mock_run.call_args_list[-1][0][0]
        self.assertIn("--context", cmd)
        self.assertIn("node-a", cmd)

    @patch("ldm_core.diagnostics.completions.platform.system")
    @patch("ldm_core.diagnostics.completions.get_actual_home")
    @patch("ldm_core.diagnostics.completions.get_resource_path")
    @patch("pathlib.Path.mkdir")
    @patch("pathlib.Path.symlink_to")
    @patch("pathlib.Path.unlink")
    @patch("pathlib.Path.exists")
    @patch("pathlib.Path.is_symlink")
    def test_refresh_man_symlink(
        self,
        mock_is_symlink,
        mock_exists,
        mock_unlink,
        mock_symlink,
        mock_mkdir,
        mock_res_path,
        mock_home,
        mock_system,
    ):
        from ldm_core.diagnostics.completions import _refresh_man_symlink

        # Setup mocks for Linux scenario
        mock_system.return_value = "Linux"
        mock_home.return_value = Path("/tmp/home")
        mock_res_path.return_value = Path("/app/resources/ldm.1")
        mock_is_symlink.return_value = True
        mock_exists.return_value = True

        # Run the logic
        _refresh_man_symlink(self.manager.diagnostics)

        # Verify interactions
        self.assertTrue(mock_mkdir.called)
        self.assertTrue(mock_unlink.called)
        self.assertTrue(mock_symlink.called)


if __name__ == "__main__":
    unittest.main()


class TestDoctorEnvironmentMarkers(unittest.TestCase):
    def test_evaluate_marker(self):
        import sys

        from ldm_core.diagnostics.doctor import _evaluate_marker

        # Test empty marker evaluates to True
        self.assertTrue(_evaluate_marker(""))

        # Test matching sys_platform
        self.assertTrue(_evaluate_marker(f"sys_platform == '{sys.platform}'"))
        self.assertTrue(_evaluate_marker(f'sys_platform == "{sys.platform}"'))
        self.assertFalse(_evaluate_marker(f"sys_platform != '{sys.platform}'"))

        # Test non-matching sys_platform
        fake_platform = "fakeos" if sys.platform != "fakeos" else "otheros"
        self.assertFalse(_evaluate_marker(f"sys_platform == '{fake_platform}'"))
        self.assertTrue(_evaluate_marker(f"sys_platform != '{fake_platform}'"))


class TestRunInfoCredentialsMasking(unittest.TestCase):
    """Verifies that ldm info suppresses raw credentials array and masks sensitive password keys."""

    def test_run_info_credentials_masked_in_metadata(self):
        from pathlib import Path
        from unittest.mock import MagicMock, patch

        from ldm_core.diagnostics.info import run_info

        handler = MagicMock()
        handler.manager.detect_project_path.return_value = Path("/tmp/test-app")
        handler.manager.parse_version.return_value = (7, 4, 3, 132)
        handler.manager.read_meta.return_value = {
            "container_name": "test-app",
            "tag": "7.4.3.132",
            "admin_password": "supersecretpassword",  # pragma: allowlist secret
            "credentials": [
                {
                    "type": "admin",
                    "email": "test@liferay.com",
                    "password": "supersecretpassword",  # pragma: allowlist secret
                }
            ],
        }

        with (
            patch("ldm_core.ui.UI.raw") as mock_raw,
            patch(
                "ldm_core.docker_service.DockerService.get_status",
                return_value="stopped",
            ),
            patch("ldm_core.config.load_targets", return_value={}),
        ):
            run_info(handler, "test-app")

            output = "\n".join(
                call[0][0] for call in mock_raw.call_args_list if call[0]
            )
            self.assertNotIn("credentials", output)
            self.assertNotIn("supersecretpassword", output)


class TestOrphanedLdmVolumes(unittest.TestCase):
    """LDM-#1266/#1267: `ldm prune` must reclaim LDM's own named volumes safely.

    `docker volume prune -f` only ever removes ANONYMOUS volumes, and LDM
    creates exclusively named ones -- so the old call matched nothing LDM made
    while reporting success. `-a` is not the fix: it would also destroy the
    database volumes of stopped-but-wanted projects. Selection is therefore by
    ownership label, cross-referenced against the live project list.
    """

    LS_OUTPUT = (
        "dead-data\tdeadproj\tdata\n"
        "dead-state\tdeadproj\tstate\n"
        "live-data\tliveproj\tdata\n"
    )

    def _handler(self, registered):
        h = MagicMock()
        h.manager.find_dxp_roots.return_value = [
            {"path": Path(f"/tmp/{n}")} for n in registered
        ]
        return h

    @patch("ldm_core.diagnostics.prune.run_command")
    def test_selects_by_label_not_by_blanket_prune(self, mock_run):
        from ldm_core.diagnostics.prune import _list_ldm_volumes

        mock_run.return_value = self.LS_OUTPUT
        _list_ldm_volumes(["docker"])

        argv = mock_run.call_args[0][0]
        self.assertIn("--filter", argv)
        self.assertIn("label=com.liferay.ldm.managed=true", argv)
        # The dangerous form must never be issued from this path.
        self.assertNotIn("-a", argv)

    @patch("ldm_core.diagnostics.prune.run_command")
    def test_volume_of_a_registered_project_is_never_orphaned(self, mock_run):
        """The false-positive case: flagging a live project's DATA loses a database."""
        from ldm_core.diagnostics.prune import _orphaned_ldm_volumes

        mock_run.return_value = self.LS_OUTPUT
        orphans = _orphaned_ldm_volumes(self._handler(["liveproj"]), ["docker"])

        names = {n for n, _, _ in orphans}
        self.assertNotIn("live-data", names)
        self.assertEqual({"dead-data", "dead-state"}, names)

    @patch("ldm_core.diagnostics.prune.run_command")
    def test_fails_closed_when_the_project_list_is_unavailable(self, mock_run):
        """If ownership can't be established, offer nothing rather than guess."""
        from ldm_core.diagnostics.prune import _orphaned_ldm_volumes

        mock_run.return_value = self.LS_OUTPUT
        h = MagicMock()
        h.manager.find_dxp_roots.side_effect = OSError("registry unreadable")

        self.assertEqual([], _orphaned_ldm_volumes(h, ["docker"]))

    @patch("ldm_core.diagnostics.prune.run_command")
    def test_prune_all_never_removes_data_volumes(self, mock_run):
        """--all may sweep regenerable state, but never a database."""
        from ldm_core.diagnostics.prune import _remove_orphaned_volumes

        h = MagicMock()
        h.manager.non_interactive = True  # automation: no prompts available
        _remove_orphaned_volumes(
            h,
            ["docker"],
            disposable=[("dead-state", "deadproj", "state")],
            destructive=[("dead-data", "deadproj", "data")],
            prune_all=True,
        )

        removed = [c[0][0] for c in mock_run.call_args_list if "rm" in c[0][0]]
        flat = " ".join(" ".join(a) for a in removed)
        self.assertIn("dead-state", flat)
        self.assertNotIn("dead-data", flat, "Regression: --all removed a DATA volume")


class TestLegacyVolumeSweep(unittest.TestCase):
    """LDM-#1267 Part 3: volumes created before ownership labelling existed.

    Docker applies volume labels only at creation -- declaring labels in compose
    for an existing volume leaves `.Labels` empty. Every installation predating
    the labelling change therefore has permanently unlabelled volumes that the
    label-driven sweep cannot see, which would otherwise make `ldm prune`
    useless on exactly the long-lived machines it was built for.

    Ownership here is inferred from the NAME, which is weaker evidence than a
    label -- so every test below pins a guard against over-reach.
    """

    ALL_VOLUMES = (
        "deadproj-data deadproj-state deadproj-db-db-data "
        "liveproj-data liveproj-state "
        "somebodyelse-cache postgres_data random-volume "
        "labelled-data"
    )

    def _handler(self, registered=("liveproj",)):
        h = MagicMock()
        h.manager.find_dxp_roots.return_value = [
            {"path": Path(f"/tmp/{n}")} for n in registered
        ]
        return h

    def _run(self, mock_run, labelled_output=""):
        from ldm_core.diagnostics.prune import _legacy_volume_candidates

        # first call = labelled listing, second = all volumes
        mock_run.side_effect = [labelled_output, self.ALL_VOLUMES]
        return _legacy_volume_candidates(self._handler(), ["docker"])

    @patch("ldm_core.diagnostics.prune.run_command")
    def test_registered_project_volumes_are_never_offered(self, mock_run):
        """The data-loss case: a live project's volumes must be untouchable."""
        groups = self._run(mock_run)
        flat = {n for vols in groups.values() for n, _ in vols}

        self.assertNotIn("liveproj-data", flat)
        self.assertNotIn("liveproj-state", flat)

    @patch("ldm_core.diagnostics.prune.run_command")
    def test_non_ldm_shaped_volumes_are_ignored(self, mock_run):
        """Third-party volumes must not be swept up by name matching."""
        groups = self._run(mock_run)
        flat = {n for vols in groups.values() for n, _ in vols}

        for name in ("somebodyelse-cache", "postgres_data", "random-volume"):
            self.assertNotIn(name, flat, f"{name} is not LDM-shaped")

    @patch("ldm_core.diagnostics.prune.run_command")
    def test_already_labelled_volumes_are_left_to_the_label_sweep(self, mock_run):
        """Part 2 owns labelled volumes; Part 3 must not double-handle them."""
        groups = self._run(mock_run, labelled_output="labelled-data\tsomeproj\tdata\n")
        flat = {n for vols in groups.values() for n, _ in vols}

        self.assertNotIn("labelled-data", flat)

    @patch("ldm_core.diagnostics.prune.run_command")
    def test_candidates_are_grouped_by_derived_project(self, mock_run):
        groups = self._run(mock_run)

        self.assertIn("deadproj", groups)
        self.assertEqual(
            {"deadproj-data", "deadproj-state", "deadproj-db-db-data"},
            {n for n, _ in groups["deadproj"]},
        )

    @patch("ldm_core.diagnostics.prune.run_command")
    def test_never_removes_anything_non_interactively(self, mock_run):
        """--all and CI must not be able to trigger a name-inferred deletion."""
        from ldm_core.diagnostics.prune import _sweep_legacy_volumes

        h = self._handler()
        h.manager.non_interactive = True
        mock_run.side_effect = ["", self.ALL_VOLUMES]

        _sweep_legacy_volumes(h, ["docker"], is_dry_run=False)

        argvs = [c[0][0] for c in mock_run.call_args_list]
        removals = [a for a in argvs if "volume" in a and "rm" in a]
        self.assertEqual(
            [],
            removals,
            f"Regression: a name-inferred deletion ran without a human: {removals}",
        )


class TestInfoReportsEffectiveNames(unittest.TestCase):
    """LDM-#1351: `ldm info` must report the name applied to each thing.

    Metadata stores the project name VERBATIM by design (#1307/#1321:
    "metadata records the name verbatim, Docker receives a transcoded ASCII
    name"). `run_info` printed those raw values, so for a project named
    `Saarbrücken` it offered container names that do not exist -- and queried
    Docker with one, which is why Status read `unknown` while `ldm list`, which
    does sanitize, reported the true status for the same project.

    The project name itself stays verbatim: that is what the user types.
    """

    RAW = "Saarbr\u00fccken"  # Saarbrücken
    SAFE = "Saarbruecken"  # sanitize_id expands the umlaut

    def _run(self, extra_meta=None, status="running"):
        from pathlib import Path as _Path
        from unittest.mock import MagicMock, patch

        from ldm_core.diagnostics.info import run_info

        meta = {
            "container_name": self.RAW,
            "liferay_container_name": self.RAW,
            "db_container_name": f"{self.RAW}-db",
            "tunnel_container_name": f"{self.RAW}-lfr-tunnel",
            "tag": "2026.q1.12-lts",
            "use_shared_search": "true",
        }
        meta.update(extra_meta or {})

        handler = MagicMock()
        handler.manager.detect_project_path.return_value = _Path("/tmp") / self.RAW
        handler.manager.parse_version.return_value = (2026, 1, 12)
        handler.manager.read_meta.return_value = meta
        handler.manager.defaults.get.side_effect = lambda _k, default=None: default

        captured: dict[str, Any] = {}
        with (
            patch("ldm_core.ui.UI.raw") as mock_raw,
            patch(
                "ldm_core.docker_service.DockerService.get_status", return_value=status
            ) as mock_status,
            patch("ldm_core.config.load_targets", return_value={}),
        ):
            run_info(handler, self.RAW)
            captured["out"] = "\n".join(
                c[0][0] for c in mock_raw.call_args_list if c[0]
            )
            captured["status_arg"] = (
                mock_status.call_args[0][0] if mock_status.call_args else None
            )
        return captured

    def test_the_status_lookup_uses_the_name_docker_knows(self):
        """The functional half: querying the verbatim name could never match."""
        got = self._run()
        self.assertEqual(self.SAFE, got["status_arg"])

    def test_container_names_are_reported_transcoded(self):
        out = self._run()["out"]
        self.assertIn(self.SAFE, out)
        self.assertIn(f"{self.SAFE}-db", out)
        self.assertIn(f"{self.SAFE}-lfr-tunnel", out)

    def test_no_container_row_offers_a_name_docker_does_not_have(self):
        """These lines exist to be pasted into `docker logs`."""
        out = self._run()["out"]
        for line in out.splitlines():
            if any(k in line for k in ("Liferay:", "Database:", "Tunnel:")):
                self.assertNotIn(self.RAW, line, line)

    def test_the_project_heading_stays_verbatim(self):
        """The user typed the real name; only Docker-facing values change."""
        out = self._run()["out"]
        self.assertIn(self.RAW, out)

    def test_the_index_prefix_is_lowercased(self):
        """Liferay lowercases it via CompanyIdIndexNameBuilder.setIndexNamePrefix."""
        out = self._run()["out"]
        self.assertIn(f"ldm-{self.SAFE.lower()}-", out)
        self.assertNotIn(f"ldm-{self.SAFE}-", out)

    def test_shared_mode_names_the_cluster_not_a_phantom_container(self):
        """In shared mode the compose defines only `liferay` -- no <project>-db."""
        out = self._run(extra_meta={"database_mode": "shared"})["out"]
        self.assertIn("liferay-db-global", out)
        self.assertIn("lportal_saarbruecken", out)
        for line in out.splitlines():
            if "Database:" in line:
                self.assertNotIn(f"{self.SAFE}-db", line, line)

    def test_isolated_mode_still_names_the_project_database_container(self):
        """Guard against over-reach: the isolated row must keep working."""
        out = self._run(extra_meta={"database_mode": "isolated"})["out"]
        self.assertIn(f"{self.SAFE}-db", out)
        self.assertNotIn("liferay-db-global", out)


class TestPruneRespectsProjectUuid(unittest.TestCase):
    """LDM-#1395: a renamed project keeps its ORIGINAL name on its Docker labels.

    Matching owners by name alone therefore reports a live, renamed project's
    containers as orphans and offers them for deletion. The UUID is stable across
    a rename, so it is the reliable owner check.
    """

    UUID = "1234abcd-0000-4444-8888-99990000ffff"

    def _run(self, container_label_name, container_label_uuid, project_uuid):
        """Drives run_prune with one container and one live project."""
        from ldm_core.diagnostics import prune as prune_mod

        handler = MagicMock()
        handler.manager.dry_run = True
        handler.manager.args = MagicMock(
            all=False, clean_hosts=False, seeds=False, samples=False, images=False
        )
        handler.manager.target = None
        handler.manager.find_dxp_roots.return_value = [{"path": Path("/tmp/renamed")}]
        handler.manager.read_meta.return_value = {
            "container_name": "new-name",
            "uuid": project_uuid,
        }

        def fake_run(cmd, *_a, **_k):
            joined = " ".join(str(c) for c in cmd)
            if (
                "ps" in cmd
                and "--filter" in joined
                and "label=com.liferay.ldm.project" in joined
            ):
                return f"old-name|{container_label_name}|{container_label_uuid}"
            return ""

        reported = []
        with (
            patch.object(prune_mod, "run_command", side_effect=fake_run),
            # LDM-#1409: run_prune also asks DockerService whether the global
            # search container is up. DockerService's statics call the
            # module-scope run_command in docker_service.py, which the patch
            # above does not reach, so this test issued a real
            # `docker ps -f name=^liferay-search-global$` on every run.
            patch("ldm_core.docker_service.run_command", return_value=""),
            patch.object(
                prune_mod.UI, "detail", side_effect=lambda m: reported.append(str(m))
            ),
            patch.object(prune_mod.UI, "raw"),
            patch.object(prune_mod.UI, "success"),
            patch.object(prune_mod.UI, "heading"),
            patch.object(prune_mod.UI, "warning"),
            patch.object(prune_mod.UI, "info"),
            patch.object(prune_mod, "_orphaned_ldm_volumes", return_value=[]),
        ):
            prune_mod.run_prune(handler)
        return " ".join(reported)

    def test_a_renamed_projects_containers_are_not_orphans(self):
        """The container still says 'old-name'; the project is now 'new-name'."""
        out = self._run("old-name", self.UUID, self.UUID)
        self.assertIn("No orphaned containers found", out)
        self.assertNotIn(
            "Found 1 orphaned", out, "a live renamed project must not be pruned"
        )

    def test_a_genuinely_dead_projects_containers_still_are(self):
        """The safeguard must not blind prune to real orphans."""
        out = self._run("gone-project", "some-other-uuid", self.UUID)
        self.assertIn("Found 1 orphaned containers", out)


class TestRemotePruneSparesOtherMachinesProjects(unittest.TestCase):
    """LDM-#2459: `ldm -y system prune --node <t>` judged ownership from THIS
    machine's registry, so on a shared node every project started from another
    machine looked orphaned -- and `-y` / `--all` force-removed its containers
    and deleted its search snapshots. A remote target must never sweep those
    on that evidence, while image and build-cache pruning keep working.
    """

    FOREIGN = "other-user-liferay"
    FOREIGN_DB = "other-project-db"
    FOREIGN_SNAPSHOT = "other-project-20261120-101010"
    SEARCH_ALL = "_snapshot/liferay_backup/_all"

    def setUp(self):
        import os
        import tempfile

        tmp = tempfile.mkdtemp(dir=TEST_TMP_ROOT)
        # Seeds, samples and certs resolve through LDM_HOME, .tmp files through
        # SCRIPT_DIR. Neither may reach the developer's real state.
        env = patch.dict(os.environ, {"LDM_HOME": tmp}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("LDM_DOCKER_TUNNEL", None)
        script_dir = patch("ldm_core.diagnostics.prune.SCRIPT_DIR", Path(tmp))
        script_dir.start()
        self.addCleanup(script_dir.stop)

    @staticmethod
    def _handler(*, target, prune_all, images=True):
        handler = MagicMock()
        handler.manager.dry_run = False
        handler.manager.non_interactive = True  # -y
        handler.manager.verbose = False
        handler.manager.args = MagicMock(
            all=prune_all,
            clean_hosts=False,
            seeds=False,
            samples=False,
            images=images,
            legacy_volumes=False,
        )
        handler.manager.target = "t" if target else None
        # The local registry knows only this machine's own project.
        handler.manager.find_dxp_roots.return_value = [{"path": Path("/tmp/mine")}]
        handler.manager.read_meta.return_value = {
            "container_name": "mine",
            "uuid": "local-uuid",
        }
        handler.manager.run_command.return_value = ""
        handler.manager._list_hosts_entries.return_value = []
        return handler

    @staticmethod
    def _node(target):
        from ldm_core.config import TargetNode

        if target:
            return TargetNode(name="t", host="10.20.30.40")
        return TargetNode(name="local", host="localhost", is_default=True)

    def _run(self, *, target, prune_all=False, handler=None):
        from ldm_core.diagnostics import prune as prune_mod

        if handler is None:
            handler = self._handler(target=target, prune_all=prune_all)
        commands = []

        def fake_run(cmd, *_a, **_k):
            commands.append([str(c) for c in cmd])
            joined = " ".join(str(c) for c in cmd)
            if "ps" in cmd and "label=com.liferay.ldm.project" in joined:
                return f"{self.FOREIGN}|other-project|foreign-uuid"
            if "ps" in cmd:
                return f"{self.FOREIGN}\n{self.FOREIGN_DB}"
            return ""

        def fake_exec(_name, cmd, *_a, **_k):
            if any(self.SEARCH_ALL in str(c) for c in cmd):
                return json.dumps({"snapshots": [{"snapshot": self.FOREIGN_SNAPSHOT}]})
            return ""

        with (
            patch(
                "ldm_core.docker_service.get_active_target",
                return_value=self._node(target),
            ),
            patch.object(prune_mod, "run_command", side_effect=fake_run),
            patch("ldm_core.docker_service.run_command", return_value=""),
            patch(
                "ldm_core.docker_service.DockerService.is_running", return_value=True
            ),
            patch(
                "ldm_core.docker_service.DockerService.exec", side_effect=fake_exec
            ) as mock_exec,
            patch("ldm_core.docker_service.DockerService.rm") as mock_rm,
            patch.object(prune_mod, "_orphaned_ldm_volumes", return_value=[]),
            patch("builtins.print"),
            patch.object(prune_mod.UI, "detail"),
            patch.object(prune_mod.UI, "raw"),
            patch.object(prune_mod.UI, "success"),
            patch.object(prune_mod.UI, "heading"),
            patch.object(prune_mod.UI, "warning"),
            patch.object(prune_mod.UI, "info"),
        ):
            prune_mod.run_prune(handler)

        snapshot_deletes = [
            [str(x) for x in c.args[1]]
            for c in mock_exec.call_args_list
            if "DELETE" in [str(x) for x in c.args[1]]
        ]
        return mock_rm, snapshot_deletes, commands

    def _assert_images_still_pruned(self, commands):
        self.assertIn(["docker", "--context", "t", "image", "prune", "-af"], commands)
        self.assertIn(["docker", "--context", "t", "builder", "prune", "-af"], commands)

    def test_yes_on_a_remote_target_removes_no_foreign_container(self):
        mock_rm, _deletes, commands = self._run(target=True)
        self.assertEqual(mock_rm.call_args_list, [])
        self._assert_images_still_pruned(commands)

    def test_all_on_a_remote_target_removes_no_foreign_container(self):
        mock_rm, _deletes, commands = self._run(target=True, prune_all=True)
        self.assertEqual(mock_rm.call_args_list, [])
        self._assert_images_still_pruned(commands)

    def test_yes_on_a_remote_target_deletes_no_foreign_snapshot(self):
        _rm, deletes, _commands = self._run(target=True)
        self.assertEqual(deletes, [])

    def test_all_on_a_remote_target_deletes_no_foreign_snapshot(self):
        _rm, deletes, _commands = self._run(target=True, prune_all=True)
        self.assertEqual(deletes, [])

    def test_local_orphans_are_still_removed(self):
        """The guard must not blind local prune to genuine orphans."""
        mock_rm, deletes, commands = self._run(target=False)
        removed = [c.args[0] for c in mock_rm.call_args_list]
        self.assertIn(self.FOREIGN, removed)
        self.assertIn(self.FOREIGN_DB, removed)
        self.assertTrue(
            any(self.FOREIGN_SNAPSHOT in " ".join(d) for d in deletes),
            f"a local orphan snapshot should still be deleted, got {deletes}",
        )
        self.assertIn(["docker", "image", "prune", "-af"], commands)

    HELPER_ID = "abcdef1234567890"

    def _helper_removals(self, *, target):
        """`docker rm -f` calls issued for a non-running LDM helper container.

        The helper is in `created` state: on a shared node that is exactly
        another user's helper about to start.
        """
        handler = self._handler(target=target, prune_all=False)

        def manager_run(cmd, *_a, **_k):
            if "label=com.liferay.ldm.helper" in [str(c) for c in cmd]:
                return f"{self.HELPER_ID}\tldm-helper-chown\tcreated"
            return ""

        handler.manager.run_command.side_effect = manager_run
        self._run(target=target, handler=handler)
        return [
            [str(x) for x in c.args[0]]
            for c in handler.manager.run_command.call_args_list
            if "rm" in [str(x) for x in c.args[0]]
            and self.HELPER_ID in [str(x) for x in c.args[0]]
        ]

    def test_yes_on_a_remote_target_removes_no_helper_container(self):
        self.assertEqual(self._helper_removals(target=True), [])

    def test_local_stray_helpers_are_still_removed(self):
        self.assertEqual(
            self._helper_removals(target=False),
            [["docker", "rm", "-f", self.HELPER_ID]],
        )

    def _volume_consent(self, *, target):
        from ldm_core.diagnostics import prune as prune_mod

        handler = self._handler(target=target, prune_all=True, images=False)
        orphan_state = [("other-project-osgi-state", "other-project", "state")]
        with (
            patch(
                "ldm_core.docker_service.get_active_target",
                return_value=self._node(target),
            ),
            patch.object(prune_mod, "run_command", return_value=""),
            patch("ldm_core.docker_service.run_command", return_value=""),
            patch.object(prune_mod, "_orphaned_ldm_volumes", return_value=orphan_state),
            patch.object(prune_mod, "_remove_orphaned_volumes") as mock_remove,
            patch("builtins.print"),
            patch.object(prune_mod.UI, "detail"),
            patch.object(prune_mod.UI, "success"),
            patch.object(prune_mod.UI, "heading"),
            patch.object(prune_mod.UI, "warning"),
            patch.object(prune_mod.UI, "info"),
        ):
            prune_mod.run_prune(handler)
        self.assertTrue(mock_remove.called)
        return mock_remove.call_args.args[4]

    def test_all_on_a_remote_target_does_not_imply_state_volume_consent(self):
        self.assertFalse(self._volume_consent(target=True))

    def test_all_locally_still_implies_state_volume_consent(self):
        self.assertTrue(self._volume_consent(target=False))


class TestInfoReportsTheProjectId(unittest.TestCase):
    """LDM-#1393: the UUID is LDM's primary key and is deliberately hidden from
    routine output -- users think in project names. `ldm info` is the diagnostic
    view, and it is where the UUID earns its place: it is the value carried on
    the Docker ownership labels (#1395), so it is what you match when working
    out which resources belong to which project."""

    UUID = "eea28136-495b-4d43-87fb-b2e84e2543ba"

    def _run(self, meta_extra):
        from pathlib import Path as _Path

        from ldm_core.diagnostics.info import run_info

        meta = {
            "container_name": "InfoCheck",
            "tag": "2026.q1.12-lts",
        }
        meta.update(meta_extra)

        handler = MagicMock()
        handler.manager.detect_project_path.return_value = _Path("/tmp/InfoCheck")
        handler.manager.parse_version.return_value = (2026, 1, 12)
        handler.manager.read_meta.return_value = meta
        handler.manager.defaults.get.side_effect = lambda _k, default=None: default

        with (
            patch("ldm_core.ui.UI.raw") as mock_raw,
            patch(
                "ldm_core.docker_service.DockerService.get_status",
                return_value="running",
            ),
            patch("ldm_core.config.load_targets", return_value={}),
        ):
            run_info(handler, "InfoCheck")
            return "\n".join(c[0][0] for c in mock_raw.call_args_list if c[0])

    def test_the_id_is_shown_when_the_project_has_one(self):
        out = self._run({"uuid": self.UUID})
        self.assertIn(self.UUID, out)
        self.assertIn("ID:", out)

    def test_no_empty_row_for_a_project_created_before_uuids(self):
        """A project with no UUID is a legitimate state, not an error -- show
        nothing rather than a blank field."""
        out = self._run({})
        self.assertNotIn("ID:", out)


class TestPruneHostsGuard(unittest.TestCase):
    """LDM-#1416: `--all` both enabled the hosts wipe and skipped its own
    confirmation, because `prune_all or (...)` short-circuits before UI.confirm
    is evaluated. A maintainer lost 15 entries -- hostnames for real
    client-extension projects -- to an unexplained `Password:` prompt with no
    list and no question.

    `--all` means "prune all categories", not "skip all confirmations".
    """

    ENTRIES: typing.ClassVar[list[str]] = ["ldm.demo", "aica.local", "forge.demo"]

    def _run(
        self,
        *,
        prune_all,
        confirm_answer,
        non_interactive=False,
        system="Darwin",
        wsl=False,
    ):
        from ldm_core.diagnostics import prune as prune_mod

        handler = MagicMock()
        handler.manager.is_wsl.return_value = wsl
        handler.manager.dry_run = False
        handler.manager.non_interactive = non_interactive
        handler.manager.args = MagicMock(
            all=prune_all, clean_hosts=True, seeds=False, samples=False, images=False
        )
        handler.manager.target = None
        handler.manager.find_dxp_roots.return_value = []
        handler.manager._list_hosts_entries.return_value = list(self.ENTRIES)

        shown = []
        with (
            patch.object(prune_mod, "run_command", return_value=""),
            patch.object(prune_mod.UI, "confirm", return_value=confirm_answer) as conf,
            patch.object(
                prune_mod.UI, "raw", side_effect=lambda m="": shown.append(str(m))
            ),
            patch.object(
                prune_mod.UI, "warning", side_effect=lambda m: shown.append(str(m))
            ),
            patch.object(prune_mod.UI, "detail"),
            patch.object(prune_mod.UI, "info"),
            patch.object(prune_mod.UI, "heading"),
            patch.object(prune_mod.UI, "success"),
            patch.object(prune_mod, "_orphaned_ldm_volumes", return_value=[]),
            patch.object(prune_mod.platform, "system", return_value=system),
        ):
            prune_mod.run_prune(handler)
        return handler, conf, "\n".join(shown)

    def test_all_no_longer_skips_the_confirmation(self):
        """The regression: --all reached the removal without ever asking."""
        handler, confirm, _ = self._run(prune_all=True, confirm_answer=False)
        confirm.assert_called()
        handler.manager._remove_hosts_entries.assert_not_called()

    def test_declining_leaves_the_hosts_file_alone(self):
        handler, _, _ = self._run(prune_all=False, confirm_answer=False)
        handler.manager._remove_hosts_entries.assert_not_called()

    def test_accepting_still_removes_them(self):
        """Refusing by default must not remove the capability."""
        handler, _, _ = self._run(prune_all=True, confirm_answer=True)
        handler.manager._remove_hosts_entries.assert_called_once_with(all_ldm=True)

    def test_the_entries_are_listed_before_the_sudo_prompt(self):
        """The user cannot judge the request without seeing it -- and the sudo
        prompt arrives with no explanation otherwise."""
        _, _, shown = self._run(prune_all=True, confirm_answer=False)
        for host in self.ENTRIES:
            self.assertIn(host, shown, f"{host} was not shown before removal")
        self.assertIn("sudo", shown.lower())
        self.assertIn("reclaims no disk space", shown.lower())

    def test_windows_and_wsl_name_uac_not_sudo(self):
        """LDM-#2655: Windows has no sudo; the hosts edit asks through UAC,
        and so does WSL, which edits the Windows hosts file."""
        for system, wsl in (("Windows", False), ("Linux", True)):
            with self.subTest(system=system, wsl=wsl):
                _, _, shown = self._run(
                    prune_all=True, confirm_answer=False, system=system, wsl=wsl
                )
                self.assertIn("administrator rights (a UAC prompt)", shown)
                self.assertNotIn("sudo", shown.lower())

    def test_y_still_means_do_not_ask_me(self):
        """-y is how a user opts out of prompts; --all is not."""
        handler, confirm, _ = self._run(
            prune_all=True, confirm_answer=False, non_interactive=True
        )
        confirm.assert_not_called()
        handler.manager._remove_hosts_entries.assert_called_once_with(all_ldm=True)

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from ldm_core.handlers.base import BaseHandler
from ldm_core.handlers.runtime import RuntimeService
from ldm_core.tests.tmproot import TEST_TMP_ROOT


class MockRuntime(BaseHandler):
    def __init__(self):
        self.args = MagicMock()
        self.args.tag_latest = False
        self.args.tag_prefix = None
        self.args.timeout = 900
        self.verbose = False
        self.non_interactive = True
        self.dry_run = False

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


class TestOrchestration(unittest.TestCase):
    def setUp(self):
        from unittest.mock import MagicMock, patch

        self.tmp_dir_obj = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self.tmp_dir_obj.name)
        self.handler = MockRuntime()
        self.handler.detect_project_path = MagicMock(return_value=self.tmp_dir)  # type: ignore[method-assign]

        # Globally mock requests.get for _wait_for_ready tests to prevent hanging/failing
        self.req_patcher = patch("requests.get")
        self.mock_req = self.req_patcher.start()
        self.mock_req.return_value = MagicMock(status_code=200)

        self.update_patcher = patch(
            "ldm_core.diagnostics.doctor.check_for_updates", return_value=(None, None)
        )
        self.update_patcher.start()

    def tearDown(self):
        self.req_patcher.stop()
        self.update_patcher.stop()

    def test_resolve_container_label_discovery(self):
        """Verify that resolve_container uses Docker labels for discovery."""
        with patch.object(BaseHandler, "run_command") as mock_run:
            # Mock 'docker ps' returning a renamed container
            mock_run.return_value = "a8cf79c6a3b2_my-project-liferay-1"

            res = self.handler.resolve_container("my-project", "liferay")

            # Verify the call used labels
            mock_run.assert_called()
            args = mock_run.call_args[0][0]
            self.assertIn("label=com.liferay.ldm.project=my-project", args)
            self.assertIn("label=com.docker.compose.service=liferay", args)

            # Verify it returned the discovered name
            self.assertEqual(res, "a8cf79c6a3b2_my-project-liferay-1")

    def test_resolve_container_fallback(self):
        """Verify that resolve_container falls back to standard name if labels fail."""
        with patch.object(BaseHandler, "run_command") as mock_run:
            mock_run.return_value = ""

            res = self.handler.resolve_container("my-project", "db")

            self.assertEqual(res, "my-project-db-1")

    @patch("ldm_core.docker_service.get_active_target")
    def test_cmd_stop_basic(self, mock_target):
        from ldm_core.config import TargetNode

        mock_target.return_value = TargetNode(
            name="local", host="localhost", is_default=True
        )
        with patch.object(BaseHandler, "run_command") as mock_run:
            self.handler.cmd_stop("test")
            # Verify stop command was issued
            mock_run.assert_called()
            call_args = mock_run.call_args[0][0]
            self.assertIn("stop", call_args)

    @patch("ldm_core.docker_service.get_active_target")
    def test_cmd_stop_remote_target(self, mock_target):
        """LDM-#1090/#1133: cmd_stop must resolve the project's own target
        (via meta["target"]), not always the local daemon -- previously it
        used the non-target-aware get_compose_cmd(), which always
        hardcoded a local prefix regardless of where the project actually
        runs."""
        from ldm_core.config import TargetNode

        mock_target.return_value = TargetNode(name="node-a", host="34.1.1.1")
        with (
            patch.object(
                self.handler.manager, "read_meta", return_value={"target": "node-a"}
            ),
            patch.object(BaseHandler, "run_command") as mock_run,
        ):
            self.handler.cmd_stop("test")
            call_args = mock_run.call_args[0][0]
            self.assertIn("--context", call_args)
            self.assertIn("node-a", call_args)
            self.assertIn("stop", call_args)

    @patch("ldm_core.docker_service.get_active_target")
    def test_cmd_restart_basic(self, mock_target):
        from ldm_core.config import TargetNode

        mock_target.return_value = TargetNode(
            name="local", host="localhost", is_default=True
        )
        with patch.object(BaseHandler, "run_command") as mock_run:
            self.handler.cmd_restart("test")
            mock_run.assert_called()
            call_args = mock_run.call_args[0][0]
            self.assertIn("restart", call_args)

    @patch("ldm_core.docker_service.get_active_target")
    def test_cmd_restart_remote_target(self, mock_target):
        """LDM-#1090/#1133: same issue/fix as test_cmd_stop_remote_target."""
        from ldm_core.config import TargetNode

        mock_target.return_value = TargetNode(name="node-b", host="5.6.7.8")
        with (
            patch.object(
                self.handler.manager, "read_meta", return_value={"target": "node-b"}
            ),
            patch.object(BaseHandler, "run_command") as mock_run,
        ):
            self.handler.cmd_restart("test")
            call_args = mock_run.call_args[0][0]
            self.assertIn("--context", call_args)
            self.assertIn("node-b", call_args)
            self.assertIn("restart", call_args)

    @patch("ldm_core.docker_service.get_active_target")
    @patch("shutil.rmtree")
    def test_cmd_down_with_delete(self, mock_rmtree, mock_target):
        from ldm_core.config import TargetNode

        mock_target.return_value = TargetNode(
            name="local", host="localhost", is_default=True
        )
        with (
            patch.object(BaseHandler, "run_command"),
            patch.object(Path, "exists", return_value=True),
        ):
            self.handler.cmd_down("test", delete=True)
            # Verify down command AND directory deletion
            self.assertTrue(mock_rmtree.called)

    @patch("ldm_core.docker_service.get_active_target")
    def test_cmd_down_remote_target(self, mock_target):
        """LDM-#1090/#1133: cmd_down's compose-down and orphan-sweep docker
        ps/rm calls must all target the project's own resolved target, not
        always the local daemon."""
        from ldm_core.config import TargetNode

        mock_target.return_value = TargetNode(name="node-a", host="34.1.1.1")
        with (
            patch.object(
                self.handler.manager, "read_meta", return_value={"target": "node-a"}
            ),
            patch.object(BaseHandler, "run_command") as mock_run,
            patch.object(Path, "exists", return_value=True),
        ):
            mock_run.return_value = ""
            self.handler.cmd_down("test")
            calls_with_context = [
                c for c in mock_run.call_args_list if "--context" in c.args[0]
            ]
            self.assertTrue(
                calls_with_context, "No run_command call used --context node-a"
            )
            for c in calls_with_context:
                self.assertIn("node-a", c.args[0])

    @patch("ldm_core.docker_service.get_active_target")
    @patch("ldm_core.runtime.orchestration.subprocess.run")
    @patch("shutil.rmtree")
    def test_cmd_down_delete_drops_shared_db_via_remote_target(
        self, mock_rmtree, mock_sub_run, mock_target
    ):
        """cmd_down(delete=True)'s shared-DB-drop docker exec must honor the
        project's resolved target (#1133) -- previously hardcoded "docker",
        silently dropping the schema on the LOCAL daemon's shared container
        instead of the remote one actually hosting it."""
        from ldm_core.config import TargetNode

        mock_target.return_value = TargetNode(name="node-a", host="34.1.1.1")
        with (
            patch.object(
                self.handler.manager,
                "read_meta",
                return_value={
                    "target": "node-a",
                    "database_mode": "shared",
                    "db_type": "postgresql",
                    "project_name": "test",
                },
            ),
            patch.object(BaseHandler, "run_command", return_value=""),
            patch.object(Path, "exists", return_value=True),
        ):
            self.handler.cmd_down("test", delete=True)

        self.assertTrue(mock_sub_run.called)

        # LDM-#2077: find the drop among the calls rather than assuming it is
        # the last one. The teardown now also removes the project directory on
        # the node, which runs after this and was silently becoming
        # `call_args`. The assertion below is unchanged in substance -- only
        # how it locates the command it is about.
        drop_cmds = [
            call[0][0]
            for call in mock_sub_run.call_args_list
            if isinstance(call[0][0], list) and "dropdb" in call[0][0]
        ]
        self.assertEqual(
            len(drop_cmds), 1, f"expected exactly one dropdb call, saw {drop_cmds}"
        )
        drop_cmd = drop_cmds[0]
        self.assertIn("--context", drop_cmd)
        self.assertIn("node-a", drop_cmd)
        self.assertIn("dropdb", drop_cmd)

    @patch("ldm_core.docker_service.get_active_target")
    def test_cmd_shell_uses_remote_target_context(self, mock_target):
        """cmd_shell's resolve_container()/exec must honor the project's
        resolved target (#1133)."""
        from ldm_core.config import TargetNode

        mock_target.return_value = TargetNode(name="node-a", host="34.1.1.1")
        with (
            patch.object(
                self.handler.manager, "read_meta", return_value={"target": "node-a"}
            ),
            patch.object(BaseHandler, "run_command", return_value="proj-liferay-1"),
            patch("ldm_core.runtime.orchestration.subprocess.run") as mock_sub_run,
        ):
            self.handler.handler.orchestration.cmd_shell("test")

        self.assertTrue(mock_sub_run.called)
        exec_cmd = mock_sub_run.call_args[0][0]
        self.assertIn("--context", exec_cmd)
        self.assertIn("node-a", exec_cmd)

    @patch("ldm_core.docker_service.get_active_target")
    @patch("shutil.rmtree")
    def test_cmd_down_dry_run(self, mock_rmtree, mock_target):
        from ldm_core.config import TargetNode

        mock_target.return_value = TargetNode(
            name="local", host="localhost", is_default=True
        )
        self.handler.dry_run = True

    def test_cmd_start_remote_target(self) -> None:
        """Test cmd_start triggers auto-sync and uses target context prefix."""
        with (
            patch.object(
                self.handler.manager, "read_meta", return_value={"target": "node-a"}
            ),
            patch("ldm_core.config.sync_project_to_target") as mock_sync,
            patch.object(BaseHandler, "run_command") as mock_run,
            patch("ldm_core.docker_service.get_active_target") as mock_target,
        ):
            from ldm_core.config import TargetNode

            mock_target.return_value = TargetNode(name="node-a", host="34.1.1.1")
            self.handler.handler.orchestration.cmd_start("test")
            mock_sync.assert_called_once()
            called_cmd = mock_run.call_args[0][0]
            self.assertIn("--context", called_cmd)
            self.assertIn("node-a", called_cmd)

    def test_cmd_start_clean_state_wipes_the_project_state(self) -> None:
        """LDM-#2564: --clean-state reaches cmd_start and wipes the real state.

        It used to remove `<project>_osgi-state-volume` -- a volume no project
        has -- and was never reached, because nothing passed `clean_state`.
        """
        with (
            patch.object(
                self.handler.manager,
                "read_meta",
                return_value={"target": "node-a", "container_name": "test"},
            ),
            patch("ldm_core.config.sync_project_to_target"),
            patch.object(BaseHandler, "run_command"),
            patch("ldm_core.docker_service.get_active_target") as mock_target,
            patch("ldm_core.snapshot.osgi_state.wipe_osgi_state") as wipe,
            patch("ldm_core.docker_service.DockerService.rm") as rm,
        ):
            from ldm_core.config import TargetNode

            mock_target.return_value = TargetNode(name="node-a", host="34.1.1.1")
            self.handler.handler.orchestration.cmd_start("test", clean_state=True)
        wipe.assert_called_once()
        self.assertEqual(wipe.call_args.kwargs["target_name"], "node-a")
        rm.assert_not_called()

    @patch("ldm_core.ui.UI.die")
    def test_cmd_start_refuses_when_containers_absent(self, mock_die) -> None:
        """LDM-#1870: `docker compose start` only starts EXISTING containers
        -- it never creates them. A project whose containers were removed
        (e.g. `docker rm`, volumes intact) must be refused with a message
        naming `ldm run`, rather than letting a real `start` reach compose
        and surface compose's own internal "service ... has no container to
        start" wording."""
        mock_die.side_effect = SystemExit(1)
        with (
            patch.object(self.handler.manager, "read_meta", return_value={}),
            patch.object(BaseHandler, "run_command", return_value="") as mock_run,
        ):
            with self.assertRaises(SystemExit):
                self.handler.handler.orchestration.cmd_start("test")

        mock_die.assert_called_once()
        message = mock_die.call_args[0][0]
        self.assertIn("ldm run", message)

        # The only run_command call must be the read-only pre-flight probe --
        # a real `compose start` must never be issued once the pre-flight
        # check refuses.
        self.assertEqual(len(mock_run.call_args_list), 1)
        probed_cmd = mock_run.call_args_list[0][0][0]
        self.assertIn("ps", probed_cmd)
        self.assertIn("-a", probed_cmd)
        self.assertIn("-q", probed_cmd)
        self.assertNotIn("start", probed_cmd)

    def test_cmd_start_all_projects_skips_absent_and_continues(self) -> None:
        """Batch `ldm start --all` must not abandon the remaining projects
        when one of them has no containers (LDM-#1343's resilience contract
        extends to this new refusal)."""
        proj_ok = self.tmp_dir / "ok"
        proj_absent = self.tmp_dir / "absent"
        proj_ok.mkdir()
        proj_absent.mkdir()

        def run_command_side_effect(cmd, **kwargs):
            if "ps" in cmd and "-a" in cmd and "-q" in cmd:
                cwd = kwargs.get("cwd", "")
                return "" if "absent" in str(cwd) else "fake-container-id"
            return ""

        with (
            patch.object(
                self.handler.manager,
                "find_dxp_roots",
                return_value=[{"path": proj_ok}, {"path": proj_absent}],
            ),
            patch.object(self.handler.manager, "read_meta", return_value={}),
            patch.object(
                BaseHandler, "run_command", side_effect=run_command_side_effect
            ) as mock_run,
        ):
            # LDM-#1343: a batch failure still processes every remaining
            # project, but the batch as a whole exits non-zero afterwards
            # (_report_batch_failures) -- that is the pre-existing batch
            # contract, not something LDM-#1870 changes. What this test
            # verifies is that the *good* project was still started.
            with self.assertRaises(SystemExit) as ctx:
                self.handler.handler.orchestration.cmd_start(all_projects=True)
            self.assertEqual(ctx.exception.code, 1)

        start_call_cwds = [
            call.kwargs.get("cwd")
            for call in mock_run.call_args_list
            if "start" in call.args[0]
        ]
        self.assertIn(str(proj_ok), start_call_cwds)
        self.assertNotIn(str(proj_absent), start_call_cwds)

    def _start_with_share(self, share_options, project="test", all_projects=False):
        """Drives cmd_start with sharing requested, mocking only the boot."""
        with (
            patch.object(self.handler.manager, "read_meta", return_value={}),
            patch.object(BaseHandler, "run_command", return_value="fake-container-id"),
            patch("ldm_core.runtime.mac_pin.configured_mac", return_value=None),
        ):
            self.handler.handler.orchestration.cmd_start(
                None if all_projects else project,
                all_projects=all_projects,
                share_options=share_options,
            )

    def test_start_without_share_never_touches_the_tunnel(self) -> None:
        """LDM-#2010: the flags are opt-in; every other start is unchanged."""
        self._start_with_share(None)
        self.handler.manager.share.cmd_start.assert_not_called()  # type: ignore[attr-defined]

    def test_start_with_share_uses_the_same_entry_point_as_share_start(self) -> None:
        """LDM-#2010: `ldm start --share` was 'unrecognized arguments'.

        `ldm run` carried the flags, but `run` reconfigures -- which is what
        someone sharing an already-configured project does not want, and in
        the reported case the reconfigure is what failed.

        Sharing is auxiliary here: the project starts, then it is shared.
        What this pins is that the second half is the ordinary `share start`
        entry point receiving the flags under its own parameter names -- not
        a third implementation of resolving one.
        """
        self._start_with_share(
            {
                "subdomain": "peters",
                "domain": "lfr-demo.se",
                "url": None,
                "provider": None,
                "image": None,
                "inspector": False,
            }
        )
        self.handler.manager.share.cmd_start.assert_called_once_with(  # type: ignore[attr-defined]
            # detect_project_path is stubbed to the temp root, so the project
            # id the tunnel is opened for is that directory's name -- the same
            # value cmd_start() prints as started.
            project_id=self.tmp_dir.name,
            subdomain="peters",
            domain="lfr-demo.se",
            url=None,
            provider=None,
            image=None,
            inspector=False,
        )

    def _start_recording(self, share_options, sidecar=True):
        """cmd_start against a real compose file; returns every compose argv
        and the order of `compose start` vs `share.cmd_start`."""
        import yaml

        services = ["liferay", "test-db"] + (["lfr-tunnel"] if sidecar else [])
        (self.tmp_dir / "docker-compose.yml").write_text(
            yaml.safe_dump({"services": {s: {"image": "x"} for s in services}})
        )
        order: list = []

        def run(cmd, *a, **kw):
            if "start" in cmd:
                order.append(("compose", list(cmd)))
            return "fake-container-id"

        self.handler.manager.share.cmd_start.side_effect = (  # type: ignore[attr-defined]
            lambda **kw: order.append(("share", kw))
        )
        with (
            patch.object(self.handler.manager, "read_meta", return_value={}),
            patch.object(BaseHandler, "run_command", side_effect=run),
            patch("ldm_core.runtime.mac_pin.configured_mac", return_value=None),
        ):
            self.handler.handler.orchestration.cmd_start(
                "test", share_options=share_options
            )
        return order

    def test_start_share_starts_the_sidecar_only_through_share_start(self) -> None:
        """LDM-#2526: `compose start` would start the lfr-tunnel-docker
        sidecar -- making the instance public -- before `share.cmd_start` ran
        the default-credentials check. It names the other services instead."""
        order = self._start_recording(
            {"provider": "lfr-tunnel-docker", "subdomain": None}
        )
        self.assertEqual([kind for kind, _ in order], ["compose", "share"])
        self.assertEqual(order[0][1][-3:], ["start", "liferay", "test-db"])

    def test_start_without_share_leaves_the_sidecar_stopped(self) -> None:
        """Plain `ldm start` no longer revives an unchecked tunnel."""
        order = self._start_recording(None)
        self.assertEqual([kind for kind, _ in order], ["compose"])
        # Named, not merely absent: a bare `compose start` starts it too.
        self.assertEqual(order[0][1][-3:], ["start", "liferay", "test-db"])

    def test_start_without_a_sidecar_is_unchanged(self) -> None:
        """Control: no sidecar in the file, so the bare `compose start` stays."""
        order = self._start_recording(None, sidecar=False)
        self.assertEqual(order[0][1][-1], "start")

    @patch("ldm_core.runtime.orchestration.UI.die", side_effect=SystemExit(1))
    def test_share_with_all_projects_is_refused(self, mock_die) -> None:
        """A tunnel leases one subdomain and forwards to one target."""
        with self.assertRaises(SystemExit):
            self._start_with_share({"subdomain": "peters"}, all_projects=True)
        self.assertIn("--share cannot be combined with --all", mock_die.call_args[0][0])
        self.handler.manager.share.cmd_start.assert_not_called()  # type: ignore[attr-defined]

    def _start_stdout(self, project="test") -> str:
        """Drives a successful `cmd_start` and returns what it really printed.

        Captured from `sys.stdout` rather than from a patched `UI.success`,
        because the defect was precisely that a message existed in the source
        and never reached the terminal -- `UI.detail` is gated behind
        `--info`/`--verbose`. Only real output can tell those two apart.
        """
        import contextlib
        import io

        from ldm_core.ui import UI

        self.assertFalse(
            UI.INFO_MODE or UI.VERBOSE,
            "this test must run at the default verbosity, where the old "
            "UI.detail line printed nothing",
        )
        buffer = io.StringIO()
        with (
            patch.object(self.handler.manager, "read_meta", return_value={}),
            patch.object(BaseHandler, "run_command", return_value="fake-container-id"),
            patch("ldm_core.runtime.mac_pin.configured_mac", return_value=None),
            contextlib.redirect_stdout(buffer),
        ):
            self.handler.handler.orchestration.cmd_start(project)
        return buffer.getvalue()

    def test_cmd_start_confirms_success_at_default_verbosity(self) -> None:
        """LDM-#1937: a successful `ldm start` printed nothing whatsoever.

        The only line it emitted was `UI.detail("Starting project: ...")`, and
        `UI.detail` returns without printing unless `INFO_MODE` or `VERBOSE`
        is set (`ui.py`). Combined with the stop hint naming `ldm run`, the
        effect was that `start` gave no evidence it had worked, so `ldm run`
        became the habit.
        """
        output = self._start_stdout()
        self.assertIn(self.tmp_dir.name, output)
        self.assertIn("started", output.lower())

    def test_cmd_start_ends_with_a_next_step_hint(self) -> None:
        """LDM-#1937: `stop` closed with a next-step hint and `start` did not."""
        output = self._start_stdout()
        self.assertIn("Next step:", output)
        self.assertIn("ldm status", output)

    @patch("ldm_core.ui.UI.die")
    @patch("ldm_core.config.get_active_target")
    def test_cmd_deploy_single_artifact_ships_to_a_remote_target(
        self, mock_target, mock_die
    ):
        """LDM-#1894 replaces the LDM-#1090/#1133 refusal with the capability.

        The old contract was "fail loudly rather than update a local copy the
        remote container never sees". That reasoning still holds -- a silent
        local-only copy remains the worst outcome -- but the answer is now to
        put the artifact on the node rather than to refuse.

        `osgi/modules` is a bind-mount from the project directory, so the
        local copy is still made (the end state must not depend on the
        target) AND the file is shipped to the node, where the running
        container reads it straight from the mount.
        """
        from ldm_core.config import TargetNode

        mock_target.return_value = TargetNode(name="node-a", host="34.1.1.1")
        mock_die.side_effect = SystemExit

        pushed = []

        def _record_push(_t, _n, f, d):
            pushed.append((f.name, d))
            return True

        with tempfile.TemporaryDirectory() as tmpdir:
            jar_path = Path(tmpdir) / "custom.jar"
            jar_path.write_text("fake jar")

            with (
                patch.object(
                    self.handler.manager,
                    "read_meta",
                    return_value={"target": "node-a"},
                ),
                patch("ldm_core.utils.atomic_copy") as mock_copy,
                patch(
                    "ldm_core.config.push_artifact_to_target",
                    side_effect=_record_push,
                ),
                patch("ldm_core.config.fix_remote_artifact_ownership"),
            ):
                self.handler.handler.orchestration.cmd_deploy(
                    "test", targets=[str(jar_path)]
                )

        mock_die.assert_not_called()
        mock_copy.assert_called_once()
        self.assertEqual([("custom.jar", "osgi/modules")], pushed)

    @patch("ldm_core.config.get_active_target")
    def test_cmd_deploy_service_uses_remote_context(self, mock_target):
        """A named-service deploy (already exists wherever the project
        runs, from a prior `ldm run`) is safely redirectable -- unlike a
        single-artifact copy."""
        from ldm_core.config import TargetNode

        mock_target.return_value = TargetNode(name="node-a", host="34.1.1.1")

        with (
            patch.object(
                self.handler.manager, "read_meta", return_value={"target": "node-a"}
            ),
            patch.object(BaseHandler, "run_command") as mock_run,
        ):
            self.handler.handler.orchestration.cmd_deploy("test", targets=["liferay"])

        call_args = mock_run.call_args[0][0]
        self.assertIn("--context", call_args)
        self.assertIn("node-a", call_args)
        self.assertIn("up", call_args)

    @patch("ldm_core.ui.UI.die")
    def test_cmd_reseed_no_tag_dies(self, mock_die):
        mock_die.side_effect = SystemExit
        with (
            patch.object(
                self.handler, "detect_project_path", return_value=self.tmp_dir
            ),
            patch.object(self.handler, "read_meta", return_value={}),
        ):
            with self.assertRaises(SystemExit):
                self.handler.handler.cmd_reseed("test")
            mock_die.assert_called_with("Project missing tag metadata. Cannot reseed.")

    @patch("ldm_core.ui.UI.success")
    @patch("ldm_core.ui.UI.confirm", return_value=True)
    def test_cmd_reseed_success(self, mock_confirm, mock_success):
        with (
            patch.object(
                self.handler, "detect_project_path", return_value=self.tmp_dir
            ),
            patch.object(
                self.handler,
                "read_meta",
                return_value={"tag": "2026.q1", "db_type": "mysql"},
            ),
            patch.object(self.handler.handler.orchestration, "cmd_reset"),
            patch.object(
                self.handler,
                "setup_paths",
                return_value={
                    "root": self.tmp_dir,
                    "data": self.tmp_dir / "data",
                    "state": self.tmp_dir / "osgi" / "state",
                },
            ),
            patch.object(self.handler.assets, "_fetch_seed", return_value=True),
            patch.object(self.handler, "verify_runtime_environment"),
            patch.object(self.handler.handler.orchestration, "cmd_run"),
        ):
            self.handler.handler.cmd_reseed("test")
            mock_success.assert_called_with("Reseed complete.")

    def test_cmd_reseed_dry_run(self):
        self.handler.dry_run = True
        with (
            patch.object(
                self.handler, "detect_project_path", return_value=self.tmp_dir
            ),
            patch.object(
                self.handler,
                "read_meta",
                return_value={"tag": "2026.q1", "db_type": "mysql"},
            ),
            patch.object(self.handler.handler.orchestration, "cmd_reset") as mock_reset,
            patch.object(self.handler.assets, "_fetch_seed") as mock_fetch,
        ):
            res = self.handler.handler.cmd_reseed("test")
            self.assertTrue(res)
            self.assertFalse(mock_reset.called)
            self.assertFalse(mock_fetch.called)

    @patch("shutil.rmtree")
    def test_cmd_reset_dry_run(self, mock_rmtree):
        self.handler.dry_run = True
        with (
            patch.object(
                self.handler, "detect_project_path", return_value=self.tmp_dir
            ),
            patch.object(
                self.handler,
                "setup_paths",
                return_value={"data": self.tmp_dir / "data"},
            ),
            patch.object(self.handler.handler.orchestration, "cmd_down") as mock_down,
        ):
            # Create data folder to simulate existence
            data_dir = self.tmp_dir / "data"
            data_dir.mkdir(parents=True, exist_ok=True)

            res = self.handler.handler.orchestration.cmd_reset("test", target="data")
            self.assertTrue(res)
            self.assertFalse(mock_rmtree.called)
            self.assertFalse(mock_down.called)

    @patch("ldm_core.docker_service.get_active_target")
    def test_cmd_reset_remote_target(self, mock_target) -> None:
        """LDM-#1090/#1133: cmd_reset's is_running check and volume ls/rm
        calls must resolve the project's own target, not always the local
        daemon."""
        from ldm_core.config import TargetNode

        mock_target.return_value = TargetNode(name="node-a", host="34.1.1.1")
        with (
            patch.object(
                self.handler, "detect_project_path", return_value=self.tmp_dir
            ),
            patch.object(
                self.handler.manager,
                "read_meta",
                return_value={"target": "node-a", "container_name": "test-runtime"},
            ),
            patch.object(
                self.handler,
                "setup_paths",
                return_value={"data": self.tmp_dir / "nonexistent"},
            ),
            patch.object(BaseHandler, "run_command") as mock_run,
        ):
            mock_run.return_value = ""
            self.handler.handler.orchestration.cmd_reset("test", target="data")

            calls_with_context = [
                c for c in mock_run.call_args_list if "--context" in c.args[0]
            ]
            self.assertTrue(
                calls_with_context, "No run_command call used --context node-a"
            )
            for c in calls_with_context:
                self.assertIn("node-a", c.args[0])

    @patch("ldm_core.ui.UI.error")
    @patch("ldm_core.ui.UI.confirm", return_value=True)
    def test_cmd_reseed_fail(self, mock_confirm, mock_error):
        with (
            patch.object(
                self.handler, "detect_project_path", return_value=self.tmp_dir
            ),
            patch.object(
                self.handler,
                "read_meta",
                return_value={"tag": "2026.q1", "db_type": "mysql"},
            ),
            patch.object(self.handler.handler.orchestration, "cmd_reset"),
            patch.object(self.handler, "setup_paths", return_value={}),
            patch.object(self.handler.assets, "_fetch_seed", return_value=False),
        ):
            self.handler.handler.cmd_reseed("test")
            mock_error.assert_called_with("Reseed failed.")

    @patch("ldm_core.pipelines.run.Pipeline.run", return_value=True)
    def test_cmd_run_invokes_pipeline(self, mock_run):
        with patch.object(
            self.handler, "detect_project_path", return_value=self.tmp_dir
        ):
            result = self.handler.cmd_run("test_proj")
            self.assertTrue(result)
            mock_run.assert_called_once()

    def test_sync_stack_runs_compose(self):
        with (
            # LDM-#1409: on Linux (and so on CI, but never on a macOS dev
            # machine) pipelines/run.py takes the
            # `elif platform.system() == "linux"` branch and calls
            # reclaim_volume_permissions, which runs
            # `docker run --rm -v <path> alpine chown -R ...`. Patching it
            # matches what test_sidecar.py already does.
            patch("ldm_core.utils.reclaim_volume_permissions"),
            patch.object(
                self.handler, "detect_project_path", return_value=self.tmp_dir
            ),
            patch.object(self.handler.config, "sync_common_assets"),
            patch.object(BaseHandler, "get_container_status", return_value="running"),
            patch.object(BaseHandler, "run_command") as mock_run_cmd,
            patch.object(BaseHandler, "check_port", return_value=True),
            patch(
                "ldm_core.pipelines.run.ConfigResolutionStage._resolve_tag",
                return_value=("2024.q1.1", False),
            ),
        ):
            result = self.handler.cmd_run(
                "test",
                no_wait=True,
                paths=self.tmp_dir,
                project_meta={"container_name": "test"},
            )
            self.assertTrue(result)
            self.assertTrue(mock_run_cmd.called)


class TestBatchResilience(unittest.TestCase):
    """LDM-#1343: one unreachable node must not abandon the remaining projects.

    `run_command` defaults to `check=True` and, on failure, calls `sys.exit()`
    rather than raising -- so a single failing project ended the whole batch and
    the projects after it were never attempted, with nothing said about them.
    Observed with `ldm rm --all`: one project removed, the next failed against a
    sleeping compute node, the two after it silently skipped.

    A try/except cannot fix that, so the batch loops pass `check=False` and
    inspect the return, which is `None` only on failure (success returns a
    string, possibly empty).
    """

    def setUp(self):
        self.manager = MockRuntime()
        from ldm_core.runtime.orchestration import OrchestrationService

        self.orch = OrchestrationService(self.manager)
        self.tmp = tempfile.TemporaryDirectory()
        self.roots = []
        for name in ("alpha", "bravo", "charlie"):
            d = Path(self.tmp.name) / name
            d.mkdir()
            (d / "docker-compose.yml").write_text("services: {}\n")
            self.roots.append(d)

    def tearDown(self):
        self.tmp.cleanup()

    def _fail_on(self, failing_name):
        """A run_command stub that mimics the REAL failure semantics.

        This matters: `utils.run_command` does not raise on failure when
        `check=True` -- it calls `sys.exit()`. A stub that merely returned None
        would let the unfixed loop carry on regardless, so the test would pass
        against the bug and only ever exercise the reporting. Honouring `check`
        is what makes it reproduce the abandonment.
        """

        calls = []

        def stub(cmd, *args, **kwargs):
            cwd = str(kwargs.get("cwd", ""))
            calls.append(cwd)
            if failing_name in cwd:
                if kwargs.get("check", True):
                    raise SystemExit(1)  # what check=True really does
                return None  # what check=False returns on failure
            return ""

        return stub, calls

    def _patch_roots(self):
        return patch.object(
            self.manager,
            "find_dxp_roots",
            return_value=[{"path": r} for r in self.roots],
        )

    def test_stop_continues_past_a_failing_project(self):
        stub, calls = self._fail_on("bravo")
        with self._patch_roots(), patch.object(self.manager, "run_command", stub):
            with self.assertRaises(SystemExit) as ctx:
                self.orch.cmd_stop(all_projects=True)

        # charlie MUST have been attempted after bravo failed.
        self.assertTrue(any("charlie" in c for c in calls), calls)
        self.assertEqual(3, len(calls))
        # and the batch still reports failure to automation
        self.assertEqual(1, ctx.exception.code)

    def test_restart_continues_past_a_failing_project(self):
        stub, calls = self._fail_on("alpha")
        with self._patch_roots(), patch.object(self.manager, "run_command", stub):
            with self.assertRaises(SystemExit):
                self.orch.cmd_restart(all_projects=True)

        self.assertEqual(3, len(calls))
        self.assertTrue(any("charlie" in c for c in calls), calls)

    def test_a_fully_successful_batch_does_not_exit(self):
        """Guard against over-reach: no failures means no SystemExit."""
        stub, calls = self._fail_on("nothing-matches-this")
        with self._patch_roots(), patch.object(self.manager, "run_command", stub):
            self.orch.cmd_stop(all_projects=True)
        self.assertEqual(3, len(calls))

    def test_a_single_project_still_fails_fast(self):
        """`check=True` is preserved off the batch path, so behaviour is unchanged."""
        seen = {}

        def stub(cmd, *args, **kwargs):
            seen.update(kwargs)
            return ""

        with (
            patch.object(
                self.manager, "detect_project_path", return_value=self.roots[0]
            ),
            patch.object(self.manager, "run_command", stub),
        ):
            self.orch.cmd_stop(project_id="alpha")

        self.assertTrue(seen.get("check"), "single-project stop must keep check=True")

    def _compose_down_kwargs(self, meta):
        """Run a single-project `rm --delete` and return the compose-down kwargs."""
        seen = {}

        def stub(cmd, *args, **kwargs):
            if "down" in cmd:
                seen.update(kwargs)
            return ""

        with (
            patch.object(
                self.manager, "detect_project_path", return_value=self.roots[0]
            ),
            patch.object(self.manager, "read_meta", return_value=meta),
            patch.object(self.manager, "run_command", stub),
            patch.object(self.manager, "unregister_project"),
            patch.object(self.manager, "safe_rmtree"),
            patch("ldm_core.config.remove_project_from_target", return_value=None),
            patch("ldm_core.utils.archive_project_config", return_value=None),
        ):
            self.orch.cmd_down(project_id="alpha", delete=True)
        return seen

    def test_a_project_on_a_dead_node_can_still_be_removed(self):
        """LDM-#2096. A project whose target node is unregistered could not be
        removed at all: `compose down` ran with check=True, `docker --context`
        could not resolve the endpoint, and the command died at exit 1 leaving
        the directory, the volumes and the registry entry in place.

        The `--all` path has always degraded here. The single-project form
        did not, so the careful degradation below it -- LDM-#2077's node
        removal, bounded by LDM-#2094 -- was unreachable whenever the node
        was gone.
        """
        seen = self._compose_down_kwargs({"target": "ldm-no-such-node.invalid"})

        self.assertFalse(
            seen.get("check", True),
            "a non-local target must not fail the teardown fast; "
            f"compose down got {seen}",
        )

    def test_a_local_project_still_fails_fast_on_teardown(self):
        """The guard that must NOT be weakened to fix the above. A local
        `compose down` that fails means containers on THIS machine, and
        deleting the directory anyway would orphan them silently."""
        seen = self._compose_down_kwargs({"target": "local"})

        self.assertTrue(
            seen.get("check"),
            f"a local project must keep check=True; compose down got {seen}",
        )

    def test_a_project_with_no_target_at_all_still_fails_fast(self):
        """The commonest case by far, and it must be treated as local."""
        seen = self._compose_down_kwargs({})

        self.assertTrue(
            seen.get("check"),
            f"a project with no target must keep check=True; got {seen}",
        )

    def test_the_failure_summary_names_every_failed_project(self):
        from ldm_core.runtime.orchestration import OrchestrationService

        with patch("ldm_core.runtime.orchestration.UI") as mock_ui:
            with self.assertRaises(SystemExit):
                OrchestrationService._report_batch_failures(
                    ["alpha", "charlie"], "stop"
                )

        reported = " ".join(str(c) for c in mock_ui.error.call_args_list)
        self.assertIn("alpha", reported)
        self.assertIn("charlie", reported)
        self.assertIn("stop", reported)

    def test_no_failures_means_no_report_and_no_exit(self):
        from ldm_core.runtime.orchestration import OrchestrationService

        with patch("ldm_core.runtime.orchestration.UI") as mock_ui:
            OrchestrationService._report_batch_failures([], "stop")
        mock_ui.error.assert_not_called()


class TestStopHintIsNotLeakedToInternalCallers(unittest.TestCase):
    """LDM-#1410: `cmd_stop` ends with a terminal next-step hint. The restore
    path calls it mid-flight, so a restore printed

        Next step: Run 'ldm run' to restart the container, ...

    in the middle of its own work. When the following Docker call then blocked,
    the last thing on screen said the command had finished. Three machines sat
    wedged behind that line, one for 84 minutes.
    """

    def _stop(self, **kwargs):
        manager = MagicMock()
        manager.find_dxp_roots.return_value = []
        manager.detect_project_path.return_value = Path(f"{TEST_TMP_ROOT}/proj")
        manager.read_meta.return_value = {"target": None}
        manager.run_command.return_value = ""
        from ldm_core.runtime.orchestration import OrchestrationService

        svc = OrchestrationService(manager)

        hints: list = []
        with (
            patch("ldm_core.ui.UI.hint", side_effect=hints.append),
            patch("ldm_core.ui.UI.detail"),
            patch("ldm_core.ui.UI.warning"),
            patch(
                "ldm_core.docker_service.DockerService.get_compose_cmd_prefix",
                return_value=["docker", "compose"],
            ),
        ):
            svc.cmd_stop("proj", **kwargs)
        return hints

    def test_a_user_facing_stop_still_gets_the_hint(self):
        """The hint is useful when `ldm stop` really is what the user ran."""
        self.assertTrue(self._stop(), "a direct stop should still suggest next steps")

    def test_an_internal_caller_can_suppress_it(self):
        self.assertEqual(
            [], self._stop(emit_hint=False), "a mid-operation stop must stay silent"
        )


class TestStopHintNamesTheCheapestCorrectCommand(unittest.TestCase):
    """LDM-#1937: `cmd_stop` runs `docker compose stop`.

    That stops the containers; it does not remove them. They still exist, so
    `ldm start` -- a plain `docker compose start` -- is what boots them again.
    The hint named `ldm run` instead, which re-runs validation, compose
    regeneration and the whole orchestration pipeline for the same result.

    `ldm run` is still the right advice when containers were *removed* rather
    than stopped (LDM-#1870, `Not Created`), but having just stopped them
    ourselves we know that is not the state the project is in.
    """

    def _stop_stdout(self, **kwargs) -> str:
        """Returns what a real `cmd_stop` printed to stdout.

        Captured from the stream rather than from a patched `UI.hint`, so the
        assertion is about output the user actually sees.
        """
        import contextlib
        import io

        manager = MagicMock()
        manager.find_dxp_roots.return_value = []
        manager.detect_project_path.return_value = Path(f"{TEST_TMP_ROOT}/proj")
        manager.read_meta.return_value = {"target": None}
        manager.run_command.return_value = ""
        from ldm_core.runtime.orchestration import OrchestrationService

        svc = OrchestrationService(manager)

        buffer = io.StringIO()
        with (
            patch(
                "ldm_core.docker_service.DockerService.get_compose_cmd_prefix",
                return_value=["docker", "compose"],
            ),
            contextlib.redirect_stdout(buffer),
        ):
            svc.cmd_stop("proj", **kwargs)
        return buffer.getvalue()

    def test_the_hint_names_ldm_start(self):
        self.assertIn("ldm start", self._stop_stdout())

    def test_the_hint_does_not_route_the_user_through_the_run_pipeline(self):
        self.assertNotIn("ldm run", self._stop_stdout())

    def test_the_internal_caller_suppression_still_holds(self):
        """LDM-#1410 must not regress while the wording changes."""
        self.assertNotIn("Next step:", self._stop_stdout(emit_hint=False))

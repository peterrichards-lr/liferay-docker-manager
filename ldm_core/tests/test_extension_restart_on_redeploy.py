"""A client extension's container restarts when its zip or routes change.

LDM-#2743. Liferay writes an extension's OAuth2 credentials into
``routes/default/<projectName>`` and rewrites them when the zip is deployed
again. Its own Spring Boot library builds its client registration once at
startup, so an extension keeps the old secret until its process restarts.

One test per trigger -- ``ldm deploy <zip>``, ``ldm run``, and the watcher
(``ldm monitor``, the docs' ``ldm dev``) for a zip and for a routes change. Each
asserts that ONLY the changed extension's container is touched, never
Liferay, the database, search or the other extension.

The fixture follows the real corpus: each LCP id differs from its folder, and
the routes directory is named from the folder (the ``projectName``), not the
id (LDM-#1944). The compose labels and routes variable come from the
composer's own helpers, so the parser here and the composer cannot drift.
Docker is never reached: every compose call is recorded at ``run_command``.
"""

from __future__ import annotations

import contextlib
import io
import json
import shutil
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import yaml

from ldm_core.handlers.composer import ComposerService
from ldm_core.runtime import extension_restart
from ldm_core.runtime.extension_oom import extension_labels

PROJECT = "proj"
# (folder == projectName, LCP id): the id drops the hyphens, as in the corpus.
CHANGED = ("ecopulse-headless-auth", "ecopulseheadlessauth")
OTHER = ("ai-tag-service", "aitagservice")
CHANGED_SVC = ComposerService.extension_service_id(PROJECT, CHANGED[1])
OTHER_SVC = ComposerService.extension_service_id(PROJECT, OTHER[1])
LIFERAY_SVC = "liferay"
DB_SVC = f"{PROJECT}-db"
SEARCH = "liferay-search-global"


def _paths(root: Path) -> dict:
    return {
        "root": root,
        "compose": root / "docker-compose.yml",
        "routes": root / "routes",
        "cx": root / "osgi" / "client-extensions",
        "ce_dir": root / "client-extensions",
        "deploy": root / "deploy",
        "modules": root / "osgi" / "modules",
        "osgi": root / "osgi",
    }


def _write_project(root: Path) -> dict:
    paths = _paths(root)
    for key in ("cx", "ce_dir", "deploy", "modules"):
        paths[key].mkdir(parents=True, exist_ok=True)
    composer = ComposerService.__new__(ComposerService)
    services: dict = {
        LIFERAY_SVC: {"container_name": PROJECT, "image": "liferay/dxp:2026.q1.0"},
        DB_SVC: {"container_name": DB_SVC, "image": "postgres:16"},
    }
    for folder, lcp_id in (CHANGED, OTHER):
        source = paths["ce_dir"] / folder
        source.mkdir(parents=True, exist_ok=True)
        svc = ComposerService.extension_service_id(PROJECT, lcp_id)
        services[svc] = {
            "image": f"{svc}:latest",
            "build": {"context": source.as_posix()},
            "container_name": svc,
            "labels": [
                "traefik.enable=true",
                f"com.liferay.ldm.project={PROJECT}",
                *extension_labels(lcp_id, source),
            ],
            "environment": [
                # What a Liferay Workspace LCP.json declares, ahead of the
                # composer's own values, as in a real generated compose file.
                *LCP_JSON_ROUTES_DEFAULTS,
                f"LIFERAY_LXC_DXP_MAIN_DOMAIN={PROJECT}.localhost",
                *composer._extension_routes_env({"project_name": folder}, lcp_id),
            ],
            "depends_on": {"liferay": {"condition": "service_healthy"}},
        }
        _write_routes(paths, folder, "old")
    paths["compose"].write_text(yaml.safe_dump({"services": services}))
    return paths


LCP_JSON_ROUTES_DEFAULTS = (
    "LIFERAY_ROUTES_CLIENT_EXTENSION=/etc/liferay/lxc/ext-init-metadata",  # pragma: allowlist secret
    "LIFERAY_ROUTES_DXP=/etc/liferay/lxc/dxp-metadata",  # pragma: allowlist secret
)

ROUTE_FILES = ("oauth2.headless.server.client.id", "oauth2.headless.server.secret")


def _write_routes(paths, folder, value, files=ROUTE_FILES):
    d = paths["routes"] / "default" / folder
    d.mkdir(parents=True, exist_ok=True)
    for name in files:
        (d / name).write_text(f"{name}-{value}")


def _read_routes(paths, folder):
    d = paths["routes"] / "default" / folder
    return {n: (d / n).read_text() for n in ROUTE_FILES if (d / n).is_file()}


def _liferay_republishes(paths, folder, gap=0.15, removed_for=0.0):
    """Liferay writes the tree's files one at a time, not atomically.

    ``removed_for``: first delete the tree and leave it absent that long, as
    a real re-deploy does (measured ~10 s; longer than the settle time here).
    """

    def write():
        if removed_for:
            time.sleep(gap)
            shutil.rmtree(paths["routes"] / "default" / folder)
            time.sleep(removed_for)
        for name in ROUTE_FILES:
            time.sleep(gap)
            _write_routes(paths, folder, "new", files=(name,))

    t = threading.Thread(target=write)
    t.start()
    return t


class _Recorder:
    """Records every command; reads the routes at the moment of each one."""

    def __init__(self, paths, on_command=None):
        self.paths = paths
        self.commands: list[list[str]] = []
        self.routes_at: list[dict] = []
        self.on_command = on_command

    def __call__(self, cmd, **_kwargs):
        self.commands.append([str(c) for c in cmd])
        self.routes_at.append(_read_routes(self.paths, CHANGED[0]))
        if self.on_command:
            self.on_command(cmd)
        return ""

    def touched(self, *verbs):
        return [c for c in self.commands if any(v in c for v in verbs)]


def _fast_timings():
    return [
        patch.object(extension_restart, "ROUTES_SETTLE_SECONDS", 0.4),
        patch.object(extension_restart, "ROUTES_WAIT_SECONDS", 3.0),
        patch.object(extension_restart, "POLL_SECONDS", 0.02),
    ]


class _Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.paths = _write_project(self.base / PROJECT)
        for p in _fast_timings():
            p.start()
            self.addCleanup(p.stop)

    def assert_nothing_else_touched(self, recorder, allowed_service):
        for cmd in recorder.commands:
            for other in (OTHER_SVC, LIFERAY_SVC, PROJECT, DB_SVC, SEARCH):
                if other == allowed_service:
                    continue
                self.assertNotIn(other, cmd, f"{other} was touched by {cmd}")


class TheDeployTrigger(_Base):
    """``ldm deploy <zip>``: the extension is rebuilt and recreated, alone."""

    def _deploy(self, republish=True, removed_for=0.0, states=None):
        from ldm_core.handlers.workspace import WorkspaceService
        from ldm_core.runtime.orchestration import OrchestrationService

        recorder = _Recorder(self.paths)
        mgr = MagicMock()
        mgr.target = None
        mgr.detect_project_path.return_value = self.paths["root"]
        mgr.setup_paths.return_value = self.paths
        mgr.read_meta.return_value = {"container_name": PROJECT}
        mgr.run_command.side_effect = recorder
        mgr.get_container_state.side_effect = lambda name, **_k: (states or {}).get(
            name, "running"
        )

        zip_path = self.base / f"{CHANGED[0]}.zip"
        with zipfile.ZipFile(zip_path, "w") as z:
            z.writestr("LCP.json", json.dumps({"id": CHANGED[1]}))
        writers = []

        def place(_self, zp, paths):
            (paths["cx"] / Path(zp).name).write_bytes(Path(zp).read_bytes())
            if republish:
                writers.append(
                    _liferay_republishes(paths, CHANGED[0], removed_for=removed_for)
                )

        out = io.StringIO()
        with (
            patch.object(WorkspaceService, "_sync_cx_artifact", place),
            contextlib.redirect_stdout(out),
        ):
            OrchestrationService(mgr).cmd_deploy(targets=[str(zip_path)])
        for w in writers:
            w.join()
        return recorder, out.getvalue()

    def test_only_that_extension_is_rebuilt_and_recreated(self):
        recorder, _ = self._deploy()
        recreated = recorder.touched("--force-recreate")
        self.assertEqual(len(recreated), 1, recorder.commands)
        self.assertEqual(recreated[0][-1], CHANGED_SVC)
        for flag in ("up", "-d", "--no-deps", "--build"):
            self.assertIn(flag, recreated[0])
        self.assert_nothing_else_touched(recorder, CHANGED_SVC)

    def test_it_waits_until_the_new_routes_are_fully_written(self):
        recorder, _ = self._deploy()
        at_recreate = recorder.routes_at[
            recorder.commands.index(recorder.touched("--force-recreate")[0])
        ]
        self.assertEqual(
            at_recreate, {n: f"{n}-new" for n in ROUTE_FILES}, "recreated too early"
        )

    def test_the_user_is_told_which_container_and_why(self):
        _, out = self._deploy()
        self.assertIn(CHANGED_SVC, out)
        self.assertIn(f"{CHANGED[0]}.zip was re-deployed", out)
        self.assertIn("re-published its routes", out)

    def test_it_waits_through_liferay_removing_the_routes_first(self):
        """Measured: the tree is deleted, then rewritten ~10 s later. Missing
        is not the result; recreating into it starts with no credentials."""
        recorder, out = self._deploy(removed_for=1.0)
        recreated = recorder.touched("--force-recreate")
        self.assertEqual([c[-1] for c in recreated], [CHANGED_SVC], recorder.commands)
        at_recreate = recorder.routes_at[recorder.commands.index(recreated[0])]
        self.assertEqual(
            at_recreate, {n: f"{n}-new" for n in ROUTE_FILES}, "recreated too early"
        )
        self.assertIn("re-published its routes", out)

    def test_a_crashed_extension_is_rebuilt_while_liferay_runs(self):
        """Redeploying a fixed zip is how a broken extension is repaired."""
        recorder, out = self._deploy(states={CHANGED_SVC: "exited"})
        self.assertEqual(
            [c[-1] for c in recorder.touched("--force-recreate")], [CHANGED_SVC]
        )
        self.assert_nothing_else_touched(recorder, CHANGED_SVC)
        self.assertNotIn("Not rebuilding", out)

    def test_a_stopped_project_stays_stopped_and_says_so(self):
        recorder, out = self._deploy(
            republish=False, states={CHANGED_SVC: "exited", PROJECT: "exited"}
        )
        self.assertEqual(recorder.touched("--force-recreate"), [])
        self.assertIn(f"Not rebuilding '{CHANGED_SVC}'", out)

    def test_unchanged_routes_still_rebuild_the_new_code(self):
        """A placed zip never rebuilt the image before; new code must run."""
        recorder, out = self._deploy(republish=False)
        self.assertEqual(
            [c[-1] for c in recorder.touched("--force-recreate")], [CHANGED_SVC]
        )
        self.assertNotIn("re-published", out)


class TheRunTrigger(_Base):
    """``ldm run``: after readiness, restart an extension whose routes changed."""

    def _run(self, republish=True):
        from ldm_core.pipelines.run import (
            ExecutionStage,
            RunPipelineContext,
            _snapshot_extension_routes,
        )

        def on_command(cmd):
            # Liferay re-publishes this extension's routes while it boots.
            if republish and "--remove-orphans" in cmd:
                _write_routes(self.paths, CHANGED[0], "new")

        recorder = _Recorder(self.paths, on_command)
        context = RunPipelineContext(MagicMock())
        mgr = context.manager
        context.set("project_id", PROJECT)
        context.set("is_new_project", False)
        context.set("no_up", False)
        context.set("paths", self.paths)
        context.set("project_meta", {"container_name": PROJECT})
        context.set("routes_before", _snapshot_extension_routes(self.paths))
        for flag in ("no_wait", "follow", "force_recreate", "rebuild", "quiet"):
            setattr(mgr.args, flag, False)
        mgr.dry_run = False
        mgr.target = None
        mgr.args.timeout = 900
        mgr.get_container_status.return_value = "healthy"
        mgr.get_container_state.return_value = "running"
        mgr.run_command.side_effect = recorder
        mgr.runtime._wait_for_ready.return_value = True
        out = io.StringIO()
        with (
            patch("ldm_core.config.sync_project_to_target"),
            patch("ldm_core.pipelines.run.offer_shared_database_tip"),
            patch("ldm_core.pipelines.run.time.sleep"),
            contextlib.redirect_stdout(out),
        ):
            ExecutionStage().execute(context)
        return recorder, out.getvalue()

    def test_only_that_extension_is_restarted(self):
        recorder, out = self._run()
        restarted = recorder.touched("restart")
        # The bring-up itself names every service; the restart names one.
        self.assertEqual(
            [c[-2:] for c in restarted], [["restart", CHANGED_SVC]], recorder.commands
        )
        self.assertIn(f"Restarting '{CHANGED_SVC}'", out)
        self.assertIn("re-published its routes", out)

    def test_unchanged_routes_restart_nothing(self):
        recorder, _ = self._run(republish=False)
        self.assertEqual(recorder.touched("restart"), [])

    def test_the_snapshot_is_taken_where_the_zips_are_placed(self):
        """The call site: ComposerStage takes it before it does anything else,
        so a running Liferay cannot re-publish ahead of it."""
        from ldm_core.pipelines import run

        class TakenError(Exception):
            pass

        with (
            patch.object(run, "_snapshot_extension_routes", side_effect=TakenError),
            self.assertRaises(TakenError),
        ):
            run.ComposerStage().execute(MagicMock())


class _MonitorHarness(_Base):
    def _monitor(self, sleeps, process=None):
        from ldm_core.workspace import monitor

        source = self.base / "workspace"
        (source / "client-extensions").mkdir(parents=True)
        recorder = _Recorder(self.paths)
        handlers = []

        class _Observer:
            def __init__(self, *_a, **_k):
                pass

            def schedule(self, handler, _path, recursive=False):
                handlers.append(handler)

            def start(self):
                pass

            def stop(self):
                pass

            def join(self, *_a, **_k):
                pass

        workspace = MagicMock()
        ldm = workspace.manager
        ldm.args.delay = 0.1
        ldm.verbose = False
        ldm.target = None
        ldm.setup_paths.return_value = self.paths
        ldm.read_meta.return_value = {"container_name": PROJECT}
        ldm.run_command.side_effect = recorder
        ldm.get_container_state.return_value = "running"
        fake_time = MagicMock()
        fake_time.sleep.side_effect = sleeps
        out = io.StringIO()
        with (
            patch("watchdog.observers.Observer", _Observer),
            patch("watchdog.observers.polling.PollingObserverVFS", _Observer),
            patch.object(monitor, "time", fake_time),
            patch.object(monitor, "platform") as fake_platform,
            contextlib.redirect_stdout(out),
        ):
            fake_platform.system.return_value = "Linux"
            monitor.cmd_monitor(workspace, source_path=str(source), project_id="p")
            if process:
                process(handlers[0], source, workspace)
        return recorder, out.getvalue(), workspace


class TheWatcherZipTrigger(_MonitorHarness):
    def test_a_rebuilt_zip_recreates_only_its_extension(self):
        writers = []

        def place(zp, paths):
            writers.append(_liferay_republishes(paths, CHANGED[0]))

        def process(handler, source, workspace):
            workspace._sync_cx_artifact.side_effect = place
            handler.pending_files = {
                source / "client-extensions" / CHANGED[0] / "dist" / f"{CHANGED[0]}.zip"
            }
            handler._process_pending()

        recorder, out, workspace = self._monitor([KeyboardInterrupt()], process)
        for w in writers:
            w.join()
        recreated = recorder.touched("--force-recreate")
        self.assertEqual([c[-1] for c in recreated], [CHANGED_SVC], recorder.commands)
        at = recorder.routes_at[recorder.commands.index(recreated[0])]
        self.assertEqual(at, {n: f"{n}-new" for n in ROUTE_FILES})
        self.assert_nothing_else_touched(recorder, CHANGED_SVC)
        # Not `compose up -d <zip folder name>`, a service that does not exist.
        workspace.runtime.cmd_deploy.assert_not_called()
        self.assertIn(f"Rebuilding and recreating '{CHANGED_SVC}'", out)


class TheWatcherRoutesTrigger(_MonitorHarness):
    def test_a_routes_change_restarts_only_its_extension(self):
        calls = {"n": 0}

        def sleep(_seconds):
            calls["n"] += 1
            if calls["n"] == 1:
                # Liferay re-publishes the OTHER extension's routes, with
                # nothing of LDM's deploying it.
                _write_routes(self.paths, OTHER[0], "new")
            if calls["n"] >= 4:
                raise KeyboardInterrupt

        with patch.object(extension_restart, "ROUTES_SETTLE_SECONDS", 0.0):
            recorder, out, _ = self._monitor(sleep)
        self.assertEqual([c[-2:] for c in recorder.commands], [["restart", OTHER_SVC]])
        self.assert_nothing_else_touched(recorder, OTHER_SVC)
        self.assertIn(f"Restarting '{OTHER_SVC}'", out)
        self.assertIn(f"routes/default/{OTHER[0]}", out)


class TheRoutesWatcher(_Base):
    """Restart only once the routes have stopped changing."""

    def test_it_waits_for_the_tree_to_settle(self):
        clock = {"t": 0.0}
        commands: list[list[str]] = []

        def record(cmd, **_k):
            commands.append(cmd)
            return ""

        mgr = MagicMock()
        mgr.get_container_state.return_value = "running"
        mgr.run_command.side_effect = record
        watcher = extension_restart.RoutesWatcher(
            mgr, self.paths, ["docker", "compose"], settle=3.0, clock=lambda: clock["t"]
        )
        watcher.poll()  # baseline
        _write_routes(self.paths, CHANGED[0], "half", files=ROUTE_FILES[:1])
        clock["t"] = 1.0
        watcher.poll()
        clock["t"] = 3.0
        _write_routes(self.paths, CHANGED[0], "new")  # still being written
        watcher.poll()
        clock["t"] = 5.0
        watcher.poll()
        self.assertEqual(commands, [], "restarted before the tree settled")
        clock["t"] = 6.0
        watcher.poll()
        self.assertEqual([c[-1] for c in commands], [CHANGED_SVC])

    def test_a_stopped_extension_is_not_started(self):
        mgr = MagicMock()
        mgr.get_container_state.return_value = "exited"
        watcher = extension_restart.RoutesWatcher(
            mgr, self.paths, ["docker", "compose"], settle=0.0
        )
        watcher.poll()
        _write_routes(self.paths, CHANGED[0], "new")
        watcher.poll()
        watcher.poll()
        mgr.run_command.assert_not_called()


class TheComposeParser(_Base):
    def test_an_extension_with_no_container_is_not_found(self):
        self.assertIsNone(
            extension_restart.container_for_zip(
                self.paths["compose"], Path("my-theme.zip")
            )
        )

    def test_the_routes_name_is_the_project_name_not_the_id(self):
        found = extension_restart.container_for_zip(
            self.paths["compose"], Path(f"{CHANGED[0]}.zip")
        )
        assert found is not None
        self.assertEqual(found.service, CHANGED_SVC)
        # The composer's value, which Docker applies, not the LCP.json
        # default listed before it.
        self.assertEqual(found.routes_name, CHANGED[0])


if __name__ == "__main__":
    unittest.main()

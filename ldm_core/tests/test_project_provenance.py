"""Who created a project, who last started it, and when (LDM-#2778, LDM-#2779).

Every agent-hint test sets its environment with `patch.dict(..., clear=True)`.
The shell running a test may itself be an agent's shell, so the real
environment is never a fixture here.
"""

import json
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

from ldm_core import provenance as pv

CANARY_TOKEN = "canary-messaging-token-0000"  # pragma: allowlist secret
SESSION = "0a1b2c3d-0000-4000-8000-000000000000"


def _manager(non_interactive=True, command="run"):
    manager = MagicMock()
    manager.non_interactive = non_interactive
    manager.args.command = command
    return manager


def _quiet_env(**extra):
    """A clean environment holding only a username and `extra`."""
    return patch.dict(os.environ, {"USER": "example-user", **extra}, clear=True)


class TheAgentHintReadsOnlyNamedMarkers(unittest.TestCase):
    def test_no_marker_means_no_hint(self):
        with _quiet_env():
            self.assertEqual(pv.detect_agent(), (None, None))

    def test_claude_code_markers(self):
        for var in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT"):
            with self.subTest(var=var), _quiet_env(**{var: "1"}):
                self.assertEqual(pv.detect_agent()[0], "claude-code")

    def test_the_session_id_is_read_from_its_named_variable(self):
        with _quiet_env(CLAUDECODE="1", CLAUDE_CODE_SESSION_ID=SESSION):
            self.assertEqual(pv.detect_agent(), ("claude-code", SESSION))

    def test_the_generic_marker_names_the_agent(self):
        with _quiet_env(AI_AGENT="some-agent_1-2"):
            self.assertEqual(pv.detect_agent()[0], "some-agent_1-2")

    def test_a_generic_marker_that_is_not_a_name_is_not_recorded_verbatim(self):
        with _quiet_env(AI_AGENT="x; rm -rf / $(id)"):
            self.assertEqual(pv.detect_agent()[0], "unknown")

    def test_a_prefix_match_would_read_a_credential_and_this_does_not(self):
        """Claude Code also sets a messaging token. A `CLAUDE_*` prefix match
        would make it an agent marker; nothing of its value may be stored."""
        with _quiet_env(CLAUDE_CODE_MESSAGING_TOKEN=CANARY_TOKEN):
            self.assertEqual(pv.detect_agent(), (None, None))
            meta = pv.stamp_creation({}, _manager(), via="run")
            pv.stamp_last_started(meta, _manager())
        self.assertNotIn(CANARY_TOKEN, json.dumps(meta))
        self.assertNotIn(pv.CREATED_BY_AGENT, meta)
        self.assertNotIn(pv.LAST_STARTED_BY_AGENT, meta)


class TheUsernameIsTheRealUser(unittest.TestCase):
    def test_sudo_user_wins_over_user(self):
        with patch.dict(
            os.environ, {"SUDO_USER": "example-user", "USER": "root"}, clear=True
        ):
            self.assertEqual(pv.current_username(), "example-user")

    def test_get_actual_home_shares_the_helper(self):
        """One resolution, not two that can drift."""
        from ldm_core import utils

        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(utils, "get_real_username", return_value="example-user"),
            patch.object(utils.platform, "system", return_value="Darwin"),
            patch.object(utils.Path, "exists", return_value=True),
        ):
            self.assertEqual(utils.get_actual_home(), Path("/Users/example-user"))


class CreationIsRecordedOnce(unittest.TestCase):
    def stamp(self, meta=None, **env):
        with (
            _quiet_env(**env),
            patch.object(pv, "current_hostname", return_value="example-host"),
        ):
            return pv.stamp_creation(
                meta if meta is not None else {}, _manager(), via="init"
            )

    def test_the_fields(self):
        meta = self.stamp(CLAUDECODE="1", CLAUDE_CODE_SESSION_ID=SESSION)
        self.assertEqual(meta[pv.CREATED_BY], "example-user")
        self.assertEqual(meta[pv.CREATED_ON], "example-host")
        self.assertEqual(meta[pv.CREATED_VIA], "init")
        self.assertEqual(meta[pv.CREATED_BY_AGENT], "claude-code")
        self.assertEqual(meta[pv.CREATED_AGENT_SESSION], SESSION)
        self.assertEqual(meta[pv.CREATED_INTERACTIVE], "false")
        self.assertNotIn(pv.CREATED_FROM, meta, "a blank project has no origin")

    def test_the_timestamp_is_timezone_aware(self):
        stamped = datetime.fromisoformat(self.stamp()[pv.CREATED_AT])
        self.assertIsNotNone(stamped.tzinfo)

    def test_an_existing_record_is_never_overwritten(self):
        original = {pv.CREATED_AT: "2026-01-01T00:00:00+00:00", "created_by": "a"}
        meta = self.stamp(dict(original))
        self.assertEqual(meta, original)

    def test_interactive_needs_both_ttys_and_no_y(self):
        manager = _manager(non_interactive=False)
        with (
            patch.object(pv.sys, "stdin") as stdin,
            patch.object(pv.sys, "stdout") as stdout,
        ):
            stdin.isatty.return_value = stdout.isatty.return_value = True
            self.assertTrue(pv.is_interactive(manager))
            self.assertFalse(pv.is_interactive(_manager(non_interactive=True)))
            stdout.isatty.return_value = False
            self.assertFalse(pv.is_interactive(manager))


class TheLastStartIsRewrittenEachTime(unittest.TestCase):
    def test_a_stale_agent_hint_is_dropped(self):
        meta = {
            pv.LAST_STARTED_BY_AGENT: "claude-code",
            pv.LAST_STARTED_AGENT_SESSION: SESSION,
        }
        with _quiet_env():
            pv.stamp_last_started(meta, _manager())
        self.assertNotIn(pv.LAST_STARTED_BY_AGENT, meta)
        self.assertNotIn(pv.LAST_STARTED_AGENT_SESSION, meta)
        self.assertEqual(meta[pv.LAST_STARTED_BY], "example-user")
        self.assertIsNotNone(datetime.fromisoformat(meta[pv.LAST_STARTED_AT]).tzinfo)

    def test_the_retired_last_run_goes(self):
        meta = {"last_run": "2025-01-01T00:00:00"}
        with _quiet_env():
            pv.stamp_last_started(meta, _manager())
        self.assertNotIn("last_run", meta)


class _MetaOnDisk:
    """A manager whose read_meta/write_meta use a real file."""

    def __init__(self, root):
        self.root = root
        self.non_interactive = True
        self.args = MagicMock(command="start")

    def read_meta(self, root):
        path = Path(root) / "meta"
        return json.loads(path.read_text()) if path.exists() else {}

    def write_meta(self, root, meta):
        (Path(root) / "meta").write_text(json.dumps(meta))


class _TmpRoot(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "proj"
        self.root.mkdir()


class TheRunPipelineStampsANewProject(_TmpRoot):
    """`ProjectInitializationStage`: `init`, and `run` on a new project."""

    def run_stage(self, command="init"):
        from ldm_core.pipelines.run import (
            ProjectInitializationStage,
            RunPipelineContext,
        )

        context = RunPipelineContext(MagicMock())
        manager = context.manager
        manager.non_interactive = True
        manager.detect_project_path.return_value = self.root
        manager.read_meta.return_value = {}
        manager.setup_paths.return_value = {"root": self.root}
        manager.args.scale_list = None
        manager.args.vanilla = False
        manager.args.command = command
        with _quiet_env(), patch("ldm_core.pipelines.run.UI"):
            ProjectInitializationStage().execute(context)
        return context.get("project_meta")

    def test_a_new_project_records_its_creation(self):
        meta = self.run_stage("init")
        self.assertEqual(meta.get(pv.CREATED_VIA), "init")
        self.assertEqual(meta.get(pv.CREATED_BY), "example-user")
        self.assertIn(pv.CREATED_AT, meta)

    def test_an_existing_project_is_not_back_filled(self):
        """The next person to run it is not its creator."""
        (self.root / "meta").write_text("{}")
        meta = self.run_stage("run")
        for key in pv.CREATION_KEYS:
            self.assertNotIn(key, meta)


class TheLocalImportStampsANewProject(_TmpRoot):
    """`ProjectSetupStage`: `ldm import <file.ldmp>`."""

    def run_stage(self, existing_meta=None):
        from ldm_core.pipelines.import_pipeline import (
            ImportPipelineContext,
            ProjectSetupStage,
        )

        tmp = self.root.parent
        project_path = tmp / "copy"
        backup_dir = tmp / "extract"
        backup_dir.mkdir()
        manifest = {
            "tag": "2026.q1.7-lts",
            "timestamp": "20261119_100000",
            "github_repository": "example-org/demo",
        }
        (backup_dir / "meta").write_text(json.dumps(manifest))
        if existing_meta is not None:
            project_path.mkdir()
            (project_path / "meta").write_text(json.dumps(existing_meta))

        manager = MagicMock()
        manager.non_interactive = True
        manager.args = MagicMock(
            project="copy",
            project_flag=None,
            host_name=None,
            ssl=None,
            port=None,
            db=None,
            command="import",
        )
        manager.detect_project_path.return_value = project_path
        manager.setup_paths.return_value = {"root": project_path}
        manager.read_meta.side_effect = lambda p: (
            json.loads((Path(p) / "meta").read_text())
            if (Path(p) / "meta").exists()
            else {}
        )
        context = ImportPipelineContext(manager=manager)
        context.set("backup_dir", backup_dir)
        context.set("source_resolved", tmp / "demo.ldmp")
        with (
            _quiet_env(),
            patch("ldm_core.pipelines.import_pipeline.UI"),
            patch.object(ProjectSetupStage, "_record_linked_workspace"),
            patch.object(ProjectSetupStage, "_resolve_cloud_project_id"),
        ):
            ProjectSetupStage().execute(context)
        return manager.write_meta.call_args.args[1]

    def test_it_records_the_package_it_came_from(self):
        meta = self.run_stage()
        self.assertEqual(
            meta.get(pv.CREATED_FROM), "package:example-org/demo@20261119_100000"
        )
        self.assertEqual(meta.get(pv.CREATED_VIA), "import")
        self.assertEqual(meta.get(pv.CREATED_BY), "example-user")

    def test_it_no_longer_writes_last_run(self):
        self.assertNotIn("last_run", self.run_stage())

    def test_an_overwritten_project_keeps_its_own_record(self):
        meta = self.run_stage(existing_meta={"tag": "x", "last_run": "old"})
        self.assertNotIn(pv.CREATED_AT, meta)
        self.assertNotIn("last_run", meta)


class TheReleaseAssetImportStampsANewProject(_TmpRoot):
    """`_hydrate_ldm_package_to_project`: quickstart, `import <github-url>`."""

    def hydrate(self, created_from=None):
        from ldm_core.tests.test_workspace import MockWorkspaceManager
        from ldm_core.workspace.importer import _hydrate_ldm_package_to_project

        manager = MockWorkspaceManager()
        manager.args.port = None
        manager.args.host_name = None
        manager.args.ssl = None
        manager.args.replace = False
        manager.args.command = "quickstart"
        with (
            _quiet_env(),
            patch.object(MockWorkspaceManager, "verify_runtime_environment"),
        ):
            _hydrate_ldm_package_to_project(
                manager.workspace,
                self.root,
                "proj",
                {"tag": "2026.q1.7-lts"},
                self.root.parent / "extract",
                created_from=created_from,
            )
        return manager.read_meta(self.root)

    def test_it_records_the_release_it_came_from(self):
        meta = self.hydrate(created_from="package:example-org/demo@v1.2.0")
        self.assertEqual(meta.get(pv.CREATED_FROM), "package:example-org/demo@v1.2.0")
        self.assertEqual(meta.get(pv.CREATED_VIA), "quickstart")
        self.assertNotIn("last_run", meta)

    def test_the_release_tag_is_read_from_the_asset_url(self):
        asset = {
            "browser_download_url": (
                "https://github.com/example-org/demo/releases/download/v1.2.0/demo.ldmp"
            )
        }
        self.assertEqual(pv.release_tag_from_asset(asset), "v1.2.0")


class AForkIsANewProject(_TmpRoot):
    """The source's creator and last start are not the fork's."""

    def test_the_source_provenance_is_not_copied(self):
        from ldm_core.tests.test_workspace import MockWorkspaceManager

        source_dir = self.root
        (source_dir / "snapshots" / "snap").mkdir(parents=True)
        source_meta = {
            "project_name": "proj",
            "port": "8080",
            pv.CREATED_AT: "2020-01-01T00:00:00+00:00",
            pv.CREATED_BY: "source-owner",
            pv.CREATED_AGENT_SESSION: SESSION,
            pv.LAST_STARTED_AT: "2020-01-02T00:00:00+00:00",
            pv.LAST_STARTED_BY: "source-owner",
            "last_run": "2020-01-02T00:00:00",
        }
        manager = MockWorkspaceManager()
        with (
            _quiet_env(),
            patch.object(MockWorkspaceManager, "register_project"),
            patch.object(MockWorkspaceManager, "check_port", return_value=True),
            patch.object(
                MockWorkspaceManager,
                "detect_project_path",
                side_effect=lambda pid, **_kw: source_dir if pid == "proj" else None,
            ),
            patch.object(
                MockWorkspaceManager,
                "setup_paths",
                side_effect=lambda p: {
                    "root": Path(p),
                    "backups": Path(p) / "snapshots",
                },
            ),
            patch(
                "ldm_core.handlers.base.BaseHandler.read_meta",
                return_value=dict(source_meta),
            ),
            patch("ldm_core.handlers.base.BaseHandler.write_meta") as write_meta,
            patch("ldm_core.handlers.runtime.RuntimeService.cmd_run"),
        ):
            manager.workspace.cmd_fork("proj", "proj-copy", snapshot="snap")
        written = write_meta.call_args.args[1]
        self.assertEqual(written[pv.CREATED_BY], "example-user")
        self.assertNotEqual(written[pv.CREATED_AT], source_meta[pv.CREATED_AT])
        self.assertEqual(written[pv.CREATED_FROM], "fork:proj@snap")
        for key in (*pv.LAST_STARTED_KEYS, pv.CREATED_AGENT_SESSION, "last_run"):
            self.assertNotIn(key, written)


class LdmStartRecordsTheStart(_TmpRoot):
    """`ldm start` bypasses the run pipeline, so it records the start itself."""

    def start(self, compose_result):
        from ldm_core.runtime.orchestration import OrchestrationService

        (self.root / "meta").write_text(
            json.dumps({"container_name": "proj", "last_run": "old"})
        )
        (self.root / "docker-compose.yml").write_text("services: {}\n")
        disk = _MetaOnDisk(self.root)
        manager = MagicMock()
        manager.non_interactive = True
        manager.read_meta.side_effect = disk.read_meta
        manager.write_meta.side_effect = disk.write_meta
        manager.target = None
        manager.detect_project_path.return_value = self.root
        manager.run_command.side_effect = lambda cmd, **_kw: (
            "abc" if "ps" in cmd else compose_result
        )
        service = OrchestrationService.__new__(OrchestrationService)
        service.manager = manager
        with (
            _quiet_env(),
            patch(
                "ldm_core.docker_service.DockerService.get_compose_cmd_prefix",
                return_value=["docker", "compose"],
            ),
            patch.object(OrchestrationService, "_verify_pinned_mac_after_lifecycle"),
            patch("ldm_core.runtime.orchestration.UI"),
            patch("ldm_core.runtime.orchestration.announce_remote_targets"),
        ):
            try:
                service.cmd_start(project_id="proj", all_projects=False)
            except SystemExit:
                pass
        return json.loads((self.root / "meta").read_text())

    def test_a_successful_start_is_recorded(self):
        meta = self.start(compose_result="")
        self.assertEqual(meta.get(pv.LAST_STARTED_BY), "example-user")
        self.assertIn(pv.LAST_STARTED_AT, meta)
        self.assertNotIn("last_run", meta)


class TheRunPipelineRecordsOnlyASuccessfulStart(unittest.TestCase):
    """`ExecutionStage`: after readiness, never on a boot that failed it."""

    def setUp(self):
        from ldm_core.pipelines.run import RunPipelineContext

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "meta").write_text(json.dumps({"container_name": "p"}))
        manager = MagicMock()
        disk = _MetaOnDisk(self.root)
        manager.read_meta.side_effect = disk.read_meta
        manager.write_meta.side_effect = disk.write_meta
        self.context = RunPipelineContext(manager)
        self.context.set("project_id", "p")
        self.context.set("is_new_project", False)
        self.context.set("dry_run", False)
        self.context.set("no_up", False)
        self.context.set("paths", {"root": self.root})
        self.context.set("project_meta", {"container_name": "p"})
        manager.non_interactive = True
        for flag in (
            "no_wait",
            "follow",
            "force_recreate",
            "rebuild",
            "quiet",
            "dry_run",
            "no_up",
        ):
            setattr(manager.args, flag, False)
        manager.dry_run = False
        manager.args.timeout = 900
        manager.get_container_status.return_value = "healthy"

    def run_stage(self, ready):
        from ldm_core.pipelines.run import ExecutionStage

        self.context.manager.runtime._wait_for_ready.return_value = ready
        with (
            _quiet_env(),
            patch("ldm_core.config.sync_project_to_target"),
            patch("ldm_core.pipelines.run.offer_shared_database_tip"),
            patch("ldm_core.pipelines.run.time.sleep"),
            patch("ldm_core.pipelines.run.UI.die", side_effect=SystemExit),
        ):
            try:
                ExecutionStage().execute(self.context)
            except SystemExit:
                pass
        return json.loads((self.root / "meta").read_text())

    def test_a_ready_boot_is_recorded(self):
        meta = self.run_stage(ready=True)
        self.assertEqual(meta.get(pv.LAST_STARTED_BY), "example-user")

    def test_a_boot_that_never_became_ready_is_not(self):
        self.assertNotIn(pv.LAST_STARTED_AT, self.run_stage(ready=False))


class ASeededProjectRecordsItsSeed(_TmpRoot):
    """`EnvironmentSetupStage` merges the meta the seed brought with it. That
    meta is the seed builder's project, and its provenance is not this one's.
    """

    def test_the_seed_is_the_origin_and_its_builder_is_not_the_creator(self):
        from ldm_core.constants import SEED_VERSION
        from ldm_core.pipelines.run import EnvironmentSetupStage, RunPipelineContext
        from ldm_core.utils import read_meta, write_meta

        root = self.root
        # What the seed extraction left on disk.
        (root / "meta").write_text(
            json.dumps(
                {
                    "project_name": "p",
                    pv.CREATED_BY: "seed-builder",
                    pv.CREATED_FROM: "package:seed-builder-origin",
                    pv.LAST_STARTED_BY: "seed-builder",
                    pv.LAST_STARTED_AT: "2020-01-01T00:00:00+00:00",
                }
            )
        )
        manager = MagicMock()
        manager.read_meta = lambda p: read_meta(Path(p) / "meta")
        manager.write_meta = lambda p, m: write_meta(Path(p) / "meta", m)
        manager.assets._ensure_seeded.return_value = True
        manager.args.command = "run"
        context = RunPipelineContext(manager=manager)
        context.set(
            "project_meta",
            {"project_name": "p", pv.CREATED_BY: "example-user"},
        )
        context.set(
            "paths",
            {k: root / k for k in ("data", "cx", "ce_dir", "deploy", "logs", "files")}
            | {"root": root},
        )
        context.set("is_new_project", True)
        context.set("tag", "2026.q1.7-lts")
        context.set("db_type", "postgresql")
        context.set("project_id", "p")
        EnvironmentSetupStage().execute(context)

        meta = read_meta(root / "meta")
        self.assertEqual(
            meta.get(pv.CREATED_FROM),
            f"seed:2026.q1.7-lts/postgresql@{SEED_VERSION}",
        )
        self.assertEqual(meta.get(pv.CREATED_BY), "example-user")
        self.assertNotIn(pv.LAST_STARTED_BY, meta)
        self.assertNotIn(pv.LAST_STARTED_AT, meta)


class TheDebugBundleLeavesOutWhoAndWhere(_TmpRoot):
    """`system doctor`'s bundle is made to be attached to an issue."""

    def test_personal_fields_are_not_in_the_bundle(self):
        import zipfile

        from ldm_core.diagnostics import doctor

        meta = {
            "container_name": "proj",
            pv.CREATED_AT: "2026-12-23T09:15:00+00:00",
            pv.CREATED_BY: "example-user",
            pv.CREATED_ON: "example-host",
            pv.CREATED_AGENT_SESSION: SESSION,
            pv.LAST_STARTED_BY: "example-user",
        }
        (self.root / ".liferay-docker.meta").write_text(json.dumps(meta))
        out_dir = self.root.parent / "out"
        out_dir.mkdir()
        runner = MagicMock()
        runner.manager.read_meta.return_value = meta
        runner.manager.target = None
        with (
            patch("ldm_core.diagnostics.doctor.Path.cwd", return_value=out_dir),
            patch(
                "ldm_core.diagnostics.doctor.get_actual_home",
                return_value=self.root.parent / "home",
            ),
            patch("ldm_core.docker_service.DockerService.get_logs", return_value=""),
            patch("ldm_core.diagnostics.doctor.UI"),
        ):
            bundle = doctor._generate_debug_bundle(runner, [], [self.root])
        with zipfile.ZipFile(bundle) as z:
            text = z.read("projects/proj/meta.txt").decode()
        for value in ("example-user", "example-host", SESSION):
            self.assertNotIn(value, text)
        self.assertIn("2026-12-23T09:15:00+00:00", text, "the date is kept")

    def test_flat_meta_is_filtered_too(self):
        text = "container_name=proj\ncreated_by=example-user\n"
        self.assertEqual(
            pv.strip_personal_from_meta_text(text), "container_name=proj\n"
        )


if __name__ == "__main__":
    unittest.main()

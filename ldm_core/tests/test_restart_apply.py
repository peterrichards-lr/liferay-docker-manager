"""`ldm restart --apply` re-applies configuration, then recreates (LDM-#2731).

Plain `ldm restart` runs `docker compose restart` on the compose file already
on disk, so a changed host name or flag needed `ldm run`, which is meant for
creating a project. `--apply` runs the run pipeline's configuration steps on
the existing project and recreates the containers -- and never offers to create
a project.
"""

import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from ldm_core.pipelines.base import Pipeline, PipelineStage
from ldm_core.pipelines.run import (
    ExecutionStage,
    ProjectInitializationStage,
    RunPipelineContext,
)
from ldm_core.tests.test_orchestration import MockRuntime
from ldm_core.ui import UI


def _parse(argv):
    from ldm_core.cli import (
        _resolve_service_disambiguation,
        get_parser,
        preprocess_args,
    )

    parser, _ = get_parser()
    args = parser.parse_args(preprocess_args(argv))
    _resolve_service_disambiguation(args)
    return args


class TheFlagReachesCmdRestart(unittest.TestCase):
    def _dispatch(self, argv):
        from ldm_core.cli import _build_command_map

        manager = MagicMock()
        _build_command_map(_parse(argv), manager)[("restart", None)]()
        return manager.runtime.cmd_restart.call_args

    def test_apply_is_passed(self):
        call = self._dispatch(["restart", "--apply", "shop"])
        self.assertEqual(call.args[0], "shop")
        self.assertIs(call.kwargs["apply"], True)

    def test_plain_restart_does_not_apply(self):
        self.assertIs(self._dispatch(["restart", "shop"]).kwargs["apply"], False)


class _Recorder(PipelineStage):
    """Stands in for the stages after ProjectInitializationStage."""

    def __init__(self):
        self.seen = {}

    def execute(self, context):
        self.seen = dict(context.data)


def _never(*_args, **_kwargs):
    raise AssertionError("restart --apply must not prompt")


class ApplyRunsTheRunPipelineOnTheExistingProject(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve() / "shop"
        self.root.mkdir()
        (self.root / "meta").write_text("container_name=shop\n", encoding="utf-8")
        self.manager = MockRuntime()
        self.detect = MagicMock(return_value=self.root)
        self.manager.detect_project_path = self.detect  # type: ignore[method-assign]
        self.recorder = _Recorder()

    def tearDown(self):
        self.tmp.cleanup()

    def _apply(self):
        pipeline = Pipeline("t", [ProjectInitializationStage(), self.recorder])
        out = io.StringIO()
        with (
            patch("ldm_core.pipelines.run.create_run_pipeline", return_value=pipeline),
            patch.object(UI, "ask", _never),
            patch.object(UI, "confirm", _never),
            patch.object(UI, "interruptible_pause", _never),
            contextlib.redirect_stdout(out),
        ):
            self.manager.handler.orchestration.cmd_restart("shop", apply=True)
        return out.getvalue()

    def test_the_pipeline_reconfigures_and_recreates_this_project(self):
        self._apply()

        seen = self.recorder.seen
        self.assertEqual(seen["paths"]["root"], self.root)
        self.assertIs(seen["is_restart"], True)
        self.assertIs(seen["force_recreate"], True)
        self.assertIs(seen["no_wait"], True)

    def test_it_never_resolves_the_project_for_creation(self):
        self._apply()

        for call in self.detect.call_args_list:
            self.assertFalse(call.kwargs.get("for_init"), call)

    def test_it_says_what_it_did_at_default_verbosity(self):
        self.assertFalse(UI.INFO_MODE or UI.VERBOSE)
        output = self._apply()
        self.assertIn("reconfigured and restarted", output)
        self.assertIn("ldm wait shop", output)


class ExecutionStageRecreatesOnTheContextFlag(unittest.TestCase):
    """The seam: `force_recreate` travels in the context, not in the args."""

    def test_force_recreate_reaches_compose_up(self):
        context = RunPipelineContext(MagicMock(), force_recreate=True, no_wait=True)
        context.set("project_id", "shop")
        context.set("project_meta", {"container_name": "shop"})
        context.set("no_up", False)
        context.set("paths", {"root": MagicMock()})
        context.manager.args.force_recreate = False
        context.manager.args.no_wait = True
        context.manager.args.rebuild = False
        context.manager.args.follow = False
        context.manager.get_container_status.return_value = "healthy"

        ExecutionStage().execute(context)

        ups = [
            c.args[0]
            for c in context.manager.run_command.call_args_list
            if c.args and isinstance(c.args[0], list) and "up" in c.args[0]
        ]
        self.assertTrue(ups, "the stack was never brought up")
        self.assertIn("--force-recreate", ups[-1])


class TheRunPipelineCanReadRestartsArgs(unittest.TestCase):
    """`--apply` runs the run pipeline under `restart`'s parsed args.

    Those lack `run`-only flags such as `--tag` and `--host-name`, so a bare
    `manager.args.tag` in a stage raises AttributeError instead of falling
    back to the project's meta.
    """

    def test_every_bare_args_read_in_the_pipeline_exists_on_restart(self):
        import re

        import ldm_core.pipelines.run as run_module

        source = Path(run_module.__file__).read_text(encoding="utf-8")
        reads = set(re.findall(r"manager\.args\.([A-Za-z_]+)\b(?!\s*=[^=])", source))
        args = _parse(["restart", "--apply", "shop"])
        missing = sorted(name for name in reads if not hasattr(args, name))
        self.assertEqual(missing, [], "bare reads restart's args do not carry")

    def test_the_tag_falls_back_to_meta(self):
        from types import SimpleNamespace

        from ldm_core.pipelines.run import ConfigResolutionStage

        manager = MagicMock()
        manager.args = SimpleNamespace()
        with patch(
            "ldm_core.utils.resolve_liferay_docker_tag",
            return_value=("2025.q1.0-lts", False),
        ):
            tag, _ = ConfigResolutionStage()._resolve_tag(
                manager, {"tag": "2025.q1.0-lts"}, False, False
            )
        self.assertEqual(tag, "2025.q1.0-lts")


class AFolderThatIsNotAProjectIsRefused(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name) / "not-a-project"
        # The shape `detect_project_path` accepts without any meta.
        (self.folder / "files").mkdir(parents=True)
        (self.folder / "deploy").mkdir()
        self.manager = MockRuntime()

    def tearDown(self):
        self.tmp.cleanup()

    def _snapshot(self):
        return sorted(
            p.relative_to(self.tmp.name) for p in Path(self.tmp.name).rglob("*")
        )

    def _refused(self, detected):
        self.manager.detect_project_path = MagicMock(return_value=detected)  # type: ignore[method-assign]
        before = self._snapshot()
        with (
            patch(
                "ldm_core.pipelines.run.create_run_pipeline",
                side_effect=AssertionError("the run pipeline must not start"),
            ),
            patch.object(UI, "ask", _never),
            patch.object(UI, "confirm", _never),
            self.assertRaises(SystemExit) as ctx,
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            self.manager.handler.orchestration.cmd_restart("not-a-project", apply=True)
        self.assertNotEqual(ctx.exception.code, 0)
        self.assertEqual(self._snapshot(), before, "something was created")

    def test_a_folder_without_meta(self):
        self._refused(self.folder)

    def test_nothing_found_at_all(self):
        self._refused(None)


class ApplyIsForOneWholeProject(unittest.TestCase):
    def _refused(self, **kwargs):
        manager = MockRuntime()
        manager.detect_project_path = MagicMock(side_effect=AssertionError)  # type: ignore[method-assign]
        with (
            self.assertRaises(SystemExit) as ctx,
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            manager.handler.orchestration.cmd_restart(apply=True, **kwargs)
        self.assertNotEqual(ctx.exception.code, 0)

    def test_with_all(self):
        self._refused(all_projects=True)

    def test_with_a_service(self):
        self._refused(project_id="shop", service="liferay")


if __name__ == "__main__":
    unittest.main()

"""A client extension the kernel killed for memory is reported (LDM-#2676).

Measured on 2026-12-09: `ecopulseheadlessauth`, whose LCP.json declares
`"memory": 50`, was killed 5 s after it started (`OOMKilled: true`, exit 137).
`ldm run` and `ldm wait` finished without a word, and the extension stayed
down. LDM must say so, name the LCP.json and the limit, and leave the limit
alone: the value is the user's.

No real Docker: the command runner is a fake that answers `docker ps` and
`docker inspect`, and `container_was_oom_killed` is patched.
"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from ldm_core.runtime import extension_oom
from ldm_core.runtime.extension_oom import (
    EXTENSION_LABEL,
    EXTENSION_SOURCE_LABEL,
    find_extension_oom_kills,
    report_extension_oom_kills,
)
from ldm_core.tests.test_refactor_regressions import EXT_ID, _services

PROJECT = "chk2676"
CONTAINER = f"{PROJECT}-{EXT_ID}"


class FakeDocker:
    """Answers the two commands the check sends; records every command."""

    def __init__(self, source, started_age=None):
        self.source = source
        self.started_age = started_age
        self.calls: list[list[str]] = []

    def __call__(self, cmd, **_kwargs):
        self.calls.append(list(cmd))
        if "ps" in cmd:
            return f"{CONTAINER}\t{EXT_ID}\t{self.source}\n"
        if "inspect" in cmd:
            return "false 2026-12-10T00:00:00.000000000Z"
        return ""


class _WithExtensionFolder(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.source = Path(tmp.name) / "ecopulse-headless-auth"
        self.source.mkdir()

    def lcp(self, **fields):
        (self.source / "LCP.json").write_text(
            json.dumps({"id": EXT_ID, **fields}), encoding="utf-8"
        )

    def report(self, killed):
        said: list[str] = []
        docker = FakeDocker(self.source)
        with (
            patch(
                "ldm_core.docker_service.DockerService.container_was_oom_killed",
                return_value=killed,
            ),
            patch(
                "ldm_core.ui.UI.error", side_effect=lambda m, *_a, **_k: said.append(m)
            ),
            patch(
                "ldm_core.ui.UI.detail", side_effect=lambda m, *_a, **_k: said.append(m)
            ),
        ):
            count = report_extension_oom_kills(
                PROJECT, settle=False, run=docker, project_ref="my-project"
            )
        return count, "\n".join(said), docker


class AKilledExtensionIsReported(_WithExtensionFolder):
    def test_it_names_the_extension_the_file_and_the_declared_limit(self):
        self.lcp(memory=50)
        count, out, _ = self.report(killed=True)

        self.assertEqual(1, count)
        self.assertIn(f"Client extension '{EXT_ID}' was killed", out)
        self.assertIn(CONTAINER, out)
        self.assertIn(f'"memory": 50 in {self.source / "LCP.json"}', out)
        self.assertIn("ldm run my-project", out)

    def test_without_a_declared_value_it_names_the_default(self):
        """LDM applies 512 MB when LCP.json is silent, and the user cannot
        raise a value they never wrote without being told where it lives."""
        self.lcp()
        _, out, _ = self.report(killed=True)

        self.assertIn("512 MB, LDM's default", out)
        self.assertIn('declares no "memory"', out)

    def test_it_never_changes_the_limit(self):
        self.lcp(memory=50)
        before = (self.source / "LCP.json").read_bytes()
        _, _, docker = self.report(killed=True)

        self.assertEqual(before, (self.source / "LCP.json").read_bytes())
        for cmd in docker.calls:
            self.assertNotIn("update", cmd)
            self.assertFalse(any("--memory" in part for part in cmd))


class AnythingElseIsLeftAlone(_WithExtensionFolder):
    def test_an_extension_that_was_not_killed_says_nothing(self):
        self.lcp(memory=50)
        count, out, _ = self.report(killed=False)

        self.assertEqual(0, count)
        self.assertEqual("", out)

    def test_could_not_ask_is_not_killed(self):
        """`container_was_oom_killed` returns None when it cannot read the flag."""
        self.lcp(memory=50)
        count, out, _ = self.report(killed=None)

        self.assertEqual(0, count)
        self.assertEqual("", out)

    def test_it_asks_only_for_this_projects_extensions(self):
        self.lcp(memory=50)
        _, _, docker = self.report(killed=False)

        ps = next(cmd for cmd in docker.calls if "ps" in cmd)
        self.assertIn(f"label=com.liferay.ldm.project={PROJECT}", ps)
        self.assertIn(f"label={EXTENSION_LABEL}", ps)

    def test_a_failing_docker_is_not_a_crash(self):
        def broken(*_a, **_k):
            raise OSError("docker is gone")

        self.assertEqual([], find_extension_oom_kills(PROJECT, run=broken))


class TheCheckWaitsForAFreshExtension(_WithExtensionFolder):
    """Extensions start once Liferay is healthy, so a check made at that moment
    can come before the kill. The measured one came 5 s after start."""

    def drive(self, age_seconds):
        from datetime import datetime, timedelta, timezone

        started = (
            datetime.now(timezone.utc) - timedelta(seconds=age_seconds)
        ).strftime("%Y-%m-%dT%H:%M:%S.123456789Z")

        def docker(cmd, **_kwargs):
            if "ps" in cmd:
                return f"{CONTAINER}\t{EXT_ID}\t{self.source}\n"
            return f"true {started}"

        with (
            patch.object(extension_oom.time, "sleep") as slept,
            patch(
                "ldm_core.docker_service.DockerService.container_was_oom_killed",
                return_value=False,
            ),
        ):
            find_extension_oom_kills(PROJECT, settle=True, run=docker)
        return slept

    def test_a_container_started_seconds_ago_is_given_time(self):
        slept = self.drive(age_seconds=2)

        slept.assert_called_once()
        self.assertGreater(slept.call_args[0][0], 10)
        self.assertLessEqual(slept.call_args[0][0], extension_oom.SETTLE_SECONDS)

    def test_a_container_that_has_been_up_a_while_is_not_waited_for(self):
        self.drive(age_seconds=120).assert_not_called()


class TheComposerLabelsTheContainer(unittest.TestCase):
    """The seam: the check finds the container and its LCP.json only through
    the labels the composer writes."""

    def test_the_extension_service_carries_its_id_and_source(self):
        labels = _services()["labels"]

        self.assertIn(f"{EXTENSION_LABEL}={EXT_ID}", labels)
        self.assertIn(f"{EXTENSION_SOURCE_LABEL}=/tmp/ms", labels)
        self.assertIn("com.liferay.ldm.project=proj", labels)


class TheReadinessWaitAsks(unittest.TestCase):
    """The caller seam: a healthy `_wait_for_ready`, the path both `ldm run`
    and `ldm wait` pass, must ask about this project's extensions."""

    def test_a_ready_project_is_checked(self):
        import itertools

        from ldm_core.tests.test_readiness import MockRuntime

        runtime = MockRuntime()
        runtime.args.browser = False
        # The wait writes startup-status.json under the project root: keep it
        # in a temp folder, as test_readiness.py does, not the working dir.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        runtime.detect_project_path = MagicMock(return_value=Path(tmp.name))  # type: ignore[method-assign]

        def answer(cmd, **_kwargs):
            if "inspect" in cmd:
                return "healthy"
            return ""

        with (
            patch("time.time", side_effect=itertools.count(1000, 1)),
            patch("time.sleep"),
            patch.object(runtime, "run_command", side_effect=answer),
            patch.object(runtime.infra, "thaw_elasticsearch", return_value=True),
            patch(
                "ldm_core.runtime.extension_oom.report_extension_oom_kills",
                return_value=0,
            ) as asked,
        ):
            ready = runtime.handler.readiness._wait_for_ready(
                {"container_name": "My Project"}, "test.local"
            )

        self.assertTrue(ready)
        asked.assert_called_once()
        self.assertEqual("My-Project", asked.call_args[0][0])


class TheDoctorReportsIt(_WithExtensionFolder):
    """Drives the real `DoctorRunner._check_project_specific`."""

    def doctor(self, killed):
        from ldm_core.config import TargetNode
        from ldm_core.diagnostics.doctor import DoctorRunner
        from ldm_core.tests.test_diagnostics import MockDiagManager

        project = self.source.parent / PROJECT
        project.mkdir()
        runner = DoctorRunner(MockDiagManager().diagnostics)
        runner.project_paths = [project]

        def docker(cmd, **_kwargs):
            if "ps" in cmd and f"label={EXTENSION_LABEL}" in cmd:
                return f"{CONTAINER}\t{EXT_ID}\t{self.source}\n"
            return ""

        with (
            patch(
                "ldm_core.docker_service.get_active_target",
                return_value=TargetNode(name="local", host="localhost"),
            ),
            patch("ldm_core.diagnostics.doctor.run_command", side_effect=docker),
            patch(
                "ldm_core.docker_service.DockerService.container_was_oom_killed",
                return_value=killed,
            ),
        ):
            runner._check_project_specific()
        rows = [r for r in runner.results if "Extension Memory" in r[0]]
        hints = "\n".join(h["text"] for h in runner.hints)
        return rows, hints

    def test_a_killed_extension_fails_the_check_and_names_its_lcp_json(self):
        self.lcp(memory=50)
        rows, hints = self.doctor(killed=True)

        self.assertEqual(1, len(rows))
        self.assertIs(False, rows[0][2])
        self.assertIn(EXT_ID, rows[0][1])
        self.assertIn(f'"memory": 50 in {self.source / "LCP.json"}', hints)

    def test_a_healthy_project_adds_no_row(self):
        self.lcp(memory=50)
        rows, _ = self.doctor(killed=False)

        self.assertEqual([], rows)


if __name__ == "__main__":
    unittest.main()

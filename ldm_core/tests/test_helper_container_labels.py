"""LDM's throwaway containers must be identifiable (LDM-#1506).

LDM runs short-lived alpine containers to chown volumes, probe writability and
measure disk. They were started anonymously, so a stray was indistinguishable
from anything the user ran -- one was found in `created` state after two days,
under the Docker-generated name `affectionate_hofstadter`:

    cmd   = ["sh","-c","chown -R 501:20 /workspace; chmod -R 777 /workspace; "]
    binds = ["/Volumes/SanDisk/.ldm/infra/search/data:/workspace"]

`--rm` removes a container when it EXITS. One that never starts never exits, so
`--rm` cannot fire. Without a label nothing could reclaim it afterwards either:
`ldm prune` sweeps orphaned volumes by ownership label (#1393/#1395) but had no
equivalent for containers.
"""

import re
import unittest
from pathlib import Path
from typing import ClassVar
from unittest.mock import MagicMock, patch

import pytest

from ldm_core.diagnostics.prune import _stray_helper_containers
from ldm_core.utils import helper_container_flags

_ROOT = Path(__file__).resolve().parent.parent


class TestHelperContainerFlags(unittest.TestCase):
    def test_still_removes_itself_on_exit(self):
        self.assertIn("--rm", helper_container_flags("chown"))

    def test_carries_the_managed_label(self):
        """Same vocabulary as archetype services, not a new one."""
        self.assertIn("com.liferay.ldm.managed=true", helper_container_flags("chown"))

    def test_purpose_is_recorded_so_a_stray_explains_itself(self):
        self.assertIn(
            "com.liferay.ldm.helper=disk-probe",
            helper_container_flags("disk-probe"),
        )


class TestEveryHelperSiteIsLabelled(unittest.TestCase):
    """No `docker run ... alpine` may go out unlabelled.

    Six call sites across four modules. A seventh added later without the
    flags would reintroduce exactly this bug, so this counts rather than
    spot-checks.
    """

    SITES: ClassVar[list[str]] = [
        "utils.py",
        "snapshot/volumes.py",
        "diagnostics/doctor.py",
        "handlers/base.py",
    ]

    def test_no_bare_rm_alpine_runs_remain(self):
        offenders = []
        for rel in self.SITES:
            src = (_ROOT / rel).read_text(encoding="utf-8")
            # A "run" whose flags are a literal --rm rather than the helper.
            for match in re.finditer(r'"run",\s*\n\s*"--rm"', src):
                line = src[: match.start()].count("\n") + 1
                offenders.append(f"{rel}:{line}")
        self.assertEqual(
            [],
            offenders,
            "unlabelled helper container run(s) -- use helper_container_flags() "
            f"so a stray can be reclaimed (LDM-#1506): {offenders}",
        )

    def test_all_six_sites_use_the_helper(self):
        total = sum(
            (_ROOT / rel).read_text(encoding="utf-8").count("helper_container_flags(")
            for rel in self.SITES
        )
        # utils.py holds the definition plus one use.
        self.assertGreaterEqual(total, 7, "expected six call sites plus the definition")


class TestStrayHelperSweep(unittest.TestCase):
    PS_OUTPUT = (
        "abc123\taffectionate_hofstadter\tcreated\n"
        "def456\tsleepy_wozniak\texited\n"
        "ghi789\tbusy_chown\trunning\n"
    )

    def _handler(self, output):
        h = MagicMock()
        h.manager.run_command.return_value = output
        return h

    def test_finds_created_and_exited_helpers(self):
        strays = _stray_helper_containers(self._handler(self.PS_OUTPUT), ["docker"])
        self.assertEqual(
            ["affectionate_hofstadter", "sleepy_wozniak"], [s[1] for s in strays]
        )

    def test_never_touches_a_running_helper(self):
        """A chown midway through a large volume must survive maintenance."""
        strays = _stray_helper_containers(self._handler(self.PS_OUTPUT), ["docker"])
        self.assertNotIn("busy_chown", [s[1] for s in strays])

    def test_filters_on_the_ownership_label(self):
        h = self._handler(self.PS_OUTPUT)
        _stray_helper_containers(h, ["docker"])
        argv = h.manager.run_command.call_args[0][0]
        self.assertIn("label=com.liferay.ldm.helper", argv)

    def test_docker_unreachable_is_not_an_error(self):
        self.assertEqual([], _stray_helper_containers(self._handler(None), ["docker"]))


@pytest.mark.exercises_docker_helper
class ATimedOutHelperIsRemoved(unittest.TestCase):
    """LDM-#2574: `--rm` never fires for a container cut off before it starts.

    Found after the v2.27.0-pre.7 share checks: `exciting_swartz`, a chown
    helper in `created` state, left by a 15s `docker run` that ran out of time
    while three projects were starting.
    """

    def _reclaim(self, run_result, docker_prefix=None):
        from ldm_core.utils import reclaim_volume_permissions

        calls = []

        def run(argv, **_kw):
            calls.append(list(argv))
            if "run" in argv:
                if isinstance(run_result, Exception):
                    raise run_result
                return run_result
            return ""

        with (
            patch("ldm_core.utils.run_command", side_effect=run),
            patch("pathlib.Path.exists", return_value=True),
            patch("ldm_core.utils.platform.system", return_value="Linux"),
        ):
            reclaim_volume_permissions(
                "/tmp/proj", uid="501", gid="20", docker_prefix=docker_prefix
            )
        (run_argv,) = [c for c in calls if "run" in c]
        removals = [c for c in calls if "rm" in c]
        return run_argv, removals

    def test_a_timeout_removes_the_helper_it_named(self):
        run_argv, removals = self._reclaim(None)
        name = run_argv[run_argv.index("--name") + 1]
        self.assertTrue(name.startswith("ldm-helper-chown-"))
        self.assertEqual([["docker", "rm", "-f", name]], removals)

    def test_a_failure_removes_it_too(self):
        run_argv, removals = self._reclaim(OSError("docker gone"))
        name = run_argv[run_argv.index("--name") + 1]
        self.assertEqual([["docker", "rm", "-f", name]], removals)

    def test_a_remote_helper_is_removed_on_the_same_engine(self):
        prefix = ["docker", "--context", "node-a"]
        run_argv, removals = self._reclaim(None, docker_prefix=prefix)
        name = run_argv[run_argv.index("--name") + 1]
        self.assertEqual([[*prefix, "rm", "-f", name]], removals)

    def test_a_helper_that_ran_is_left_to_rm(self):
        _run_argv, removals = self._reclaim("750")
        self.assertEqual([], removals)

    def test_each_run_gets_its_own_name(self):
        from ldm_core.utils import helper_container_name

        self.assertNotEqual(
            helper_container_name("chown"), helper_container_name("chown")
        )


class ATimedOutMountProbeIsRemoved(unittest.TestCase):
    """LDM-#2574: the `ldm run` mount probe has the same 120s-bounded shape."""

    def _probe(self, probe_result):
        import contextlib
        import io
        import os
        import tempfile

        from ldm_core.handlers.base import BaseHandler
        from ldm_core.ui import UI

        handler = BaseHandler(MagicMock())
        handler.verbose = False
        calls = []

        def run(argv, **_kw):
            calls.append(list(argv))
            return probe_result if "run" in argv else ""

        handler.run_command = run  # type: ignore[method-assign,assignment]
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("platform.system", return_value="Linux"),
            patch(
                "ldm_core.handlers.base.shutil.which", return_value="/usr/bin/docker"
            ),
            patch.dict(os.environ, {"LDM_DRY_RUN": ""}),
            UI.patch(verbose=False, info_mode=False, quiet_mode=False),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            root = Path(tmp)
            with contextlib.suppress(SystemExit):
                handler.verify_runtime_environment(
                    {"root": root, "files": root / "files"}
                )
        runs = [c for c in calls if c[:2] == ["docker", "run"]]
        removals = [c for c in calls if c[:2] == ["docker", "rm"]]
        return runs, removals

    def test_a_probe_that_timed_out_is_removed_by_its_name(self):
        runs, removals = self._probe(None)
        self.assertEqual(1, len(runs), "the mount probe must have run")
        name = runs[0][runs[0].index("--name") + 1]
        self.assertTrue(name.startswith("ldm-helper-chown-"))
        self.assertEqual([["docker", "rm", "-f", name]], removals)

    def test_a_probe_that_answered_is_left_to_rm(self):
        runs, removals = self._probe("OK")
        self.assertEqual(1, len(runs))
        self.assertEqual([], removals)


if __name__ == "__main__":
    unittest.main()

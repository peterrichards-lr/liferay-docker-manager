"""LDM-#2644: release.py confirms a macOS build before it bumps or tags.

The build that produces the macOS binaries is required at the tag. When a
PR's macOS job never got a runner, a macOS break was first seen by the tag's
CI, after a protected tag had been pushed. Since LDM-#2686 that build is the
Linux leg, which cross-packages the macOS zipapps. The gate runs before the bump, so a
refusal spends nothing.

The decision is a pure function, and the wait loop takes its clock, its gh
calls and its sleep as arguments, so every path runs here with no network.
"""

import unittest
from unittest import mock

from ldm_core.tests.release_script_loader import load_release

URL = "https://github.com/o/r/actions/runs/1/job/2"


class TestClassify(unittest.TestCase):
    def setUp(self):
        self.release = load_release()

    def classify(self, runs):
        return self.release.classify_macos_runs(runs)[0]

    def test_no_run_is_none(self):
        self.assertEqual(self.classify([]), "none")

    def test_skipped_or_cancelled_is_none(self):
        # A docs-only change skips the build; a newer push cancels it.
        self.assertEqual(
            self.classify(
                [("completed", "skipped", URL), ("completed", "cancelled", URL)]
            ),
            "none",
        )

    def test_queued_or_running_is_pending(self):
        self.assertEqual(self.classify([("queued", "", URL)]), "pending")
        self.assertEqual(self.classify([("in_progress", "", URL)]), "pending")

    def test_a_failure_is_failure(self):
        self.assertEqual(self.classify([("completed", "failure", URL)]), "failure")
        self.assertEqual(self.classify([("completed", "timed_out", URL)]), "failure")

    def test_a_passing_rerun_outranks_an_earlier_failure(self):
        self.assertEqual(
            self.classify(
                [("completed", "failure", URL), ("completed", "success", URL)]
            ),
            "success",
        )

    def test_a_rerun_in_progress_outranks_a_failure(self):
        # Pending outranks failure: a re-run in progress may still pass.
        self.assertEqual(
            self.classify([("completed", "failure", URL), ("queued", "", URL)]),
            "pending",
        )


class _Clock:
    def __init__(self):
        self.t = 0.0

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += s


class TestEnsure(unittest.TestCase):
    def setUp(self):
        self.release = load_release()
        self.clock = _Clock()
        self.dispatched = []
        patcher = mock.patch.dict(
            "os.environ", {"LDM_RELEASE_SKIP_MACOS_CHECK": ""}, clear=False
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def ensure(self, sequence, timeout_s=600, dispatch_ok=True):
        answers = iter(sequence)
        last = [None]

        def get_runs(_sha):
            try:
                last[0] = next(answers)
            except StopIteration:
                pass
            return last[0]

        def dispatch(ref):
            self.dispatched.append(ref)
            return dispatch_ok

        return self.release.ensure_macos_build(
            "release/v9.9.9",
            "a" * 40,
            timeout_s=timeout_s,
            interval_s=30,
            get_runs=get_runs,
            dispatch=dispatch,
            sleep=self.clock.sleep,
            now=self.clock.now,
        )

    def test_an_existing_pass_tags_at_once(self):
        self.assertTrue(self.ensure([[("completed", "success", URL)]]))
        self.assertEqual(self.dispatched, [])

    def test_a_failure_refuses(self):
        self.assertFalse(self.ensure([[("completed", "failure", URL)]]))
        self.assertEqual(self.dispatched, [])

    def test_no_build_dispatches_once_and_waits_for_it(self):
        ok = self.ensure(
            [
                [],
                [],
                [("queued", "", URL)],
                [("in_progress", "", URL)],
                [("completed", "success", URL)],
            ]
        )
        self.assertTrue(ok)
        self.assertEqual(self.dispatched, ["release/v9.9.9"])

    def test_a_queued_pr_build_is_waited_for_not_duplicated(self):
        ok = self.ensure([[("queued", "", URL)], [("completed", "success", URL)]])
        self.assertTrue(ok)
        self.assertEqual(self.dispatched, [])

    def test_a_starved_runner_times_out_and_refuses(self):
        self.assertFalse(self.ensure([[("queued", "", URL)]], timeout_s=300))
        self.assertGreaterEqual(self.clock.t, 300)

    def test_a_failed_dispatch_refuses(self):
        self.assertFalse(self.ensure([[]], dispatch_ok=False))

    def test_an_unreadable_api_refuses(self):
        self.assertFalse(self.ensure([None]))

    def test_the_skip_variable_skips_it(self):
        with mock.patch.dict("os.environ", {"LDM_RELEASE_SKIP_MACOS_CHECK": "1"}):
            self.assertTrue(self.ensure([[("completed", "failure", URL)]]))


class TestWiring(unittest.TestCase):
    """Both paths that tag call the gate before they bump. Config-level,
    deliberately: driving main() would need a real repository and GitHub."""

    def test_bump_and_promote_check_before_bumping(self):
        from ldm_core.tests.release_script_loader import RELEASE_PY

        text = RELEASE_PY.read_text(encoding="utf-8")
        promote_gate = text.index("        require_macos_build(current_branch)\n")
        self.assertLess(promote_gate, text.index('"--promote",\n                "-y",'))
        bump_gate = text.index("    require_macos_build(current_branch)\n")
        self.assertLess(
            bump_gate, text.index("    # 4. Bump the version using ldm system version")
        )


class TestTheGateNamesARealJob(unittest.TestCase):
    """LDM-#2686: the gate waits for a check run by name. A name no job in
    ci.yml produces is never "success" -- it dispatches CI and then waits 90
    minutes for nothing. Read the workflow, not a copy of it."""

    def setUp(self):
        from pathlib import Path

        import yaml

        root = Path(__file__).resolve().parents[2]
        self.jobs = yaml.safe_load(
            (root / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        )["jobs"]
        self.name = load_release().MACOS_CHECK_NAME

    def test_the_gated_name_is_a_leg_of_the_build_matrix(self):
        legs = {
            f"build ({os})" for os in self.jobs["build"]["strategy"]["matrix"]["os"]
        }

        self.assertIn(self.name, legs)

    def test_that_leg_packages_the_macos_binaries(self):
        os_name = self.name[len("build (") : -1]
        steps = [
            step
            for step in self.jobs["build"]["steps"]
            if "ldm-macos-arm64" in str(step.get("run", ""))
        ]

        self.assertTrue(steps)
        self.assertTrue(all(os_name in str(step.get("if", "")) for step in steps))

    def test_the_release_does_not_wait_for_a_macos_runner(self):
        needs = self.jobs["release"]["needs"]
        needs = [needs] if isinstance(needs, str) else needs

        self.assertNotIn("macos-smoke", needs)
        self.assertNotIn("macos-latest", self.jobs["build"]["strategy"]["matrix"]["os"])


if __name__ == "__main__":
    unittest.main()

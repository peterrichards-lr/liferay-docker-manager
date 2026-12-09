"""The first-boot waits cannot hang on a stalled Docker call (LDM-#2628).

ldm-cx-samples CI, v2.27.2-pre.1, run 47348793672 boot 1: "Waiting for 2 site
initializer(s) to finish..." and then nothing for 39 minutes, until the job
was cancelled. The wait has a 300 s deadline, but it checks it between polls,
and each poll's `docker logs` ran with no timeout. Locally the same wait gave
up at 300 s as designed.

Every Docker call these waits make now carries a timeout. The runner returns
None for a timed-out `check=False` call (LDM-#1615), which reads as "nothing
yet", so each wait reaches its own deadline.
"""

import itertools
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from ldm_core.workspace import site_initializers as si


class _Wait(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.calls: list[dict] = []
        self.manager = MagicMock()

        def stalled(argv, **kwargs):
            # What the runner returns once a bounded call times out.
            self.calls.append(kwargs)

        self.manager.run_command.side_effect = stalled
        clock = itertools.count(0, 30)
        for target in (
            patch("time.sleep"),
            patch.object(si.time, "monotonic", side_effect=lambda: next(clock)),
        ):
            target.start()
            self.addCleanup(target.stop)

    def assert_every_docker_call_was_bounded(self):
        self.assertTrue(self.calls)
        for kwargs in self.calls:
            self.assertEqual(si.DOCKER_READ_TIMEOUT, kwargs.get("timeout"), kwargs)


class TheSiteInitializerWait(_Wait):
    def test_it_gives_up_at_its_deadline(self):
        with patch.object(si.UI, "warning") as warning:
            done = si.wait_for_site_initializers(
                self.manager, self.root, {"container_name": "p"}, 0, 2, timeout=300
            )
        self.assertFalse(done)
        # LDM-#2659 added warnings after this one; it is still the first.
        self.assertIn("did not finish within 300s", warning.call_args_list[0].args[0])
        self.assert_every_docker_call_was_bounded()


class TheBatchWait(_Wait):
    def test_its_docker_calls_are_bounded(self):
        cx = self.root / "osgi" / "client-extensions"
        cx.mkdir(parents=True)
        with patch.object(si, "batch_bundles", return_value=[("b", 1)]):
            done = si.wait_for_batch_imports(
                self.manager, self.root, cx, {"container_name": "p"}, timeout=300
            )
        self.assertFalse(done)
        self.assert_every_docker_call_was_bounded()


class TheFragmentCollectionWait(_Wait):
    def test_its_docker_calls_are_bounded(self):
        staged = self.root / "f.zip"
        staged.write_bytes(b"PK")
        si._deploy_fragment_collections(
            self.manager,
            self.root,
            {"deploy": self.root / "deploy"},
            {"container_name": "p"},
            [staged],
            timeout=300,
        )
        self.assert_every_docker_call_was_bounded()


if __name__ == "__main__":
    unittest.main()

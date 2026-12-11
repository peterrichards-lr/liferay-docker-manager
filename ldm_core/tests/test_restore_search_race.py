"""LDM-#2689: a restore must not report healthy indices as dead.

`ldm restore` waited for `_recovery` to show one `"stage":"DONE"` and no
`"stage":"INDEX"`, then probed each index's `_count` once. Shards still in INIT,
VERIFY_INDEX, TRANSLOG or FINALIZE passed the wait, answered 503, and were
reported dead -- 9, 5 and 13 indices on three runs, a different set each time,
and the restore exited 3 over healthy indices.

The fakes below are Elasticsearch during and after a restore. No real Docker
or Elasticsearch is touched.
"""

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ldm_core.snapshot.search import SearchSnapshotService
from ldm_core.tests.test_restore_clears_stale_search import LIVE_INDICES, PROJECT
from ldm_core.tests.test_snapshot import MockSnapshotManager

COMPANY_INDEX, OTHER_INDEX = LIVE_INDICES


def recovery(*stages):
    """A `_recovery` body with one index per stage, compact as Elasticsearch
    sends it (`"stage":"DONE"`, no spaces)."""
    return json.dumps(
        {f"idx-{i}": {"shards": [{"stage": s}]} for i, s in enumerate(stages)},
        separators=(",", ":"),
    )


class TheWaitNeedsEveryShardDone(unittest.TestCase):
    finished = staticmethod(SearchSnapshotService._recovery_finished)

    def test_every_shard_done_is_finished(self):
        self.assertTrue(self.finished(recovery("DONE", "DONE", "DONE")))

    def test_a_shard_in_any_earlier_stage_is_not_finished(self):
        for stage in ("INIT", "INDEX", "VERIFY_INDEX", "TRANSLOG", "FINALIZE"):
            with self.subTest(stage=stage):
                self.assertFalse(self.finished(recovery("DONE", stage)))

    def test_no_shards_listed_is_not_finished(self):
        self.assertFalse(self.finished("{}"))


class _Elasticsearch:
    """Elasticsearch during a restore.

    `recoveries` are the `_recovery` bodies returned in turn (the last repeats).
    `counts` maps an index to the `_count` statuses it answers in turn (the
    last repeats), so an index can answer 503 while it starts, then 200.
    """

    def __init__(self, recoveries, counts):
        self.recoveries = list(recoveries)
        self.counts = {name: list(seq) for name, seq in counts.items()}
        self.counted = []
        self.recovery_served = []  # every `_recovery` body handed out, in order

    def __call__(self, argv, *_args, **_kwargs):
        if not isinstance(argv, list):
            return ""
        if "ps" in argv:
            return "container-id"
        url = next(
            (t for t in argv if isinstance(t, str) and t.startswith("localhost:9200/")),
            "",
        )
        if "_cat/indices" in url:
            return "\n".join(LIVE_INDICES)
        if "_recovery" in url:
            body = self.recoveries[0]
            self.recovery_served.append(body)
            if len(self.recoveries) > 1:
                self.recoveries.pop(0)
            return body
        if url.endswith("/_count"):
            name = url[len("localhost:9200/") : -len("/_count")]
            self.counted.append(name)
            seq = self.counts.get(name, ["200"])
            status = seq[0]
            if len(seq) > 1:
                seq.pop(0)
            return status
        return '{"acknowledged":true}'


class ARestoreReportsOnlyIndicesThatStayDead(unittest.TestCase):
    def setUp(self):
        self.manager = MockSnapshotManager()
        self.test_dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.test_dir)
        from ldm_core.config import TargetNode

        patcher = patch("ldm_core.docker_service.get_active_target")
        patcher.start().return_value = TargetNode(
            name="local", host="localhost", is_default=True
        )
        self.addCleanup(patcher.stop)

    def restore(self, es):
        with (
            patch.object(self.manager, "run_command", side_effect=es),
            patch("time.sleep"),
            patch("ldm_core.snapshot.search.UI.success") as success,
            patch("ldm_core.snapshot.search.UI.warning") as warning,
        ):
            dead = self.manager.snapshot.search._restore_search(
                self.test_dir, {"search_snapshot": "snap1"}, PROJECT
            )
        return dead, success, warning

    def test_indices_still_starting_after_the_wait_are_not_reported_dead(self):
        """The reported shape: shards answer 503 while they start, then 200."""
        es = _Elasticsearch(
            [recovery("DONE", "DONE")],
            {COMPANY_INDEX: ["503", "503", "200"], OTHER_INDEX: ["503", "200"]},
        )

        dead, success, warning = self.restore(es)

        self.assertEqual(dead, [])
        success.assert_called_once()
        warning.assert_not_called()

    def test_the_wait_holds_while_some_shards_are_still_recovering(self):
        """One shard DONE and one in FINALIZE is not a finished restore. The
        probe must not run until every shard is DONE."""
        es = _Elasticsearch(
            [recovery("DONE", "FINALIZE"), recovery("DONE", "DONE")],
            {},
        )
        probes_before_done = []

        original = es.__call__

        def spy(argv, *a, **k):
            if isinstance(argv, list) and any(
                isinstance(t, str) and t.endswith("/_count") for t in argv
            ):
                # The latest `_recovery` answer LDM saw still listed a shard
                # that was not DONE.
                last = es.recovery_served[-1] if es.recovery_served else ""
                probes_before_done.append('"stage":"FINALIZE"' in last)
            return original(argv, *a, **k)

        dead, _success, _warning = self.restore(spy)

        self.assertEqual(dead, [])
        self.assertTrue(probes_before_done, "no index was probed at all")
        self.assertFalse(
            any(probes_before_done), "indices were probed before every shard was DONE"
        )

    def test_an_index_that_never_answers_is_still_reported(self):
        """LDM-#2316 must keep working: a dead shard answers 503 for ever."""
        es = _Elasticsearch([recovery("DONE", "DONE")], {COMPANY_INDEX: ["503"]})

        dead, success, warning = self.restore(es)

        self.assertEqual(dead, [COMPANY_INDEX])
        success.assert_not_called()
        warning.assert_called_once()
        self.assertGreater(
            es.counted.count(COMPANY_INDEX), 1, "the dead index was asked only once"
        )


if __name__ == "__main__":
    unittest.main()

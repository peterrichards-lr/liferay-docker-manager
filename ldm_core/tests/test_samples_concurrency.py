"""Two `ldm init --samples` at once must not wreck each other (LDM-#2576).

`download_samples` extracted through fixed scratch paths in the shared cache
(`temp_extract_samples`, `<destination>.partial`) and each run began by
deleting them, so one run deleted the other's extraction mid-way. These drive
the real lock and the real `download_samples` against a temporary home.
"""

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from ldm_core.handlers.assets import (
    SAMPLES_CACHE_STATE,
    AssetService,
    _samples_cache_lock,
    samples_package_file,
)
from ldm_core.utils import FileLock


class _Home(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        self.cache = self.home / ".ldm" / "references" / "samples"
        self.cache.mkdir(parents=True)
        patcher = patch(
            "ldm_core.handlers.assets.get_actual_home", return_value=self.home
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._tmp.cleanup)
        self.assets = AssetService(MagicMock())

    def cached_pack(self, tag):
        (self.cache / "samples_latest.ldmp").write_bytes(b"pack")
        (self.cache / SAMPLES_CACHE_STATE).write_text(
            json.dumps({"release_tag": tag}), encoding="utf-8"
        )

    def installed(self, destination, tag):
        destination.mkdir(parents=True)
        samples_package_file(destination).write_text(
            json.dumps({"release_tag": tag, "manifest": {}}), encoding="utf-8"
        )


class TheCacheIsHeldByOneProcess(_Home):
    def test_a_second_run_waits_and_does_not_extract_over_the_first(self):
        """The waiter finds the pack in place and leaves the tree alone."""
        self.cached_pack("v1.3.3")
        destination = self.home / "extracted"
        holder = FileLock(self.cache / ".samples.lock")
        holder.acquire(retries=1)

        def finish_first_run():
            time.sleep(1.5)
            self.installed(destination, "v1.3.3")
            holder.release()

        first = threading.Thread(target=finish_first_run)
        first.start()
        with patch("tarfile.open") as tar:
            started = time.monotonic()
            ok = self.assets.download_samples("2.27.0", destination, "v1.3.3")
            waited = time.monotonic() - started
        first.join()
        self.assertTrue(ok)
        self.assertGreaterEqual(waited, 1.0, "the second run did not wait")
        tar.assert_not_called()

    def test_a_lock_never_released_times_out(self):
        holder = FileLock(self.cache / ".samples.lock")
        holder.acquire(retries=1)
        self.addCleanup(holder.release)
        self.assertIsNone(_samples_cache_lock(self.cache, wait_seconds=1))

    def test_a_timeout_is_a_failure_and_extracts_nothing(self):
        self.cached_pack("v1.3.3")
        with (
            patch("ldm_core.handlers.assets._samples_cache_lock", return_value=None),
            patch("tarfile.open") as tar,
        ):
            ok = self.assets.download_samples(
                "2.27.0", self.home / "extracted", "v1.3.3"
            )
        self.assertFalse(ok)
        tar.assert_not_called()

    def test_the_lock_is_released_afterwards(self):
        self.cached_pack("v1.3.3")
        destination = self.home / "extracted"
        self.installed(destination, "v1.3.3")
        self.assertTrue(self.assets.download_samples("2.27.0", destination, "v1.3.3"))
        lock = _samples_cache_lock(self.cache, wait_seconds=1)
        self.assertIsNotNone(lock, "the lock was left held")
        assert lock is not None
        lock.release()

    def test_an_older_installed_release_is_still_replaced(self):
        """The skip is for the same release only; a refresh still extracts."""
        self.cached_pack("v1.3.4")
        destination = self.home / "extracted"
        self.installed(destination, "v1.3.3")
        with patch("tarfile.open") as tar:
            self.assets.download_samples("2.27.0", destination, "v1.3.4")
        tar.assert_called()


if __name__ == "__main__":
    unittest.main()

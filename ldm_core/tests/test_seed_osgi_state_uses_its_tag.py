"""A seed's OSGi state is checked against the seed's own tag (LDM-#2764).

A new project restores its seed before the project's meta is written, and the
seed archive carries no meta. The OSGi-state check therefore resolved the image
with no tag -- `liferay/dxp:latest` -- and compared the seed against whatever
`latest` image was local. On a machine whose `latest` was any other build, every
seed lost its OSGi state, and the restore still printed "including OSGi state".

This drives the real `_fetch_seed` on a cached seed, the real archive
extraction and the real hydration. Only Docker is faked: the image lookup
answers per image name, and the volume copy is recorded rather than run.
"""

import io
import tarfile
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from typing import Any, cast
from unittest.mock import MagicMock, patch

from ldm_core.config import TargetNode
from ldm_core.constants import SEED_VERSION
from ldm_core.handlers.assets import AssetService
from ldm_core.handlers.base import BaseHandler
from ldm_core.handlers.composer import ComposerService
from ldm_core.handlers.snapshot import SnapshotService
from ldm_core.snapshot import osgi_state

TAG = "2026.q4.3"
SEED_DIGEST = "sha256:" + "5" * 64
OTHER_DIGEST = "sha256:" + "0" * 64

# What `docker image inspect` reports, per image, on the reporting machine:
# the tag's image is the seed's build; the local `latest` is an older one.
IMAGES = {
    f"liferay/dxp:{TAG}": ["sha256:" + "3" * 64, SEED_DIGEST],
    "liferay/dxp:latest": [OTHER_DIGEST],
}


class _Manager(BaseHandler):
    def __init__(self):
        self.args = Namespace(
            force=False,
            no_osgi_seed=False,
            database_mode=None,
            search_mode=None,
        )
        self.target = None
        self.verbose = False
        self.non_interactive = True
        self.snapshot = SnapshotService(self)
        self.composer = MagicMock()
        self.composer.is_using_named_volumes.return_value = True
        # The real resolution, which is what decides which image is checked.
        self.composer._resolve_liferay_image = lambda meta: (
            ComposerService._resolve_liferay_image(cast(Any, None), meta)
        )
        self.runtime = MagicMock()
        self.defaults = MagicMock()

    def verify_runtime_environment(self, paths):
        pass

    def run_command(self, *args, **kwargs):
        return ""


def _seed_archive(path):
    with tarfile.open(path, "w:gz") as tar:
        for name, body in (
            ("osgi/state/.ldm_image", SEED_DIGEST + "\n"),
            ("osgi/state/org.eclipse.osgi/bundle.data", "bundles"),
            ("data/hypersonic/lportal.script", "db"),
        ):
            data = body.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))


class ASeedIsCheckedAgainstItsOwnTag(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.root = self.home / "projects" / "ldm575"
        self.root.mkdir(parents=True)
        seeds = self.home / ".ldm" / "seeds"
        seeds.mkdir(parents=True)
        _seed_archive(seeds / f"seeded-{TAG}-postgresql-shared-v{SEED_VERSION}.tar.gz")

        self.manager = _Manager()
        self.assets = AssetService(self.manager)
        self.paths = self.manager.setup_paths(self.root)
        self.asked: list[str] = []

        def ids(image, docker_prefix, pull=True):
            self.asked.append(image)
            return list(IMAGES.get(image, []))

        local = TargetNode(name="local", host="localhost", is_default=True)
        for target, kwargs in (
            ("ldm_core.handlers.assets.get_actual_home", {"return_value": self.home}),
            ("ldm_core.snapshot.volumes.time.sleep", {}),
            ("ldm_core.docker_service.get_active_target", {"return_value": local}),
        ):
            patcher = patch(target, **kwargs)
            patcher.start()
            self.addCleanup(patcher.stop)
        ids_patch = patch.object(osgi_state, "local_image_ids", side_effect=ids)
        ids_patch.start()
        self.addCleanup(ids_patch.stop)
        clear_patch = patch.object(osgi_state, "clear_volume")
        clear_patch.start()
        self.addCleanup(clear_patch.stop)
        sync = patch.object(self.manager.snapshot.volumes, "_sync_volume")
        self.synced = sync.start()
        self.addCleanup(sync.stop)

    def _restore(self):
        with patch("ldm_core.handlers.assets.UI") as ui:
            ok = self.assets._fetch_seed(TAG, "postgresql", "shared", self.paths)
        self.assertTrue(ok)
        return " ".join(str(c) for c in ui.success.call_args_list)

    def test_the_state_is_checked_against_the_seeds_tag_not_latest(self):
        self._restore()
        self.assertIn(f"liferay/dxp:{TAG}", self.asked)
        self.assertNotIn("liferay/dxp:latest", self.asked)

    def test_the_matching_state_is_restored(self):
        said = self._restore()
        restored = [c.args[0] for c in self.synced.call_args_list]
        self.assertIn(Path(self.paths["state"]), [Path(p) for p in restored])
        self.assertIn("including OSGi state", said)

    def test_a_discarded_state_is_not_reported_as_restored(self):
        self.addCleanup(
            IMAGES.__setitem__, f"liferay/dxp:{TAG}", IMAGES[f"liferay/dxp:{TAG}"]
        )
        IMAGES[f"liferay/dxp:{TAG}"] = [OTHER_DIGEST]
        said = self._restore()
        self.assertNotIn("including OSGi state", said)
        self.assertIn("rebuilds the OSGi state", said)

    def test_a_projects_own_meta_still_wins(self):
        """An existing project's recorded tag is the one checked."""
        self.manager.write_meta(self.root, {"tag": "2026.q3.11"})
        self._restore()
        self.assertIn("liferay/dxp:2026.q3.11", self.asked)
        self.assertNotIn(f"liferay/dxp:{TAG}", self.asked)


if __name__ == "__main__":
    unittest.main()

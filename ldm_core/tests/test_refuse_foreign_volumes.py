"""A new project refuses to boot on another project's volumes (LDM-#2629).

v2.27.2-pre.1 checks: `ldm init e2e-boot` (uuid e8b9...) reused
`e2e-boot-db-db-data`, created the day before by a different project of the
same name (uuid 4a9e...) that `ldm down` had left behind. The "first boot" ran
on that old database and both site initializers failed. Nothing said so.

Ownership is the `com.liferay.ldm.project.uuid` label (LDM-#1395). Only a
volume carrying ANOTHER project's uuid is refused; nothing is deleted.
"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import yaml

from ldm_core.pipelines.run import FIRST_BOOT_PENDING, _refuse_foreign_volumes
from ldm_core.utils import LDM_VOLUME_LABEL_UUID

OURS = "e8b9aaaa-0000-0000-0000-000000000000"
THEIRS = "4a9ebbbb-0000-0000-0000-000000000000"


class _Die(SystemExit):
    def __init__(self, message, **kwargs):
        super().__init__(1)
        self.message = message
        self.kwargs = kwargs


def _die(message, **kwargs):
    raise _Die(message, **kwargs)


class _Project(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        compose = {
            "services": {},
            "volumes": {
                "e2e-boot-db-db-data": {"name": "e2e-boot-db-db-data"},
                "e2e-boot-state": {"name": "e2e-boot-state"},
                "liferay-search-global": {"external": True},
            },
        }
        (self.root / "docker-compose.yml").write_text(yaml.safe_dump(compose))
        self.existing: dict = {}
        self.inspected: list = []
        self.manager = MagicMock()
        self.manager.run_command.side_effect = self.inspect
        self.meta = {"uuid": OURS, FIRST_BOOT_PENDING: "true"}

    def inspect(self, argv, **kwargs):
        name = argv[-1]
        self.inspected.append(name)
        if name not in self.existing:
            return None  # docker volume inspect fails: absent
        labels = self.existing[name]
        return f"{json.dumps(labels)}|2026-12-03T10:00:00Z"

    def run_check(self):
        with patch("ldm_core.pipelines.run.UI.die", side_effect=_die):
            _refuse_foreign_volumes(
                self.manager, {"root": self.root}, self.meta, ["docker"]
            )


class AnotherProjectsVolume(_Project):
    def test_is_refused_naming_it_and_how_to_remove_it(self):
        self.existing["e2e-boot-db-db-data"] = {LDM_VOLUME_LABEL_UUID: THEIRS}
        with self.assertRaises(_Die) as raised:
            self.run_check()
        self.assertIn("e2e-boot-db-db-data", raised.exception.kwargs["details"])
        self.assertIn(THEIRS, raised.exception.kwargs["details"])
        self.assertIn(
            "docker volume rm e2e-boot-db-db-data", raised.exception.kwargs["tip"]
        )
        self.manager.run_command.assert_called()
        self.assertFalse(
            any("rm" in c.args[0] for c in self.manager.run_command.call_args_list),
            "LDM must never delete the volume itself",
        )


class WhatIsAllowed(_Project):
    def test_its_own_volume(self):
        self.existing["e2e-boot-db-db-data"] = {LDM_VOLUME_LABEL_UUID: OURS}
        self.run_check()

    def test_absent_volumes(self):
        self.run_check()

    def test_a_volume_without_a_uuid_label(self):
        """It may be one this run's restore just created."""
        self.existing["e2e-boot-db-db-data"] = {"com.liferay.ldm.managed": "true"}
        self.run_check()

    def test_an_external_volume_is_never_inspected(self):
        self.run_check()
        self.assertNotIn("liferay-search-global", self.inspected)

    def test_an_existing_project_is_not_checked(self):
        """No first-boot marker: its volumes are its own by now."""
        self.existing["e2e-boot-db-db-data"] = {LDM_VOLUME_LABEL_UUID: THEIRS}
        self.meta.pop(FIRST_BOOT_PENDING)
        self.run_check()
        self.assertEqual([], self.inspected)


if __name__ == "__main__":
    unittest.main()

"""The generated `liferay` service carries a stop grace period (LDM-#2697).

`ldm stop` runs `docker compose stop` with no `-t`, so without a
`stop_grace_period` Docker SIGKILLs Liferay after its default 10 s. A clean
shutdown -- Equinox writing its OSGi state -- can take longer, and the kill can
tear the state in the project's `-state` volume (the mechanism of LDM-#2667).

Setting it on the service covers every compose stop/down/restart path at once.
These drive the real `write_docker_compose` and read the YAML it would write.
"""

import os
from unittest.mock import patch

import yaml

from ldm_core.tests.test_liferay_env_reaches_compose import _ComposeFixture


class TheLiferayServiceIsGivenTimeToShutDown(_ComposeFixture):
    def _rendered_compose(self):
        from ldm_core.config import TargetNode

        meta = {
            "container_name": "proj",
            "tag": "2026.q1.0-lts",
            "host_name": "localhost",
            "db_type": "postgresql",
        }
        with (
            patch.dict(os.environ, {"GITHUB_ACTIONS": "false"}),
            patch(
                "ldm_core.config.get_active_target",
                return_value=TargetNode(
                    name="local", host="localhost", is_default=True
                ),
            ),
            patch("ldm_core.utils.safe_write_text") as write,
        ):
            self.composer.write_docker_compose(self.paths, meta)
        return yaml.safe_load(write.call_args.args[1])

    def test_liferay_has_a_180s_stop_grace_period(self):
        liferay = self._rendered_compose()["services"]["liferay"]
        self.assertEqual(liferay.get("stop_grace_period"), "180s")

    def test_it_matches_the_snapshot_stop_grace(self):
        """One value for every stop: the snapshot's own `-t` (LDM-#2667)."""
        from ldm_core.handlers.snapshot import SnapshotService

        liferay = self._rendered_compose()["services"]["liferay"]
        self.assertEqual(
            liferay.get("stop_grace_period"),
            f"{SnapshotService._LIFERAY_STOP_GRACE}s",
        )

"""An extension that started before Liferay published its routes is restarted.

LDM-#2743, measured after `ldm restart --apply` on a Spring Boot extension:
Liferay reported healthy, the extension started (it is gated on
`service_healthy`), and only 14 s later did Liferay create its OAuth2
applications and write its routes. The extension logged "Unable to get client
ID: 404" and kept running without credentials, because Liferay's library
reads them once.

`ldm wait` -- which `ldm start` and `ldm restart` tell the user to run -- and
`ldm run` now restart such an extension. The rule needs no record of the past:
Liferay rewrites every extension's routes on each boot, so an extension whose
container started before its tree's last write read stale or no credentials.
Docker is never reached: `docker inspect` and `compose restart` are answered
at `run_command`.
"""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import yaml

from ldm_core.handlers.composer import ComposerService
from ldm_core.runtime import extension_restart
from ldm_core.runtime.extension_oom import extension_labels

PROJECT = "proj"
FOLDER, LCP_ID = "se-estimator-calc", "se-estimator-calc"
SVC = ComposerService.extension_service_id(PROJECT, LCP_ID)
BOOT = 1_000_000.0  # Liferay's start, as a POSIX time


def _iso(ts: float) -> str:
    """Docker's StartedAt form, nanoseconds included."""
    return (
        datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")
        + "123Z"
    )


class _Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name) / PROJECT
        self.paths = {
            "root": root,
            "compose": root / "docker-compose.yml",
            "routes": root / "routes",
        }
        source = root / "client-extensions" / FOLDER
        source.mkdir(parents=True)
        composer = ComposerService.__new__(ComposerService)
        self.paths["compose"].write_text(
            yaml.safe_dump(
                {
                    "services": {
                        "liferay": {"container_name": PROJECT},
                        SVC: {
                            "container_name": SVC,
                            "labels": list(extension_labels(LCP_ID, source)),
                            "environment": [
                                # What a Workspace LCP.json declares, first.
                                "LIFERAY_ROUTES_CLIENT_EXTENSION=/etc/liferay/lxc/ext-init-metadata",  # pragma: allowlist secret
                                *composer._extension_routes_env(
                                    {"project_name": FOLDER}, LCP_ID
                                ),
                            ],
                        },
                    }
                }
            )
        )
        self.started = {PROJECT: BOOT}
        self.states = {SVC: "running", PROJECT: "running"}
        self.commands: list[list[str]] = []
        for p in (
            patch.object(extension_restart, "POLL_SECONDS", 0.01),
            patch.object(extension_restart, "ROUTES_SETTLE_SECONDS", 0.0),
        ):
            p.start()
            self.addCleanup(p.stop)

    def _write_routes(self, at: float):
        d = self.paths["routes"] / "default" / FOLDER
        d.mkdir(parents=True, exist_ok=True)
        f = d / "oauth2.headless.server.client.id"
        f.write_text("id")
        os.utime(f, (at, at))

    def _manager(self):
        mgr = MagicMock()

        def run(cmd, **_k):
            cmd = [str(c) for c in cmd]
            self.commands.append(cmd)
            if "inspect" in cmd:
                ts = self.started.get(cmd[-1])
                return _iso(ts) if ts is not None else ""
            return ""

        mgr.run_command.side_effect = run
        mgr.get_container_state.side_effect = lambda name, **_k: self.states.get(
            name, "running"
        )
        return mgr

    def _refresh(self, timeout=0.2):
        return extension_restart.refresh_extensions_after_boot(
            self._manager(),
            self.paths,
            ["docker", "compose"],
            ["docker"],
            {"container_name": PROJECT},
            timeout=timeout,
        )

    def restarts(self):
        return [c[-1] for c in self.commands if "restart" in c]


class AnExtensionThatStartedTooEarly(_Base):
    def test_is_restarted(self):
        """The measured case: healthy, extension up, routes 12 s later."""
        self.started[SVC] = BOOT + 48
        self._write_routes(BOOT + 60)
        self.assertEqual(self._refresh(), [SVC])
        self.assertEqual(self.restarts(), [SVC])

    def test_is_restarted_when_its_routes_arrive_during_the_wait(self):
        self.started[SVC] = BOOT + 48
        self._write_routes(BOOT - 500)  # last boot's tree

        real_sleep = extension_restart.time.sleep
        calls = {"n": 0}

        def sleep(seconds):
            calls["n"] += 1
            if calls["n"] == 3:
                self._write_routes(BOOT + 60)
            real_sleep(seconds)

        with patch.object(extension_restart.time, "sleep", sleep):
            self.assertEqual(self._refresh(timeout=5.0), [SVC])

    def test_that_crashed_without_credentials_is_restarted(self):
        self.started[SVC] = BOOT + 48
        self.states[SVC] = "exited"
        self._write_routes(BOOT + 60)
        self.assertEqual(self._refresh(), [SVC])


class AnExtensionThatIsCurrent(_Base):
    def test_that_started_after_its_routes_is_left_alone(self):
        self._write_routes(BOOT + 60)
        self.started[SVC] = BOOT + 61
        self.assertEqual(self._refresh(), [])
        self.assertEqual(self.restarts(), [])

    def test_whose_routes_were_not_published_this_boot_is_left_alone(self):
        self.started[SVC] = BOOT + 48
        self._write_routes(BOOT - 500)
        self.assertEqual(self._refresh(), [])

    def test_that_was_stopped_on_purpose_is_not_started(self):
        self.started[SVC] = BOOT + 48
        self.states[SVC] = "created"
        self._write_routes(BOOT + 60)
        self.assertEqual(self._refresh(), [])


class LdmWaitRunsTheCheck(unittest.TestCase):
    def _wait(self, ready):
        from ldm_core.runtime.readiness import ReadinessService

        service = ReadinessService.__new__(ReadinessService)
        with (
            patch.object(ReadinessService, "_wait_until_ready", return_value=ready),
            patch.object(ReadinessService, "_refresh_extensions_after_boot") as refresh,
        ):
            result = service.cmd_wait("proj", timeout=5)
        return result, refresh

    def test_once_the_portal_is_ready(self):
        result, refresh = self._wait(True)
        self.assertTrue(result)
        refresh.assert_called_once_with("proj")

    def test_not_when_it_never_became_ready(self):
        result, refresh = self._wait(False)
        self.assertFalse(result)
        refresh.assert_not_called()


if __name__ == "__main__":
    unittest.main()

"""Share start and stop say what happened, and do not hang (v2.27.7 Share batch).

- LDM-#2600: the sidecar's `docker compose up` could sit for over ten minutes
  with no container created; and `share stop` reported removing a container
  that never existed.
- LDM-#2554: on Windows the native `-background` tunnel stayed attached to the
  terminal's console and died when it closed.
- LDM-#2553: an unreserved subdomain was refused by the gateway only after the
  client had started and failed.

`subprocess.run` is recorded, never run, through the same `_Start` harness as
test_share_custom_domain.py. The `check-subdomain` exit codes are lfr-tunnel's
own (cmd/lfr-tunnel/check_subdomain.go): 0 usable, 1 taken, 2 unknown, 3 free
but must be reserved first.
"""

import contextlib
import io
import os
import subprocess
from unittest.mock import MagicMock, patch

from ldm_core.handlers.share import native_client_spawn_options
from ldm_core.tests.test_share_custom_domain import _completed, _Start


def _calls(mock_run, needle):
    return [c for c in mock_run.call_args_list if c.args and needle in c.args[0]]


@patch.dict(os.environ, {}, clear=True)
@patch("subprocess.run")
class TheSubdomainIsCheckedBeforeTheClientStarts(_Start):
    """LDM-#2553."""

    def answer(self, check_exit):
        def run(cmd, *_a, **_k):
            if "check-subdomain" in cmd:
                return _completed(
                    returncode=check_exit,
                    stdout="demo.lfr-demo.se  available, but reserve it in the "
                    "portal first: https://lfr-demo.se/portal",
                )
            return _completed()

        return run

    def start_with(self, mock_run, version, check_exit):
        self.service._get_installed_version.return_value = version
        mock_run.side_effect = self.answer(check_exit)
        with patch("ldm_core.handlers.share.UI") as ui:
            ui.die.side_effect = lambda *_a, exit_code=1, **_k: (_ for _ in ()).throw(
                SystemExit(exit_code)
            )
            self.service.cmd_start(subdomain="demo", domain="lfr-demo.se")
        return ui

    def test_a_name_that_must_be_reserved_is_refused_before_the_start(self, mock_run):
        with self.assertRaises(SystemExit) as ctx:
            self.start_with(mock_run, "1.52.19", 3)
        self.assertEqual(ctx.exception.code, 3)
        self.assertEqual(len(_calls(mock_run, "check-subdomain")), 1)
        self.assertFalse(_calls(mock_run, "-background"))

    def test_taken_and_unknown_answers_leave_the_start_to_report(self, mock_run):
        # 1 can be this project's own running tunnel; 2 is no answer at all.
        for code in (0, 1, 2):
            with self.subTest(exit=code):
                mock_run.reset_mock()
                self.start_with(mock_run, "1.52.19", code)
                self.assertEqual(len(_calls(mock_run, "-background")), 1)

    def test_a_client_older_than_v1_52_13_is_not_asked(self, mock_run):
        # Before #2615 the client exited 0 for "reserve it first".
        self.start_with(mock_run, "1.52.12", 3)
        self.assertFalse(_calls(mock_run, "check-subdomain"))
        self.assertEqual(len(_calls(mock_run, "-background")), 1)


@patch.dict(os.environ, {}, clear=True)
@patch("subprocess.run")
class TheNativeClientIsDetachedOnWindows(_Start):
    """LDM-#2554."""

    def test_the_options_are_windows_only(self, _mock_run):
        flags = native_client_spawn_options("nt")["creationflags"]
        self.assertTrue(flags & 0x00000008)  # DETACHED_PROCESS
        self.assertTrue(flags & 0x00000200)  # CREATE_NEW_PROCESS_GROUP
        self.assertEqual(native_client_spawn_options("posix"), {})

    def test_the_start_passes_them_to_the_client(self, mock_run):
        with patch(
            "ldm_core.handlers.share.native_client_spawn_options",
            return_value={"creationflags": 520},
        ):
            self.start(mock_run, subdomain="demo", domain="lfr-demo.se")
        (spawn,) = _calls(mock_run, "-background")
        self.assertEqual(spawn.kwargs.get("creationflags"), 520)
        # Output capture still works: the log path is read from it.
        self.assertTrue(spawn.kwargs.get("capture_output"))


@patch.dict(os.environ, {}, clear=True)
@patch("subprocess.run")
class TheSidecarStartIsBounded(_Start):
    """LDM-#2600: no inherited stdin, a time limit, and a message naming the wait."""

    def setUp(self):
        super().setUp()
        self.mock_manager.runtime = MagicMock()
        compose = patch(
            "ldm_core.utils.get_compose_cmd", return_value=["docker-compose"]
        )
        compose.start()
        self.addCleanup(compose.stop)

    def test_a_hung_compose_up_is_stopped_and_explained(self, mock_run):
        def run(cmd, *_a, **_k):
            if cmd[-3:] == ["up", "-d", "lfr-tunnel"]:
                raise subprocess.TimeoutExpired(cmd, _k.get("timeout") or 0)
            return _completed(stdout="lfr-tunnel version v1.52.19")

        mock_run.side_effect = run
        with self.assertRaises(SystemExit) as ctx:
            with patch("ldm_core.handlers.share.UI") as ui:
                ui.die.side_effect = lambda *_a, exit_code=1, **_k: (
                    _ for _ in ()
                ).throw(SystemExit(exit_code))
                self.service.cmd_start(
                    subdomain="demo", domain="lfr-demo.se", provider="lfr-tunnel-docker"
                )
        self.assertEqual(ctx.exception.code, 3)
        (up,) = [
            c
            for c in mock_run.call_args_list
            if c.args[0][-3:] == ["up", "-d", "lfr-tunnel"]
        ]
        self.assertIs(up.kwargs.get("stdin"), subprocess.DEVNULL)
        self.assertTrue(up.kwargs.get("timeout"))
        (message,) = [c.args[0] for c in ui.die.call_args_list]
        self.assertIn("did not finish within", message)


class ShareStopSaysWhetherThereWasATunnel(_Start):
    """LDM-#2600: real stdout, UI unpatched."""

    def stop(self, inspect_result):
        self.meta = {"share_provider": "lfr-tunnel-docker", "container_name": "proj"}

        def run(cmd, *_a, **_k):
            if "inspect" in cmd:
                return inspect_result
            return _completed()

        out = io.StringIO()
        with (
            patch("subprocess.run", side_effect=run),
            patch("ldm_core.utils.get_compose_cmd", return_value=["docker-compose"]),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(out),
        ):
            self.service.cmd_stop(project_id="proj")
        return out.getvalue()

    def test_no_container_is_not_reported_as_removed(self):
        said = self.stop(
            _completed(returncode=1, stderr="Error: No such container: proj-lfr-tunnel")
        )
        self.assertIn("No tunnel container was running", said)
        self.assertNotIn("stopped and removed", said)

    def test_a_real_container_still_is(self):
        said = self.stop(_completed(stdout="abc123"))
        self.assertIn("Tunnel container stopped and removed.", said)

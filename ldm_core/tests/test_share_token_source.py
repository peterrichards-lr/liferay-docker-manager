"""Where `ldm share` gets its tunnel token, and what a 401 says about it.

LDM-#2705: the OS keyring used to outrank `~/.lfr-tunnel/token`, the only
thing `lfr-tunnel login` updates, so a replaced token was never used.

LDM-#2706: a 401 said "verify your LFT_CLIENT_TOKEN" whatever the real source
was -- including when that variable was never in the user's environment.

Every token here is an obviously fake value. The OS keyring is an in-memory
fake patched over `ldm_core.utils.keyring`, so these tests drive the real
`get_keyring_token`/`set_keyring_token` without reaching the real vault, and
`~/.lfr-tunnel` and `~/.ldmrc` live under a temporary `LDM_HOME`.
"""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from ldm_core.handlers.share import ShareService
from ldm_core.utils import load_global_config_safe, save_global_config_safe

SERVICE = "liferay-docker-manager"
USER = "lfr_tunnel_token"

OLD = "fake-old-token-0000"
NEW = "fake-new-token-1111"


class FakeKeyring:
    """In-memory stand-in for the `keyring` module."""

    def __init__(self):
        self.store = {}

    def get_password(self, service, user):
        return self.store.get((service, user))

    def set_password(self, service, user, password):
        self.store[(service, user)] = password

    def delete_password(self, service, user):
        if (service, user) not in self.store:
            raise KeyError("not found")
        del self.store[(service, user)]


class HomeConfig:
    """Reads ~/.ldmrc from the temporary LDM_HOME, as the real handler does."""

    def __init__(self, home):
        self.home = home

    def get_global_config(self):
        return load_global_config_safe(self.home / ".ldmrc")


class TokenSourceBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        self.keyring = FakeKeyring()

        env = {
            k: v
            for k, v in os.environ.items()
            if k not in ("LFT_CLIENT_TOKEN", "LDM_NO_KEYRING", "GITHUB_ACTIONS")
        }
        env["LDM_HOME"] = str(self.home)
        for p in (
            patch.dict(os.environ, env, clear=True),
            patch("ldm_core.utils.keyring", self.keyring),
        ):
            p.start()
            self.addCleanup(p.stop)

        manager = MagicMock()
        manager.non_interactive = True
        manager.config = HomeConfig(self.home)
        self.manager = manager
        self.service = ShareService(manager)

    def tearDown(self):
        self._tmp.cleanup()

    # -- the three stored copies -------------------------------------------
    def put_file(self, token):
        path = self.home / ".lfr-tunnel" / "token"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(token + "\n")

    def put_keyring(self, token):
        self.keyring.store[(SERVICE, USER)] = token

    def put_ldmrc(self, token):
        save_global_config_safe(self.home / ".ldmrc", {USER: token, "other": "x"})

    # -- a 401, through the real diagnosis path ------------------------------
    def docker_401_reason(self):
        """Drive `_poll_tunnel_health`'s sidecar log branch to a 401."""

        def fake_run(argv, **_kwargs):
            if "logs" in argv:
                return MagicMock(
                    returncode=0,
                    stdout="[Error] Failed to register: gateway error (401): unauthorized",
                    stderr="",
                )
            if "inspect" in argv:
                return MagicMock(returncode=0, stdout="false", stderr="")
            return MagicMock(returncode=1, stdout="", stderr="Connection refused")

        with (
            patch("ldm_core.handlers.share.subprocess.run", side_effect=fake_run),
            patch("time.sleep"),
        ):
            ok, reason = self.service._poll_tunnel_health(
                "sub", container_name="proj-lfr-tunnel", timeout=0.01
            )
        self.assertFalse(ok)
        return reason

    def native_401_reason(self):
        """Drive `_poll_tunnel_health`'s native client-log branch to a 401."""
        status = MagicMock(returncode=1, stdout="", stderr="")
        self.service._ensure_binary = MagicMock(return_value=Path("/nonexistent"))  # type: ignore[method-assign]
        self.service.resolve_client_log_path = MagicMock(  # type: ignore[method-assign]
            return_value=Path("/nonexistent.log")
        )
        self.service._read_client_log = MagicMock(  # type: ignore[method-assign]
            return_value=(
                Path("/nonexistent.log"),
                "gateway error (401): unauthorized",
            )
        )
        with (
            patch("ldm_core.handlers.share.subprocess.run", return_value=status),
            patch("requests.get", side_effect=OSError("no inspector")),
            patch("time.sleep"),
        ):
            ok, reason = self.service._poll_tunnel_health("sub", timeout=0.01)
        self.assertFalse(ok)
        return reason

    def assert_no_token_value(self, text):
        for value in (OLD, NEW):
            self.assertNotIn(value, text)


class TestReplacedTokenFileWins(TokenSourceBase):
    """LDM-#2705."""

    def test_token_file_outranks_a_stale_keyring_copy(self):
        self.put_keyring(OLD)
        self.put_file(NEW)
        self.put_ldmrc(OLD)

        self.assertEqual(self.service._get_auth_token(), NEW)

    def test_keyring_is_refreshed_from_the_token_file(self):
        self.put_keyring(OLD)
        self.put_file(NEW)

        self.service._get_auth_token()

        self.assertEqual(self.keyring.store[(SERVICE, USER)], NEW)

    def test_no_keyring_entry_is_created_when_there_was_none(self):
        self.put_file(NEW)

        self.assertEqual(self.service._get_auth_token(), NEW)
        self.assertNotIn((SERVICE, USER), self.keyring.store)

    def test_keyring_still_used_when_there_is_no_token_file(self):
        self.put_keyring(OLD)
        self.put_ldmrc(NEW)

        self.assertEqual(self.service._get_auth_token(), OLD)

    def test_ldmrc_is_the_last_stored_source(self):
        self.put_ldmrc(NEW)

        self.assertEqual(self.service._get_auth_token(), NEW)

    def test_explicit_environment_variable_still_wins(self):
        self.put_file(OLD)
        self.put_keyring(OLD)
        os.environ["LFT_CLIENT_TOKEN"] = NEW

        self.assertEqual(self.service._get_auth_token(), NEW)


class TestUnauthorizedNamesTheSource(TokenSourceBase):
    """LDM-#2706: one test per source, through both 401 diagnosis sites."""

    def _reasons(self):
        self.service._get_auth_token()
        return [self.docker_401_reason(), self.native_401_reason()]

    def test_token_file(self):
        self.put_file(NEW)
        for reason in self._reasons():
            self.assertIn("Authentication Failed", reason)
            self.assertIn(str(self.home / ".lfr-tunnel" / "token"), reason)
            self.assertIn("lfr-tunnel login", reason)
            self.assertNotIn("LFT_CLIENT_TOKEN", reason)
            self.assert_no_token_value(reason)

    def test_keyring(self):
        self.put_keyring(OLD)
        for reason in self._reasons():
            self.assertIn("OS keyring", reason)
            self.assertIn(f"{SERVICE} / {USER}", reason)
            self.assertIn("ldm share token --reset", reason)
            self.assertNotIn("LFT_CLIENT_TOKEN", reason)
            self.assert_no_token_value(reason)

    def test_ldmrc(self):
        self.put_ldmrc(OLD)
        for reason in self._reasons():
            self.assertIn(str(self.home / ".ldmrc"), reason)
            self.assertIn(USER, reason)
            self.assertNotIn("LFT_CLIENT_TOKEN", reason)
            self.assert_no_token_value(reason)

    def test_environment(self):
        os.environ["LFT_CLIENT_TOKEN"] = NEW
        for reason in self._reasons():
            self.assertIn("LFT_CLIENT_TOKEN", reason)
            self.assertIn("environment", reason)
            self.assert_no_token_value(reason)

    def test_prompt(self):
        self.manager.non_interactive = False
        with (
            patch("ldm_core.ui.UI.ask", return_value=NEW),
            patch("ldm_core.handlers.share.UI.ask", return_value=NEW),
        ):
            reasons = self._reasons()
        for reason in reasons:
            self.assertIn("lfr-tunnel login", reason)
            self.assertNotIn("LFT_CLIENT_TOKEN", reason)
            self.assert_no_token_value(reason)

    def test_client_reported_auth_failure_names_the_source_too(self):
        self.put_keyring(OLD)
        self.service._get_auth_token()
        reason = self.service._diagnose_tunnel_info(
            {"auth": {"valid": False, "error_message": "Invalid token"}}, "sub"
        )
        self.assertIn("Invalid token", reason)
        self.assertIn("OS keyring", reason)
        self.assertNotIn("LFT_CLIENT_TOKEN", reason)

    def test_ldm_own_sidecar_export_is_not_reported_as_the_environment(self):
        """The sidecar path puts the token into LDM's environment itself
        (`export_sidecar_token`). A later resolution in the same process must
        not then blame a variable the user never set."""
        self.put_keyring(OLD)
        token = self.service._get_auth_token()
        self.service.export_sidecar_token(token)
        self.service._get_auth_token()

        reason = self.docker_401_reason()
        self.assertIn("OS keyring", reason)
        self.assertNotIn("LFT_CLIENT_TOKEN", reason)

    def test_unresolved_source_never_names_the_variable(self):
        reason = self.docker_401_reason()
        self.assertIn("Authentication Failed", reason)
        self.assertNotIn("LFT_CLIENT_TOKEN", reason)


class TestTokenReset(TokenSourceBase):
    """LDM-#2705: one step to clear LDM's own copies."""

    def test_reset_clears_keyring_and_ldmrc_but_not_the_token_file(self):
        self.put_keyring(OLD)
        self.put_ldmrc(OLD)
        self.put_file(NEW)

        with patch("ldm_core.handlers.share.UI") as ui:
            self.service.cmd_token(reset=True)

        self.assertNotIn((SERVICE, USER), self.keyring.store)
        config = load_global_config_safe(self.home / ".ldmrc")
        self.assertNotIn(USER, config)
        self.assertEqual(config.get("other"), "x")
        self.assertEqual((self.home / ".lfr-tunnel" / "token").read_text().strip(), NEW)
        printed = " ".join(str(c) for c in ui.mock_calls)
        self.assert_no_token_value(printed)

    def test_reset_with_nothing_stored_succeeds(self):
        with patch("ldm_core.handlers.share.UI"):
            self.service.cmd_token(reset=True)
        self.assertEqual(self.keyring.store, {})

    def test_status_names_the_source_without_the_value(self):
        self.put_keyring(OLD)
        with patch("ldm_core.handlers.share.UI") as ui:
            self.service.cmd_token(reset=False)
        printed = " ".join(str(c) for c in ui.mock_calls)
        self.assertIn("OS keyring", printed)
        self.assert_no_token_value(printed)
        # A status check must not refresh, prompt or write anything.
        self.assertEqual(self.keyring.store, {(SERVICE, USER): OLD})

    def test_cli_dispatches_share_token_reset(self):
        from ldm_core.cli import get_parser

        parser, _ = get_parser()
        args = parser.parse_args(["share", "token", "--reset"])
        self.assertEqual(args.command, "share")
        self.assertEqual(args.subcommand, "token")
        self.assertTrue(args.reset)


if __name__ == "__main__":
    unittest.main()

"""`ldm info --json --meta`: the project's meta, filtered (LDM-#2780).

The canary meta holds one of each kind of thing the filter must keep out, each
with a value that cannot appear by accident. The assertions read real stdout
from the real `run_info`, because what ships is the call site, not the helper.
"""

import json
import unittest

from ldm_core.cli import _build_command_map, get_parser, preprocess_args
from ldm_core.diagnostics.info import filter_meta_for_json
from ldm_core.tests import test_json_output as _json_output

# Every value here must never reach stdout.
SECRETS = {
    "credentials": [
        {
            "type": "admin",
            "password": "canary-cred-0001",  # pragma: allowlist secret
        }
    ],
    "custom_env": json.dumps({"API_TOKEN": "canary-env-0002"}),
    "db_password": "canary-pass-0003",  # pragma: allowlist secret
    "Client_Secret": "canary-secret-0004",  # pragma: allowlist secret
    "lfr_tunnel_token": "canary-token-0005",  # pragma: allowlist secret
    "activation_key": "canary-key-0006",  # pragma: allowlist secret
    "port_api-key-svc": "canary-not-a-port-0007",
}
# Kept, as stored.
HARMLESS = {
    "created_by": "example-user",
    "created_on": "example-host",
    "last_started_by": "example-user",
    "ssl": "false",
    "port": "8080",
    "port_keycloak": "58082",
    "scale_api-key-svc": "2",
}


def _parse(*argv):
    return get_parser()[0].parse_args(preprocess_args(["ldm", *argv])[1:])


class TheFilter(unittest.TestCase):
    def test_every_excluded_kind_is_omitted_key_and_all(self):
        out = filter_meta_for_json({**SECRETS, **HARMLESS})
        for key in SECRETS:
            self.assertNotIn(key, out)
        self.assertEqual({k: out[k] for k in HARMLESS}, HARMLESS)

    def test_a_secret_nested_in_a_value_is_omitted_too(self):
        out = filter_meta_for_json(
            {
                "seed_config": {
                    "admin_password": "canary-nested-0008",  # pragma: allowlist secret
                    "tag": "t",
                }
            }
        )
        self.assertEqual(out["seed_config"], {"tag": "t"})

    def test_extensions_stored_as_a_json_string_are_decoded(self):
        exts = [{"id": "svc", "is_service": True}]
        out = filter_meta_for_json({"extensions": json.dumps(exts)})
        self.assertEqual(out["extensions"], exts)

    def test_values_are_not_coerced(self):
        out = filter_meta_for_json({"share": "true", "port": "8080"})
        self.assertEqual(out, {"share": "true", "port": "8080"})


class TheOutput(unittest.TestCase):
    """Drives the real `run_info` through test_json_output's harness, held
    rather than inherited so its own tests do not run twice."""

    def setUp(self):
        harness = _json_output.TestInfoJson("test_it_carries_no_credentials")
        harness.setUp()
        self.addCleanup(harness.doCleanups)
        harness.meta.update(SECRETS)
        harness.meta.update(HARMLESS)
        self._info = harness._info

    def test_no_secret_reaches_stdout(self):
        code, out, _err = self._info(as_json=True, include_meta=True)
        self.assertIsNone(code)
        for marker in ("canary-", "s3cret"):
            self.assertNotIn(marker, out)
        meta = json.loads(out)["meta"]
        self.assertEqual(meta["created_by"], "example-user")
        self.assertEqual(meta["port_keycloak"], "58082")

    def test_without_meta_the_object_is_unchanged(self):
        _code, plain, _err = self._info(as_json=True)
        _code, with_meta, _err = self._info(as_json=True, include_meta=True)
        data = json.loads(with_meta)
        data.pop("meta")
        self.assertEqual(json.loads(plain), data)
        self.assertNotIn('"meta"', plain)

    def test_meta_without_json_is_refused(self):
        code, out, _err = self._info(include_meta=True)
        self.assertEqual(code, 1)
        self.assertNotIn("canary-", out)

    def test_credentials_ignore_meta_as_they_ignore_json(self):
        code, out, _err = self._info(
            credentials_only=True, include_meta=True, as_json=True
        )
        self.assertIsNone(code)
        self.assertNotIn('"meta"', out)


class TheFlag(unittest.TestCase):
    def test_it_reaches_the_handler(self):
        from unittest.mock import MagicMock

        args = _parse("info", "acme", "--json", "--meta")
        manager = MagicMock()
        _build_command_map(args, manager)[("info", None)]()
        kwargs = manager.diagnostics.cmd_info.call_args.kwargs
        self.assertIs(kwargs["include_meta"], True)
        self.assertIs(kwargs["as_json"], True)

    def test_it_defaults_off(self):
        self.assertIs(_parse("info", "acme", "--json").meta, False)

    def test_it_is_on_info_only(self):
        """Not on a shared parent parser: parents= shares action objects."""
        with self.assertRaises(SystemExit):
            _parse("status", "--meta")


if __name__ == "__main__":
    unittest.main()

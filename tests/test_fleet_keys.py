"""Exercise the Mac enrollment CLI with synthetic wire records and no network."""

import base64
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
import subprocess
import unittest
from unittest.mock import patch

from scripts import fleet_keys


HOST = "alpha"
TITLE = "eksys-fleet/alpha"
KEYS = "repos/erikkrieg/eksys-fleet/keys"
WIRE = b"\0\0\0\x0bssh-ed25519\0\0\0\x20" + bytes(range(32))
PUBLIC = "ssh-ed25519 " + base64.b64encode(WIRE).decode()
OTHER = "ssh-ed25519 " + base64.b64encode(WIRE[:-32] + b"z" * 32).decode()
FINGERPRINT = "SHA256:ZkAslGjFiUHdGf/WUL8rQvkib4PTvQatUV0OUQSncCA"
SERVER = (PUBLIC + " sensitive-comment\n").encode()
ENTRY = {"title": TITLE, "key": PUBLIC, "read_only": True, "id": 42}


class FleetKeyTests(unittest.TestCase):
    def setUp(self):
        transport = patch.object(fleet_keys.subprocess, "run")
        self.transport = transport.start()
        self.addCleanup(transport.stop)

    def invoke(self, args, *responses, success=True, platform="darwin"):
        self.transport.reset_mock()
        self.transport.side_effect = [
            result if isinstance(result, Exception) else subprocess.CompletedProcess(
                [], 0, result if isinstance(result, bytes) else json.dumps(result).encode()
            ) for result in responses
        ]
        output = io.StringIO()
        with patch.object(fleet_keys.sys, "platform", platform), \
                redirect_stdout(output), redirect_stderr(output):
            code = fleet_keys.main(args)
        self.assertEqual(code, 0 if success else 1, output.getvalue())
        self.output = output.getvalue()
        for sensitive in (PUBLIC, OTHER, "sensitive-comment", "private-detail"):
            self.assertNotIn(sensitive, self.output)
        self.calls = self.transport.call_args_list
        for call in self.calls:
            self.assertFalse(call.kwargs.get("shell"))
            self.assertTrue(call.kwargs["check"])
            self.assertEqual(call.kwargs["stderr"], subprocess.DEVNULL)
            self.assertGreater(call.kwargs["timeout"], 0)

    def test_inspect_strict_ssh_then_paginated_github_without_changes(self):
        with patch.dict(os.environ, {"GH_TOKEN": "private-detail", "GH_DEBUG": "api"}):
            self.invoke(["inspect", HOST], SERVER, [[]])
        self.assertIn(TITLE, self.output)
        self.assertIn(FINGERPRINT, self.output)
        self.assertIn("Not registered", self.output)
        ssh, listing = self.calls
        argv = ssh.args[0]
        self.assertEqual(argv[:3], ["/usr/bin/ssh", "-F", "/dev/null"])
        self.assertEqual(argv[-3:], ["--", HOST, "cat /run/eksys-fleet-key/id_ed25519.pub"])
        for flag in ("-n", "-a", "-T", "-x", "BatchMode=yes", "StrictHostKeyChecking=yes",
                     "UpdateHostKeys=no", "ClearAllForwardings=yes"):
            self.assertIn(flag, argv)
        self.assertEqual(ssh.kwargs["stdin"], subprocess.DEVNULL)
        self.assertNotIn("GH_TOKEN", ssh.kwargs["env"])
        self.assertNotIn("GH_DEBUG", listing.kwargs["env"])
        self.assertEqual(listing.args[0], ["gh", "api", "--hostname", "github.com",
                                          "--method", "GET", KEYS, "--paginate", "--slurp"])

    def test_ssh_stdin_requires_explicit_opt_in(self):
        argv = fleet_keys.ssh_command(HOST, "fixed-command")
        self.assertIn("-n", argv)
        argv.remove("-n")
        self.assertEqual(fleet_keys.ssh_command(HOST, "fixed-command", stdin=True), argv)
        with self.assertRaises(ValueError):
            fleet_keys.ssh_command("-oProxyCommand=bad", "fixed-command", stdin=True)

    def test_invalid_arguments_and_non_mac_fail_before_transport(self):
        for args in ([], ["help", HOST], ["inspect", HOST, FINGERPRINT],
                     ["register", HOST], ["revoke", HOST], ["register", HOST, FINGERPRINT, "x"]):
            self.invoke(args, success=False)
        for host in ("", "-oProxyCommand=bad", "user@beta", "a.b", "a/", "a\n", "a-", "a"*64):
            self.invoke(["inspect", host], success=False)
        for bad in ("", "MD5:1234", "SHA256:short", FINGERPRINT + "=", FINGERPRINT[:-1] + "B"):
            self.invoke(["revoke", HOST, bad], success=False)
        for action in ("inspect", "register", "revoke"):
            args = [action, HOST] + ([] if action == "inspect" else [FINGERPRINT])
            self.invoke(args, success=False, platform="linux")

    def test_server_must_return_one_well_formed_ed25519_record(self):
        bad_header = b"ssh-ed25519 " + base64.b64encode(b"x" + WIRE[1:])
        for line in (b"", SERVER + SERVER, b"ssh-rsa x\n", b"ssh-ed25519 " + b"!"*68,
                     bad_header, b"prefix " + SERVER, SERVER + b"\0", SERVER + b"\xff"):
            self.invoke(["register", HOST, FINGERPRINT], line, success=False)
            self.assertEqual(len(self.calls), 1)

    def test_expected_fingerprint_must_match_before_github(self):
        self.invoke(["register", HOST, FINGERPRINT], OTHER.encode(), success=False)
        self.assertIn("mismatch", self.output)
        self.assertEqual(len(self.calls), 1)

    def test_registration_sends_only_the_public_record_and_explicit_read_only(self):
        self.invoke(["register", HOST, FINGERPRINT], SERVER, [[]], ENTRY)
        self.assertIn("Registered read-only", self.output)
        post = self.calls[-1]
        self.assertEqual(post.args[0], ["gh", "api", "--hostname", "github.com",
                                       "--method", "POST", KEYS, "--input", "-"])
        self.assertEqual(json.loads(post.kwargs["input"]),
                         {"key": PUBLIC, "title": TITLE, "read_only": True})

    def test_later_page_match_is_idempotent(self):
        unrelated = dict(ENTRY, key="ssh-rsa placeholder", title="unmanaged", id=17)
        self.invoke(["register", HOST, FINGERPRINT], (PUBLIC + " \n").encode(),
                    [[unrelated], [dict(ENTRY, key=PUBLIC + " different-comment")]])
        self.assertIn("Already registered", self.output)
        self.assertEqual(len(self.calls), 2)

    def test_no_mutation_on_collisions_privilege_or_ambiguous_results(self):
        for pages in ([], [ENTRY], [[ENTRY], [dict(ENTRY, id=7)]],
                      [[ENTRY], [dict(ENTRY, title="unrelated", key=OTHER)]],
                      [[dict(ENTRY, key=OTHER)]], [[dict(ENTRY, title="someone-else")]],
                      [[dict(ENTRY, read_only=False)]], [[dict(ENTRY, read_only=1)]],
                      [[dict(ENTRY, enabled=False)]], [[dict(ENTRY, id="42/anything")]],
                      [[dict(ENTRY, id=True)]], [[{}]]):
            self.invoke(["register", HOST, FINGERPRINT], SERVER, pages, success=False)
            self.invoke(["revoke", HOST, FINGERPRINT], pages, success=False)

    def test_duplicate_response_fields_cannot_override_privilege(self):
        ambiguous = json.dumps([[ENTRY]]).replace(
            '"read_only": true', '"read_only": false, "read_only": true'
        ).encode()
        self.invoke(["register", HOST, FINGERPRINT], SERVER, ambiguous, success=False)
        self.invoke(["revoke", HOST, FINGERPRINT], ambiguous, success=False)

    def test_post_response_must_match_and_be_read_only(self):
        for result in (dict(ENTRY, title="other"), dict(ENTRY, key=OTHER),
                       dict(ENTRY, key=OTHER, title="other"), dict(ENTRY, read_only=False),
                       dict(ENTRY, read_only=None), {}):
            self.invoke(["register", HOST, FINGERPRINT], SERVER, [[]], result, success=False)
            self.assertEqual(len(self.calls), 3)
            self.assertNotIn("Registered", self.output)

    def test_lost_host_revocation_uses_only_github_and_rechecks_id(self):
        self.invoke(["revoke", HOST, FINGERPRINT], [[ENTRY]], ENTRY, b"")
        self.assertIn("Revoked", self.output)
        self.assertEqual([c.args[0][5:7] for c in self.calls], [
            ["GET", KEYS], ["GET", KEYS + "/42"], ["DELETE", KEYS + "/42"]
        ])
        self.assertTrue(all(c.args[0][0] == "gh" for c in self.calls))
        self.invoke(["revoke", HOST, FINGERPRINT], [[]])
        self.assertIn("Already absent", self.output)
        self.assertEqual(len(self.calls), 1)

    def test_revocation_stops_if_entry_changes(self):
        for changed in (dict(ENTRY, id=17), dict(ENTRY, key=OTHER),
                        dict(ENTRY, title="elsewhere"), dict(ENTRY, read_only=False)):
            self.invoke(["revoke", HOST, FINGERPRINT], [[ENTRY]], changed, success=False)
            self.assertEqual(len(self.calls), 2)

    def test_transport_errors_hide_remote_data_and_fail_closed(self):
        for error in (FileNotFoundError("private-detail"),
                      subprocess.TimeoutExpired("private-detail", 30),
                      subprocess.CalledProcessError(1, "private-detail")):
            self.invoke(["inspect", HOST], error, success=False)
            self.assertIn("known_hosts", self.output)
            self.invoke(["revoke", HOST, FINGERPRINT], error, success=False)
            self.assertIn("GitHub request failed", self.output)
        self.invoke(["inspect", HOST], SERVER, b"private-detail", success=False)


if __name__ == "__main__":
    unittest.main()

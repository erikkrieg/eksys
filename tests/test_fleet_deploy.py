"""Failure and retry tests for the attended command. No real subprocesses."""

from contextlib import contextmanager, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from scripts import fleet, fleet_deploy as command, fleet_keys, fleet_transport
if __package__:
    from . import test_fleet as fixture, test_fleet_keys as keys
else:
    import test_fleet as fixture
    import test_fleet_keys as keys


FIRST, NEXT = fixture.FIRST, fixture.SECOND
BASE = "/nix/store/" + "0" * 32 + "-original"


class DeployTests(unittest.TestCase):
    def mock(self, obj, attr, **options):
        change = patch.object(obj, attr, **options)
        self.addCleanup(change.stop)
        return change.start()

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.addCleanup(os.umask, os.umask(0o077))
        settings = patch.dict(os.environ, HOME=str(self.root), XDG_STATE_HOME=str(self.root),
                              FLEET_EVAL_DIR=str(self.root / "cache"))
        settings.start()
        self.addCleanup(settings.stop)
        output = redirect_stdout(io.StringIO())
        output.__enter__()
        self.addCleanup(output.__exit__, None, None, None)
        self.pin = self.root / "eksys/fleet/node/pin.json"
        self.target = self.root / "eksys/target"
        self.revision = FIRST
        self.paths = (BASE, BASE)
        self.registry = []
        self.actions = []
        self.installed = False
        self.mock(fleet, "local_server", return_value="node")
        self.mock(command, "system_paths", side_effect=lambda: self.paths)
        self.mock(command, "installation_present", side_effect=lambda: self.installed)
        self.mock(fleet_transport, "helper", side_effect=self.helper)
        self.source = self.mock(fleet, "api", side_effect=self.github)
        self.fetch = self.mock(fleet, "fetch_server", side_effect=self.fetch_server)
        self.keys = self.mock(fleet_keys, "request", side_effect=self.key_request)
        self.prompt = self.mock(command, "confirm")
        self.mock(fleet, "prepare", side_effect=self.prepare)
        self.build = self.mock(subprocess, "check_output", side_effect=lambda argv, **kw: argv[-1])
        self.switch = self.mock(subprocess, "run", side_effect=self.activate)

    @contextmanager
    def helper(self, host):
        def remote(action, *args, data=None, tty=False):
            self.actions.append(action)
            self.assertEqual(tty, action == "apply")
            with patch.object(sys, "platform", "linux"), redirect_stdout(io.StringIO()) as output:
                command.remote_action(action, host, list(args), io.BytesIO(data or b""))
            return None if tty else output.getvalue().encode()
        yield remote

    def mac(self, revision="main"):
        with patch.object(sys, "platform", "darwin"):
            command.mac_deploy("node", revision)

    def github(self, path, *args):
        if path == "git/ref/heads/main":
            return self.revision.encode()
        self.assertEqual(path, "tarball/" + FIRST)
        return fixture.server_bundle()

    def key_request(self, argv, env, failure, body=None):
        self.assertEqual(sys.platform, "darwin")
        if argv[0] == "/usr/bin/ssh":
            return keys.SERVER
        if argv[5] == "GET":
            return json.dumps([self.registry]).encode()
        self.assertEqual(argv[5], "POST")
        self.assertFalse(self.registry)
        entry = dict(json.loads(body), id=9)
        self.assertIs(entry["read_only"], True)
        self.registry.append(entry)
        return json.dumps(entry).encode()

    def fetch_server(self, host, rev):
        if not self.registry:
            raise ValueError("Access revoked")
        rev = self.revision if rev == "main" else rev
        source = fixture.SERVER + ("\n# updated" if rev == NEXT else "")
        data = fleet.server_source(fixture.server_bundle(source), host)
        return {"revision": rev, "sha256": hashlib.sha256(data).hexdigest()}, data

    def prepare(self, host, raw, temp, cache, env, *, bootstrap):
        self.assertTrue(bootstrap, "All deploys must check access is enabled")
        digest = hashlib.sha256(raw).hexdigest()
        system = "/nix/store/" + digest[:32] + "-server"
        return ["fake-nix", system], {"derivation": system + ".drv", "source": digest, "system": system}

    def activate(self, argv, **kwargs):
        self.assertEqual(argv[:3], ["bash", "./scripts/activate.sh", "nixos"])
        self.paths = (argv[-1], argv[-1])
        self.installed = True

    def test_no_op_neither_rewrites_successful_pin_nor_needs_mac_credentials(self):
        self.mac()
        after = self.pin.stat(), self.target.stat()
        self.source.side_effect = self.keys.side_effect = AssertionError("Unexpected GitHub API call")
        self.mac()
        command.deploy("node")
        self.assertEqual(after, (self.pin.stat(), self.target.stat()))
        self.assertEqual(self.prompt.call_count, 2)
        self.build.assert_called_once()
        self.switch.assert_called_once()
        self.assertEqual(self.actions.count("seed"), 1)

    def test_interrupted_confirmation_resumes_at_the_same_revision_without_a_second_switch(self):
        self.prompt.side_effect = [None, KeyboardInterrupt()]
        with self.assertRaises(KeyboardInterrupt):
            self.mac()
        self.assertTrue(json.loads(self.pin.read_bytes())["enrolling"])
        self.assertFalse(self.registry)
        with self.assertRaisesRegex(ValueError, "Resume"):
            command.deploy("node")
        self.prompt.side_effect = None
        self.mac()
        self.assertEqual(self.actions.count("seed"), 1)
        self.switch.assert_called_once()
        self.assertEqual(len(self.registry), 1)
        self.assertNotIn("enrolling", json.loads(self.pin.read_bytes()))

    def test_lost_registration_response_does_not_post_again(self):
        def lost_response(argv, *args):
            result = self.key_request(argv, *args)
            if self.registry:
                raise fleet_keys.EnrollmentError("Connection lost after POST")
            return result

        self.keys.side_effect = lost_response
        with self.assertRaisesRegex(ValueError, "Connection lost"):
            self.mac()
        self.keys.side_effect = self.key_request
        self.mac()
        self.assertEqual(self.prompt.call_count, 2)
        self.assertEqual(len(self.registry), 1)
        self.switch.assert_called_once()

    def test_fresh_fetch_mismatch_leaves_enrollment_pending(self):
        self.fetch.side_effect = lambda host, revision: self.fetch_server(host, NEXT)
        with self.assertRaisesRegex(ValueError, "Fresh fetch differs"):
            self.mac()
        self.assertTrue(json.loads(self.pin.read_bytes())["enrolling"])
        self.fetch.side_effect = self.fetch_server
        self.mac(FIRST)
        self.assertEqual(len(self.registry), 1)
        self.switch.assert_called_once()

    def test_preflight_and_seed_comparison_fail_before_a_switch(self):
        self.registry.append(dict(keys.ENTRY, title="eksys-fleet/node"))
        with self.assertRaisesRegex(ValueError, "already exists"):
            self.mac()
        self.assertNotIn("seed", self.actions)
        self.registry.clear()
        with patch.object(command, "identity", side_effect=[FIRST, NEXT]):
            with self.assertRaisesRegex(ValueError, "differs from the Mac"):
                self.mac()
        self.assertFalse(self.pin.exists() or self.registry)
        self.build.assert_not_called()
        self.switch.assert_not_called()

    def test_failed_switch_after_both_links_move_never_implies_success(self):
        def fail(argv, **kwargs):
            self.activate(argv)
            raise subprocess.CalledProcessError(4, argv)

        self.switch.side_effect = fail
        with self.assertRaises(subprocess.CalledProcessError):
            self.mac()
        with self.assertRaisesRegex(ValueError, "without a successful pin"):
            self.mac()
        self.assertFalse(self.pin.exists() or self.target.exists() or self.registry)
        self.switch.assert_called_once()

    def test_ordinary_refresh_never_recreates_a_revoked_key(self):
        self.mac()
        self.registry.clear()
        old = self.pin.read_bytes()
        self.keys.reset_mock()
        with self.assertRaisesRegex(ValueError, "revoked"):
            self.mac()
        self.assertEqual(self.pin.read_bytes(), old)
        self.keys.assert_not_called()
        self.assertEqual(self.actions.count("seed"), 1)
        self.switch.assert_called_once()

    def test_repair_missing_cached_data_or_target_from_verified_source_without_switching(self):
        self.mac()
        before = self.pin.read_bytes()
        payload = self.pin.parent / json.loads(before)["current"]["sha256"]
        expected = payload.read_bytes()
        for missing in (payload, self.target):
            missing.unlink()
            self.mac()
            self.assertEqual(payload.read_bytes(), expected)
            self.assertEqual(self.target.read_text(), "fleet/node\n")
            self.assertEqual(self.pin.read_bytes(), before)
        self.build.assert_called_once()
        self.switch.assert_called_once()

    def test_damaged_state_cannot_trigger_new_enrollment_or_select_a_file(self):
        self.mac()
        saved = json.loads(self.pin.read_bytes())
        for value in (dict(saved, enrolling=1), dict(saved, current=dict(saved["current"], sha256="../x"))):
            self.pin.write_text(json.dumps(value))
            with self.assertRaisesRegex(ValueError, "Invalid enrollment state"):
                self.mac()
        self.pin.unlink()
        with self.assertRaisesRegex(ValueError, "without a successful pin"):
            self.mac()
        self.assertEqual(self.actions.count("seed"), 1)
        self.switch.assert_called_once()

    def test_declining_a_change_keeps_the_last_successful_selection(self):
        self.mac()
        saved = self.pin.read_bytes()
        self.prompt.side_effect = ValueError("Cancelled.")
        with self.assertRaisesRegex(ValueError, "Cancelled"):
            self.mac(NEXT)
        self.assertEqual(self.pin.read_bytes(), saved)
        self.build.assert_called_once()
        self.switch.assert_called_once()

    def test_changed_revision_switches_once_and_a_failed_update_preserves_the_pin(self):
        self.mac()
        old = self.pin.read_bytes()
        self.revision = NEXT
        self.switch.side_effect = subprocess.CalledProcessError(1, "failed")
        with self.assertRaises(subprocess.CalledProcessError):
            self.mac()
        self.assertEqual(self.pin.read_bytes(), old)
        self.switch.side_effect = self.activate
        self.mac()
        self.mac(NEXT)
        self.assertEqual(self.switch.call_count, 3)
        pin = json.loads(self.pin.read_bytes())
        self.assertEqual((pin["current"]["revision"], pin["previous"]["revision"]), (NEXT, FIRST))

    def test_profile_drift_and_rollback_require_review(self):
        self.mac()
        self.paths = (self.paths[0], BASE)
        with self.assertRaisesRegex(ValueError, "disagree"):
            self.mac()
        self.paths = (BASE, BASE)
        with self.assertRaisesRegex(ValueError, "last successful"):
            self.mac()
        self.switch.assert_called_once()

    def test_resume_is_serialized_and_a_wrong_host_cannot_receive_a_seed(self):
        with fleet.activation_lock(self.root / "eksys", "deploy"):
            with self.assertRaisesRegex(ValueError, "in progress"):
                self.mac()
        with self.assertRaisesRegex(ValueError, "matching NixOS"):
            command.remote_action("seed", "other", [], io.BytesIO())
        self.source.assert_not_called()

    def test_no_floating_or_ambiguous_status_is_treated_as_new(self):
        for reply in (b"", b"new", b"new\nextra\n", b"ready main hash\n", b"other\n"):
            with self.assertRaisesRegex(ValueError, "Unexpected server status"):
                command.status(lambda action: reply)
        for host, revision in (("node", "previous"), ("node", "whatever"), ("eksys", FIRST),
                               ("../node", FIRST), ("node", "b" * 40)):
            with self.assertRaises(ValueError):
                command.deploy(host, revision)
        with self.assertRaisesRegex(ValueError, "admin Mac"):
            command.deploy("node")
        self.source.assert_not_called()
        self.keys.assert_not_called()
        self.switch.assert_not_called()

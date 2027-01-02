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
from unittest.mock import Mock, patch

from scripts import fleet, fleet_deploy as command, fleet_keys, fleet_plan as plan, fleet_transport, fleet_trial
if __package__:
    from . import test_fleet as fixture, test_fleet_keys as keys
else:
    import test_fleet as fixture
    import test_fleet_keys as keys


FIRST, NEXT = fixture.FIRST, fixture.SECOND
BASE = "/nix/store/" + "0" * 32 + "-nixos-system-node-original"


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
        self.receipt = None
        self.pending = self.pin.parent / "pending.json"
        self.mac_state = self.root / "mac/eksys/deploy/node.json"
        self.staging = self.root / ("eksys-deploy-" + "0"*32)
        self.staging.mkdir(mode=0o700)
        self.after_action = None
        self.connections = 0
        self.peer = Mock(address="100.64.0.1", known_hosts="/tmp/stub",
                         device_id="peer1", fingerprint="SHA256:example")
        self.registry = []
        self.actions = []
        self.installed = False
        self.mock(fleet, "local_server", return_value="node")
        self.mock(plan, "system_paths", side_effect=lambda: self.paths)
        self.mock(plan, "installation_present", side_effect=lambda: self.installed)
        self.unit_comparison = plan.changed_units
        self.mock(plan, "changed_units", return_value=["tailscaled.service"])
        self.mock(fleet_trial, "read_receipt", side_effect=lambda: self.receipt)
        self.mock(fleet_transport, "verify", return_value=self.peer)
        self.mock(fleet_keys.fleet_peer, "resolve", return_value=self.peer)
        self.mock(command.time, "sleep")
        root = patch.object(fleet, "ROOT", self.staging)
        root.start()
        self.addCleanup(root.stop)
        self.mock(fleet_transport, "helper", side_effect=self.helper)
        self.source = self.mock(fleet, "api", side_effect=self.github)
        self.fetch = self.mock(fleet, "fetch_server", side_effect=self.fetch_server)
        self.keys = self.mock(fleet_keys, "request", side_effect=self.key_request)
        self.prompt = self.mock(command, "confirm")
        self.mock(fleet, "prepare", side_effect=self.prepare)
        self.build = self.mock(subprocess, "check_output", side_effect=lambda argv, **kw: argv[-1])
        self.sudo = self.mock(plan, "privileged", side_effect=self.activate)
        self.unexpected = self.mock(subprocess, "run", side_effect=AssertionError("unexpected command"))

    @contextmanager
    def helper(self, host):
        self.connections += 1

        def remote(action, *args, data=None, tty=False):
            self.actions.append(action)
            self.assertEqual(tty, action in ("apply", "confirm"))
            self.assertEqual(data is not None, action in ("proof", "seed"))
            with patch.object(sys, "platform", "linux"), redirect_stdout(io.StringIO()) as output, \
                    patch.dict(os.environ, XDG_STATE_HOME=str(self.root)):
                command.remote_action(action, host, list(args), io.BytesIO(data or b""))
            if self.after_action:
                self.after_action(action)
            return None if tty else output.getvalue().encode()
        yield remote

    def mac(self, revision="main"):
        with patch.object(sys, "platform", "darwin"), \
                patch.dict(os.environ, XDG_STATE_HOME=str(self.root / "mac")):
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
        return ["fake-nix", "--no-link", system], {"derivation": system + ".drv", "source": digest, "system": system}

    def activate(self, info, proof=None):
        if proof is None:
            self.assertEqual(info["phase"], "prepared")
            self.assertEqual(self.paths, (info["old"], info["old"]))
            self.assertTrue(self.pending.exists())
            self.assertTrue(self.mac_state.exists())
            self.assertFalse(self.mac_state.stat().st_mode & 0o077)
            self.receipt = dict(info, phase="waiting", new=info["system"], fingerprint=keys.FINGERPRINT)
            self.paths = (info["system"], info["old"])
            self.installed = True
        else:
            self.assertEqual(info["phase"], "waiting")
            self.assertEqual(hashlib.sha256(proof).hexdigest(), self.receipt["attempt"])
            self.assertEqual(self.paths, (info["system"], info["old"]))
            self.assertFalse(list(self.staging.glob(".proof-*")))
            self.assertNotIn(proof, self.pending.read_bytes())
            self.assertFalse(self.registry and info["kind"] == "first")
            self.receipt["phase"] = "committed"
            self.paths = (info["system"], info["system"])

    def revert(self):
        self.receipt["phase"] = "reverted"
        self.paths = (self.receipt["old"],) * 2

    def interrupt(self, step, error):
        def cut(action):
            if action == step:
                self.after_action = None
                raise error
        self.after_action = cut

    def check_counts(self, starts, confirms):
        self.assertEqual(self.actions.count("apply"), starts)
        self.assertEqual(self.actions.count("confirm"), confirms)

    def test_no_op_neither_rewrites_successful_pin_nor_needs_mac_credentials(self):
        self.mac()
        after = self.pin.stat(), self.target.stat()
        self.source.side_effect = self.keys.side_effect = AssertionError("Unexpected GitHub API call")
        self.mac()
        command.deploy("node")
        self.assertEqual(after, (self.pin.stat(), self.target.stat()))
        self.assertEqual(self.prompt.call_count, 2)
        self.build.assert_called_once()
        self.check_counts(1, 1)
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
        self.check_counts(1, 1)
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
        self.check_counts(1, 1)

    def test_fresh_fetch_mismatch_leaves_enrollment_pending(self):
        self.fetch.side_effect = lambda host, revision: self.fetch_server(host, NEXT)
        with self.assertRaisesRegex(ValueError, "Fresh fetch differs"):
            self.mac()
        self.assertTrue(json.loads(self.pin.read_bytes())["enrolling"])
        self.fetch.side_effect = self.fetch_server
        self.mac(FIRST)
        self.assertEqual(len(self.registry), 1)
        self.check_counts(1, 1)

    def test_preflight_and_seed_comparison_fail_before_a_switch(self):
        self.registry.append(dict(keys.ENTRY, title="eksys-fleet/node"))
        with self.assertRaisesRegex(ValueError, "already exists"):
            self.mac()
        self.assertNotIn("seed", self.actions)
        self.registry.clear()
        with patch.object(plan, "identity", side_effect=[FIRST, FIRST, NEXT, NEXT]):
            with self.assertRaisesRegex(ValueError, "differs from the Mac"):
                self.mac()
        self.assertFalse(self.pin.exists() or self.registry)
        self.build.assert_not_called()
        self.sudo.assert_not_called()

    def test_failed_trial_after_both_links_move_never_implies_success(self):
        def fail(info, proof=None):
            self.activate(info, proof)
            self.paths = (info["system"],) * 2
            self.receipt["phase"] = "review"
            raise subprocess.CalledProcessError(4, "test")

        self.sudo.side_effect = fail
        with self.assertRaises(subprocess.CalledProcessError):
            self.mac()
        with self.assertRaisesRegex(ValueError, "manual review"):
            self.mac()
        self.assertFalse(self.pin.exists() or self.target.exists() or self.registry)
        self.check_counts(1, 0)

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
        self.check_counts(1, 1)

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
        self.check_counts(1, 1)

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
        self.check_counts(1, 1)

    def test_declining_a_change_keeps_the_last_successful_selection(self):
        self.mac()
        saved = self.pin.read_bytes()
        self.prompt.side_effect = ValueError("Cancelled.")
        with self.assertRaisesRegex(ValueError, "Cancelled"):
            self.mac(NEXT)
        self.assertEqual(self.pin.read_bytes(), saved)
        self.assertFalse(self.pending.exists() or self.mac_state.exists())
        self.assertEqual(self.build.call_count, 2)  # build precedes approval
        self.check_counts(1, 1)

    def test_changed_revision_switches_once_and_a_failed_update_preserves_the_pin(self):
        self.mac()
        old = self.pin.read_bytes()
        self.revision = NEXT
        self.sudo.side_effect = subprocess.CalledProcessError(1, "failed")
        with self.assertRaises(subprocess.CalledProcessError):
            self.mac()
        self.assertEqual(self.pin.read_bytes(), old)
        self.sudo.side_effect = self.activate
        self.mac()
        self.mac(NEXT)
        self.check_counts(3, 2)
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
        self.check_counts(1, 1)

    def test_resume_is_serialized_and_a_wrong_host_cannot_receive_a_seed(self):
        with fleet.activation_lock(self.root / "eksys", "deploy"):
            with self.assertRaisesRegex(ValueError, "in progress"):
                command.remote_action("prepare", "node", ["main", FIRST])
        with self.assertRaisesRegex(ValueError, "matching NixOS"):
            command.remote_action("seed", "other", [], io.BytesIO())
        self.source.assert_not_called()

    def test_no_floating_or_ambiguous_status_is_treated_as_new(self):
        for reply in (b"", b"new", b"new\nextra\n", b"ready main hash\n", b"other\n"):
            with self.assertRaisesRegex(ValueError, "Unexpected server status"):
                command.status(lambda action, value=reply: value, "node")
        for host, revision in (("node", "previous"), ("node", "whatever"), ("eksys", FIRST),
                               ("../node", FIRST), ("node", "b" * 40)):
            with self.assertRaises(ValueError):
                command.deploy(host, revision)
        with self.assertRaisesRegex(ValueError, "admin Mac"):
            command.deploy("node")
        self.source.assert_not_called()
        self.keys.assert_not_called()
        self.sudo.assert_not_called()

    def test_disconnect_during_handoff_reconnects_and_confirms_once(self):
        self.interrupt("apply", fleet_transport.Disconnected())
        self.mac()
        self.assertEqual(self.connections, 2)
        self.check_counts(1, 1)
        self.assertEqual(self.actions.count("seed"), 1)
        self.assertEqual(len(self.registry), 1)
        self.assertFalse(self.pending.exists() or self.mac_state.exists())
        self.assertIn("tailscaled.service", self.prompt.call_args_list[0].args[0])
        self.assertIn("--out-link", self.build.call_args.args[0])

    def test_lost_initial_ack_does_not_resubmit_an_unaccepted_request(self):
        self.sudo.side_effect = fleet_transport.Disconnected()
        with self.assertRaisesRegex(ValueError, "No handoff receipt"):
            self.mac()
        self.check_counts(1, 0)
        self.assertIsNone(self.receipt)
        self.assertFalse(self.pin.exists() or self.registry)
        self.sudo.side_effect = self.activate
        self.mac()
        self.assertEqual(self.prompt.call_count, 3)  # two reviews and registration
        self.check_counts(2, 1)
        self.build.assert_called_once()

    def test_lost_response_after_confirmation_reads_success_and_skips_replay(self):
        self.interrupt("confirm", fleet_transport.Disconnected())
        self.mac()
        self.assertEqual(self.connections, 2)
        self.check_counts(1, 1)
        self.assertEqual(len(self.registry), 1)

    def test_resume_after_sleep_does_not_reselect_main(self):
        self.interrupt("apply", KeyboardInterrupt())
        with self.assertRaises(KeyboardInterrupt):
            self.mac()
        self.assertFalse(self.pin.exists() or self.target.exists() or self.registry)
        self.assertTrue(self.pending.exists() and self.mac_state.exists())
        self.revision = NEXT
        self.mac()
        self.assertEqual(json.loads(self.pin.read_text())["current"]["revision"], FIRST)
        self.check_counts(1, 1)
        self.assertEqual(self.actions.count("prepare"), 1)
        self.assertEqual(self.actions.count("proof"), 1)

    def test_confirm_after_access_recovery_requires_the_original_mac(self):
        self.interrupt("apply", KeyboardInterrupt())
        with self.assertRaises(KeyboardInterrupt):
            self.mac()
        original = self.mac_state.read_text()
        self.mac_state.write_text(json.dumps(dict(json.loads(original), secret=NEXT)))
        with self.assertRaisesRegex(ValueError, "pending deployment"):
            self.mac()
        self.mac_state.write_text(original)
        self.peer.device_id = "replacement"
        with self.assertRaisesRegex(ValueError, "Tailscale identity"):
            self.mac()
        self.peer.device_id = "peer1"
        self.mac_state.unlink()
        with self.assertRaisesRegex(ValueError, "pending deployment"):
            self.mac()
        self.check_counts(1, 0)
        self.assertNotIn("proof", self.actions)

    def test_challenge_mismatch_or_changed_receipt_never_reaches_sudo(self):
        self.interrupt("apply", KeyboardInterrupt())
        with self.assertRaises(KeyboardInterrupt):
            self.mac()
        with plan.server_state("node") as server:
            args = [server.info["attempt"], plan.approval(server.info)]
            with self.assertRaisesRegex(ValueError, "different deployment"):
                command.dispatch(server, "proof", args, io.BytesIO(FIRST.encode()))
            with self.assertRaisesRegex(ValueError, "approved plan"):
                command.dispatch(server, "confirm", [FIRST, NEXT], None)
        self.receipt["revision"] = NEXT
        with self.assertRaisesRegex(ValueError, "differs from"):
            self.mac()
        self.assertEqual(self.sudo.call_count, 1)
        self.assertFalse(self.pin.exists() or self.registry)

    def test_reverted_first_trial_keeps_key_unregistered_and_needs_new_approval(self):
        self.interrupt("apply", KeyboardInterrupt())
        with self.assertRaises(KeyboardInterrupt):
            self.mac()
        self.revert()
        failed = self.receipt["attempt"]
        with self.assertRaisesRegex(ValueError, "restored"):
            self.mac()
        self.assertTrue(self.installed)
        self.assertFalse(self.pin.exists() or self.pending.exists() or self.registry)
        self.check_counts(1, 0)
        self.mac()
        self.assertNotEqual(failed, self.receipt["attempt"])
        self.check_counts(2, 1)
        self.assertEqual(self.prompt.call_count, 3)
        self.assertEqual(len(self.registry), 1)

    def test_password_failure_waits_for_rollback_and_preserves_the_last_good_pin(self):
        self.mac()
        old = self.pin.read_bytes()
        self.interrupt("proof", subprocess.CalledProcessError(1, "sudo"))
        with self.assertRaises(subprocess.CalledProcessError):
            self.mac(NEXT)
        self.assertEqual(self.pin.read_bytes(), old)
        self.revert()
        with self.assertRaisesRegex(ValueError, "restored"):
            self.mac()
        self.check_counts(2, 1)
        self.assertEqual(self.pin.read_bytes(), old)

    def test_connection_lost_after_receipt_before_reconciling_update(self):
        self.mac()
        saved = self.pin.read_bytes()
        self.interrupt("confirm", KeyboardInterrupt())
        with self.assertRaises(KeyboardInterrupt):
            self.mac(NEXT)
        self.assertEqual(self.receipt["phase"], "committed")
        self.assertEqual(self.pin.read_bytes(), saved)
        self.mac()
        self.assertEqual(json.loads(self.pin.read_text())["current"]["revision"], NEXT)
        self.check_counts(2, 2)

    def test_crash_between_writing_the_pin_and_clearing_pending_is_recoverable(self):
        with patch.object(plan.Server, "clear", side_effect=KeyboardInterrupt()):
            with self.assertRaises(KeyboardInterrupt):
                self.mac()
        self.assertTrue(self.pending.exists() and self.pin.exists())
        self.assertFalse(self.registry)
        self.target.unlink()
        self.mac()
        self.assertEqual(self.target.read_text(), "fleet/node\n")
        self.check_counts(1, 1)

    def test_lost_final_enrollment_response_verifies_without_repeating_key_post(self):
        self.interrupt("finish", fleet_transport.Disconnected())
        self.mac()
        self.check_counts(1, 1)
        self.assertEqual(len(self.registry), 1)
        self.assertEqual(self.actions.count("prepare"), 1)
        self.assertFalse(self.mac_state.exists())

    def test_resume_registration_without_mac_record_does_not_resolve_main_after_a_lost_reply(self):
        self.interrupt("reconcile", KeyboardInterrupt())
        with self.assertRaises(KeyboardInterrupt):
            self.mac()
        self.assertNotIn("secret", json.loads(self.mac_state.read_text()))
        self.mac_state.unlink()
        self.revision = NEXT
        self.interrupt("finish", fleet_transport.Disconnected())
        self.mac()
        self.assertEqual(self.actions.count("prepare"), 1)
        self.assertEqual(json.loads(self.pin.read_text())["current"]["revision"], FIRST)
        self.assertEqual(len(self.registry), 1)
        self.check_counts(1, 1)

    def test_reconcile_without_mac_record_never_replays_the_approved_change(self):
        self.interrupt("confirm", KeyboardInterrupt())
        with self.assertRaises(KeyboardInterrupt):
            self.mac()
        self.mac_state.unlink()
        self.revision = NEXT
        self.interrupt("reconcile", fleet_transport.Disconnected())
        self.mac()
        self.assertEqual(self.actions.count("prepare"), 1)
        self.assertEqual(len(self.registry), 1)
        self.check_counts(1, 1)

    def test_failed_update_postcheck_retains_the_receipt_for_retry(self):
        self.mac()
        def fail_check(host, revision):
            if self.receipt["revision"] == NEXT:
                raise ValueError("fetch offline")
            return self.fetch_server(host, revision)
        self.fetch.side_effect = fail_check
        with self.assertRaisesRegex(ValueError, "offline"):
            self.mac(NEXT)
        self.assertTrue(self.pending.exists())
        self.fetch.side_effect = self.fetch_server
        self.mac()
        self.check_counts(2, 2)
        saved = json.loads(self.pin.read_text())
        self.assertEqual((saved["current"]["revision"], saved["previous"]["revision"]), (NEXT, FIRST))

    def test_server_can_build_a_different_output_but_cannot_trust_its_own_inbound_access(self):
        self.mac()
        saved = self.pin.read_bytes()
        command.deploy("node", NEXT)
        self.assertEqual(self.pin.read_bytes(), saved)
        self.assertFalse(self.pending.exists())
        self.check_counts(1, 1)

    def test_unexpected_status_is_rejected_before_review(self):
        info = dict(phase="ready", system=BASE, host="node", revision=NEXT, identity=FIRST)
        for changes in (dict(host="other"), dict(phase="unknown"), dict(revision="main"),
                        dict(system=BASE + "\x1b"), dict(debug="unexpected")):
            with self.assertRaisesRegex(ValueError, "Unexpected server status"):
                command.parse_status((json.dumps(dict(info, **changes)) + "\n").encode(), "node")

    def test_changed_drop_in_is_reported_without_a_base_unit_change(self):
        old, new = self.root / "a", self.root / "b"
        for index, system in enumerate((old, new)):
            unit = system / "etc/systemd/system/tailscaled.service"
            dropin = unit.with_suffix(".service.d")
            dropin.mkdir(parents=True)
            unit.symlink_to(self.root / "common")
            (dropin / "overrides.conf").symlink_to(self.root / f"unit-{index}")
        self.assertEqual(self.unit_comparison(old, new), ["tailscaled.service"])

    def test_pending_enrollment_requires_its_exact_successful_first_receipt(self):
        self.interrupt("reconcile", KeyboardInterrupt())
        with self.assertRaises(KeyboardInterrupt):
            self.mac()
        self.assertTrue(json.loads(self.pin.read_bytes())["enrolling"])
        self.keys.reset_mock()
        valid = self.receipt
        for receipt in (None, dict(valid, kind="update"), dict(valid, identity=NEXT),
                        dict(valid, revision=NEXT), dict(valid, phase="reverted", old=valid["new"])):
            self.receipt = receipt
            with self.subTest(receipt=receipt), self.assertRaises(ValueError):
                self.mac()
            self.keys.assert_not_called()
        self.receipt = dict(valid, fingerprint=fleet_keys.key_material(keys.OTHER)[1])
        with self.assertRaisesRegex(ValueError, "differs from the successful trial"):
            self.mac()
        self.assertFalse(self.registry)
        self.receipt = valid
        self.mac()
        self.check_counts(1, 1)

    def test_explicit_revision_cannot_approve_a_different_interrupted_attempt(self):
        for step in ("prepare", "apply", "confirm", "reconcile", "finish"):
            self.interrupt(step, KeyboardInterrupt())
            with self.subTest(step=step), self.assertRaises(KeyboardInterrupt):
                self.mac(FIRST)
            previous = len(self.actions), self.keys.call_count, self.prompt.call_count
            with self.assertRaisesRegex(ValueError, f"just deploy node {FIRST}"):
                self.mac(NEXT)
            self.assertEqual(self.actions[previous[0]:], ["status"])
            self.assertEqual((self.keys.call_count, self.prompt.call_count), previous[1:])
        self.mac(FIRST)
        self.check_counts(1, 1)
        self.assertEqual(len(self.registry), 1)

    def test_seed_loss_cannot_follow_a_new_main_or_trigger_another_transfer(self):
        self.interrupt("seed", fleet_transport.Disconnected())
        with self.assertRaisesRegex(ValueError, "preparation"):
            self.mac()
        self.assertEqual(self.actions.count("seed"), 1)
        self.assertEqual(self.source.call_count, 2)
        self.sudo.assert_not_called()

    def test_decline_after_sudo_refusal_and_lost_cleanup_reply_stays_cancelled(self):
        self.sudo.side_effect = subprocess.CalledProcessError(1, "sudo")
        with self.assertRaises(subprocess.CalledProcessError):
            self.mac()
        self.prompt.side_effect = ValueError("Cancelled.")
        self.interrupt("cancel", fleet_transport.Disconnected())
        with self.assertRaisesRegex(ValueError, "Cancelled"):
            self.mac()
        self.assertFalse(self.pending.exists())
        self.mac()
        self.assertFalse(self.mac_state.exists())
        self.assertEqual(self.actions.count("prepare"), 1)
        self.assertEqual(self.actions.count("seed"), 1)
        self.check_counts(1, 0)

    def test_each_continuous_outage_has_its_own_reconnect_window(self):
        clock = [0]
        def interrupt_twice(action):
            if action == "status" and self.connections == 1:
                raise fleet_transport.Disconnected()
            if action == "apply":
                clock[0] += command.RECONNECT + 10
                raise fleet_transport.Disconnected()
        self.after_action = interrupt_twice
        with patch.object(command.time, "monotonic", side_effect=lambda: clock[0]):
            self.mac()
        self.assertEqual(self.connections, 3)
        self.check_counts(1, 1)

    def test_deadline_expiry_reports_unknown_without_new_handoff(self):
        self.interrupt("apply", fleet_transport.Disconnected())
        with patch.object(command, "RECONNECT", 0), self.assertRaisesRegex(ValueError, "Outcome unknown"):
            self.mac()
        self.check_counts(1, 0)
        self.assertFalse(self.pin.exists() or self.registry)
        self.mac()
        self.check_counts(1, 1)

    def test_wrong_seed_output_is_rejected_even_if_the_opaque_identity_matches(self):
        self.interrupt("prepare", KeyboardInterrupt())
        with self.assertRaises(KeyboardInterrupt):
            self.mac()
        with patch.dict(os.environ, XDG_STATE_HOME=str(self.root / "mac")):
            session = command.Deployment("node", "main", self.peer)
        with plan.server_state("node") as server:
            with self.assertRaisesRegex(ValueError, "differs"):
                session.check(dict(server.info, revision=NEXT))
            with self.assertRaisesRegex(ValueError, "differs"):
                session.check(dict(server.info, system=BASE))
        self.sudo.assert_not_called()


class PrivilegeTests(unittest.TestCase):
    def setUp(self):
        self.info = dict(host="node", old=BASE, system=BASE + "-next", kind="first",
                         revision=FIRST, identity=NEXT, worker=FIRST, attempt=NEXT)
        self.worker = "/nix/store/" + "c" * 32 + "-fleet_trial.py"
        for change in (patch.object(plan.os, "isatty", return_value=True),
                       patch.object(plan.os, "getuid", return_value=1234),
                       patch.object(plan, "store_worker", return_value=self.worker)):
            change.start()
            self.addCleanup(change.stop)

    def test_noninteractive_probe_cannot_receive_proof_or_use_a_different_command(self):
        proof = FIRST.encode()
        with patch.object(subprocess, "run", return_value=Mock(returncode=1)) as sudo:
            plan.privileged(self.info, proof)
        probe, confirm = sudo.call_args_list
        self.assertEqual(probe.kwargs["stdin"], subprocess.DEVNULL)
        argv = probe.args[0].copy()
        argv.remove("-n")
        self.assertEqual(argv, confirm.args[0])
        self.assertEqual(argv, ["/run/wrappers/bin/sudo", "-k", "-H", "--",
                                self.info["system"] + "/sw/bin/python3", "-IB", self.worker,
                                "confirm", "node", NEXT])
        self.assertEqual(confirm.kwargs["input"], proof)
        self.assertNotIn("NIX_CONFIG", confirm.kwargs["env"])
        self.assertNotIn("-S", argv)

    def test_passwordless_or_unexpected_probe_cannot_send_the_challenge(self):
        for code in (0, 65, -1, 127):
            with patch.object(subprocess, "run", return_value=Mock(returncode=code)) as sudo:
                with self.assertRaisesRegex(ValueError, "password-required"):
                    plan.privileged(self.info, FIRST.encode())
                sudo.assert_called_once()
                self.assertNotIn("input", sudo.call_args.kwargs)

    def test_wrong_host_or_nonterminal_never_launches_sudo(self):
        with patch.object(subprocess, "run") as sudo:
            with self.assertRaisesRegex(ValueError, "NixOS output"):
                plan.privileged(dict(self.info, host="other"))
            with patch.object(os, "isatty", return_value=False), self.assertRaisesRegex(ValueError, "terminal"):
                plan.privileged(self.info)
            sudo.assert_not_called()

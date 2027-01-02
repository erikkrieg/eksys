"""Exercise Mac peer discovery against synthetic Tailscale status only."""

from contextlib import ExitStack, redirect_stderr
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from scripts import fleet_keys, fleet_peer as peer, fleet_transport
if __package__:
    from . import test_fleet_keys as keys
else:
    import test_fleet_keys as keys


HOST = keys.HOST
ID = "nFixtureID"
V6 = "fd7a:115c:a1e0::123"


class PeerTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.app = self.root / "Tailscale"
        self.app.touch()
        self.path = self.root / "eksys/tailscale/alpha.known_hosts"
        self.node = {"ID": ID, "DNSName": "alpha.example.ts.net.", "InNetworkMap": True,
                     "TailscaleIPs": [V6, keys.ADDRESS], "Online": True,
                     "sshHostKeys": ["ssh-rsa placeholder", keys.PUBLIC]}
        self.data = {
            "BackendState": "Running", "CurrentTailnet": {"MagicDNSSuffix": "example.ts.net"},
            "Self": {"ID": "nMac", "DNSName": "mac.example.ts.net.", "TailscaleIPs": ["100.64.0.9"]},
            "Peer": {"nodekey:rotating": self.node},
        }
        stack.enter_context(patch.dict(os.environ, XDG_STATE_HOME=str(self.root),
                                      GH_TOKEN="token", SSH_AUTH_SOCK="agent"))
        stack.enter_context(patch.object(sys, "platform", "darwin"))
        stack.enter_context(patch.object(peer, "APP", self.app))
        self.tty = stack.enter_context(patch.object(sys.stdin, "isatty", return_value=True))
        self.input = stack.enter_context(patch("builtins.input", side_effect=AssertionError("Unexpected prompt")))
        self.output = stack.enter_context(redirect_stderr(io.StringIO()))
        self.cli = stack.enter_context(patch.object(subprocess, "run", side_effect=self.status))

    def status(self, argv, **kwargs):
        self.assertEqual(argv[1:], ["status", "--json"])
        self.assertEqual(kwargs["env"]["TAILSCALE_BE_CLI"], "1")
        self.assertNotIn("GH_TOKEN", kwargs["env"])
        self.assertNotIn("SSH_AUTH_SOCK", kwargs["env"])
        self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
        self.assertGreater(kwargs["timeout"], 0)
        return subprocess.CompletedProcess(argv, 0, json.dumps(self.data).encode())

    def test_first_binding_is_private_and_reusable_across_address_and_node_key_changes(self):
        target = fleet_transport.verify(HOST)
        self.assertEqual(target, peer.Peer(keys.ADDRESS, self.path, ID, keys.PUBLIC, keys.FINGERPRINT))
        self.assertEqual(self.cli.call_args.args[0][0], str(self.app))
        self.assertIn(f"Saved the Tailscale identity for {HOST}", self.output.getvalue())
        self.assertNotIn(ID, self.output.getvalue())
        self.assertNotIn(keys.FINGERPRINT, self.output.getvalue())
        self.assertNotIn(keys.PUBLIC, self.output.getvalue())
        self.assertEqual(self.path.parent.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.path.read_text(), f"{HOST} {keys.PUBLIC} {ID}\n")
        original = self.path.stat().st_mtime_ns
        self.data["Peer"] = {"nodekey:new": self.node}
        self.node.update(TailscaleIPs=[V6], Online=False)
        self.assertEqual(fleet_transport.verify(HOST).address, V6)
        self.assertEqual(fleet_keys.ssh_command(HOST, "true")[-2], V6)
        self.assertEqual(self.path.stat().st_mtime_ns, original)
        self.input.assert_not_called()
        self.assertEqual(self.output.getvalue().count("Saved"), 1)

    def test_only_an_attended_deployment_can_create_a_binding(self):
        with self.assertRaisesRegex(ValueError, "just deploy alpha"):
            fleet_keys.ssh_command(HOST, "true")
        self.tty.return_value = False
        with self.assertRaisesRegex(ValueError, "attended"):
            fleet_transport.verify(HOST)
        self.cli.assert_not_called()
        self.input.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_identity_change_during_discovery_never_creates_a_binding(self):
        for mutation in ({"ID": "other"}, {"sshHostKeys": [keys.OTHER]}):
            with self.subTest(mutation=mutation), patch.dict(self.node):
                def change_identity(*args, **kwargs):
                    result = self.status(*args, **kwargs)
                    self.node.update(mutation)
                    return result

                self.cli.side_effect = change_identity
                with self.assertRaisesRegex(ValueError, "during discovery"):
                    fleet_transport.verify(HOST)
                self.assertFalse(self.path.exists())

    def test_identity_change_on_reconnect_never_repins(self):
        target = fleet_transport.verify(HOST)
        for mutation in ({"ID": "other"}, {"ID": ID, "sshHostKeys": [keys.OTHER]}):
            self.node.update(mutation)
            for verify in (fleet_transport.verify, peer.resolve):
                with self.assertRaisesRegex(ValueError, "mismatch"):
                    verify(HOST)
        self.input.assert_not_called()
        self.assertEqual(self.path.read_bytes(), target.pin(HOST))

    def test_replacing_both_pin_and_identity_cannot_redirect_a_running_session(self):
        fleet_transport.verify(HOST)
        self.node["ID"] = "replacement"
        self.path.write_text(f"{HOST} {keys.PUBLIC} replacement\n")
        with self.assertRaisesRegex(ValueError, "binding changed"):
            fleet_keys.ssh_command(HOST, "true")
        self.path.unlink()
        with self.assertRaisesRegex(ValueError, "disappeared"):
            fleet_transport.verify(HOST)
        self.input.assert_not_called()

    def test_concurrent_deployment_never_overwrites_an_existing_binding(self):
        def race(*args, **kwargs):
            result = self.status(*args, **kwargs)
            if self.cli.call_count == 2:
                self.path.write_bytes(b"concurrent")
            return result

        self.cli.side_effect = race
        with self.assertRaises(FileExistsError):
            fleet_transport.verify(HOST)
        self.assertEqual(self.path.read_bytes(), b"concurrent")
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_reject_invalid_peer_metadata_and_conflicts_before_saving(self):
        for field, invalid in {
            "ID": [None, "", 42, "nMac", "unsafe\n", "x;exit"],
            "DNSName": ["alpha.other.net.", None, "alpha", "mac.example.ts.net."],
            "TailscaleIPs": [None, [], "100.64.0.1", ["100.64.0.1", "192.168.1.1"],
                             ["100.64.0.9"], ["host"], ["127.0.0.1"], [V6 + "%en0"],
                             ["100.64.0.1", "100.64.0.2"]],
            "sshHostKeys": [None, [], "ssh-ed25519", [keys.PUBLIC, keys.OTHER], ["ssh-rsa x"],
                            [keys.PUBLIC + "\n"], [keys.OTHER + "\n" + keys.PUBLIC], ["ssh-ed25519 x"]],
            "InNetworkMap": [False, None], "Expired": [True], "ShareeNode": [True],
            "AltSharerUserID": [8],
        }.items():
            for value in invalid:
                with self.subTest(field=field, value=value), patch.dict(self.node, {field: value}):
                    with self.assertRaises(ValueError):
                        fleet_transport.verify(HOST)
        for conflict in ({"ID": ID}, {"DNSName": "ALPHA.other.net."}, {"TailscaleIPs": [V6]}):
            with patch.dict(self.data["Peer"], {"nodekey:other": conflict}), self.assertRaises(ValueError):
                fleet_transport.verify(HOST)
        self.input.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_tampered_pin_permissions_entries_and_symlinks_are_rejected(self):
        target = fleet_transport.verify(HOST)
        self.path.chmod(0o644)
        with self.assertRaises(ValueError):
            fleet_transport.verify(HOST)
        self.path.chmod(0o600)
        self.path.write_bytes(target.pin(HOST) + b"* ssh-ed25519 extra\n")
        with self.assertRaises(ValueError):
            peer.resolve(HOST)
        self.path.unlink()
        self.path.symlink_to(self.root / "missing")
        with self.assertRaises(ValueError):
            fleet_transport.verify(HOST)
        self.input.assert_not_called()

    def test_unsafe_state_directory_and_non_mac_are_rejected(self):
        with patch.object(sys, "platform", "linux"), self.assertRaises(ValueError):
            fleet_transport.verify(HOST)
        for host in ("eksys", "a\n", "bad.name", "x/other", "-option"):
            with self.assertRaises(ValueError):
                fleet_transport.verify(host)
        with patch.dict(os.environ, XDG_STATE_HOME=str(self.root / "%h")), self.assertRaises(ValueError):
            fleet_transport.verify(HOST)
        self.cli.assert_not_called()

    def test_cli_fallback_and_transient_discovery_errors(self):
        self.app.unlink()
        with patch.object(peer.shutil, "which", return_value=None), self.assertRaisesRegex(ValueError, "CLI"):
            fleet_transport.verify(HOST)
        with patch.object(peer.shutil, "which", return_value="/test/bin/tailscale"):
            fleet_transport.verify(HOST)
            self.assertEqual(self.cli.call_args.args[0][0], "/test/bin/tailscale")
            self.data["BackendState"] = "Starting"
            with self.assertRaises(fleet_transport.Disconnected):
                peer.resolve(HOST)
            for error in (subprocess.TimeoutExpired("tailscale", 10), subprocess.CalledProcessError(1, [])):
                self.cli.side_effect = error
                with self.assertRaises(fleet_transport.Disconnected):
                    peer.resolve(HOST)

    def test_malformed_and_duplicate_status_fields_stop_discovery(self):
        self.cli.side_effect = None
        for raw in (b"malformed", b"{}", b'{"Peer": {}, "Peer": {}}', b"null", b"[]"):
            self.cli.return_value = subprocess.CompletedProcess([], 0, raw)
            with self.assertRaises(ValueError):
                fleet_transport.verify(HOST)
        self.input.assert_not_called()

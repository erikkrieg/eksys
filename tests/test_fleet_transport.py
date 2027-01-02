"""Substitute a disposable local shell for SSH. Never run an actual deploy handler."""

from contextlib import ExitStack, redirect_stderr
import io
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from scripts import fleet_transport as transport


RUN_SHELL = subprocess.run
DARWIN = sys.platform == "darwin"
HOST = "alpha"
COMMIT = "a" * 64
SYSTEM = "/nix/store/" + "b" * 32 + "-nixos-system-alpha-26.11"
SEED = b"\x00private seed\xff\r\n"
FILES = {
    "scripts/nix.sh", "scripts/activate.sh", "scripts/fleet.py", "scripts/fleet_keys.py",
    "scripts/fleet_seed.py", "scripts/fleet_deploy.py", "scripts/fleet_transport.py", "flake.lock",
}


class TransportTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.temp = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.repo = self.temp / "checkout"
        (self.repo / "scripts").mkdir(parents=True)
        for name in FILES:
            (self.repo / name).write_text("placeholder")
        (self.repo / "scripts/nix.sh").write_text("""
            case "$2" in
                seed) cat ;;
                apply) exit 0 ;;
                *) printf '%s\\n' "$@" ;;
            esac
        """)
        (self.repo / "scripts/private.json").write_bytes(SEED)
        self.marker = self.temp / "NIXOS"
        self.marker.touch()
        self.hostname = HOST
        stack.enter_context(patch.object(transport, "ROOT", self.repo))
        stack.enter_context(patch.object(sys, "platform", "darwin"))
        self.ssh = stack.enter_context(patch.object(subprocess, "run", side_effect=self.shell))

    def shell(self, argv, **opts):
        # Execute the remote Bash fragment only. Replace its identity probes
        # and relocate every directory, including cleanup, inside this test.
        self.assertEqual(argv[:3], ["/usr/bin/ssh", "-F", "/dev/null"])
        self.assertEqual(argv[-3:-1], ["--", HOST])
        self.assertTrue(opts["check"])
        command = shlex.split(argv[-1])
        self.assertEqual(command[:2], ["bash", "-ceu"])
        self.assertEqual(command[3:5], ["deploy", HOST])
        self.assertRegex(command[5], r"^/tmp/eksys-deploy-[0-9a-f]{32}$")
        self.directory = self.temp / Path(command[5]).name
        command[5] = str(self.directory)
        command[2] = command[2].replace("/etc/NIXOS", "NIXOS").replace("$(hostname -s)", self.hostname)
        if DARWIN:
            command[2] = command[2].replace("stat -c %a --", "stat -f %Lp")
        return RUN_SHELL(command, cwd=self.temp, input=opts["input"] or b"",
                         capture_output=True, check=True)

    def test_public_allowlist_and_separate_seed_and_terminal_streams(self):
        with patch.dict(os.environ, GH_TOKEN="private-token"), patch.object(os, "isatty", return_value=True):
            with transport.helper(HOST) as remote:
                self.assertEqual(self.directory.stat().st_mode & 0o777, 0o700)
                self.assertEqual(remote("status"), b"deploy-remote\nstatus\nalpha\n")
                self.assertEqual(remote("seed", data=SEED), SEED)
                self.assertIsNone(remote("apply", "seed-" + COMMIT, COMMIT, tty=True))
                self.assertEqual(remote("finish", COMMIT),
                                 f"deploy-remote\nfinish\nalpha\n{COMMIT}\n".encode())
        self.assertFalse(self.directory.exists())
        create, upload, status, seed, apply, finish, cleanup = self.ssh.call_args_list
        payload = upload.kwargs["input"]
        self.assertNotIn(SEED, payload)
        with tarfile.open(fileobj=io.BytesIO(payload)) as archive:
            self.assertEqual(set(archive.getnames()), FILES)
            self.assertTrue(all(item.isfile() and item.mode == 0o600 for item in archive))
        for call in self.ssh.call_args_list:
            argv = call.args[0]
            self.assertIn("StrictHostKeyChecking=yes", argv)
            self.assertIn("ClearAllForwardings=yes", argv)
            self.assertIn("-a", argv)
            self.assertNotIn("private seed", str(argv))
            self.assertNotIn("GH_TOKEN", call.kwargs["env"])
        for call in (create, status, finish, cleanup):
            self.assertIn("-n", call.args[0])
            self.assertEqual(call.kwargs["stdin"], subprocess.DEVNULL)
        for call in (seed, upload):
            self.assertIn("-T", call.args[0])
            self.assertNotIn("-n", call.args[0])
            self.assertEqual(call.kwargs["stdout"], subprocess.PIPE)
        self.assertEqual(seed.kwargs["input"], SEED)
        self.assertIn("-t", apply.args[0])
        self.assertNotIn("-n", apply.args[0])
        for key in ("stdin", "stdout", "input", "timeout"):
            self.assertIsNone(apply.kwargs.get(key))

    def test_only_admin_mac_named_servers_and_regular_public_files(self):
        for host in ("eksys", "-oProxyCommand=bad", "a;b", "a.b", "a\n", "user@a"):
            with self.assertRaises(ValueError), transport.helper(host):
                self.fail()
        with patch.object(sys, "platform", "linux"), self.assertRaises(ValueError), transport.helper(HOST):
            self.fail()
        source = self.repo / "scripts/fleet.py"
        source.unlink()
        source.symlink_to("private.json")
        with self.assertRaises(ValueError), transport.helper(HOST):
            self.fail()
        self.ssh.assert_not_called()

    def test_wrong_hostname_or_non_nixos_stops_before_upload(self):
        self.hostname = "elsewhere"
        with self.assertRaises(subprocess.CalledProcessError), transport.helper(HOST):
            self.fail()
        self.hostname = HOST
        self.marker.unlink()
        with self.assertRaises(subprocess.CalledProcessError), transport.helper(HOST):
            self.fail()
        self.assertEqual(self.ssh.call_count, 2)
        self.assertTrue(all(call.kwargs["input"] is None for call in self.ssh.call_args_list))
        self.assertFalse(self.directory.exists())

    def test_invalid_actions_arguments_and_mixed_streams_never_reach_ssh(self):
        with transport.helper(HOST) as remote, patch.object(os, "isatty", return_value=False):
            for arg in ("", "previous", "a" * 63, "main;exit", "seed-foo", SYSTEM, SYSTEM + "/../bin", None):
                with self.assertRaises(ValueError):
                    remote("finish", arg)
            for action, options in (
                ("post", {}), ("apply", {}), ("apply", {"tty": True}),
                ("apply", {"tty": True, "data": SEED}), ("status", {"tty": True}),
                ("seed", {}), ("seed", {"data": "text"}), ("status", {"data": SEED}),
            ):
                with self.assertRaises(ValueError):
                    remote(action, **options)
            self.assertEqual(self.ssh.call_count, 2)

    def test_failed_extraction_and_remote_action_are_cleaned_up(self):
        with patch.object(transport, "bundle", return_value=b"invalid tar"):
            with self.assertRaises(subprocess.CalledProcessError), transport.helper(HOST):
                self.fail()
        self.assertFalse(self.directory.exists())
        (self.repo / "scripts/nix.sh").write_text("exit 23")
        with self.assertRaises(subprocess.CalledProcessError) as failure, transport.helper(HOST) as remote:
            remote("status")
        self.assertEqual(failure.exception.returncode, 23)
        self.assertFalse(self.directory.exists())

    def test_cleanup_never_removes_a_preexisting_directory(self):
        name = "c" * 32
        existing = self.temp / ("eksys-deploy-" + name)
        existing.mkdir(mode=0o700)
        with patch.object(transport.secrets, "token_hex", return_value=name):
            with self.assertRaises(subprocess.CalledProcessError), transport.helper(HOST):
                self.fail()
        self.assertTrue(existing.exists())
        self.assertEqual(self.ssh.call_count, 1)

    def test_unsafe_cleanup_stops_and_preserves_an_earlier_error(self):
        output = io.StringIO()
        with redirect_stderr(output):
            with self.assertRaises(subprocess.CalledProcessError), transport.helper(HOST):
                self.directory.chmod(0o755)
            self.assertTrue(self.directory.exists())
            with self.assertRaisesRegex(ValueError, "original failure"), transport.helper(HOST):
                self.directory.chmod(0o755)
                raise ValueError("original failure")
        self.assertEqual(output.getvalue().count("Could not remove"), 2)

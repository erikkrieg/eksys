"""Isolated deployment transactions. No Nix, sudo, systemd, sockets or SSH."""

from contextlib import redirect_stderr
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from scripts import fleet_trial as trial


SECRET = b"b" * 64
ATTEMPT = hashlib.sha256(SECRET).hexdigest()
KEY_BLOB = b"\0\0\0\x0bssh-ed25519\0\0\0\x20" + b"x" * 32
FINGERPRINT = "SHA256:" + base64.b64encode(hashlib.sha256(KEY_BLOB).digest()).decode().rstrip("=")


class TrialTests(unittest.TestCase):
    def mock(self, obj, name, *args, **kwargs):
        change = patch.object(obj, name, *args, **kwargs)
        self.addCleanup(change.stop)
        return change.start()

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.addCleanup(os.umask, os.umask(0o077))
        errors = redirect_stderr(io.StringIO())
        errors.__enter__()
        self.addCleanup(errors.__exit__, None, None, None)
        for name in ("STATE", "ROOTS", "KEY_DIR", "PUBLIC_DIR", "RUNNING", "PROFILE", "BOOT_ID", "CGROUP"):
            self.mock(trial, name, root / name)
        self.mock(trial, "ROOT", os.getuid())
        self.mock(trial, "STORE", re.escape(str(root)) + r"/[0-9a-z]{32}-")
        self.mock(trial, "WORKER", root / ("c" * 32 + "-fleet_trial.py"))
        self.mock(trial.grp, "getgrnam", return_value=SimpleNamespace(gr_gid=os.getgid()))
        self.mock(trial.socket, "gethostname", return_value="node")
        self.mock(trial.socket, "socket")
        self.mock(trial, "FETCH_SOCKET", SimpleNamespace(lstat=lambda: SimpleNamespace(st_mode=stat.S_IFSOCK)))
        self.mock(trial, "DEPLOY_SOCKET", SimpleNamespace(lstat=lambda: SimpleNamespace(st_mode=stat.S_IFSOCK)))
        trial.WORKER.touch()
        trial.BOOT_ID.write_text("same-boot")
        self.old = str(root / ("a" * 32 + "-nixos-system-node-1"))
        self.new = str(root / ("b" * 32 + "-nixos-system-node-2"))
        Path(self.old).mkdir()
        self.bin = Path(self.new) / "sw/bin"
        self.bin.mkdir(parents=True)
        (self.bin / "python3").symlink_to(sys.executable)
        (self.bin / "fleet-health").touch()
        trial.RUNNING.symlink_to(self.old)
        trial.PROFILE.symlink_to(self.old)
        self.args = ["node", ATTEMPT, "d" * 64, "e" * 64, self.old, self.new, "first"]
        self.receipt = trial.STATE / "receipt.json"
        self.commands = []
        self.actions = []
        self.failed = set()
        self.timed_out = set()
        self.provision = self.create_fixture_key
        self.clock = 1
        self.wait = self.confirm
        self.unit_active = False
        self.health = [b"active"] * len(trial.HEALTH_UNITS)
        self.access = [b"active"] * len(trial.ACCESS_UNITS)
        self.mock(trial, "now", side_effect=lambda: self.clock)
        self.mock(trial.time, "sleep", side_effect=lambda _: self.wait())
        self.mock(trial.subprocess, "run", side_effect=self.command)

    def create_fixture_key(self):
        trial.KEY_DIR.mkdir(mode=0o700)
        (trial.KEY_DIR / "id_ed25519").write_bytes(b"fixture for origin check")
        trial.PUBLIC_DIR.mkdir()
        trial.PUBLIC_DIR.chmod(0o755)
        public = trial.PUBLIC_DIR / "id_ed25519.pub"
        public.write_bytes(b"ssh-ed25519 " + base64.b64encode(KEY_BLOB) + b"\n")
        public.chmod(0o644)

    def command(self, argv, **kwargs):
        self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual(kwargs["cwd"], "/")
        self.assertEqual(kwargs["env"]["PATH"], str(self.bin))
        self.assertEqual(kwargs["env"]["NIXOS_REBUILD_NO_SYSTEMD_RUN"], "1")
        self.assertNotIn("SSH_AUTH_SOCK", kwargs["env"])
        self.assertGreater(kwargs["timeout"], 0)
        self.assertEqual(Path(argv[0]).parent, self.bin)
        self.commands.append(argv)
        result = SimpleNamespace(stdout=None)
        if argv[0].endswith("/systemd-run"):
            self.assertIn("--property=KillMode=control-group", argv)
            self.assertIn("--service-type=exec", argv)
            self.assertTrue(any(s.startswith("--property=RuntimeMaxSec=") for s in argv))
            self.assertFalse(set(argv) & {"--scope", "--pipe", "--pty"})
            args = argv[argv.index("--") + 1:]
            self.assertEqual(args[:3], [str(self.bin / "python3"), "-IB", str(trial.WORKER)])
            if args[3] == "_phase":
                self.assertFalse(self.unit_active, "Launched a rebuild before the previous service stopped")
                trial.run_phase(*args[4:])
            else:
                self.assertEqual(args[3:], ["_watch", ATTEMPT])
                self.assertFalse(trial.read_receipt())
                self.assertIn("--property=Restart=on-failure", argv)
                self.assertIn("--property=WatchdogSignal=SIGKILL", argv)
                self.assertIn(f"--property=WatchdogSec={trial.WATCHDOG_TIMEOUT}s", argv)
        elif argv[0].endswith("/nixos-rebuild"):
            self.assertEqual(argv[2], "--store-path")
            self.assertIn(argv[1], ("test", "boot"))
            self.assertIn(argv[3], (self.old, self.new))
            self.assertTrue(all((trial.ROOTS / (ATTEMPT + "-" + n)).exists()
                                for n in ("old", "new", "worker")))
            action = (argv[1], argv[3])
            self.actions.append(action)
            if action in self.timed_out:
                raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
            link = trial.RUNNING if argv[1] == "test" else trial.PROFILE
            link.unlink()
            link.symlink_to(argv[3])
            if action == ("test", self.new):
                self.provision()
            if action in self.failed:
                raise subprocess.CalledProcessError(4, argv)
        elif argv[0].endswith("/systemctl"):
            if argv[1] == "show":
                result.stdout = b"active" if self.unit_active else b"inactive"
            elif argv[1] == "stop":
                self.unit_active = False
            elif argv[2:] == list(trial.ACCESS_UNITS):
                result.stdout = b"\n".join(self.access)
            else:
                signed = ["eksys-deploy.socket"] if "approval" in trial.read_receipt() else []
                self.assertEqual(argv[1:], ["is-active", *trial.HEALTH_UNITS, *signed])
                result.stdout = b"\n".join(self.health)
        else:
            self.assertEqual(argv[0], str(self.bin / "fleet-health"))
        return result

    def confirm(self):
        self.assertEqual(trial.read_receipt()["phase"], "waiting")
        self.mock(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(SECRET)))
        trial.main(["confirm", "node", ATTEMPT])

    def expire(self):
        self.clock = trial.read_receipt()["deadline"]

    def run_trial(self):
        trial.main(["start", *self.args])
        self.assertEqual(trial.read_receipt()["phase"], "starting")
        self.assertEqual(self.actions, [])
        trial.watch(ATTEMPT)
        return trial.read_receipt()

    def test_signed_approval_binds_the_proof_and_survives_a_long_activation(self):
        approval = "a" * 64
        clock = self.mock(trial.time, "time", return_value=500)
        self.health.append(b"active")
        def confirm_signed():
            clock.return_value = 900  # The original start window has closed.
            before = trial.read_receipt()
            self.assertEqual(before["approval"], approval)
            for other in (None, "c" * 64):
                with self.assertRaisesRegex(ValueError, "no longer awaiting"):
                    trial.confirm("node", ATTEMPT, SECRET, other)
            self.assertEqual(trial.read_receipt(), before)
            self.mock(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(SECRET)))
            trial.main(["signed-confirm", "node", ATTEMPT, approval])
        self.wait = confirm_signed
        trial.main(["signed-start", *self.args, "none", "800", approval])
        trial.watch(ATTEMPT)
        self.assertEqual(trial.read_receipt()["phase"], "committed")
        self.assertEqual(self.actions, [("test", self.new), ("boot", self.new)])
        self.assertNotIn(SECRET, self.receipt.read_bytes())

    def test_signed_start_rechecks_previous_receipt_and_expiry_under_lock(self):
        self.mock(trial.time, "time", return_value=500)
        approval = "a" * 64
        for parent, expiry in (("committed-" + ATTEMPT, "800"), ("none", "500"), ("none", "861")):
            with self.assertRaisesRegex(ValueError, "stale"):
                trial.main(["signed-start", *self.args, parent, expiry, approval])
        self.assertFalse(self.receipt.exists() or self.commands)
        self.health.append(b"active")
        self.wait = self.expire
        trial.main(["signed-start", *self.args, "none", "800", approval])
        trial.watch(ATTEMPT)
        self.assertEqual(trial.read_receipt()["phase"], "reverted")
        self.assertEqual(trial.paths(), (self.old, self.old))
        with self.assertRaisesRegex(ValueError, "stale"):
            trial.main(["signed-start", *self.args, "none", "800", approval])

    def test_signed_trial_rolls_back_without_a_usable_confirmation_socket(self):
        self.mock(trial.time, "time", return_value=500)
        self.health.append(b"active")
        self.mock(trial, "DEPLOY_SOCKET", Path(self.old) / "missing")
        trial.main(["signed-start", *self.args, "none", "800", "a" * 64])
        trial.watch(ATTEMPT)
        self.assertEqual(trial.read_receipt()["phase"], "reverted")
        self.assertEqual(self.actions, [("test", self.new), ("test", self.old)])

    def test_unpaired_legacy_worker_command_cannot_start_after_pairing(self):
        trial.directory(trial.STATE)
        (trial.STATE / "mac.der").touch()
        with self.assertRaisesRegex(ValueError, "signed Mac"):
            trial.main(["start", *self.args])
        self.assertFalse(self.receipt.exists() or self.commands)

    def test_detached_trial_then_boot_once_after_fresh_confirmation(self):
        row = self.run_trial()
        self.assertEqual(row["phase"], "committed")
        self.assertEqual(row["fingerprint"], FINGERPRINT)
        self.assertEqual(self.actions, [("test", self.new), ("boot", self.new)])
        self.assertEqual(trial.paths(), (self.new, self.new))
        self.assertEqual(stat.S_IMODE(self.receipt.stat().st_mode), 0o640)
        self.assertEqual(stat.S_IMODE(trial.STATE.stat().st_mode), 0o711)
        self.assertNotIn(SECRET, self.receipt.read_bytes())
        self.assertNotIn(SECRET.decode(), repr(self.commands))
        self.assertEqual(list(trial.ROOTS.iterdir()), [])
        with self.assertRaises(ValueError):
            trial.confirm("node", ATTEMPT, SECRET)
        trial.watch(ATTEMPT)
        self.assertEqual(len(self.actions), 2)

    def test_lost_ssh_before_receipt_never_authorizes_a_trial(self):
        with patch.object(trial, "record", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                trial.start(*self.args)
        trial.watch(ATTEMPT)
        self.assertIsNone(trial.read_receipt())
        self.assertEqual(self.actions, [])
        self.assertEqual(list(trial.ROOTS.iterdir()), [])

    def test_passwordless_probe_has_distinct_exit_and_never_touches_state(self):
        self.mock(sys, "stdin", SimpleNamespace(buffer=io.BytesIO()))
        with self.assertRaises(SystemExit) as raised:
            trial.main(["confirm", "node", ATTEMPT])
        self.assertEqual(raised.exception.code, 65)
        self.assertFalse(trial.STATE.exists())
        self.assertFalse(self.commands)

    def test_stale_start_cannot_extend_activation_deadline(self):
        trial.start(*self.args)
        self.expire()
        trial.watch(ATTEMPT)
        self.assertEqual(trial.read_receipt()["phase"], "reverted")
        self.assertEqual(self.actions, [])

    def test_wrong_success_baseline_prevents_automatic_retry(self):
        self.run_trial()
        trial.RUNNING.unlink()
        trial.PROFILE.unlink()
        trial.RUNNING.symlink_to(self.old)
        trial.PROFILE.symlink_to(self.old)
        with self.assertRaisesRegex(ValueError, "no longer matches"):
            trial.start("node", "f" * 64, *self.args[2:-1], "update")

    def test_wrong_host_or_secret_and_expired_confirmation_cannot_extend_trial(self):
        def rejected():
            waiting = trial.read_receipt()
            for host, secret in (("elsewhere", SECRET), ("node", b"e" * 64), ("node", SECRET + b"\n")):
                with self.assertRaises(ValueError):
                    trial.confirm(host, ATTEMPT, secret)
            self.expire()
            with self.assertRaises(ValueError):
                trial.confirm("node", ATTEMPT, SECRET)
            self.assertEqual(trial.read_receipt(), waiting)
        self.wait = rejected
        row = self.run_trial()
        self.assertEqual((row["phase"], row["reason"]), ("reverted", "timeout"))
        self.assertEqual(self.actions, [("test", self.new), ("test", self.old)])
        self.assertEqual(trial.paths(), (self.old, self.old))

    def test_confirmation_winning_the_race_has_a_separate_save_deadline(self):
        def on_deadline():
            self.clock = trial.read_receipt()["deadline"] - 1
            self.confirm()
            self.clock += 1
        self.wait = on_deadline
        self.assertEqual(self.run_trial()["phase"], "committed")

    def test_test_failure_after_live_change_is_not_success(self):
        self.failed.add(("test", self.new))
        self.assertEqual(self.run_trial()["phase"], "reverted")
        self.assertEqual(self.actions, [("test", self.new), ("test", self.old)])

    def test_missing_service_reverts_before_requesting_confirmation(self):
        self.health[1] = b"inactive"
        self.assertEqual(self.run_trial()["phase"], "reverted")
        self.assertEqual(self.actions, [("test", self.new), ("test", self.old)])

    def test_transient_tailnet_startup_is_rechecked_before_waiting(self):
        calls = []
        def command(row, name, *args, **options):
            if name == "fleet-health":
                calls.append(row["phase"])
                if len(calls) == 1:
                    raise subprocess.CalledProcessError(1, name)
            return normal(row, name, *args, **options)
        normal = trial.command
        def wait():
            if trial.read_receipt()["phase"] == "testing":
                self.clock += 2_000_000_000
            else:
                self.assertEqual(trial.read_receipt()["deadline"], trial.until(trial.CONFIRM_TIMEOUT))
                self.confirm()
        self.wait = wait
        with patch.object(trial, "command", side_effect=command):
            self.assertEqual(self.run_trial()["phase"], "committed")
        self.assertEqual(calls, ["testing", "testing", "saving"])

    def test_restored_links_without_remote_access_require_review(self):
        self.wait = self.expire
        self.access[0] = b"inactive"
        self.assertEqual(self.run_trial()["phase"], "review")
        self.assertEqual(trial.paths(), (self.old, self.old))

    def test_supervisor_keepalive_uses_the_systemd_notification_socket(self):
        with patch.dict(os.environ, NOTIFY_SOCKET="@fixture"):
            self.assertEqual(self.run_trial()["phase"], "committed")
        client = trial.socket.socket.return_value.__enter__.return_value
        client.sendto.assert_called_with(b"WATCHDOG=1", "\0fixture")

    def test_partial_boot_failure_restores_boot_selection_and_access(self):
        self.failed.add(("boot", self.new))
        self.assertEqual(self.run_trial()["phase"], "reverted")
        self.assertEqual(self.actions, [("test", self.new), ("boot", self.new),
                                        ("test", self.old), ("boot", self.old)])
        self.assertEqual(trial.paths(), (self.old, self.old))

    def test_hung_boot_repair_does_not_prevent_restoring_live_access(self):
        self.failed.add(("boot", self.new))
        self.timed_out.add(("boot", self.old))
        self.assertEqual(self.run_trial()["phase"], "review")
        self.assertEqual(self.actions[-2:], [("test", self.old), ("boot", self.old)])
        self.assertEqual(trial.paths(), (self.old, self.new))

    def test_known_live_failure_still_attempts_boot_repair(self):
        self.failed.update({("boot", self.new), ("test", self.old)})
        self.assertEqual(self.run_trial()["phase"], "review")
        self.assertEqual(self.actions[-2:], [("test", self.old), ("boot", self.old)])
        self.assertEqual(trial.paths(), (self.old, self.old))

    def test_timed_out_live_restoration_does_not_start_overlapping_boot_work(self):
        self.failed.add(("boot", self.new))
        self.timed_out.add(("test", self.old))
        self.assertEqual(self.run_trial()["phase"], "review")
        self.assertNotIn(("boot", self.old), self.actions)

    def test_failed_recovery_preserves_roots_and_requires_review_even_if_both_links_match(self):
        self.failed.update({("boot", self.new), ("boot", self.old)})
        self.assertEqual(self.run_trial()["phase"], "review")
        self.assertEqual(trial.paths(), (self.old, self.old))
        self.assertEqual(len(list(trial.ROOTS.iterdir())), 3)
        with self.assertRaises(ValueError):
            trial.start("node", "f" * 64, *self.args[2:])

    def test_no_exit_status_replaces_a_durable_receipt(self):
        trial.start(*self.args)
        with patch.object(trial, "launch", return_value=None):
            trial.watch(ATTEMPT)
        self.assertEqual(trial.read_receipt()["phase"], "review")

    def test_restart_during_activation_fences_hung_cgroup_before_recovery(self):
        trial.start(*self.args)
        trial.record(trial.read_receipt(), "testing", 30)
        self.unit_active = True
        trial.watch(ATTEMPT)
        self.assertFalse(self.unit_active)
        self.assertEqual(self.actions, [("test", self.old)])
        self.assertEqual(trial.read_receipt()["phase"], "reverted")

    def test_hung_trial_is_stopped_at_activation_deadline(self):
        launch = trial.launch
        def hanging(row, label, timeout, *args):
            if label == "trial":
                self.unit_active = True
                return
            launch(row, label, timeout, *args)
        self.wait = self.expire
        with patch.object(trial, "launch", side_effect=hanging):
            self.assertEqual(self.run_trial()["phase"], "reverted")
        self.assertFalse(self.unit_active)
        self.assertEqual(self.actions, [("test", self.old)])

    def test_delayed_service_must_be_fenced_after_phase_invalidation(self):
        trial.start(*self.args)
        trial.record(trial.read_receipt(), "testing", 10)
        stop = trial.stop
        seen = []
        def delayed(row, label):
            seen.append(row["phase"])
            stop(row, label)
            if row["phase"] == "testing":
                self.unit_active = True
            else:
                with self.assertRaises(ValueError):
                    trial.run_phase(ATTEMPT, "testing")
        with patch.object(trial, "stop", side_effect=delayed):
            trial.watch(ATTEMPT)
        self.assertEqual(seen, ["testing", "restoring"])
        self.assertEqual(self.actions, [("test", self.old)])
        self.assertEqual(trial.read_receipt()["phase"], "reverted")

    def test_never_start_recovery_while_a_cgroup_remains_populated(self):
        self.args[-1] = "update"
        trial.start(*self.args)
        row = trial.record(trial.read_receipt(), "saving", 30)
        group = trial.CGROUP / trial.unit(row, "save")
        group.mkdir(parents=True)
        (group / "cgroup.events").write_text("populated 1\n")
        trial.watch(ATTEMPT)
        self.assertEqual(trial.read_receipt()["phase"], "review")
        self.assertEqual(self.actions, [])

    def test_duplicate_start_and_reboot_do_not_restart_trial(self):
        trial.start(*self.args)
        with self.assertRaises(ValueError):
            trial.start(*self.args)
        trial.BOOT_ID.write_text("another-boot")
        trial.watch(ATTEMPT)
        self.assertEqual(trial.read_receipt()["phase"], "review")
        self.assertFalse(self.actions)

    def test_first_retry_only_accepts_the_retained_key(self):
        key = trial.KEY_DIR / "id_ed25519"
        self.wait = self.expire
        row = self.run_trial()
        self.assertTrue(trial.allows_retry(row, "node", self.old))
        self.assertFalse(trial.allows_retry(row, "node", self.new))
        self.assertNotIn(key.read_bytes(), self.receipt.read_bytes())
        args = ["node", "f" * 64, *self.args[2:]]
        key.write_bytes(b"replaced")
        with self.assertRaises(ValueError):
            trial.start(*args)
        key.write_bytes(b"fixture for origin check")
        with patch.object(trial, "launch"):
            trial.start(*args)
        self.assertEqual(trial.read_receipt()["phase"], "starting")

    def test_missing_persistent_key_cannot_enter_waiting(self):
        self.provision = lambda: None
        row = self.run_trial()
        self.assertEqual((row["phase"], row["reason"], row.get("key")), ("reverted", "testing", None))

    def test_empty_key_directory_is_allowed_only_during_rollback(self):
        self.provision = lambda: trial.KEY_DIR.mkdir(mode=0o700)
        row = self.run_trial()
        self.assertEqual((row["phase"], row["reason"], row["key"]), ("reverted", "testing", "empty"))

    def test_symlinked_public_half_cannot_enter_waiting(self):
        def symlink():
            self.create_fixture_key()
            public = trial.PUBLIC_DIR / "id_ed25519.pub"
            public.unlink()
            public.symlink_to(trial.BOOT_ID)
        self.provision = symlink
        row = self.run_trial()
        self.assertEqual((row["phase"], row["reason"]), ("reverted", "testing"))

    def test_public_key_substitution_cannot_be_committed(self):
        def replace_public():
            public = trial.PUBLIC_DIR / "id_ed25519.pub"
            public.write_bytes(b"ssh-ed25519 " + base64.b64encode(KEY_BLOB[:-1] + b"y"))
            self.confirm()
        self.wait = replace_public
        row = self.run_trial()
        self.assertEqual((row["phase"], row["fingerprint"]), ("reverted", FINGERPRINT))
        self.assertNotIn(("boot", self.new), self.actions)

    def test_private_key_substitution_requires_review(self):
        def replace_private():
            (trial.KEY_DIR / "id_ed25519").write_bytes(b"changed after waiting")
            self.confirm()
        self.wait = replace_private
        self.assertEqual(self.run_trial()["phase"], "review")
        self.assertEqual(trial.paths(), (self.old, self.old))
        self.assertNotIn(("boot", self.new), self.actions)

    def test_key_digest_is_rechecked_after_boot_installation(self):
        rebuild = trial.rebuild
        def change_during_boot(row, operation, target):
            rebuild(row, operation, target)
            if (operation, target) == ("boot", "new"):
                (trial.KEY_DIR / "id_ed25519").write_bytes(b"changed during boot installation")
        with patch.object(trial, "rebuild", side_effect=change_during_boot):
            self.assertEqual(self.run_trial()["phase"], "review")
        self.assertEqual(self.actions[-2:], [("test", self.old), ("boot", self.old)])
        self.assertEqual(trial.paths(), (self.old, self.old))

    def test_unknown_key_or_symlinked_key_is_never_adopted(self):
        trial.KEY_DIR.mkdir(mode=0o700)
        key = trial.KEY_DIR / "id_ed25519"
        key.write_bytes(b"unexplained")
        with self.assertRaises(ValueError):
            trial.start(*self.args)
        key.unlink()
        key.symlink_to(trial.BOOT_ID)
        with self.assertRaises(OSError):
            trial.start(*self.args)
        self.assertFalse(self.commands)

    def test_rejects_wrong_host_output_unsafe_path_and_malformed_commit(self):
        for index, bad in ((0, "other"), (1, "bad"), (2, "-"), (3, ""), (4, self.new),
                           (5, self.new + "/../different"), (6, "skip")):
            args = self.args.copy()
            args[index] = bad
            with self.assertRaises(ValueError):
                trial.start(*args)
        self.assertFalse(self.commands)

    def test_rejects_untrusted_receipt_without_following_symlinks(self):
        trial.STATE.mkdir()
        self.receipt.symlink_to(trial.BOOT_ID)
        with self.assertRaises(OSError):
            trial.read_receipt()
        self.receipt.unlink()
        self.receipt.write_text(json.dumps({"phase": "committed"}))
        with self.assertRaises(ValueError):
            trial.read_receipt()
        self.receipt.unlink()
        trial.STATE.chmod(0o777)
        with self.assertRaises(ValueError):
            trial.read_receipt()


if __name__ == "__main__":
    unittest.main()

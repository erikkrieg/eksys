"""Exercise the root verifier in a private fake store, with disposable keys."""

import base64
from contextlib import redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from scripts import fleet_authorize as auth


OPENSSL = shutil.which("openssl")
SECRET = "9" * 64
ATTEMPT = hashlib.sha256(SECRET.encode()).hexdigest()


def encode(data):
    return base64.b64encode(data).decode("ascii")


class AuthorizationTests(unittest.TestCase):
    def mock(self, obj, name, *args, **kwargs):
        change = patch.object(obj, name, *args, **kwargs)
        self.addCleanup(change.stop)
        return change.start()

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.addCleanup(os.umask, os.umask(0o077))
        self.root = root = Path(temp.name).resolve()
        self.mock(auth, "ROOT", os.geteuid())
        self.mock(auth, "STATE", root / "state")
        self.mock(auth, "STORE", re.escape(str(root)) + r"/[0-9a-df-np-sv-z]{32}-")
        self.mock(auth.socket, "gethostname", return_value="node")
        self.now = int(time.time())
        self.clock = self.mock(auth.time, "time", return_value=self.now)
        self.pin = auth.STATE / "mac.der"
        self.receipt = auth.STATE / "receipt.json"
        self.result = root / "worker-result"
        self.worker = root / ("c" * 32 + "-fleet_trial.py")
        self.worker.write_text(
            "import hashlib, json, os, sys\n"
            f"with open({str(self.result)!r}, 'w') as stream:\n"
            "    json.dump([sys.argv, hashlib.sha256(sys.stdin.buffer.read()).hexdigest(), "
            "os.getenv('LEAK_TEST')], stream)\n"
            "print('must not appear in the response')\n")
        self.worker.chmod(0o444)
        self.system = root / ("b" * 32 + "-nixos-system-node-2")
        binary = self.system / "sw/bin/python3"
        binary.parent.mkdir(parents=True)
        binary.symlink_to(sys.executable)
        self.system.chmod(0o555)
        self.addCleanup(self.system.chmod, 0o700)
        self.message = dict(purpose="eksys-deploy-v1", host="node", kind="update",
                            old=str(root / ("a" * 32 + "-nixos-system-node-1")), system=str(self.system),
                            attempt=ATTEMPT, revision="d" * 64, identity="e" * 64,
                            worker=hashlib.sha256(self.worker.read_bytes()).hexdigest(),
                            predecessor="committed-" + "f" * 64, expires=self.now + 300)
        self.packet = dict(message=self.message, worker=str(self.worker), proof=None,
                           public=encode(auth.P256 + bytes(64)), signature=encode(bytes(70)))

    def canonical(self):
        return json.dumps(self.message, separators=(",", ":"), sort_keys=True).encode("ascii")

    def approval(self):
        return hashlib.sha256(self.canonical()).hexdigest()

    def run_request(self, mode="serve", **overrides):
        raw = json.dumps(dict(self.packet, **overrides)).encode()
        with redirect_stdout(io.StringIO()) as output:
            auth.authorize(OPENSSL or "/unused", mode, io.BytesIO(raw))
        self.assertEqual(output.getvalue(), "ok\n")

    def pin_key(self):
        auth.check_pin(base64.b64decode(self.packet["public"]), True)

    def receipt_data(self):
        record = dict(self.message, phase="waiting", approval=self.approval())
        record["new"] = record.pop("system")
        return record

    def write_receipt(self, **overrides):
        self.receipt.write_text(json.dumps(dict(self.receipt_data(), **overrides)))
        self.receipt.chmod(0o640)

    def test_reject_invalid_or_ambiguous_requests_before_dispatch(self):
        raw = json.dumps(self.packet).encode()
        for data in (b"", b"[]", raw + raw, raw.ljust(4097), raw.replace(b'"kind":', b'"kind":"first","kind":'),
                     raw.replace(b'"public":', b'"public":"","public":'), b"\xff"):
            with self.subTest(data=data[:16]), self.assertRaises(ValueError):
                auth.request(io.BytesIO(data))
        for bad in (dict(pair=True), dict(signature="invalid"), dict(public=encode(bytes(91))),
                    dict(public=self.packet["public"] + "="), dict(worker="/tmp/fleet_trial.py"),
                    dict(worker=str(self.worker) + "/../fleet_trial.py"), dict(proof="8" * 64),
                    dict(proof=None, message=[]), dict(message={"host": "node"})):
            with self.subTest(fields=list(bad)), self.assertRaises(ValueError):
                self.run_request("pair", **bad)
        for bad in (dict(extra="x"), dict(host="other"), dict(revision="A" * 64), dict(identity=[]),
                    dict(worker=True), dict(predecessor="committed"), dict(purpose="other"), dict(kind="pair"),
                    dict(system=self.message["old"]), dict(old=self.message["old"].replace("node", "other")),
                    dict(system=str(self.system) + "/child"), dict(expires=True), dict(expires=self.now),
                    dict(expires=self.now + 361), dict(expires=float(self.now + 5))):
            with self.subTest(fields=list(bad)), self.assertRaises(ValueError):
                self.run_request("pair", message=dict(self.message, **bad))
        self.assertFalse(auth.STATE.exists())

    def test_socket_cannot_pair_or_accept_untrusted_state(self):
        with self.assertRaises((OSError, ValueError)):
            self.run_request()
        self.assertFalse(auth.STATE.exists())
        auth.STATE.mkdir()
        auth.STATE.chmod(0o711)
        with self.assertRaises((OSError, ValueError)):
            self.run_request()
        self.assertFalse(self.pin.exists())
        self.pin_key()
        for target, unsafe in ((auth.STATE, 0o777), (self.pin, 0o666)):
            mode = stat.S_IMODE(target.stat().st_mode)
            target.chmod(unsafe)
            with self.subTest(path=target.name), self.assertRaises(ValueError):
                self.run_request()
            target.chmod(mode)
        backup = self.pin.rename(self.root / "backup")
        self.pin.symlink_to(backup)
        for mode in ("serve", "pair"):
            with self.subTest(mode=mode), self.assertRaises((OSError, ValueError)):
                auth.check_pin(backup.read_bytes(), mode == "pair")
        self.assertTrue(self.pin.is_symlink())

    def test_reject_modified_worker_and_non_immutable_store_entries_before_pairing(self):
        self.mock(auth, "verify")
        for path, mode in ((self.worker, 0o644), (self.system, 0o755)):
            original = path.stat().st_mode
            path.chmod(mode)
            with self.assertRaises(ValueError):
                self.run_request("pair")
            path.chmod(original)
        with self.assertRaises(ValueError):
            self.run_request("pair", message=dict(self.message, worker="0" * 64))
        backup = self.worker.rename(self.root / "backup")
        self.worker.symlink_to(backup)
        with self.assertRaises(ValueError):
            self.run_request("pair")
        self.assertFalse(auth.STATE.exists())
        self.assertFalse(self.result.exists())

    def test_confirmation_needs_exact_waiting_receipt_and_never_pairs(self):
        self.mock(auth, "verify")
        with self.assertRaises(ValueError):
            self.run_request("pair", proof=SECRET)
        self.assertFalse(auth.STATE.exists())
        self.pin_key()
        with self.assertRaises((OSError, ValueError)):
            self.run_request(proof=SECRET)
        for bad in (dict(phase="committed"), dict(approval=None), dict(approval="1" * 64),
                    dict(host="other"), dict(attempt="a" * 64), dict(revision="b" * 64),
                    dict(kind="first"), dict(new=self.message["old"]), dict(identity="e" * 63)):
            self.write_receipt(**bad)
            with self.subTest(fields=list(bad)), self.assertRaises(ValueError):
                self.run_request(proof=SECRET)
        self.assertFalse(self.result.exists())

    def test_worker_failure_never_returns_success(self):
        self.pin_key()
        self.mock(auth, "verify")
        self.mock(auth.subprocess, "run", side_effect=subprocess.CalledProcessError(1, ["worker"]))
        with redirect_stdout(io.StringIO()) as output, self.assertRaises(subprocess.CalledProcessError):
            auth.authorize(OPENSSL or "/unused", "serve", io.BytesIO(json.dumps(self.packet).encode()))
        self.assertEqual(output.getvalue(), "")

    def sign(self):
        key = self.root / "test-key"
        subprocess.run([OPENSSL, "genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:prime256v1",
                        "-out", key], check=True)
        self.packet["public"] = encode(subprocess.check_output(
            [OPENSSL, "pkey", "-in", key, "-pubout", "-outform", "DER"]))
        self.packet["signature"] = encode(subprocess.check_output(
            [OPENSSL, "dgst", "-sha256", "-sign", key], input=self.canonical()))

    @unittest.skipUnless(OPENSSL, "needs OpenSSL for a real P-256 signature")
    def test_signature_pair_start_and_late_confirmation_with_an_isolated_worker(self):
        self.sign()
        with patch.dict(os.environ, LEAK_TEST="private"):
            self.run_request("pair")
            inode = self.pin.stat().st_ino
            self.run_request("pair")
            self.run_request()
            self.assertEqual(self.pin.stat().st_ino, inode)
            self.assertEqual(stat.S_IMODE(self.pin.stat().st_mode), 0o644)
            self.assertEqual(self.pin.read_bytes(), base64.b64decode(self.packet["public"]))
            self.assertEqual(json.loads(self.result.read_text()), [
                [str(self.worker), "signed-start", "node", ATTEMPT, self.message["revision"],
                 self.message["identity"], self.message["old"], str(self.system), "update",
                 self.message["predecessor"], str(self.message["expires"]), self.approval()],
                hashlib.sha256(b"").hexdigest(), None])
            self.clock.return_value = self.message["expires"] + 1
            with self.assertRaises(ValueError):
                self.run_request()
            self.write_receipt()
            self.run_request(proof=SECRET)
            self.assertEqual(json.loads(self.result.read_text()), [
                [str(self.worker), "signed-confirm", "node", ATTEMPT, self.approval()], ATTEMPT, None])

    @unittest.skipUnless(OPENSSL, "needs OpenSSL for a real P-256 signature")
    def test_correctly_shaped_forgery_and_changed_signer_fail_closed(self):
        self.sign()
        for bad in (dict(revision="a" * 64), dict(expires=self.now + 10), dict(predecessor="none"),
                    dict(identity="f" * 64), dict(attempt="4" * 64), dict(kind="first"), dict(worker="1" * 64)):
            with self.subTest(fields=list(bad)), self.assertRaisesRegex(ValueError, "signature"):
                self.run_request("pair", message=dict(self.message, **bad))
        self.assertFalse(auth.STATE.exists())
        self.pin_key()
        first = self.pin.read_bytes()
        self.sign()
        for mode in ("serve", "pair"):
            with self.subTest(mode=mode), self.assertRaisesRegex(ValueError, "paired key"):
                self.run_request(mode)
        self.assertEqual(self.pin.read_bytes(), first)
        self.assertFalse(self.result.exists())

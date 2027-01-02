"""Native checks. Only EKSYS_TOUCHID_TEST=1 creates a temporary key and requests Touch ID."""

import base64
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import time
import unittest


SOURCE = Path(__file__).resolve().parents[1] / "scripts/fleet_touchid.swift"


def request():
    fields = dict(
        purpose="eksys-deploy-v1", host="node", revision="0123456789abcdef" * 4,
        identity="a" * 64, attempt="b" * 64, worker="c" * 64, kind="update",
        old="/nix/store/" + "1" * 32 + "-nixos-system-node-old",
        system="/nix/store/" + "2" * 32 + "-nixos-system-node-new",
        predecessor="none", expires=int(time.time()) + 60,
    )
    return json.dumps(fields, sort_keys=True, separators=(",", ":")).encode()


@unittest.skipUnless(sys.platform == "darwin", "Requires the macOS frameworks")
class TouchIDTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if subprocess.run(["/usr/bin/xcode-select", "-p"], capture_output=True).returncode:
            raise unittest.SkipTest("Requires Xcode Command Line Tools")
        build = tempfile.TemporaryDirectory()
        cls.addClassCleanup(build.cleanup)
        cls.binary = Path(build.name) / "fleet-touchid"
        subprocess.run(["/usr/bin/xcrun", "swiftc", SOURCE, "-o", cls.binary], check=True)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.state = self.root / "private"
        self.state.mkdir(mode=0o700)
        self.key = self.state / "deploy-key.sealed"

    def invoke(self, operation, data=b"", *, success=False, state=None):
        result = subprocess.run([self.binary, operation, state or self.state],
                                input=data, capture_output=True, timeout=90)
        if success:
            self.assertEqual(result.returncode, 0, result.stderr.decode())
            self.assertEqual(result.stdout.count(b"\n"), 1)
            return base64.b64decode(result.stdout.rstrip(b"\n"), validate=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, b"")
        self.assertTrue(result.stderr)
        return result.stderr

    def test_no_implicit_creation(self):
        self.invoke("public")
        self.invoke("sign", request())
        self.assertFalse(self.key.exists())

    def test_reject_unsafe_paths_and_never_replace_bad_keys(self):
        alias = self.root / "alias"
        alias.symlink_to(self.state)
        self.invoke("init", state=alias)
        self.state.chmod(0o755)
        self.invoke("init")
        self.state.chmod(0o700)
        self.assertFalse(self.key.exists())
        self.key.symlink_to(self.root / "missing")
        self.invoke("init")
        self.assertTrue(self.key.is_symlink())
        self.key.unlink()
        self.key.write_bytes(b"corrupt")
        for mode in (0o644, 0o600):
            self.key.chmod(mode)
            self.invoke("init")
            self.assertEqual(self.key.read_bytes(), b"corrupt")

    def test_prompt_must_match_unambiguous_deployment_bytes(self):
        valid = request()
        self.assertIn(b"no saved", self.invoke("sign", valid))
        for invalid in (valid.replace(b"eksys-deploy-v1", b"something-else"),
                        valid.replace(b'"node"', b'"node\\napprove"'),
                        valid.replace(b"01234567", b"abcdefgh"),
                        b'{"host":"other",' + valid[1:], valid + b"\n", b"x" * 8193):
            with self.subTest(invalid=invalid[:40]):
                self.assertIn(b"request", self.invoke("sign", invalid))

    @unittest.skipUnless(os.getenv("EKSYS_TOUCHID_TEST") == "1", "Interactive Touch ID check")
    def test_one_touch_id_approval_signs_the_exact_request(self):
        public = self.invoke("init", success=True)
        self.assertEqual(stat.S_IMODE(self.key.stat().st_mode), 0o600)
        self.assertEqual(self.invoke("init", success=True), public)
        self.assertEqual(self.invoke("public", success=True), public)
        message = request()
        signature = self.invoke("sign", message, success=True)
        pem, sig = self.root / "public.pem", self.root / "signature.der"
        pem.write_bytes(b"-----BEGIN PUBLIC KEY-----\n" + base64.encodebytes(public)
                        + b"-----END PUBLIC KEY-----\n")
        sig.write_bytes(signature)
        command = ["/usr/bin/openssl", "dgst", "-sha256", "-verify", pem, "-signature", sig]
        subprocess.run(command, input=message, capture_output=True, check=True)
        self.assertNotEqual(subprocess.run(command, input=message + b"\n",
                                           capture_output=True).returncode, 0)

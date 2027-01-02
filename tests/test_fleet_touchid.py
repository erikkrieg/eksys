"""Exercise Mac approval on any platform with synthetic helper responses."""

import base64
from contextlib import ExitStack, redirect_stdout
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

from scripts import fleet_touchid as touchid


SELECTION = dict(
    host="node", revision="0123456789abcdef" * 4, identity="a" * 64, attempt="b" * 64,
    worker="c" * 64, kind="update", old="/nix/store/" + "1" * 32 + "-nixos-system-node-old",
    system="/nix/store/" + "2" * 32 + "-nixos-system-node-new",
)
PUBLIC = bytes(range(91))
SIGNATURE = bytes(range(71))
PIN = hashlib.sha256(PUBLIC).hexdigest()
PARENT = "committed-" + "f" * 64
NOW = 1800000000


class ApprovalTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.state = self.root / "eksys/touch-id"
        self.info = dict(SELECTION, phase="prepared", signer=PIN, pair=False, units=["sshd.service"])
        stack.enter_context(patch.dict(os.environ, HOME=str(self.root), XDG_STATE_HOME=str(self.root),
                                       SSH_AUTH_SOCK="agent", GH_TOKEN="token", DYLD_INSERT_LIBRARIES="inject"))
        stack.enter_context(patch.object(sys, "platform", "darwin"))
        self.tty = stack.enter_context(patch.object(sys.stdin, "isatty", return_value=True))
        self.arch = stack.enter_context(patch.object(touchid.platform, "machine", return_value="arm64"))
        self.clock = stack.enter_context(patch.object(touchid, "time")).time
        self.clock.return_value = NOW
        self.output = stack.enter_context(redirect_stdout(io.StringIO()))
        stack.enter_context(patch("builtins.input", side_effect=AssertionError("Extra prompt")))
        self.cli = stack.enter_context(patch.object(subprocess, "run", side_effect=self.command))
        self.actions = []
        self.signed = []
        self.failure = None
        self.responses = {op: base64.b64encode(value) + b"\n" for op, value in
                          (("init", PUBLIC), ("public", PUBLIC), ("sign", SIGNATURE))}

    def command(self, argv, **kw):
        # Neither the compiler nor the helper should inherit agents, tokens or loader settings.
        self.assertEqual(kw["env"], {"HOME": str(self.root), "PATH": "/usr/bin:/bin:/usr/sbin:/sbin"})
        self.assertGreater(kw["timeout"], 0)
        if argv[0] == "/usr/bin/xcrun":
            self.assertEqual(kw["stdin"], subprocess.DEVNULL)
            self.assertIn("swiftc", argv)
            self.assertIn(self.arch.return_value + "-apple-macosx11.0", argv)
            self.assertEqual(argv[-1], str(touchid.SOURCE))
            self.binary = Path(kw["cwd"]) / "fleet-touchid"
            self.assertEqual(self.binary.parent.stat().st_mode & 0o777, 0o700)
            self.assertEqual(argv[argv.index("-o") + 1], str(self.binary))
            op = "compile"
        else:
            op = argv[1]
            self.assertEqual(argv, [str(self.binary), op, str(self.state)])
            self.assertEqual(self.state.stat().st_mode & 0o777, 0o700)
            self.assertEqual(kw["stdout"], subprocess.PIPE)
            if op == "sign":
                self.signed.append(kw["input"])
            else:
                self.assertEqual(kw["input"], b"")
        self.actions.append(op)
        if op == "sign" and self.failure == "timeout":
            raise subprocess.TimeoutExpired(argv, kw["timeout"])
        return subprocess.CompletedProcess(argv, int(self.failure == op), self.responses.get(op))

    def test_update_signs_only_the_exact_canonical_request_once(self):
        packet = touchid.approve(self.info, PARENT)
        expected = dict(SELECTION, purpose="eksys-deploy-v1", predecessor=PARENT, expires=NOW + 300)
        self.assertEqual(self.actions, ["compile", "public", "sign"])
        self.assertEqual(self.signed, [json.dumps(expected, sort_keys=True, separators=(",", ":")).encode()])
        self.assertEqual(packet, dict(message=expected, public=base64.b64encode(PUBLIC).decode(),
                                      signature=base64.b64encode(SIGNATURE).decode()))
        self.assertFalse(self.binary.parent.exists())
        self.assertIn("node at 0123456789ab", self.output.getvalue())
        self.assertIn("sshd.service", self.output.getvalue())
        self.assertNotIn("sudo", self.output.getvalue())

    def test_first_pairing_can_initialize_and_sign_once_on_intel(self):
        self.arch.return_value = "x86_64"
        packet = touchid.approve(dict(self.info, signer=None, pair=True, kind="first"), None)
        self.assertEqual(self.actions, ["compile", "init", "sign"])
        self.assertEqual(packet["message"]["predecessor"], "none")
        self.assertIn("sudo", self.output.getvalue())

    def test_pinned_pairing_retry_never_regenerates_a_missing_or_mismatched_key(self):
        for pair in (True, False):
            for failure in ("public", None):
                with self.subTest(pair=pair, failure=failure):
                    self.actions.clear()
                    self.failure = failure
                    expected = PIN if failure else "0" * 64
                    with self.assertRaises(ValueError):
                        touchid.approve(dict(self.info, pair=pair, signer=expected), PARENT)
                    self.assertEqual(self.actions, ["compile", "public"])
                    self.assertFalse(self.binary.parent.exists())
        touchid.approve(dict(self.info, pair=True), PARENT)
        self.assertEqual(self.actions[-3:], ["compile", "public", "sign"])

    def test_invalid_pairing_metadata_cannot_create_a_key(self):
        for pair, signer in ((False, None), (False, ""), (True, ""), (True, "invalid")):
            with self.subTest(pair=pair, signer=signer), self.assertRaises(ValueError):
                touchid.approve(dict(self.info, pair=pair, signer=signer), PARENT)
        self.assertNotIn("init", self.actions)
        self.assertNotIn("sign", self.actions)

    def test_requires_attended_supported_mac_and_safe_helper_and_state(self):
        alias = self.root / "helper.swift"
        alias.symlink_to(touchid.SOURCE)
        with patch.object(sys, "platform", "linux"), self.assertRaises(ValueError):
            touchid.approve(self.info, PARENT)
        with patch.object(touchid, "SOURCE", alias), self.assertRaises(ValueError):
            touchid.approve(self.info, PARENT)
        self.tty.return_value = False
        with self.assertRaises(ValueError):
            touchid.approve(self.info, PARENT)
        self.tty.return_value = True
        self.arch.return_value = "unknown"
        with self.assertRaises(ValueError):
            touchid.approve(self.info, PARENT)
        self.arch.return_value = "arm64"
        self.state.mkdir(parents=True, exist_ok=True)
        self.state.chmod(0o755)
        with self.assertRaises(ValueError):
            touchid.approve(self.info, PARENT)
        self.cli.assert_not_called()

    def test_compile_failure_cancellation_or_expiry_never_retries(self):
        for failure in ("compile", "sign", "timeout", "expired"):
            with self.subTest(failure=failure):
                self.actions.clear()
                self.failure = failure
                if failure == "expired":
                    self.clock.side_effect = [NOW, NOW + 300]
                with self.assertRaises(subprocess.TimeoutExpired if failure == "timeout" else ValueError):
                    touchid.approve(self.info, PARENT)
                expected = ["compile"] if failure == "compile" else ["compile", "public", "sign"]
                self.assertEqual(self.actions, expected)
                self.assertFalse(self.binary.parent.exists())

    def test_reject_unframed_noncanonical_and_wrong_size_responses(self):
        signature = self.responses["sign"]
        for raw in (signature.rstrip(), b" " + signature, signature + b"\n", b"!!!\n",
                    base64.b64encode(b"x" * 7) + b"\n", base64.b64encode(b"x" * 73) + b"\n"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                self.responses["sign"] = raw
                touchid.approve(self.info, PARENT)
        self.responses["init"] = base64.b64encode(PUBLIC[:-1]) + b"\n"
        with self.assertRaises(ValueError):
            touchid.approve(dict(self.info, signer=None, pair=True), None)
        self.assertEqual(self.actions[-1], "init")

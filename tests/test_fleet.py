"""Exercise the published-data workflow offline. No network, sudo, or OS switches."""

import base64
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import socket
import stat
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch

from scripts import fleet, fleet_plan, fleet_seed


FIRST = "a" * 64
SECOND = "b" * 64


def client(alias="alpha"):
    return {
        "version": 1,
        "hosts": [{"alias": alias, "user": "tester", "rexId": "host:00000000-0000-4000-8000-000000000001"}],
        "builder": None,
    }


def bundle(entries):
    raw = io.BytesIO()
    with tarfile.open(mode="w:gz", fileobj=raw) as archive:
        for name, content in entries.items():
            entry = tarfile.TarInfo(name)
            if content is None:
                entry.type = tarfile.SYMTYPE
                entry.linkname = "../outside"
                archive.addfile(entry)
            else:
                entry.size = len(content)
                archive.addfile(entry, io.BytesIO(content))
    return raw.getvalue()


class ConnectionTests(unittest.TestCase):
    def test_client_uses_one_file_at_the_resolved_commit(self):
        raw = json.dumps(client()).encode()
        with patch.object(fleet, "api", side_effect=[FIRST.encode(), raw]) as api:
            pin, result = fleet.download("main", "eksys")
            self.assertEqual(pin["revision"], FIRST)
            self.assertEqual(result, raw)
            self.assertEqual([args[0][0] for args in api.call_args_list],
                             ["git/ref/heads/main", f"contents/client.json?ref={FIRST}"])

    def test_server_uses_an_archive_at_a_full_commit(self):
        archive = bundle({"tree/flake.nix": b"config", "tree/flake.lock": b"lock",
                          "tree/hosts/nixos/default.nix": b"common",
                          "tree/hosts/nixos/node/default.nix": b"mine",
                          "tree/hosts/nixos/other/default.nix": b"private",
                          "tree/docs/notes.md": b"notes", "tree/unexpected.json": b"private",
                          "tree/hosts/nixos/another.nix": b"private", "tree/traits/README.md": b"notes"})
        with patch.object(fleet, "api", return_value=archive) as api:
            _, payload = fleet.download(SECOND, "node")
            with tempfile.TemporaryDirectory() as tmp:
                fleet.unpack_server(payload, Path(tmp))
                files = sorted(p.read_bytes() for p in Path(tmp).rglob("*") if p.is_file())
                self.assertEqual(files, [b"common", b"config", b"lock", b"mine"])
            api.assert_called_once_with(f"tarball/{SECOND}")
            for ref in ("b" * 40, "feature", "x/../y", "", "-h"):
                with self.assertRaises(ValueError):
                    fleet.download(ref, "node")
            self.assertEqual(api.call_count, 1)

    def test_archive_requires_the_requested_machine_and_unique_paths(self):
        items = {"tree/flake.nix": b"config", "tree/flake.lock": b"lock",
                 "tree/hosts/nixos/node/default.nix": b"machine"}
        with self.assertRaisesRegex(ValueError, "Missing fleet source"):
            fleet.server_source(bundle(items), "other")
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            fleet.server_source(bundle({**items, "tree/./flake.nix": b"x"}), "node")

    def test_builder_key_is_a_single_encoded_ed25519_key(self):
        blob = b"\0\0\0\x0bssh-ed25519\0\0\0\x20" + bytes(range(32))
        line = b"ssh-ed25519 " + base64.b64encode(blob)
        for key in (line, line + b"\n", line + b" extra", line[:-4], line + b"\n" + line,
                    b"ssh-ed25519 " + base64.b64encode(b"x" * len(blob))):
            record = client()
            record["builder"] = {"alias": "alpha", "publicHostKey": base64.b64encode(key).decode()}
            if key in (line, line + b"\n"):
                fleet.validate_client(json.dumps(record).encode())
            else:
                with self.assertRaises(ValueError):
                    fleet.validate_client(json.dumps(record).encode())

    def test_malformed_or_unexpected_client_data_is_rejected(self):
        record = client()
        host = record["hosts"][0]
        bad = [
            dict(record, hosts=[]), dict(record, version=True), dict(record, version=2),
            dict(record, builder={"publicHostKey": "", "alias": "other"}),
            dict(record, hosts=[host, dict(host, alias="other")]),
            dict(record, hosts=[host, dict(host, rexId=host["rexId"][:-1] + "2")]),
            dict(record, hosts=[dict(host, user="a\nProxyCommand no")]),
            dict(record, hosts=[dict(host, rexId="bad")]), dict(record, secret=True),
            dict(record, hosts=[dict(host, rexApp="true")]),
            client("alpha.*"), client("x\nHost *"), client("x-"),
        ]
        for value in (True, False):
            fleet.validate_client(json.dumps(dict(record, hosts=[dict(host, rexApp=value)])).encode())
        for data in bad:
            with self.subTest(data=data), self.assertRaises(ValueError):
                fleet.validate_client(json.dumps(data).encode())
        with self.assertRaisesRegex(ValueError, "Duplicate JSON"):
            fleet.validate_client(b'{"version":2,"version":1}')

    def test_archive_has_one_root_and_no_links_or_parent_access(self):
        with tempfile.TemporaryDirectory() as directory:
            for name, data in (("/tmp/escape", b""), ("top/../escape", b""),
                               ("top/.git/config", b""), ("other/file", b""), ("top/link", None)):
                archive = bundle({"top/flake.nix": b"", "top/flake.lock": b"", name: data})
                with tempfile.TemporaryDirectory(dir=directory) as temp, self.assertRaises(ValueError):
                    fleet.unpack_server(archive, Path(temp))
            self.assertEqual(list(Path(directory).iterdir()), [])


# The derivation only unpacks local test data in a disposable build store.
SYSTEM = """
    derivation {
      name = label;
      system = "builtin";
      builder = "builtin:fetchurl";
      url = "file://${./example}";
      outputHashAlgo = "sha256";
      outputHashMode = "flat";
      outputHash = builtins.hashString "sha256" "fixture";
    }
"""
MAC = """
{
  inputs.fleet-client = { url = "path:./client"; flake = false; };
  outputs = { self, fleet-client }:
    let
      client = builtins.fromJSON (builtins.readFile (fleet-client + "/client.json"));
      label = "mac-" + (builtins.head client.hosts).alias;
    in { darwinConfigurations.eksys.system = %s; };
}
""" % SYSTEM
SERVER = """
{
  outputs = _: let label = "server"; in {
    nixosConfigurations.node.config.fleet.access.enable = true;
    nixosConfigurations.node.config.system.build.toplevel = %s;
  };
}
""" % SYSTEM.replace("./example", "./hosts/nixos/node/default.nix")


def server_bundle(config=SERVER):
    return bundle({"snapshot/flake.nix": config.encode(), "snapshot/hosts/nixos/node/default.nix": b"fixture",
                   "snapshot/hosts/nixos/other/default.nix": b"excluded",
                   "snapshot/flake.lock": b'{"nodes":{"root":{"inputs":{}}},"root":"root","version":7}'})


class ProvisioningTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.sock = self.root / "fetch"
        self.addCleanup(os.umask, os.umask(0o077))
        for mock in (patch.object(fleet, "FETCH_SOCKET", self.sock),
                     patch.object(fleet, "local_server", return_value="node"),
                     patch.dict(os.environ, XDG_STATE_HOME=str(self.root))):
            mock.start()
            self.addCleanup(mock.stop)

    def socket_reply(self, revision, reply):
        # Exercise the wire format even where the sandbox forbids all socket I/O.
        with patch.object(fleet, "service_socket") as connect:
            client = connect.return_value.__enter__.return_value
            client.makefile.return_value = io.BytesIO(reply)
            try:
                with patch.object(fleet, "api", side_effect=AssertionError("gh on server")):
                    return fleet.resolve("check", revision, self.root / "node", {})
            finally:
                client.sendall.assert_called_once_with(f"node {revision}\n".encode())
                client.shutdown.assert_called_once_with(socket.SHUT_WR)

    def test_service_selects_commit_without_workstation_credential(self):
        data = server_bundle()
        pin, raw = self.socket_reply("main", FIRST.encode() + b"\n" + data)
        self.assertEqual(pin, {"revision": FIRST, "sha256": hashlib.sha256(raw).hexdigest()})
        self.assertEqual(raw, fleet.server_source(data, "node"))
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as archive:
            self.assertNotIn("source/hosts/nixos/other/default.nix", archive.getnames())

    def test_wrong_commit_is_refused(self):
        with self.assertRaisesRegex(ValueError, "different commit"):
            self.socket_reply(FIRST, SECOND.encode() + b"\n" + server_bundle())

    def test_service_error_is_not_a_snapshot(self):
        with self.assertRaisesRegex(ValueError, "deploy key"):
            self.socket_reply("main", b"failed\n")

    def test_missing_or_unsafe_socket_never_attempts_gh(self):
        with patch.object(fleet, "api", side_effect=AssertionError("gh on server")):
            with self.assertRaisesRegex(ValueError, "just deploy node"):
                fleet.resolve("check", FIRST, self.root / "node", {})
            self.sock.touch()
            with self.assertRaisesRegex(ValueError, "private to the operator"):
                fleet.resolve("check", FIRST, self.root / "node", {})
            for mode, uid in [(0o666, os.getuid()), (0o600, os.getuid() + 1)]:
                with patch.object(Path, "lstat") as metadata:
                    metadata.return_value.st_mode = stat.S_IFSOCK | mode
                    metadata.return_value.st_uid = uid
                    with self.assertRaisesRegex(ValueError, "private to the operator"):
                        fleet.resolve("check", FIRST, self.root / "node", {})

    def test_seed_transfer_never_sends_a_token_or_other_host(self):
        output = io.StringIO()
        with patch.object(sys, "platform", "darwin"), \
                patch.dict(os.environ, GH_TOKEN="private"), \
                patch.object(fleet, "api", return_value=server_bundle()) as api, \
                patch.object(fleet_seed.fleet_keys.fleet_peer, "resolve",
                             return_value=Mock(address="100.64.0.2", known_hosts="/tmp/stub")), \
                patch.object(fleet_seed.fleet_keys, "run_ssh") as ssh, redirect_stdout(output):
            fleet_seed.send("node", FIRST)
        api.assert_called_once_with("tarball/" + FIRST)
        kwargs = ssh.call_args.kwargs
        self.assertNotIn("GH_TOKEN", ssh.call_args.args[1])
        self.assertEqual(ssh.call_args.args[0][-2], "100.64.0.2")
        self.assertTrue(ssh.call_args.args[0][-1].endswith(fleet_seed.RECEIVER))
        self.assertNotIn("-n", ssh.call_args.args[0])
        self.assertIn("StrictHostKeyChecking=yes", ssh.call_args.args[0])
        blob = kwargs["data"]
        self.assertEqual(blob, f"node {FIRST}\n".encode() + fleet.server_source(server_bundle(), "node"))
        ticket = "seed-" + hashlib.sha256(blob).hexdigest()
        self.assertIn(ticket, output.getvalue())
        fleet_seed.receive(io.BytesIO(blob))
        self.assertEqual((self.root / "eksys/seeds" / ticket).read_bytes(), blob)
        self.assertFalse((self.root / "eksys/target").exists())

    def test_seed_rejects_untrusted_names_and_wrong_recipients(self):
        with patch.object(sys, "platform", "darwin"), \
                patch.object(subprocess, "run", side_effect=AssertionError("unexpected command")):
            for host, rev in (("a b", FIRST), ("eksys", FIRST), ("node", "main")):
                with self.assertRaises(ValueError):
                    fleet_seed.send(host, rev)
        for header in (f"other {FIRST}", "node main", f"node {FIRST} x"):
            with self.assertRaises(ValueError):
                fleet_seed.receive(io.BytesIO(header.encode() + b"\n" + server_bundle()))
        self.assertFalse((self.root / "eksys").exists())


class FleetTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.repo = self.root / "public"
        self.repo.mkdir()
        self.target = self.root / "state/eksys/target"
        self.pin = self.target.parent / "fleet/eksys/pin.json"
        self.events = self.root / "events"
        self.lock = self.repo / "flake.lock"
        self.flake = self.repo / "flake.nix"
        self.flake.write_text(MAC)
        (self.repo / "example").write_text("fixture")
        (self.repo / "client").mkdir()
        (self.repo / "client/client.json").write_text("{}")
        (self.repo / "scripts").mkdir()

        # No sudo executable or network fetcher in the test PATH. Translate
        # only the explicitly selected daemon store to this test's build store.
        tools = self.root / "bin"
        tools.mkdir()
        nix = shutil.which("nix")
        git = shutil.which("git")
        for name in ("bash", "sh"):
            (tools / name).symlink_to(shutil.which(name))
        (tools / "nix").write_text("""#!/bin/sh
set -eu
[ "$1" = --store ] || exit 10
[ -z "${GH_TOKEN:-}${GITHUB_TOKEN:-}${NIX_REMOTE:-}" ] || exit 11
if [ "$2" = daemon ]; then
  shift 2
  [ "$1" = build ] && [ "$2" = --eval-store ] || exit 12
  [ "$4" = --builders ] && [ -z "$5" ] || exit 13
  if [ -n "${UNEXPECTED_OUTPUT:-}" ]; then
    echo "$UNEXPECTED_OUTPUT"
    exit 0
  fi
  set -- --store "$HOME/build" "$@"
fi
exec "%s" --offline "$@" 2>>"$HOME/nix.log"
""" % nix)
        (tools / "nix").chmod(0o700)
        (self.repo / "scripts/activate.sh").write_text("""
set -eu
[ -z "${GH_TOKEN:-}${GITHUB_TOKEN:-}" ] || exit 14
[ -f "$HOME/build$2" ] || exit 15
echo "$1 $2" >> "$HOME/events"
[ -z "${FAIL_SWITCH:-}" ]
""")
        env = {
            "PATH": str(tools), "HOME": str(self.root), "XDG_STATE_HOME": str(self.root / "state"),
            "NIX_CONF_DIR": str(self.root / "no-settings"), "NIX_USER_CONF_FILES": "/dev/null",
            "GH_TOKEN": "synthetic", "GITHUB_TOKEN": "synthetic",
            "GIT_CONFIG_NOSYSTEM": "1",
        }
        self.addCleanup(os.chdir, Path.cwd())
        self.addCleanup(os.umask, os.umask(0o077))
        os.chdir(self.repo)
        for mock in (patch.dict(os.environ, env, clear=True), patch.object(fleet.platform, "system", return_value="Darwin"),
                     patch.object(fleet, "local_server", return_value=None)):
            mock.start()
            self.addCleanup(mock.stop)
        subprocess.run([nix, "--store", str(self.root / "lock-store"), "--offline",
                        "--extra-experimental-features", "nix-command flakes", "flake", "lock",
                        f"path:{self.repo}"], check=True, stderr=subprocess.PIPE)
        for args in (("init", "-q"), ("add", "flake.nix", "flake.lock", "client", "example")):
            subprocess.run([git, *args], check=True, stderr=subprocess.PIPE)
        self.old_lock = self.lock.read_bytes()
        os.environ["NIX_REMOTE"] = str(self.root / "unwanted-store")

    def run_fleet(self, action, revision="", data=None, target="fleet/eksys"):
        def api(path, *args):
            if data is None:
                self.fail(f"Unexpected fetch of {path}")
            return SECOND.encode() if path.startswith("git/ref/") else data

        with patch.object(fleet, "api", side_effect=api), redirect_stdout(io.StringIO()), \
                redirect_stderr(io.StringIO()) as err:
            fleet.run(action, target, revision)
        self.assertEqual(self.lock.read_bytes(), self.old_lock)
        return err.getvalue()

    def select(self):
        self.run_fleet("select", FIRST, json.dumps(client()).encode())
        return json.loads(self.pin.read_bytes())

    def flake_response(self, command, edit):
        """Change just one field of the installed Nix's JSON response."""
        check_output = subprocess.check_output

        def run(args, **kwargs):
            output = check_output(args, **kwargs)
            if args[3:5] == ["flake", command]:
                response = json.loads(output)
                edit(response)
                return json.dumps(response).encode()
            return output

        return patch.object(subprocess, "check_output", side_effect=run)

    def test_first_deploy_agrees_across_nix_metadata_formats(self):
        raw = fleet.server_source(server_bundle(), "node")
        pin = {"revision": FIRST, "sha256": hashlib.sha256(raw).hexdigest()}
        with redirect_stdout(io.StringIO()):
            standard, _, _ = fleet_plan.evaluate("node", pin, raw)
            with self.flake_response("metadata", lambda data: data["locked"].pop("narHash", None)):
                lazy, _, _ = fleet_plan.evaluate("node", pin, raw)
        self.assertRegex(standard["source"], r"^sha256-")
        self.assertEqual(lazy, standard)
        self.assertFalse(self.target.exists() or self.events.exists())

    def test_missing_metadata_hash_cannot_hide_a_changed_snapshot(self):
        def tamper(data):
            data["locked"].pop("narHash", None)
            # The path: reference points to the prefetched directory on disk.
            frozen = Path(data["original"]["path"])
            self.assertTrue(frozen.is_relative_to(self.root))
            (frozen / "example").chmod(0o600)
            (frozen / "example").write_text("changed")

        with self.flake_response("metadata", tamper), self.assertRaisesRegex(ValueError, "source snapshot"):
            self.select()
        self.assertFalse(self.pin.exists() or self.target.exists() or self.events.exists())

    def test_conflicting_hash_or_missing_prefetch_hash_stops_before_selection(self):
        for command, edit in (
            ("metadata", lambda data: data["locked"].update(narHash="sha256-wrong")),
            ("prefetch", lambda data: data.pop("hash")),
        ):
            with self.subTest(command=command), self.flake_response(command, edit), \
                    self.assertRaisesRegex(ValueError, "source snapshot|prefetch"):
                self.select()
            self.assertFalse(self.pin.exists() or self.target.exists() or self.events.exists())

    def test_check_cannot_select_or_activate_a_target(self):
        message = self.run_fleet("check", data=json.dumps(client()).encode())
        self.assertIn(f"just bt fleet/eksys {SECOND}", message)
        self.assertFalse(self.target.exists() or self.pin.exists() or self.events.exists())
        with self.assertRaisesRegex(ValueError, "Missing"):
            self.run_fleet("select")

    def test_mac_edits_use_the_saved_file_offline(self):
        saved = self.select()
        self.assertEqual(self.target.read_text().strip(), "fleet/eksys")
        self.assertEqual(self.pin.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.pin.parent.stat().st_mode & 0o777, 0o700)
        self.flake.write_text(MAC.replace("mac-", "edited-"))
        self.run_fleet("rebuild")
        current = json.loads(self.pin.read_bytes())["current"]
        self.assertEqual(saved["current"]["revision"], current["revision"])
        self.assertNotEqual(saved["current"]["source"], current["source"])
        self.assertTrue(current["system"].endswith("-edited-alpha"))
        self.assertEqual(self.events.read_text().splitlines()[-1], "darwin " + current["system"])
        self.assertFalse(list((self.root / "build").rglob("client.json")))

    def test_update_and_previous_do_not_touch_the_public_lock(self):
        self.select()
        self.run_fleet("update", data=json.dumps(client("beta")).encode())
        state = json.loads(self.pin.read_bytes())
        self.assertEqual((state["current"]["revision"], state["previous"]["revision"]), (SECOND, FIRST))
        self.run_fleet("update", "previous")
        self.assertEqual(json.loads(self.pin.read_bytes())["current"]["revision"], FIRST)
        self.assertEqual(len(self.events.read_text().splitlines()), 3)

    def test_invalid_or_missing_data_never_silently_refetches(self):
        state = self.select()
        original = self.pin.read_bytes()
        cached = self.pin.parent / state["current"]["sha256"]
        with self.assertRaises(ValueError):
            self.run_fleet("update", SECOND, b"{}")
        cached.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "Changed fleet data"):
            self.run_fleet("rebuild")
        cached.unlink()
        with self.assertRaisesRegex(ValueError, "Missing saved data"):
            self.run_fleet("rebuild")
        self.assertEqual(self.pin.read_bytes(), original)
        self.assertEqual(len(self.events.read_text().splitlines()), 1)

    def test_failed_switch_preserves_prior_selection_and_pin(self):
        self.select()
        before = self.pin.read_bytes()
        self.target.write_text("public/eksys\n")
        os.environ["FAIL_SWITCH"] = "yes"
        with self.assertRaises(subprocess.CalledProcessError):
            self.run_fleet("select", SECOND, json.dumps(client("beta")).encode())
        self.assertEqual(self.target.read_text(), "public/eksys\n")
        self.assertEqual(self.pin.read_bytes(), before)
        self.assertEqual(len(self.events.read_text().splitlines()), 2)

    def test_different_build_output_never_reaches_activation(self):
        first = self.select()
        old_system = first["current"]["system"]
        with patch.dict(os.environ, UNEXPECTED_OUTPUT=old_system):
            with self.assertRaisesRegex(ValueError, "different output"):
                self.run_fleet("update", SECOND, json.dumps(client("beta")).encode())
        self.assertEqual(self.events.read_text().splitlines(), ["darwin " + old_system])
        self.assertEqual(json.loads(self.pin.read_bytes()), first)

    def test_unlocked_graph_fails_before_any_override_or_switch(self):
        self.flake.write_text(MAC.replace("outputs =", 'inputs.other = { url = "path:./client"; flake = false; }; outputs ='))
        with self.assertRaises(subprocess.CalledProcessError):
            self.select()
        self.assertEqual(self.lock.read_bytes(), self.old_lock)
        self.assertFalse(self.events.exists() or self.target.exists())

    def test_missing_override_is_an_error_even_if_the_mac_builds(self):
        self.flake.write_text('''{
          outputs = _: let label = "unconnected"; in {
            darwinConfigurations.eksys.system = %s;
          };
        }''' % SYSTEM)
        self.lock.write_text('{"nodes":{"root":{}},"root":"root","version":7}')
        with self.assertRaisesRegex(ValueError, "fleet-client input"):
            self.select()
        self.assertFalse(self.target.exists() or self.events.exists())

    def test_concurrent_activation_is_rejected(self):
        with fleet.activation_lock(self.target.parent, "select"):
            with self.assertRaisesRegex(ValueError, "in progress"):
                self.select()
        self.assertFalse(self.events.exists())

    def test_private_archive_uses_its_own_locked_server_output(self):
        self.flake.write_text("this public flake is deliberately invalid")
        data = fleet.server_source(server_bundle(), "node")
        pin = {"revision": FIRST, "sha256": hashlib.sha256(data).hexdigest()}
        with patch.object(fleet, "local_server", return_value="node"), \
                patch.object(fleet, "fetch_server", return_value=(pin, data)) as fetch:
            # A previous confirmed deployment left a successful selection.
            directory = fleet.private_dir(fleet.private_dir(self.target.parent / "fleet") / "node")
            with fleet.stage_selection(directory, {}, pin, data):
                pass
            original = (directory / "pin.json").read_bytes()
            self.assertIn("No system or selection changed",
                          self.run_fleet("select", FIRST, target="fleet/node"))
            self.run_fleet("rebuild", target="fleet/node")
            fetch.assert_called_once_with("node", FIRST)
            fetch.side_effect = ValueError("offline")
            with self.assertRaisesRegex(ValueError, "offline"):
                self.run_fleet("update", SECOND, target="fleet/node")
            self.assertEqual(original, (directory / "pin.json").read_bytes())
            (directory / "pending.json").write_text("{}")
            for action in ("rebuild", "select", "update"):
                with self.assertRaisesRegex(ValueError, "trial is pending"):
                    self.run_fleet(action, target="fleet/node")
        self.assertEqual(self.target.read_text(), "fleet/node\n")
        self.assertFalse(self.events.exists())

    @patch.object(fleet, "local_server", return_value="node")
    def test_bootstrap_must_install_the_fetch_service(self, local):
        disabled = server_bundle(SERVER.replace("enable = true", "enable = false"))
        blob = f"node {FIRST}\n".encode() + fleet.server_source(disabled, "node")
        ticket = "seed-" + hashlib.sha256(blob).hexdigest()
        fleet_seed.receive(io.BytesIO(blob))
        with self.assertRaises(subprocess.CalledProcessError):
            self.run_fleet("select", ticket, target="fleet/node")
        self.assertFalse(self.target.exists() or self.events.exists())
        self.assertIn("no fleet access service", (self.root / "nix.log").read_text())

    @patch.object(fleet, "local_server", return_value="node")
    def test_bootstrap_is_a_reviewed_first_source_only(self, local):
        source = fleet.server_source(server_bundle(), "node")
        blob = f"node {FIRST}\n".encode() + source
        ticket = "seed-" + hashlib.sha256(blob).hexdigest()
        path = self.target.parent / "seeds" / ticket
        with patch.object(fleet, "fetch_server", side_effect=AssertionError("bootstrap fetched")):
            fleet_seed.receive(io.BytesIO(blob))
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertFalse(self.target.exists() or self.events.exists())
            message = self.run_fleet("check", ticket, target="fleet/node")
            self.assertIn(f"just deploy node {FIRST}", message)
            self.assertFalse(self.target.exists() or self.events.exists())
            path.write_bytes(blob + b"x")
            with self.assertRaisesRegex(ValueError, "digest"):
                self.run_fleet("select", ticket, target="fleet/node")
            fleet_seed.receive(io.BytesIO(blob))
            message = self.run_fleet("select", ticket, target="fleet/node")
            self.assertIn(f"just deploy node {FIRST}", message)
            self.assertTrue(path.exists())
            self.assertFalse(self.target.exists() or self.events.exists())
            directory = fleet.private_dir(self.target.parent / "fleet/node")
            pin = {"revision": FIRST, "sha256": hashlib.sha256(source).hexdigest()}
            with fleet.stage_selection(directory, {}, pin, source):
                pass
            with self.assertRaisesRegex(ValueError, "already enrolled"):
                fleet_seed.receive(io.BytesIO(blob))
            with self.assertRaisesRegex(ValueError, "first enrollment"):
                self.run_fleet("select", ticket, target="fleet/node")

    @patch.object(fleet, "local_server", return_value="node")
    def test_nixos_rejects_other_hosts_and_floating_switches(self, local):
        with patch.object(fleet, "fetch_server", side_effect=AssertionError("attempted fetch")):
            for action, name, rev in (("check", "other", FIRST), ("check", "eksys", FIRST),
                                      ("select", "node", "main"), ("update", "node", "")):
                with self.subTest(action=action, name=name), self.assertRaises(ValueError):
                    self.run_fleet(action, rev, target="fleet/" + name)
            self.assertFalse(self.target.exists() or self.events.exists())

    def test_wrong_host_and_invalid_names_fail_before_any_fetch(self):
        for target in ("fleet/other", "fleet/../other", "fleet/a#b", "fleet/NYC", "fleet/", "public/foo"):
            with self.subTest(target=target), self.assertRaises(ValueError):
                self.run_fleet("select", FIRST, target=target)
        with patch.object(fleet.platform, "system", return_value="Linux"), self.assertRaises(ValueError):
            self.select()
        self.assertFalse(self.events.exists() or self.target.exists())

    def test_private_cache_and_target_preflight(self):
        bad = self.root / "public-cache"
        bad.mkdir(mode=0o700)
        bad.chmod(0o755)
        with patch.dict(os.environ, FLEET_EVAL_DIR=str(bad)), self.assertRaises(ValueError):
            self.select()
        self.target.mkdir(parents=True)
        with self.assertRaises(ValueError):
            self.select()
        self.assertFalse(self.events.exists())

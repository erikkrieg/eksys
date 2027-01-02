"""Bind a Mac deployment target to one Tailscale device and SSH host key."""

import base64
from dataclasses import dataclass
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

if __package__:
    from . import fleet
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import fleet


APP = Path("/Applications/Tailscale.app/Contents/MacOS/Tailscale")
NETWORKS = (ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48"))
PUBLIC_KEY = re.compile(r"ssh-ed25519 ([A-Za-z0-9+/]{68})(?: [ -~]{0,256})?\n?")
# An attended invocation may open many helpers. A local pin change between
# connections must never redirect the rest of this invocation to another peer.
_bindings = {}


class Disconnected(OSError):
    """Discovery or the SSH link failed. No conclusion about remote changes is possible."""


@dataclass(frozen=True)
class Peer:
    address: str
    known_hosts: Path
    device_id: str
    key: str
    fingerprint: str

    def pin(self, host):
        # Stable ID as the known_hosts comment. The IP may change on reconnect.
        return f"{host} {self.key} {self.device_id}\n".encode("ascii")


def key_material(line):
    """Validate one SSH wire record and drop any comment before sending it on."""
    error = "Expected a single OpenSSH Ed25519 public key."
    match = PUBLIC_KEY.fullmatch(line)
    fleet.require(match, error)
    encoded = match.group(1)
    blob = base64.b64decode(encoded, validate=True)
    fleet.require(blob.startswith(b"\0\0\0\x0bssh-ed25519\0\0\0\x20") and len(blob) == 51, error)
    digest = base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")
    return "ssh-ed25519 " + encoded, "SHA256:" + digest


def status():
    binary = str(APP) if APP.is_file() else shutil.which("tailscale")
    fleet.require(binary and os.path.isabs(binary), "Install the Tailscale Mac app or CLI first.")
    env = {"HOME": str(Path.home()), "PATH": "/usr/bin:/bin", "TAILSCALE_BE_CLI": "1"}
    try:
        raw = subprocess.run(
            [binary, "status", "--json"], env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=10,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        raise Disconnected("Cannot read Tailscale status on the Mac. Check the app and login.") from None
    try:
        data = json.loads(raw, object_pairs_hook=fleet.unique_fields)
    except (ValueError, RecursionError):
        raise ValueError("Invalid Tailscale status JSON. Check the Mac client.") from None
    fleet.require(isinstance(data, dict) and isinstance(data.get("BackendState"), str),
                  "Expected Tailscale status JSON on the Mac.")
    if data["BackendState"] != "Running":
        raise Disconnected("Tailscale is not running on the Mac.")
    return data


def addresses(node):
    ips = node.get("TailscaleIPs") or []
    fleet.require(isinstance(ips, list) and all(isinstance(ip, str) and "%" not in ip for ip in ips),
                  "Invalid Tailscale addresses.")
    try:
        return [ipaddress.ip_address(ip) for ip in ips]
    except ValueError:
        raise ValueError("Invalid Tailscale address.") from None


def discover(host, path):
    data = status()
    peers, local, tailnet = (data.get(field) for field in ("Peer", "Self", "CurrentTailnet"))
    fleet.require(isinstance(peers, dict) and all(isinstance(p, dict) for p in peers.values())
                  and isinstance(local, dict) and local.get("ID") and isinstance(tailnet, dict)
                  and isinstance(tailnet.get("MagicDNSSuffix"), str) and tailnet["MagicDNSSuffix"],
                  "Mac Tailscale status must identify the local device, tailnet and peers.")
    nodes = [local, *peers.values()]
    # HostName is self-reported and need not be unique. Match the tailnet's DNS label.
    names = [node for node in nodes if isinstance(node.get("DNSName"), str)
             and node["DNSName"].partition(".")[0].lower() == host]
    fleet.require(len(names) == 1 and names[0] is not local,
                  f"Expected a unique Tailscale peer named {host}. Check the active tailnet.")
    node = names[0]
    fqdn = f"{host}.{tailnet['MagicDNSSuffix']}".lower()
    fleet.require(node["DNSName"].lower().removesuffix(".") == fqdn
                  and not node.get("ShareeNode") and not node.get("AltSharerUserID")
                  and not node.get("Expired") and node.get("InNetworkMap") is True,
                  f"Expected a current, unexpired device in this tailnet for {host}.")
    device_id = node.get("ID")
    fleet.require(isinstance(device_id, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", device_id)
                  and sum(other.get("ID") == device_id for other in nodes) == 1,
                  f"Missing or conflicting Tailscale device ID for {host}.")
    keys = node.get("sshHostKeys")
    error = f"Expected one advertised Tailscale SSH Ed25519 key for {host}. Check SSH policy and client."
    fleet.require(isinstance(keys, list) and all(isinstance(k, str) and "\n" not in k
                                               and "\r" not in k for k in keys), error)
    ed25519 = [key for key in keys if key.startswith("ssh-ed25519")]
    fleet.require(len(ed25519) == 1, error)
    key, fingerprint = key_material(ed25519[0])
    # Only peer addresses are eligible. Never use a LAN endpoint, subnet route or DNS fallback.
    ips = addresses(node)
    fleet.require(ips and len({ip.version for ip in ips}) == len(ips)
                  and all(any(ip in network for network in NETWORKS) for ip in ips)
                  and not any(set(ips).intersection(addresses(other)) for other in nodes if other is not node),
                  f"Missing, unsafe or conflicting Tailscale addresses for {host}.")
    # Online can be stale after a restart. The new SSH handshake proves reachability.
    return Peer(str(min(ips, key=lambda ip: ip.version)), path, device_id, key, fingerprint)


def first_binding(host, path):
    fleet.require(sys.stdin.isatty(), "Approve the first Tailscale binding in an attended Mac terminal.")
    peer = discover(host, path)
    print(f"""First Tailscale connection to {host}. Independently verify both values before approval.
  Device ID     {peer.device_id}
  SSH Ed25519   {peer.fingerprint}

At the server console check the device ID and whether Tailscale uses the system key.
  tailscale status --json | jq -r .Self.ID
  ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub -E sha256

If the keys differ, pause. Verify the separate Tailscale SSH key from another trusted peer.
  tailscale status --json | jq -r '.Peer[] | select(.ID=="{peer.device_id}") | .sshHostKeys[] | select(startswith("ssh-ed25519 "))' | ssh-keygen -E sha256 -lf -""",
          file=sys.stderr, flush=True)
    answer = input("Enter the verified device ID and SHA256 fingerprint, separated by a space: ")
    fleet.require(answer == f"{peer.device_id} {peer.fingerprint}", "Tailscale approval cancelled.")
    pin = peer.pin(host)
    peer = discover(host, path)
    fleet.require(peer.pin(host) == pin, "Tailscale identity changed during approval.")
    # Publish a complete, private file without overwriting any concurrent approval.
    with tempfile.NamedTemporaryFile(dir=path.parent) as out:
        out.write(pin)
        out.flush()
        os.fsync(out.fileno())
        os.link(out.name, path)
    fleet.sync_dir(path.parent)
    return peer


def resolve(host, *, approve=False):
    """Always refresh discovery. Only the first attended deployment can create a binding."""
    fleet.require(sys.platform == "darwin" and fleet.HOST.fullmatch(host) and host != "eksys",
                  "Use a short NixOS server hostname on the admin Mac.")
    path = fleet.private_dir(fleet.state_dir() / "tailscale") / f"{host}.known_hosts"
    # OpenSSH parses quotes, % tokens and environment references in this option.
    fleet.require(not re.search(r'["\\%$\x00-\x1f\x7f]', str(path)), "Unsafe known_hosts path.")
    try:
        pin = fleet.read_private(path)
    except FileNotFoundError:
        fleet.require(path not in _bindings, "The approved Tailscale binding disappeared.")
        fleet.require(approve, f"No approved Tailscale binding. Run 'just deploy {host}' on the Mac first.")
        peer = first_binding(host, path)
        pin = peer.pin(host)
    else:
        peer = discover(host, path)
        fleet.require(pin == peer.pin(host), f"Tailscale device ID or SSH host key mismatch for {host}. "
                      "Review the Mac binding and the intended device independently.")
    fleet.require(_bindings.setdefault(path, pin) == pin, "The approved Tailscale binding changed.")
    return peer

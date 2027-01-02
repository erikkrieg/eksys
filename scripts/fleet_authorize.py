"""Root verifier for one Mac-approved deployment, run from a fixed NixOS unit.

Only the separate, attended sudo invocation can pair a Mac. Socket clients
can submit a signed plan or confirm that exact trial after reconnecting.
"""

import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import sys
import tempfile
import time


ROOT = 0
STATE = Path("/var/lib/eksys-deploy")
STORE = r"/nix/store/[0-9a-df-np-sv-z]{32}-"
HEX = re.compile(r"[0-9a-f]{64}")
SELECTION = ("host", "attempt", "revision", "identity", "old", "system", "kind")
# DER SubjectPublicKeyInfo for id-ecPublicKey, prime256v1, uncompressed point.
P256 = bytes.fromhex("3059301306072a8648ce3d020106082a8648ce3d03010703420004")


class Denied(ValueError):
    """Messages safe to display without echoing untrusted input or proofs."""


def require(ok, reason="Invalid deployment authorization."):
    if not ok:
        raise Denied(reason)


def unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs))
    return result


def decode(text):
    require(isinstance(text, str))
    data = base64.b64decode(text, validate=True)
    require(base64.b64encode(data).decode("ascii") == text)
    return data


def request(stream):
    raw = stream.read(4097)
    require(0 < len(raw) <= 4096)
    packet = json.loads(raw.decode("ascii"), object_pairs_hook=unique)
    require(isinstance(packet, dict) and set(packet) == {"message", "public", "signature", "worker", "proof"})
    message = packet["message"]
    require(isinstance(message, dict)
            and set(message) == {*SELECTION, "purpose", "worker", "predecessor", "expires"}
            and all(isinstance(v, str) for k, v in message.items() if k != "expires")
            and type(message["expires"]) is int and message["expires"] > 0
            and message["purpose"] == "eksys-deploy-v1" and message["kind"] in ("first", "update"))
    host = message["host"]
    require(host == socket.gethostname() and host != "eksys"
            and re.fullmatch(r"[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?", host),
            "The deployment is for a different host.")
    system = STORE + "nixos-system-" + re.escape(host) + r"-[a-zA-Z0-9+._=-]+"
    require(all(re.fullmatch(system, message[name]) for name in ("old", "system"))
            and message["system"] != message["old"]
            and all(HEX.fullmatch(message[name]) for name in ("attempt", "revision", "identity", "worker"))
            and re.fullmatch(r"none|(?:committed|reverted)-[0-9a-f]{64}", message["predecessor"])
            and isinstance(packet["worker"], str) and re.fullmatch(STORE + r"fleet_trial\.py", packet["worker"]))
    public, signature = decode(packet["public"]), decode(packet["signature"])
    require(len(public) == 91 and public.startswith(P256) and 8 <= len(signature) <= 72)
    proof = packet["proof"]
    if proof is None:
        require(0 < message["expires"] - int(time.time()) <= 360,
                "Deployment approval expired or clocks disagree.")
    else:
        require(isinstance(proof, str) and HEX.fullmatch(proof)
                and hmac.compare_digest(hashlib.sha256(proof.encode()).hexdigest(), message["attempt"]),
                "Confirmation belongs to a different deployment.")
    return message, public, signature, packet["worker"], proof


def verify(openssl, public, signature, payload):
    # Only public data enters these private temporary files. The reconnect
    # proof never goes to OpenSSL, the filesystem, argv or the environment.
    with tempfile.TemporaryDirectory(prefix="eksys-verify-", dir="/tmp") as directory:
        key, sig = Path(directory) / "mac.der", Path(directory) / "signature.der"
        key.write_bytes(public)
        sig.write_bytes(signature)
        result = subprocess.run(
            [openssl, "dgst", "-sha256", "-keyform", "DER", "-verify", key, "-signature", sig],
            input=payload, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd="/", env={}, timeout=10)
        require(result.returncode == 0, "Mac deployment signature verification failed.")


def read_state(name, mode, limit):
    fd = os.open(STATE / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == ROOT and stat.S_IMODE(info.st_mode) == mode
                and info.st_nlink <= 1 and 0 < info.st_size <= limit, "Unsafe deployment state file.")
        return stream.read(limit + 1)


def check_pin(public, pairing):
    if pairing:
        try:
            STATE.mkdir(mode=0o711)
        except FileExistsError:
            pass
        else:
            STATE.chmod(0o711)
    info = STATE.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == ROOT and stat.S_IMODE(info.st_mode) == 0o711,
            "Unsafe deployment state directory.")
    if pairing and not os.path.lexists(STATE / "mac.der"):
        with tempfile.NamedTemporaryFile(dir=STATE) as stream:
            stream.write(public)
            stream.flush()
            os.fchmod(stream.fileno(), 0o644)
            os.fsync(stream.fileno())
            # Publish without replacement, even if another pairing raced us.
            os.link(stream.name, STATE / "mac.der")
        directory = os.open(STATE, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    require(read_state("mac.der", 0o644, 91) == public, "Mac key differs from the paired key.")


def immutable(path, kind):
    info = Path(path).lstat()
    require(kind(info.st_mode) and info.st_uid == ROOT and not info.st_mode & 0o222,
            "Expected immutable deployment paths in the Nix store.")
    return info


def check_target(message, worker):
    immutable(message["system"], stat.S_ISDIR)
    info = immutable(worker, stat.S_ISREG)
    require(0 < info.st_size <= 1024 * 1024
            and hashlib.sha256(Path(worker).read_bytes()).hexdigest() == message["worker"],
            "Deployment worker differs from the signed plan.")


def authorize(openssl, mode, stream):
    require(os.geteuid() == ROOT and os.path.isabs(openssl) and mode in ("serve", "pair"))
    message, public, signature, worker, proof = request(stream)
    if mode == "serve":
        check_pin(public, False)
    else:
        require(proof is None, "Pairing only accepts a new deployment.")
    payload = json.dumps(message, sort_keys=True, separators=(",", ":")).encode("ascii")
    verify(openssl, public, signature, payload)
    check_target(message, worker)
    approval = hashlib.sha256(payload).hexdigest()
    command = [message["system"] + "/sw/bin/python3", "-IB", worker]
    if proof is None:
        if mode == "pair":
            check_pin(public, True)
        command.extend(["signed-start", *(message[k] for k in SELECTION),
                        message["predecessor"], str(message["expires"]), approval])
    else:
        # The worker rechecks this receipt and its monotonic deadline under
        # lock. A long activation may legitimately outlast the start window.
        receipt = json.loads(read_state("receipt.json", 0o640, 8192), object_pairs_hook=unique)
        require(isinstance(receipt, dict) and receipt.get("phase") == "waiting"
                and receipt.get("approval") == approval and receipt.get("new") == message["system"]
                and all(receipt.get(k) == message[k] for k in SELECTION if k != "system"),
                "No matching trial is waiting for confirmation.")
        command.extend(["signed-confirm", message["host"], message["attempt"], approval])
    subprocess.run(command, input=proof.encode() if proof else b"", stdout=subprocess.DEVNULL,
                   cwd="/", env={}, check=True, timeout=45)
    print("ok", flush=True)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        require(len(sys.argv) == 3)
        authorize(sys.argv[1], sys.argv[2], sys.stdin.buffer)
    except Denied as error:
        sys.exit(str(error))
    except (OSError, ValueError, RecursionError, subprocess.SubprocessError):
        sys.exit("Authorization failed. Check the paired Mac key, deployment receipt and journal.")

"""Inspect, enroll or revoke a single read-only fleet deploy key from the Mac."""

import base64
import json
import os
from pathlib import Path
import pwd
import re
import shlex
import subprocess
import sys
import tempfile

if __package__:
    from . import fleet_peer
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import fleet_peer


KEYS = "repos/erikkrieg/eksys-fleet/keys"
READ_KEY = "cat /run/eksys-fleet-key/id_ed25519.pub"
HOST = re.compile(r"[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?")
key_material = fleet_peer.key_material
USAGE = "Usage: fleet_keys.py inspect HOST | {register,revoke} HOST SHA256:..."


class EnrollmentError(ValueError):
    """An operator-facing error that contains no remote or GitHub output."""


def require(condition, message):
    if not condition:
        raise EnrollmentError(message)


def validate_host(host):
    require(HOST.fullmatch(host), "Expected one lowercase, short fleet hostname.")


def validate_fingerprint(value):
    # OpenSSH omits the final padding byte of the base64-encoded SHA256 digest.
    error = "Supply an independently verified SHA256 fingerprint."
    match = re.fullmatch(r"SHA256:([A-Za-z0-9+/]{43})", value)
    require(match, error)
    padded = (match.group(1) + "=").encode()
    require(base64.b64encode(base64.b64decode(padded)) == padded, error)


def ssh_command(host, command, *, stdin=False, tty=False):
    """Use only Tailscale SSH, with the Mac login and one verified peer key."""
    validate_host(host)
    require(not (stdin and tty), "Cannot send binary data through a terminal.")
    peer = fleet_peer.resolve(host)
    login = pwd.getpwuid(os.getuid()).pw_name
    command = (f'test "$(id -un)" = {shlex.quote(login)} && test "$(id -u)" -gt 0 && '
               + command)
    return [
        "/usr/bin/ssh", "-F", "/dev/null", "-S", "none", "-t" if tty else "-T", "-a", "-x",
        "-l", login, "-o", "CanonicalizeHostname=no",
        "-o", "IdentityAgent=none", "-o", "IdentityFile=none", "-o", "PubkeyAuthentication=no",
        "-o", "PreferredAuthentications=none", "-o", "EscapeChar=none",
        "-o", f'UserKnownHostsFile="{peer.known_hosts}"', "-o", "GlobalKnownHostsFile=/dev/null",
        "-o", f"HostKeyAlias={host}", "-o", "HostKeyAlgorithms=ssh-ed25519",
        "-o", "VerifyHostKeyDNS=no", "-o", "CheckHostIP=no",
        "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
        "-o", "UpdateHostKeys=no", "-o", "ClearAllForwardings=yes",
        "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=2",
        *([] if stdin or tty else ["-n"]), "--", peer.address, command,
    ]


def ssh_environment():
    env = {k: os.environ[k] for k in ("HOME", "TERM") if k in os.environ}
    return dict(env, PATH="/usr/bin:/bin")


def run_ssh(argv, env, *, data=None, tty=False, timeout=30, quiet=False):
    # Capture only OpenSSH's local diagnostics. Keep the remote terminal, build
    # progress and Tailscale reauthentication banners live during deployment.
    with tempfile.NamedTemporaryFile(prefix="eksys-ssh-") as log:
        try:
            result = subprocess.run(
                [*argv[:3], "-E", log.name, *argv[3:]], env=env, check=True, input=data,
                stdin=None if tty or data is not None else subprocess.DEVNULL,
                stdout=None if tty else subprocess.PIPE, stderr=subprocess.DEVNULL if quiet else None,
                timeout=timeout,
            )
            return None if tty else result.stdout
        except subprocess.TimeoutExpired:
            raise fleet_peer.Disconnected("Tailscale SSH timed out.") from None
        except subprocess.CalledProcessError as exc:
            if exc.returncode != 255:
                raise
            diagnostic = log.read().lower()
            if b"host key" in diagnostic or b"host identification" in diagnostic:
                raise EnrollmentError("Tailscale SSH host key verification failed. "
                                      "Check the Mac binding and intended device.") from None
            raise fleet_peer.Disconnected("Tailscale SSH disconnected. Check connectivity, "
                                          "SSH policy and the Mac login.") from None


def request(argv, env, failure, body=None):
    try:
        if argv[0] == "/usr/bin/ssh":
            return run_ssh(argv, env, quiet=True)
        return subprocess.run(
            argv, input=body, stdin=subprocess.DEVNULL if body is None else None,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30,
            env=env, check=True,
        ).stdout
    except fleet_peer.Disconnected:
        raise
    except (OSError, subprocess.SubprocessError):
        raise EnrollmentError(failure) from None


def unique_fields(pairs):
    fields = dict(pairs)
    require(len(fields) == len(pairs), "Duplicate GitHub response field.")
    return fields


def github(method, path=KEYS, body=None):
    argv = ["gh", "api", "--hostname", "github.com", "--method", method, path]
    if method == "GET" and path == KEYS:
        argv += ["--paginate", "--slurp"]
    if body is not None:
        argv += ["--input", "-"]
        body = json.dumps(body).encode()
    env = dict(os.environ, GH_PROMPT_DISABLED="1", GH_NO_UPDATE_NOTIFIER="1")
    env.pop("GH_DEBUG", None)
    raw = request(argv, env, "GitHub request failed. Check gh authentication, repository "
                  "administration access and deploy key state before retrying.", body)
    if method == "DELETE":
        return
    try:
        return json.loads(raw, object_pairs_hook=unique_fields)
    except (ValueError, RecursionError):
        raise EnrollmentError("Invalid GitHub response. Check deploy keys manually.") from None


def check_entry(entry, title, fingerprint):
    """Return the matching ID. Reject partial matches, including unmanaged copies."""
    require(isinstance(entry, dict) and isinstance(entry.get("title"), str)
            and isinstance(entry.get("key"), str)
            and type(entry.get("id")) is int and entry["id"] > 0,
            "Invalid GitHub deploy key record.")
    same_title = entry["title"] == title
    key = entry["key"]
    same_key = key.startswith("ssh-ed25519") and key_material(key)[1] == fingerprint
    if not same_title and not same_key:
        return None
    require(same_title and same_key, "Deploy key title or fingerprint collision. Review manually.")
    require(entry.get("read_only") is True, "Deploy key is not confirmed read-only. Review manually.")
    require(entry.get("enabled", True) is True, "Deploy key is disabled. Review manually.")
    return entry["id"]


def entries():
    pages = github("GET")
    require(isinstance(pages, list) and pages and all(isinstance(p, list) for p in pages),
            "Expected a paginated GitHub deploy key list.")
    seen = set()
    for page in pages:
        for entry in page:
            require(isinstance(entry, dict) and isinstance(entry.get("title"), str)
                    and type(entry.get("id")) is int and entry["id"] > 0,
                    "Invalid GitHub deploy key record.")
            require(entry["id"] not in seen, "Duplicate GitHub deploy key ID. Retry the lookup.")
            seen.add(entry["id"])
            yield entry


def lookup(title, fingerprint):
    match = None
    for entry in entries():
        key_id = check_entry(entry, title, fingerprint)
        if key_id:
            require(match is None, "Ambiguous deploy key entries. Review manually.")
            match = key_id
    return match


def read_key(host):
    raw = request(ssh_command(host, READ_KEY), ssh_environment(),
                  "Cannot read the server key. Check Tailscale SSH, login and the fleet key service.")
    return key_material(raw.decode("ascii", errors="replace"))


def validate_args(args):
    require(sys.platform == "darwin", "Run fleet key management on the admin Mac.")
    require(args and len(args) == {"inspect": 2, "register": 3, "revoke": 3}.get(args[0]), USAGE)
    validate_host(args[1])
    if args[0] != "inspect":
        validate_fingerprint(args[2])


def manage(args):
    validate_args(args)
    action, host = args[:2]
    title = "eksys-fleet/" + host
    if action != "inspect":
        fingerprint = args[2]
    if action != "revoke":
        public_key, observed = read_key(host)
        if action == "register":
            require(observed == fingerprint, "Server fingerprint mismatch. Registration stopped.")
        fingerprint = observed

    print(title, fingerprint)
    key_id = lookup(title, fingerprint)
    if action == "inspect":
        print("Registered read-only." if key_id else "Not registered.")
    elif action == "register":
        if key_id:
            print("Already registered read-only.")
            return
        created = github("POST", body={"title": title, "key": public_key, "read_only": True})
        require(check_entry(created, title, fingerprint), "Unexpected GitHub key. Review manually.")
        print("Registered read-only.")
    elif key_id:
        # Re-check this exact ID immediately before deleting it, even for a lost host.
        path = f"{KEYS}/{key_id}"
        require(check_entry(github("GET", path), title, fingerprint) == key_id,
                "GitHub deploy key changed. Revocation stopped.")
        github("DELETE", path)
        print("Revoked.")
    else:
        print("Already absent.")


def check_registration(host, fingerprint):
    # The attended deploy coordinator checks this itself. The standalone
    # register command must also refuse an unconfirmed or rolled-back trial.
    if __package__:
        from . import fleet_deploy, fleet_transport
    else:
        import fleet_deploy
        import fleet_transport
    with fleet_transport.helper(host) as remote:
        info = fleet_deploy.status(remote, host)
        require(info["phase"] in ("enrolling", "ready")
                or (info["phase"] == "committed" and info.get("kind") == "update"),
                "Registration requires a confirmed deployment. Resume 'just deploy' first.")
        if info["phase"] == "enrolling":
            require(info.get("fingerprint") == fingerprint, "Deploy key differs from the successful trial.")


def main(args):
    try:
        if args and args[0] == "register":
            validate_args(args)
            check_registration(args[1], args[2])
        manage(args)
    except (ValueError, OSError) as error:
        print(error, file=sys.stderr)
        return 1
    except subprocess.SubprocessError:
        print("Cannot verify deployment status. Registration stopped.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

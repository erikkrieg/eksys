"""Inspect, enroll or revoke a single read-only fleet deploy key from the Mac."""

import base64
import hashlib
import json
import os
import re
import subprocess
import sys


KEYS = "repos/erikkrieg/eksys-fleet/keys"
READ_KEY = "cat /run/eksys-fleet-key/id_ed25519.pub"
HOST = re.compile(r"[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?")
PUBLIC_KEY = re.compile(r"ssh-ed25519 ([A-Za-z0-9+/]{68})(?: [ -~]{0,256})?\n?")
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
    """Use a fixed remote command. Bypass aliases, proxies and shared connections."""
    validate_host(host)
    require(not (stdin and tty), "Cannot send binary data through a terminal.")
    return [
        "/usr/bin/ssh", "-F", "/dev/null", "-S", "none", "-t" if tty else "-T", "-a", "-x",
        "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
        "-o", "UpdateHostKeys=no", "-o", "ClearAllForwardings=yes",
        "-o", "ConnectTimeout=10", *([] if stdin or tty else ["-n"]), "--", host, command,
    ]


def ssh_environment():
    env = {k: os.environ[k] for k in ("HOME", "SSH_AUTH_SOCK") if k in os.environ}
    return dict(env, PATH="/usr/bin:/bin")


def request(argv, env, failure, body=None):
    try:
        return subprocess.run(
            argv, input=body, stdin=subprocess.DEVNULL if body is None else None,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30,
            env=env, check=True,
        ).stdout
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


def key_material(line):
    """Validate one SSH wire record and drop any comment before sending it on."""
    error = "Expected a single OpenSSH Ed25519 public key."
    match = PUBLIC_KEY.fullmatch(line)
    require(match, error)
    encoded = match.group(1)
    blob = base64.b64decode(encoded, validate=True)
    require(blob.startswith(b"\0\0\0\x0bssh-ed25519\0\0\0\x20") and len(blob) == 51, error)
    digest = base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")
    return "ssh-ed25519 " + encoded, "SHA256:" + digest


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
                  "Cannot read the server key. Check MagicDNS, the verified known_hosts "
                  "entry, SSH login and the fleet key service.")
    return key_material(raw.decode("ascii", errors="replace"))


def manage(args):
    require(sys.platform == "darwin", "Run fleet key management on the admin Mac.")
    require(args and len(args) == {"inspect": 2, "register": 3, "revoke": 3}.get(args[0]), USAGE)
    action, host = args[:2]
    validate_host(host)
    title = "eksys-fleet/" + host
    if action != "inspect":
        fingerprint = args[2]
        validate_fingerprint(fingerprint)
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


def main(args):
    try:
        manage(args)
    except EnrollmentError as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

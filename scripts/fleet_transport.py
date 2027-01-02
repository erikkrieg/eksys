"""Run one attended deployment using a disposable copy of the public helpers."""

from contextlib import contextmanager
import io
import os
from pathlib import Path
import re
import secrets
import shlex
import subprocess
import sys
import tarfile

if __package__:
    from . import fleet_keys
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import fleet_keys


ROOT = Path(__file__).resolve().parents[1]
Disconnected = fleet_keys.fleet_peer.Disconnected
FILES = (
    "scripts/nix.sh", "scripts/activate.sh", "scripts/fleet.py", "scripts/fleet_keys.py",
    "scripts/fleet_peer.py", "scripts/fleet_plan.py", "scripts/fleet_trial.py",
    "scripts/fleet_seed.py", "scripts/fleet_deploy.py", "scripts/fleet_transport.py", "flake.lock",
)
ARGUMENT = re.compile(r"main|(?:seed-)?[0-9a-f]{64}")
TERMINAL = ("apply", "confirm")
ACTIONS = ("status", "seed", "prepare", "proof", "finish", "cancel", "reconcile", *TERMINAL)

# Repeat the identity check on every connection, including before extracting
# the archive. The directory is created once, exclusively, by the first call.
IDENTITY = """
umask 077
if [[ ! -f /etc/NIXOS || "$(hostname -s)" != "$1" ]]; then
    echo 'Expected the matching NixOS server.' >&2
    exit 1
fi
"""
PRIVATE = """
[[ -d $2 && ! -L $2 && -O $2 && "$(stat -c %a -- "$2")" == 700 ]]
"""


def verify(host):
    """Approve a first binding only at the start of an attended Mac deployment."""
    peer = fleet_keys.fleet_peer.resolve(host, approve=True)
    print(f"Verified Tailscale binding for {host} ({peer.device_id}), SSH Ed25519 {peer.fingerprint}.",
          file=sys.stderr, flush=True)
    return peer


def bundle():
    """Only regular files on the explicit list, without local ownership or timestamps."""
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as archive:
        for name in FILES:
            path = ROOT / name
            if path.resolve() != path or not path.is_file():
                raise ValueError(f"Expected a regular public helper at {name}.")
            data = path.read_bytes()
            entry = tarfile.TarInfo(name)
            entry.size = len(data)
            entry.mode = 0o600
            archive.addfile(entry, io.BytesIO(data))
    return stream.getvalue()


@contextmanager
def helper(host):
    """Yield a callable for this host only. The Mac never borrows a remote checkout."""
    fleet_keys.validate_host(host)
    if sys.platform != "darwin" or host == "eksys":
        raise ValueError("Deploy from the admin Mac to a named NixOS server.")
    directory = "/tmp/eksys-deploy-" + secrets.token_hex(16)

    def run(body, *, data=None, tty=False, timeout=30):
        command = shlex.join(["bash", "-ceu", IDENTITY + body, "deploy", host, directory])
        argv = fleet_keys.ssh_command(host, command, stdin=data is not None, tty=tty)
        return fleet_keys.run_ssh(argv, fleet_keys.ssh_environment(), data=data, tty=tty, timeout=timeout)

    def remote(action, *args, data=None, tty=False):
        if action not in ACTIONS or not all(
                isinstance(arg, str) and ARGUMENT.fullmatch(arg) for arg in args):
            raise ValueError("Invalid deployment action or argument.")
        if action == "seed":
            if not isinstance(data, bytes) or not data:
                raise ValueError("A seed requires a binary snapshot.")
        elif action == "proof":
            if not isinstance(data, bytes) or not re.fullmatch(rb"[0-9a-f]{64}", data):
                raise ValueError("A proof requires the exact challenge on standard input.")
        elif data is not None:
            raise ValueError("Only seed and proof accept binary data.")
        if tty is not (action in TERMINAL) or (tty and not os.isatty(0)):
            raise ValueError("Only apply and confirm require an attended terminal.")
        invocation = shlex.join(["bash", "./scripts/nix.sh", "deploy-remote", action, host, *args])
        # SSH keepalives catch lost connections even during a long build or attended sudo.
        timeout = None if tty or action in ("prepare", "finish", "reconcile") else 120
        return run(PRIVATE + 'cd -- "$2"\nexec ' + invocation, data=data, tty=tty, timeout=timeout)

    payload = bundle()
    run('mkdir -m 700 -- "$2"')
    completed = False
    try:
        run(PRIVATE + 'cd -- "$2"\nunset TAR_OPTIONS\ntar --no-same-owner -xf -', data=payload)
        yield remote
        completed = True
    finally:
        try:
            run(PRIVATE + 'rm -rf -- "$2"')
        except (ValueError, OSError, subprocess.SubprocessError):
            print(f"Could not remove the public deployment helpers at {host}:{directory}.",
                  file=sys.stderr)
            if completed:  # Preserve an earlier deployment failure if there was one.
                raise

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
FILES = (
    "scripts/nix.sh", "scripts/activate.sh", "scripts/fleet.py", "scripts/fleet_keys.py",
    "scripts/fleet_seed.py", "scripts/fleet_deploy.py", "scripts/fleet_transport.py", "flake.lock",
)
ARGUMENT = re.compile(r"main|(?:seed-)?[0-9a-f]{64}")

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

    def run(body, *, data=None, tty=False):
        command = shlex.join(["bash", "-ceu", IDENTITY + body, "deploy", host, directory])
        argv = fleet_keys.ssh_command(host, command, stdin=data is not None, tty=tty)
        result = subprocess.run(
            argv, env=fleet_keys.ssh_environment(), check=True, input=data,
            stdin=None if tty or data is not None else subprocess.DEVNULL,
            stdout=None if tty else subprocess.PIPE,
        )
        return None if tty else result.stdout

    def remote(action, *args, data=None, tty=False):
        if action not in ("status", "seed", "apply", "finish") or not all(
                isinstance(arg, str) and ARGUMENT.fullmatch(arg) for arg in args):
            raise ValueError("Invalid deployment action or argument.")
        if action == "seed":
            if not isinstance(data, bytes) or not data:
                raise ValueError("A seed requires a binary snapshot.")
        elif data is not None:
            raise ValueError("Only a seed accepts binary data.")
        if tty is not (action == "apply") or (tty and not os.isatty(0)):
            raise ValueError("Only apply requires an attended terminal.")
        invocation = shlex.join(["bash", "./scripts/nix.sh", "deploy-remote", action, host, *args])
        return run(PRIVATE + 'cd -- "$2"\nexec ' + invocation, data=data, tty=tty)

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
        except (OSError, subprocess.SubprocessError):
            print(f"Could not remove the public deployment helpers at {host}:{directory}.",
                  file=sys.stderr)
            if completed:  # Preserve an earlier deployment failure if there was one.
                raise

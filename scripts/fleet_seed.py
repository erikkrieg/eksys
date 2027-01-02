"""Transfer one reviewed server source before its deploy key exists."""

import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile

# Standalone entrypoints use python -I. Load only our sibling modules.
if __package__:
    from . import fleet, fleet_keys
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import fleet
    import fleet_keys


RECEIVER = 'cd "$HOME/eksys" && exec bash ./scripts/nix.sh receive-seed'


def packet(host, revision, archive):
    blob = f"{host} {revision}\n".encode("ascii") + archive
    return "seed-" + hashlib.sha256(blob).hexdigest(), blob


def send(host, revision):
    fleet.require(sys.platform == "darwin", "Send the bootstrap source from the admin Mac.")
    fleet.require(fleet.HOST.fullmatch(host) and host != "eksys" and fleet.COMMIT.fullmatch(revision),
                  "Use a short server hostname and a reviewed, full fleet commit ID.")
    _, archive = fleet.download(revision, host)
    # The operator gets the digest from this trusted Mac, never from the remote shell.
    ticket, blob = packet(host, revision, archive)
    try:
        fleet_keys.run_ssh(fleet_keys.ssh_command(host, RECEIVER, stdin=True),
                           fleet_keys.ssh_environment(), data=blob, timeout=120, quiet=True)
    except fleet_keys.fleet_peer.Disconnected:
        raise
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("Bootstrap transfer failed. Verify the Tailscale binding, login, ~/eksys checkout "
                         "and that the server has no saved fleet revision.") from exc
    print(f"Staged {revision} for {host}. No activation requested.")
    print(f"On the server run 'just check fleet/{host} {ticket}'.")


def receive(stream):
    name = fleet.local_server()
    fleet.require(name and name != "eksys" and fleet.HOST.fullmatch(name),
                  "Bootstrap reception requires a named NixOS host.")
    state = fleet.state_dir()
    fleet.require(not any(os.path.lexists(state / "fleet" / name / file)
                          for file in ("pin.json", "pending.json")),
                  "A fleet revision is already enrolled or pending.")
    blob = stream.read(fleet.MAX_SOURCE + 131)
    fleet.require(len(blob) <= fleet.MAX_SOURCE + 130, "Oversized bootstrap source.")
    fleet.parse_seed(blob, name)
    directory = fleet.private_dir(state / "seeds")
    ticket = "seed-" + hashlib.sha256(blob).hexdigest()
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        path = Path(tmp) / "snapshot"
        path.write_bytes(blob)
        os.replace(path, directory / ticket)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        if sys.argv[1:] == ["receive"]:
            receive(sys.stdin.buffer)
        elif len(sys.argv) == 4 and sys.argv[1] == "send":
            send(*sys.argv[2:])
        else:
            sys.exit("Use 'just fleet-seed HOST REV' on the Mac.")
    except (OSError, ValueError, tarfile.TarError, subprocess.SubprocessError) as exc:
        sys.exit(str(exc))

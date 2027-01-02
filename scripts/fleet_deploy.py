"""One attended command for first enrollment, retry and routine server updates."""

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile

if __package__:
    from . import fleet, fleet_keys, fleet_seed, fleet_transport
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import fleet
    import fleet_keys
    import fleet_seed
    import fleet_transport


def validate(host, revision):
    fleet.require(fleet.HOST.fullmatch(host) and host != "eksys",
                  "Choose a short NixOS server name.")
    fleet.require(revision == "main" or fleet.COMMIT.fullmatch(revision),
                  "Use main or the full 64-character private commit.")


def confirm(message, phrase):
    fleet.require(sys.stdin.isatty(), "Run this step in an attended terminal.")
    print(message, file=sys.stderr, flush=True)
    fleet.require(input(f"Type '{phrase}' to continue: ") == phrase, "Cancelled.")


def identity(pin):
    # The NAR describes the files themselves. GitHub and Git can order or
    # compress the same tree differently on the Mac and server.
    values = [pin[key] for key in ("revision", "source", "derivation", "system")]
    fleet.require(all(isinstance(v, str) and v for v in values)
                  and fleet.COMMIT.fullmatch(values[0]), "Invalid fleet selection.")
    return hashlib.sha256(json.dumps(values).encode()).hexdigest()


def evaluate(host, pin, raw):
    cache = fleet.evaluation_cache()
    env = fleet.nix_environment(cache)
    with tempfile.TemporaryDirectory(prefix="deploy-", dir=cache) as work:
        # The installable uses the frozen path in the separate evaluation
        # store. Require the fetch service even when updating an existing host.
        build, record = fleet.prepare(host, raw, Path(work), cache, env, bootstrap=True)
    return dict(pin, **record), build, env


def system_paths():
    return tuple(str(Path(p).resolve(strict=True)) for p in (
        "/run/current-system", "/nix/var/nix/profiles/system"))


def installation_present():
    # Loss of a user's pin, a rollback or a missing socket is not a fresh host.
    return any(os.path.lexists(path) for path in (
        fleet.FETCH_SOCKET, "/run/eksys-fleet-key", "/var/lib/eksys-fleet-key",
        "/etc/systemd/system/eksys-fleet-key.service",
        "/etc/systemd/system/eksys-fleet-fetch.socket"))


@contextmanager
def server_state(host):
    fleet.require(fleet.local_server() == host and host != "eksys" and fleet.HOST.fullmatch(host),
                  "Run on the matching NixOS host.")
    state = fleet.state_dir()
    with fleet.activation_lock(state, "deploy"):
        directory = fleet.private_dir(state / "fleet" / host)
        saved = fleet.saved_state(directory)
        running, profile = system_paths()
        fleet.require(running == profile, "Running system and boot profile disagree. "
                      "Check for a partial switch or rollback before deploying.")
        if saved:
            current = saved["current"]
            fleet.require(current.get("system") == running,
                          "System differs from the last successful fleet switch. "
                          "Inspect the generation and services before deploying.")
            fleet.require(type(saved.get("enrolling", False)) is bool
                          and isinstance(current.get("sha256"), str)
                          and fleet.COMMIT.fullmatch(current["sha256"]),
                          "Invalid enrollment state or saved data digest.")
            identity(current)
        else:
            target = state / "target"
            fleet.require(not installation_present() and not (directory / "pin.json").exists()
                          and not (target.exists() and target.read_bytes().startswith(b"fleet/")),
                          "Found an existing installation without a successful pin. "
                          "Check the login, saved state and last activation. Refusing to reseed.")
        yield directory, saved, running


def verified_fetch(host, current):
    pin, raw = fleet.fetch_server(host, current["revision"])
    fetched, _, _ = evaluate(host, pin, raw)
    fleet.require(identity(fetched) == identity(current),
                  "Fresh fetch differs from the activated configuration.")
    return fetched, raw


def apply(host, revision, expected=None):
    first = bool(fleet.SEED.fullmatch(revision))
    if first:
        fleet.require(expected and fleet.COMMIT.fullmatch(expected), "Missing Mac evaluation.")
    else:
        validate(host, revision)
        fleet.require(expected is None, "Unexpected enrollment argument.")

    with server_state(host) as (directory, saved, running):
        current = saved.get("current")
        fleet.require(not saved.get("enrolling"), f"Resume 'just deploy {host}' on the Mac.")
        if first:
            pin, raw = fleet.resolve("select", revision, directory, saved)
        else:
            fleet.require(current, f"First run 'just deploy {host}' on the admin Mac.")
            # Resolve main once. Build and switch only the bytes evaluated here.
            pin, raw = fleet.fetch_server(host, revision)
        candidate, build, env = evaluate(host, pin, raw)
        print(f"{host} at {candidate['revision']}", flush=True)
        if first:
            fleet.require(identity(candidate) == expected, "The server evaluation differs from the Mac.")
        elif current["revision"] == candidate["revision"]:
            fleet.require(identity(current) == identity(candidate),
                          "A saved revision evaluated differently. Review the inputs.")
            payload = directory / current["sha256"]
            target = fleet.state_dir() / "target"
            if (current["sha256"] == candidate["sha256"]
                    and payload.exists() and fleet.read_private(payload) == raw
                    and target.exists() and target.read_bytes() == f"fleet/{host}\n".encode()):
                print(f"{host} is up to date.")
                return

        switch = running != candidate["system"]
        fleet.require(current or switch, "Found the candidate already active without a successful pin.")
        if switch:
            caution = (" Confirm console recovery, a second login and password sudo first."
                       if first else "")
            confirm(f"Switch {host} persistently to the system above?{caution}", "yes")
            output = subprocess.check_output(build, text=True, env=env).strip()
            fleet.require(candidate["system"] == output, "Build differs from the evaluated system.")

        with fleet.stage_selection(directory, saved, candidate, raw, enrolling=first):
            fleet.require(system_paths() == (running, running), "System changed during deployment.")
            if switch:
                subprocess.run(["bash", "./scripts/activate.sh", "nixos", output], check=True, env=env)
                fleet.require(system_paths() == (output, output),
                              "Switch did not activate and persist the selected system.")

        if first:
            (fleet.state_dir() / "seeds" / revision).unlink(missing_ok=True)
        elif switch:
            verified_fetch(host, candidate)
        else:
            print("Updated the saved selection. The active system is unchanged.")


def remote_action(action, host, args, stream=None):
    """Private SSH protocol. Only apply runs with a terminal and can invoke sudo."""
    if action == "apply" and len(args) in (1, 2):
        apply(host, *args)
        return
    with server_state(host) as (directory, saved, _):
        if action == "status" and not args:
            if not saved:
                print("new")
            else:
                current = saved["current"]
                phase = "enrolling" if saved.get("enrolling") else "ready"
                print(phase, current["revision"], identity(current))
        elif action == "seed" and not args and not saved:
            fleet_seed.receive(stream)
        elif action == "finish" and len(args) == 1 and saved.get("enrolling"):
            current = saved["current"]
            fleet.require(args[0] == identity(current), "The host selection changed during enrollment.")
            pin, raw = verified_fetch(host, current)
            with fleet.stage_selection(directory, saved, pin, raw):
                fleet.require(system_paths() == (pin["system"], pin["system"]),
                              "System changed during enrollment.")
        else:
            raise ValueError("Unexpected deployment request or changed enrollment state.")


def status(remote):
    reply = remote("status")
    if reply == b"new\n":
        return "new", None, None
    match = re.fullmatch(rb"(enrolling|ready) ([0-9a-f]{64}) ([0-9a-f]{64})\n", reply)
    fleet.require(match, "Unexpected server status. Refusing to enroll or deploy.")
    return tuple(value.decode("ascii") for value in match.groups())


def enroll(remote, host, revision, pending):
    """Resume only a recorded first enrollment. A routine fetch error never enters here."""
    title = "eksys-fleet/" + host
    if not pending:
        fleet.require(all(entry["title"] != title for entry in fleet_keys.entries()),
                      "A deploy key already exists for this host. Check its identity before enrollment.")
    pin, archive = fleet.download(revision, host)
    candidate, _, _ = evaluate(host, pin, archive)
    commit, expected = candidate["revision"], identity(candidate)
    if not pending:
        ticket, blob = fleet_seed.packet(host, commit, archive)
        remote("seed", data=blob)
        remote("apply", ticket, expected, tty=True)
    fleet.require(status(remote) == ("enrolling", commit, expected),
                  "The first switch does not match the Mac evaluation. Stopping before registration.")

    _, fingerprint = fleet_keys.read_key(host)
    if not fleet_keys.lookup(title, fingerprint):
        confirm(f"Compare {host}'s deploy key {fingerprint} with the eksys-fleet-key console message.\n"
                "If the message scrolled away, run this on the trusted console.\n"
                "  ssh-keygen -lf /run/eksys-fleet-key/id_ed25519.pub -E sha256\n"
                "Only approve a verified first enrollment. This grants read access to the private repo.",
                f"register {host}")
        # Re-read the public key and GitHub state after the operator's comparison.
        fleet_keys.manage(["register", host, fingerprint])
    remote("finish", expected)
    fleet.require(status(remote) == ("ready", commit, expected), "Could not verify enrollment.")
    print(f"Enrolled {host} at {commit}.")


def mac_deploy(host, revision):
    validate(host, revision)
    with fleet_transport.helper(host) as remote:
        phase, previous, _ = status(remote)
        if phase == "new":
            enroll(remote, host, revision, pending=False)
            return
        if phase == "enrolling":
            print(f"Finishing enrollment of {host} at {previous}.")
            enroll(remote, host, previous, pending=True)
            if previous == revision:
                return
        remote("apply", revision, tty=True)
        phase, selected, _ = status(remote)
        fleet.require(phase == "ready" and revision in ("main", selected),
                      "Could not verify the selected revision after deployment.")
        print(f"Verified {host} at {selected}.")


def deploy(host, revision="main"):
    validate(host, revision)
    if fleet.local_server() is not None:
        apply(host, revision)
    else:
        fleet.require(sys.platform == "darwin", "Deploy from the Mac or the matching NixOS server.")
        fleet.require(sys.stdin.isatty(), "Run deployment in an attended terminal.")
        mac_deploy(host, revision)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        if sys.argv[1:2] == ["deploy"] and len(sys.argv) in (3, 4):
            deploy(*sys.argv[2:])
        elif sys.argv[1:2] == ["deploy-remote"] and len(sys.argv) >= 4:
            remote_action(sys.argv[2], sys.argv[3], sys.argv[4:], stream=sys.stdin.buffer)
        else:
            raise ValueError("Usage: just deploy HOST [REV]")
    except (EOFError, KeyboardInterrupt):
        sys.exit("Cancelled.")
    except subprocess.CalledProcessError as exc:
        sys.exit(f"Deployment stopped ({exc.returncode}). Check the error above and the last successful selection.")
    except (OSError, ValueError, KeyError, TypeError, tarfile.TarError, subprocess.SubprocessError) as exc:
        sys.exit(f"Deployment stopped. {exc}")

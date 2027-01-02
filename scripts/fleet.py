"""Use a pinned, published fleet output. Never import a neighboring checkout."""

import argparse
import base64
from contextlib import contextmanager
import fcntl
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import re
import socket
import stat
import subprocess
import sys
import tarfile
import tempfile


REPOSITORY = "erikkrieg/eksys-fleet"
# This repository uses Git's SHA-256 object format.
COMMIT = re.compile(r"[0-9a-f]{64}")
HOST = re.compile(r"[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?")
REX_ID = re.compile(r"host:[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
MAX_SOURCE = 16 * 1024 * 1024
ROOT = Path(__file__).resolve().parents[1]
FETCH_SOCKET = Path("/run/eksys-fleet-fetch.sock")
SEED = re.compile(r"seed-([0-9a-f]{64})")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def unique_fields(pairs):
    result = dict(pairs)
    require(len(pairs) == len(result), "Duplicate JSON field.")
    return result


def validate_client(raw):
    """Reject unsafe connection records before staging anything for Nix."""
    data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_fields)
    require(isinstance(data, dict) and set(data) == {"version", "hosts", "builder"}
            and type(data["version"]) is int and data["version"] == 1,
            "Expected version 1 of client.json.")
    require(isinstance(data["hosts"], list) and data["hosts"], "The fleet client has no hosts.")
    aliases, ids = set(), set()
    fields = {"alias", "user", "rexId"}
    for host in data["hosts"]:
        require(isinstance(host, dict) and set(host) in (fields, fields | {"rexApp"})
                and all(isinstance(host[key], str) for key in fields)
                and isinstance(host.get("rexApp", False), bool)
                and HOST.fullmatch(host["alias"]) and REX_ID.fullmatch(host["rexId"])
                and re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", host["user"]),
                "Invalid SSH alias, login or Rex host ID.")
        require(host["alias"] not in aliases and host["rexId"] not in ids,
                "Duplicate SSH alias or Rex host ID.")
        aliases.add(host["alias"])
        ids.add(host["rexId"])

    builder = data["builder"]
    if builder is None:
        return
    require(isinstance(builder, dict) and set(builder) == {"alias", "publicHostKey"}
            and isinstance(builder["alias"], str) and builder["alias"] in aliases
            and isinstance(builder["publicHostKey"], str), "Invalid builder or unknown host.")
    # Nix expects base64 of a known_hosts key (itself type + base64 blob).
    key = base64.b64decode(builder["publicHostKey"], validate=True)
    match = re.fullmatch(rb"ssh-ed25519 ([A-Za-z0-9+/]{68})\n?", key)
    require(base64.b64encode(key).decode("ascii") == builder["publicHostKey"]
            and match and base64.b64decode(match[1], validate=True).startswith(
        b"\0\0\0\x0bssh-ed25519\0\0\0\x20"), "Invalid Ed25519 builder key.")


def archive_files(raw):
    """Read regular files below a GitHub tarball's single top-level folder."""
    root = None
    total = 0
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as archive:
        for index, member in enumerate(archive):
            parts = Path(member.name).parts
            require(index < 2048 and parts and not member.name.startswith("/")
                    and not {"..", ".git"}.intersection(parts), "Unsafe fleet archive path.")
            root = root or parts[0]
            require(parts[0] == root, "Expected one archive root.")
            if member.isdir():
                continue
            total += member.size
            require(len(parts) > 1 and member.isfile() and 0 <= member.size <= MAX_SOURCE
                    and total <= MAX_SOURCE, "Unexpected archive entry or oversized source.")
            with archive.extractfile(member) as source:
                yield Path(*parts[1:]), source, member


def server_source(raw, name):
    # Apply the same narrow selection to GitHub archives and socket replies.
    # New top-level files must be explicitly approved before reaching a host.
    common = {"flake.nix", "flake.lock", "client.json",
              "hosts/nixos/default.nix", "hosts/nixos/disks.nix"}
    require(0 < len(raw) <= MAX_SOURCE, "Missing or oversized fleet archive.")
    buf = io.BytesIO()
    seen = set()
    with tarfile.open(fileobj=buf, mode="w") as selected:
        for path, stream, member in archive_files(raw):
            parts = path.parts
            if path.suffix == ".md" or not (
                str(path) in common or parts[0] in ("inventory", "traits")
                or parts[:3] == ("hosts", "nixos", name)
            ):
                continue
            require(str(path) not in seen, "Duplicate fleet source path.")
            seen.add(str(path))
            entry = tarfile.TarInfo(f"source/{path}")
            entry.mode = 0o700 if member.mode & stat.S_IXUSR else 0o600
            entry.size = member.size
            selected.addfile(entry, stream)
    require({"flake.nix", "flake.lock", f"hosts/nixos/{name}/default.nix"} <= seen,
            f"Missing fleet source for {name}.")
    return gzip.compress(buf.getvalue(), mtime=0)


def unpack_server(raw, dest):
    for path, source, member in archive_files(raw):
        output = dest / path
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open("xb") as stream:
            stream.write(source.read())
        if member.mode & stat.S_IXUSR:
            output.chmod(0o700)
    require(all((dest / name).is_file() for name in ("flake.nix", "flake.lock")),
            "Missing fleet flake or lock.")


def api(path, *args):
    return subprocess.check_output([
        "gh", "api", "--hostname", "github.com", f"repos/{REPOSITORY}/{path}", *args,
    ])


def download(revision, name):
    """Workstation GitHub API access. The server never needs a gh login."""
    require(revision == "main" or COMMIT.fullmatch(revision), "Use main, previous or a full fleet commit ID.")
    if revision == "main":
        # Read only the ref. The commits API can include patches for other files.
        revision = api("git/ref/heads/main", "--jq", ".object.sha").decode("ascii").strip()
    require(COMMIT.fullmatch(revision), "Use main, previous or a full fleet commit ID.")
    if name == "eksys":
        raw = api(f"contents/client.json?ref={revision}", "-H", "Accept: application/vnd.github.raw+json")
    else:
        raw = server_source(api(f"tarball/{revision}"), name)
    require(len(raw) <= MAX_SOURCE, "Oversized fleet download.")
    return {"revision": revision, "sha256": hashlib.sha256(raw).hexdigest()}, raw


@contextmanager
def service_socket(path=None):
    path = FETCH_SOCKET if path is None else path
    info = path.lstat()
    require(stat.S_ISSOCK(info.st_mode) and info.st_uid == os.getuid()
            and stat.S_IMODE(info.st_mode) == 0o600,
            "The fleet socket must be private to the operator. Check the login and socket unit.")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(130)
        connection.connect(str(path))
        yield connection


def fetch_server(name, revision):
    """Request one snapshot from the installed service. Never fall back to gh."""
    require(HOST.fullmatch(name) and name == local_server() and name != "eksys",
            "Use the matching NixOS host or check a different target on the Mac.")
    require(revision == "main" or COMMIT.fullmatch(revision), "Use main, previous or a full fleet commit ID.")
    try:
        with service_socket() as connection:
            connection.sendall(f"{name} {revision}\n".encode("ascii"))
            connection.shutdown(socket.SHUT_WR)
            with connection.makefile("rb") as reply:
                header = reply.readline(66)
                require(re.fullmatch(rb"[0-9a-f]{64}\n", header),
                        "Fleet fetch failed. Check the read-only deploy key and the fetch service journal.")
                actual = header[:-1].decode("ascii")
                require(revision in ("main", actual), "The service returned a different commit.")
                raw = server_source(reply.read(MAX_SOURCE + 1), name)
    except OSError as exc:
        raise ValueError(f"Fleet service unavailable ({exc}). Check the socket and deploy key. "
                         f"First enrollment starts with 'just deploy {name}' on the Mac.") from exc
    return {"revision": actual, "sha256": hashlib.sha256(raw).hexdigest()}, raw


def private_dir(path):
    require(path.is_absolute() and not path.is_symlink() and not path.resolve().is_relative_to(ROOT),
            f"Expected a private directory outside the checkout at {path}.")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.stat()
    require(info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o700,
            f"Expected owner-only permissions (0700) on {path}.")
    return path.resolve()


def read_private(path):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077,
            f"Expected a private regular file at {path}.")
    require(info.st_size <= MAX_SOURCE + 130, "Oversized fleet state file.")
    return path.read_bytes()


def sync_dir(path):
    fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def save_private(path, data):
    """Replace one file durably, without following the previous entry."""
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        staged = Path(tmp) / "data"
        with staged.open("xb") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(staged, path)
        sync_dir(path.parent)


def state_dir():
    return Path(os.getenv("XDG_STATE_HOME") or Path.home() / ".local/state") / "eksys"


def parse_seed(blob, name):
    """An operator on the Mac binds the hostname, commit and bytes with one digest."""
    header, newline, archive = blob.partition(b"\n")
    host, _, revision = header.decode("ascii").partition(" ")
    require(newline and host == name and COMMIT.fullmatch(revision),
            "Bootstrap source must name this NixOS host and a full commit.")
    raw = server_source(archive, name)
    return {"revision": revision, "sha256": hashlib.sha256(raw).hexdigest()}, raw


class Busy(ValueError):
    pass


@contextmanager
def activation_lock(state, action):
    if action == "check":
        yield
        return
    # An overnight session and an interactive session can share a login.
    area = private_dir(state / "fleet")
    target = state / "target"
    require(not target.is_symlink() and (not target.exists() or target.is_file())
            and state.stat().st_dev == area.stat().st_dev and os.access(state, os.W_OK),
            f"Cannot safely record the selected target in {target}.")
    with (area / "activation.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise Busy("Another fleet rebuild is in progress.") from exc
        yield


def resolve(action, revision, directory, saved):
    # Only checks can follow a moving branch on NixOS.
    if not revision and (action == "update" or (action == "check" and not saved)):
        revision = "main"
    name = directory.name
    local = local_server()
    if local is not None:
        require(local == name and name != "eksys",
                "A server may only request its own system. Check other targets on the Mac.")
        if SEED.fullmatch(revision):
            require(not saved and action in ("check", "select"), "Bootstrap is for first enrollment only.")
            blob = read_private(private_dir(state_dir() / "seeds") / revision)
            require(revision == "seed-" + hashlib.sha256(blob).hexdigest(),
                    "Bootstrap source does not match the digest from the Mac.")
            return parse_seed(blob, name)
        require(action == "check" or revision != "main",
                f"Use 'just deploy {name}' for the latest system or supply a full commit.")
    if revision and revision != "previous":
        return fetch_server(name, revision) if local is not None else download(revision, name)
    slot = "previous" if revision else "current"
    pin = saved.get(slot)
    require(pin and COMMIT.fullmatch(pin["revision"]) and re.fullmatch("[0-9a-f]{64}", pin["sha256"]),
            f"Missing {slot} fleet revision. Check 'just check fleet/{directory.name} main' first.")
    try:
        raw = read_private(directory / pin["sha256"])
    except FileNotFoundError as exc:
        raise ValueError(f"Missing saved data for {pin['revision']}. "
                         f"Check 'just check fleet/{directory.name} {pin['revision']}' to refetch.") from exc
    require(hashlib.sha256(raw).hexdigest() == pin["sha256"], "Changed fleet data. Refusing rebuild.")
    return dict(pin), raw


def nix_environment(cache):
    env = os.environ.copy()
    # No GitHub CLI credentials cross the evaluation or activation boundary.
    for key in ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN",
                "NIX_REMOTE"):
        env.pop(key, None)
    env["XDG_CACHE_HOME"] = str(cache / "cache")
    env["NIX_CONFIG"] = """experimental-features = nix-command flakes
builders =
flake-registry =
accept-flake-config = false
allow-import-from-derivation = false"""
    return env


def prepare(name, raw, temp, cache, env, *, bootstrap=False):
    """Freeze the original source and verify its lock before any override."""
    source = temp / "input"
    source.mkdir()
    mac = name == "eksys"
    options = ["--no-update-lock-file"]
    if mac:
        validate_client(raw)
        (source / "client.json").write_bytes(raw)
        root = "."
        options = ["--override-input", "fleet-client", f"path:{source}", "--no-write-lock-file"]
        attr = "darwinConfigurations.eksys.system"
    else:
        unpack_server(raw, source)
        root = f"path:{source}"
        attr = f"nixosConfigurations.{name}.config.system.build.toplevel"

    store = cache / "store"
    require(not store.is_symlink(), "Refusing a symlinked evaluation store.")
    nix = ["nix", "--store", str(store)]
    # Metadata alone can report a lazy Git tree that isn't materialized.
    source_info = json.loads(subprocess.check_output(
        [*nix, "flake", "prefetch", "--json", root], env=env))
    expected = source_info.get("hash")
    require(isinstance(expected, str) and expected.startswith("sha256-"),
            "Nix flake prefetch did not return a SHA-256 source hash.")
    frozen = store / source_info["storePath"].lstrip("/")
    metadata = json.loads(subprocess.check_output(
        [*nix, "flake", "metadata", "--no-update-lock-file", "--json", f"path:{frozen}"], env=env))
    # Lazy flake metadata can omit locked.narHash for a path input. Verify
    # the actual snapshot against prefetch and any hash reported in metadata.
    source_hash = subprocess.check_output(
        [*nix, "hash", "path", "--type", "sha256", "--sri", str(frozen)], env=env, text=True).strip()
    require(source_hash == expected and metadata["locked"].get("narHash", expected) == expected,
            "Inconsistent source snapshot. The frozen files or Nix metadata differ from prefetch.")
    locks = metadata["locks"]
    inputs = locks["nodes"][locks["root"]].get("inputs", {})
    if mac:
        # Nix only warns if the target of --override-input is absent.
        node = locks["nodes"].get(inputs.get("fleet-client"), {})
        require(node.get("flake") is False and node.get("locked") == {"type": "path", "path": "./client"},
                "Expected the public flake's empty, data-only fleet-client input.")
        locked = source_info.get("locked", {})
    else:
        key = inputs.get("eksys")
        locked = locks["nodes"][key]["locked"] if key else {}
    installable = f"path:{frozen}#{attr}"
    check_target = installable
    # Nix coerces an attribute set with an outPath field to a string.
    describe = "d: { derivation = d.drvPath; system = d.outPath; }"
    if bootstrap:
        # The command needs the fetch service for initial access and every
        # subsequent deployment. Reject revisions that would remove it.
        check_target = f"path:{frozen}#nixosConfigurations.{name}.config"
        describe = (f'c: if c.fleet.access.enable or false then ({describe}) c.system.build.toplevel '
                    'else throw "This host has no fleet access service in the selected revision."')
    drv = json.loads(subprocess.check_output([
        *nix, "eval", *options, "--json", check_target, "--apply", describe,
    ], env=env))
    print(drv["derivation"], flush=True)
    build = ["nix", "--store", "daemon", "build", "--eval-store", str(store), "--builders", "",
             "--no-link", "--print-out-paths", *options, installable]
    return build, {
        "source": source_hash,
        "publicRevision": locked.get("dirtyRev") or locked.get("rev"),
        "lock": hashlib.sha256((frozen / "flake.lock").read_bytes()).hexdigest(),
        **drv,
    }


def local_server():
    return socket.gethostname().split(".")[0] if Path("/etc/NIXOS").is_file() else None


def evaluation_cache():
    cache_home = Path(os.getenv("XDG_CACHE_HOME") or Path.home() / ".cache")
    cache = private_dir(Path(os.getenv("FLEET_EVAL_DIR") or cache_home / "eksys-fleet"))
    require(not (cache / "cache").is_symlink(), "Refusing a symlinked Nix cache.")
    return cache


def saved_state(directory):
    manifest = directory / "pin.json"
    require(not manifest.is_symlink(), "Refusing a symlinked fleet pin.")
    saved = json.loads(read_private(manifest), object_pairs_hook=unique_fields) if manifest.exists() else {}
    require(isinstance(saved, dict) and (not saved or isinstance(saved.get("current"), dict)),
            "Invalid saved fleet pin.")
    return saved


@contextmanager
def stage_selection(directory, saved, pin, raw, *, enrolling=False):
    """Prepare the entire selection first. Promote only on a successful return."""
    prior = saved.get("current")
    if prior and prior["revision"] == pin["revision"]:
        prior = saved.get("previous")
    record = {"current": pin, "previous": prior}
    if enrolling:
        record["enrolling"] = True
    with tempfile.TemporaryDirectory(prefix="candidate-", dir=directory) as scratch:
        stage = Path(scratch)
        (stage / "data").write_bytes(raw)
        (stage / "pin").write_text(json.dumps(record, indent=2) + "\n")
        (stage / "target").write_text(f"fleet/{directory.name}\n")
        for item in ("data", "pin", "target"):
            with (stage / item).open("rb") as stream:
                os.fsync(stream.fileno())
        yield
        os.replace(stage / "data", directory / pin["sha256"])
        sync_dir(directory)
        os.replace(stage / "pin", directory / "pin.json")
        sync_dir(directory)
        os.replace(stage / "target", state_dir() / "target")
        sync_dir(state_dir())


def run(action, target, revision):
    os.umask(0o077)
    prefix, _, name = target.partition("/")
    require(prefix == "fleet" and HOST.fullmatch(name), "Expected fleet/NAME.")
    mac = name == "eksys"
    if action != "check":
        if mac:
            require(platform.system() == "Darwin", "The personal Mac target requires macOS.")
        else:
            require(local_server() == name,
                    "Select a matching local NixOS host. Use 'just check' for other machines.")
    state = state_dir()
    cache = evaluation_cache()
    directory = state / "fleet" / name
    env = nix_environment(cache)
    with activation_lock(state, action), tempfile.TemporaryDirectory(prefix="review-", dir=cache) as work:
        temp = Path(work)
        if action != "check" or directory.exists():
            directory = private_dir(private_dir(state / "fleet") / name)
        saved = saved_state(directory)
        if not mac and action != "check":
            # Only the external Mac can test inbound access. Local builds
            # (including a cached rebuild) never change either system link.
            require(not os.path.lexists(directory / "pending.json"),
                    f"A trial is pending. Resume 'just deploy {name}' on the Mac.")
        require(action == "check" or not saved.get("enrolling"),
                f"Resume 'just deploy {name}' on the Mac before another switch.")
        pin, raw = resolve(action, revision, directory, saved)
        print(f"{target} at {pin['revision']} (sha256 {pin['sha256']})", file=sys.stderr)
        bootstrap = bool(SEED.fullmatch(revision))
        build, record = prepare(name, raw, temp, cache, env, bootstrap=bootstrap)
        if action == "check":
            if mac:
                print(f"Select the checked revision on its host with 'just bt {target} {pin['revision']}'.",
                      file=sys.stderr)
            else:
                print(f"Deploy this revision on the Mac with 'just deploy {name} {pin['revision']}'.",
                      file=sys.stderr)
            return
        output = subprocess.check_output(build, text=True, env=env).strip()
        require(record["system"] == output, "Build produced a different output than the checked system.")
        if not mac:
            print(f"Built {output}. No system or selection changed.\n"
                  f"To activate, run 'just deploy {name} {pin['revision']}' on the Mac.", file=sys.stderr)
            return
        pin.update(record)
        with stage_selection(directory, saved, pin, raw):
            # All Nix work is complete before requesting administrator access.
            subprocess.run(["bash", "./scripts/activate.sh", "darwin", output],
                           check=True, env=env)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("check", "select", "rebuild", "update"))
    parser.add_argument("target")
    parser.add_argument("revision", nargs="?", default="")
    args = parser.parse_args()
    try:
        run(args.action, args.target, args.revision)
    except (OSError, ValueError, KeyError, TypeError, tarfile.TarError, subprocess.CalledProcessError) as exc:
        sys.exit(f"{args.target}: {exc}")


if __name__ == "__main__":
    main()

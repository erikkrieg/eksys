"""Root half of an attended NixOS deployment. Run only from the Nix store.

The SSH terminal can disappear at any time. An independent systemd service
owns recovery. Each activation gets its own bounded cgroup. Only the process
that observed a successful rebuild can publish the next phase.
"""

from contextlib import contextmanager
import base64
import fcntl
import grp
import hashlib
import hmac
import json
import math
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import sys
import tempfile
import time


ACTIVATION_TIMEOUT = 300
CONFIRM_TIMEOUT = 300
SAVE_TIMEOUT = 180
HEALTH_TIMEOUT = 50
RESTORE_TIMEOUT = 300
STOP_TIMEOUT = 10
WATCHDOG_TIMEOUT = 30

STATE = Path("/var/lib/eksys-deploy")
ROOTS = Path("/nix/var/nix/gcroots/eksys-deploy")
KEY_DIR = Path("/var/lib/eksys-fleet-key")
PUBLIC_DIR = Path("/run/eksys-fleet-key")
FETCH_SOCKET = Path("/run/eksys-fleet-fetch.sock")
DEPLOY_SOCKET = Path("/run/eksys-deploy.sock")
RUNNING = Path("/run/current-system")
PROFILE = Path("/nix/var/nix/profiles/system")
BOOT_ID = Path("/proc/sys/kernel/random/boot_id")
CGROUP = Path("/sys/fs/cgroup/system.slice")
WORKER = Path(__file__)
ROOT = 0
HEX = re.compile(r"[0-9a-f]{64}")
STORE = r"/nix/store/[0-9a-df-np-sv-z]{32}-"
FINISHED = ("committed", "reverted", "review")
UNITS = {"testing": "trial", "saving": "save", "restoring": "restore"}
ACCESS_UNITS = ("tailscaled.service", "sshd.service", "nix-daemon.socket")
HEALTH_UNITS = (*ACCESS_UNITS, "eksys-fleet-fetch.socket", "eksys-fleet-key.service")


def require(condition, message="Invalid deployment state. Inspect the host locally."):
    if not condition:
        raise ValueError(message)


def now():
    # Count time spent suspended and ignore changes to the wall clock.
    return time.clock_gettime_ns(time.CLOCK_BOOTTIME)


def until(seconds):
    return now() + seconds * 1_000_000_000


def remaining(row):
    seconds = (row["deadline"] - now()) / 1_000_000_000
    require(seconds > 0, "The deployment deadline has passed.")
    return seconds


def validate(row):
    fields = ("host", "attempt", "revision", "identity", "old", "new", "kind", "phase", "boot")
    require(isinstance(row, dict) and all(isinstance(row.get(k), str) for k in fields))
    host = row["host"]
    require(re.fullmatch(r"[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?", host) and host != "eksys")
    require(all(HEX.fullmatch(row[k]) for k in ("attempt", "revision", "identity")))
    system = STORE + "nixos-system-" + re.escape(host) + r"-[a-zA-Z0-9+._=-]+"
    require(all(re.fullmatch(system, row[k]) for k in ("old", "new")) and row["old"] != row["new"])
    require(row["kind"] in ("first", "update"))
    if "approval" in row:
        require(isinstance(row["approval"], str) and HEX.fullmatch(row["approval"]))
    require(row["phase"] in (*FINISHED, *UNITS, "starting", "waiting"))
    require(type(row.get("deadline")) is int and row["deadline"] >= 0)
    require(row.get("key") in (None, "empty") or
            isinstance(row["key"], str) and HEX.fullmatch(row["key"]))
    if row["phase"] == "restoring":
        require(row.get("reason") in ("testing", "timeout", "saving")
                and row.get("restore_boot") is (row["reason"] == "saving"))
    if row["kind"] == "first" and row["phase"] in ("waiting", "saving", "committed"):
        require(row.get("key") not in (None, "empty") and isinstance(row.get("fingerprint"), str)
                and re.fullmatch(r"SHA256:[A-Za-z0-9+/]{43}", row["fingerprint"]))
    return row


def secure(info, kind):
    require(kind(info.st_mode) and info.st_uid == ROOT and not info.st_mode & 0o022,
            "Unsafe deployment file or directory.")


def directory(path):
    try:
        path.mkdir(mode=0o711)
    except FileExistsError:
        pass
    else:
        path.chmod(0o711)  # sudo may inherit a restrictive umask
    secure(path.lstat(), stat.S_ISDIR)


def read_receipt():
    """Read as the operator, including when the deployment checkout has gone."""
    try:
        secure(STATE.lstat(), stat.S_ISDIR)
        fd = os.open(STATE / "receipt.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        secure(info, stat.S_ISREG)
        # A concurrent rename can detach this already-open, immutable snapshot.
        require(info.st_nlink <= 1 and info.st_size <= 8192)
        row = validate(json.load(stream))
    if row["phase"] not in FINISHED and row["boot"] != BOOT_ID.read_text().strip():
        return dict(row, phase="review", reason="reboot")
    return row


def allows_retry(receipt, host, old):
    """Only the privileged start can additionally verify the retained key."""
    return bool(receipt and receipt["phase"] == "reverted" and receipt["kind"] == "first"
                and receipt["host"] == host and receipt["old"] == old)


@contextmanager
def locked():
    directory(STATE)
    fd = os.open(STATE / "lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        secure(os.fstat(fd), stat.S_ISREG)
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield read_receipt()
    finally:
        os.close(fd)


def sync_directory(path):
    fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def record(row, phase, seconds=0, **extra):
    deadline = row["deadline"] if seconds is None else until(seconds) if seconds else 0
    updated = validate(dict(row, phase=phase, deadline=deadline, **extra))
    with tempfile.NamedTemporaryFile(dir=STATE, mode="w", delete=False) as stream:
        json.dump(updated, stream, sort_keys=True)
        stream.write("\n")
        stream.flush()
        os.fchown(stream.fileno(), -1, grp.getgrnam("wheel").gr_gid)
        os.fchmod(stream.fileno(), 0o640)
        os.fsync(stream.fileno())
    os.replace(stream.name, STATE / "receipt.json")
    sync_directory(STATE)
    return updated


def key_state():
    """Remember a trial-created deploy key without copying it into the receipt."""
    try:
        directory_fd = os.open(KEY_DIR, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    try:
        owner = os.fstat(directory_fd)
        require(stat.S_IMODE(owner.st_mode) == 0o700)
        if not os.listdir(directory_fd):
            return "empty"
        fd = os.open("id_ed25519", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            require(stat.S_ISREG(info.st_mode) and info.st_uid == owner.st_uid and info.st_nlink == 1
                    and stat.S_IMODE(info.st_mode) in (0o400, 0o600) and 0 < info.st_size <= 4096)
            data = stream.read(4097)
            require(len(data) == info.st_size)
            return hashlib.sha256(data).hexdigest()
    finally:
        os.close(directory_fd)


def public_fingerprint():
    owner = KEY_DIR.lstat()
    require(stat.S_ISDIR(owner.st_mode))
    directory_fd = os.open(PUBLIC_DIR, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        runtime = os.fstat(directory_fd)
        require(runtime.st_uid == owner.st_uid and stat.S_IMODE(runtime.st_mode) == 0o755)
        fd = os.open("id_ed25519.pub", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            require(stat.S_ISREG(info.st_mode) and info.st_uid == owner.st_uid and info.st_nlink == 1
                    and stat.S_IMODE(info.st_mode) == 0o644)
            match = re.fullmatch(rb"ssh-ed25519 ([A-Za-z0-9+/]{68})\n?", stream.read(128))
            require(match, "Invalid published deploy key.")
            blob = base64.b64decode(match[1], validate=True)
            require(blob.startswith(b"\0\0\0\x0bssh-ed25519\0\0\0\x20"))
            return "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")
    finally:
        os.close(directory_fd)


def key_proof(row):
    if row["kind"] != "first":
        return {}
    key = key_state()
    if row.get("key") not in (None, "empty"):
        require(key == row["key"], "The trial deploy key changed.")
    if row["phase"] == "restoring":
        # The key service might never have run. Its runtime directory goes
        # away on rollback, but any persistent key must survive unchanged.
        return {"key": key}
    require(key not in (None, "empty"), "The trial did not provision a deploy key.")
    fingerprint = public_fingerprint()
    require(row.get("fingerprint", fingerprint) == fingerprint, "The public deploy key changed.")
    return {"key": key, "fingerprint": fingerprint}


def paths():
    result = []
    for path in (RUNNING, PROFILE):
        info = path.lstat()
        require(stat.S_ISLNK(info.st_mode) and info.st_uid == ROOT)
        result.append(str(path.resolve(strict=True)))
    return tuple(result)


def check_system(row, live, boot):
    require(socket.gethostname() == row["host"] and paths() == (row[live], row[boot]),
            "Unexpected host, running system or boot selection.")


def protect(row):
    directory(ROOTS)
    for name, target in (("old", row["old"]), ("new", row["new"]), ("worker", str(WORKER))):
        link = ROOTS / (row["attempt"] + "-" + name)
        if not os.path.lexists(link):
            link.symlink_to(target)
        require(os.readlink(link) == target and Path(target).exists())
    sync_directory(ROOTS)


def release(attempt):
    require(HEX.fullmatch(attempt))
    directory(ROOTS)
    for name in ("old", "new", "worker"):
        (ROOTS / (attempt + "-" + name)).unlink(missing_ok=True)
    sync_directory(ROOTS)


def command(row, program, *args, timeout=10, capture=False):
    bindir = row["new"] + "/sw/bin"
    env = {"HOME": "/root", "PATH": bindir, "LANG": "C.UTF-8", "USER": "root",
           "NIXOS_REBUILD_NO_SYSTEMD_RUN": "1"}
    return subprocess.run([bindir + "/" + program, *args], check=True, cwd="/", env=env,
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE if capture else None,
                          timeout=timeout).stdout


def health(row, *, restored=False):
    # is-active's exit status alone only proves *one* of the units is active.
    units = ACCESS_UNITS if restored else HEALTH_UNITS
    signed = not restored and "approval" in row
    if signed:
        units = (*units, "eksys-deploy.socket")
    output = command(row, "systemctl", "is-active", *units, capture=True)
    require(output.splitlines() == [b"active"] * len(units), "Required services are unavailable.")
    if restored:
        return
    require(stat.S_ISSOCK(FETCH_SOCKET.lstat().st_mode), "The fleet fetch socket is unavailable.")
    if signed:
        require(stat.S_ISSOCK(DEPLOY_SOCKET.lstat().st_mode), "The Mac approval socket is unavailable.")
    if os.path.lexists(row["new"] + "/sw/bin/fleet-health"):
        # tailscaled can be active briefly before its control connection is up.
        deadline = min(until(HEALTH_TIMEOUT), row["deadline"])
        while now() < deadline:
            try:
                command(row, "fleet-health", timeout=(deadline - now()) / 1_000_000_000)
                return
            except subprocess.CalledProcessError:
                if row["phase"] != "testing" or until(2) >= deadline:
                    raise
                time.sleep(2)
        raise ValueError("Health checks exceeded the deployment deadline.")


def unit(row, label):
    return "eksys-" + label + "-" + row["attempt"] + ".service"


def heartbeat():
    # PID 1 restarts a frozen supervisor even if its overall runtime budget
    # still has several minutes left. The receipt retains the original deadline.
    address = os.environ.get("NOTIFY_SOCKET")
    if address:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as connection:
            connection.settimeout(1)
            try:
                connection.sendto(b"WATCHDOG=1", "\0" + address[1:] if address.startswith("@") else address)
            except OSError:
                # PID 1 may be re-executing. A sustained loss triggers its watchdog.
                pass


def launch(row, label, timeout, *args):
    options = ["--quiet", "--service-type=exec", "--unit=" + unit(row, label),
               "--property=Slice=system.slice", "--property=KillMode=control-group",
               f"--property=TimeoutStopSec={STOP_TIMEOUT}s", f"--property=RuntimeMaxSec={timeout}s"]
    if label == "watch":
        options.extend(["--property=Restart=on-failure", "--property=RestartSec=1s",
                        f"--property=WatchdogSec={WATCHDOG_TIMEOUT}s", "--property=WatchdogSignal=SIGKILL",
                        "--property=RestartForceExitStatus=SIGTERM SIGHUP SIGINT SIGPIPE"])
    command(row, "systemd-run", *options, "--", row["new"] + "/sw/bin/python3", "-IB",
            str(WORKER), *args)


def idle(row, name):
    heartbeat()
    state = command(row, "systemctl", "show", "--property=ActiveState", "--value",
                    name, capture=True).strip()
    return state in (b"inactive", b"failed")


def stop(row, label):
    """Fence a timed-out rebuild before starting another one, even after a crash."""
    name = unit(row, label)

    if not idle(row, name):
        command(row, "systemctl", "stop", name, timeout=STOP_TIMEOUT + 5)
        require(idle(row, name))
    try:
        events = (CGROUP / name / "cgroup.events").read_text()
    except FileNotFoundError:
        return
    require("populated 0" in events.splitlines(), "Activation processes remain. Check the host.")


def start(host, attempt, revision, identity, old, new, kind, predecessor=None, expires=None, approval=None):
    row = validate(dict(host=host, attempt=attempt, revision=revision, identity=identity,
                        old=old, new=new, kind=kind, phase="starting", deadline=0,
                        boot=BOOT_ID.read_text().strip()))
    for system in (old, new):
        secure(Path(system).lstat(), stat.S_ISDIR)
    require(os.path.samefile(sys.executable, new + "/sw/bin/python3"))
    with locked() as previous:
        if approval is not None:
            # Recheck under the same lock that publishes the receipt. Even a
            # rolled-back trial consumes its approval and changes the parent.
            parent = previous["phase"] + "-" + previous["attempt"] if previous else "none"
            require(HEX.fullmatch(approval) and predecessor == parent
                    and 0 < int(expires) - int(time.time()) <= 360,
                    "The Mac approval is stale or already used.")
            row["approval"] = approval
        else:
            require(not os.path.lexists(STATE / "mac.der"), "Use a signed Mac deployment.")
        if previous:
            require(previous["phase"] in ("committed", "reverted") and previous["host"] == host
                    and previous["attempt"] != attempt, "Resolve the earlier deployment first.")
            baseline = previous["new" if previous["phase"] == "committed" else "old"]
            require(old == baseline, "The previous successful deployment no longer matches.")
        check_system(row, "old", "old")
        if kind == "first":
            require((not previous or allows_retry(previous, host, old))
                    and key_state() == (previous or {}).get("key"),
                    "Unexplained or changed deploy key. Inspect enrollment before continuing.")
            row["key"] = (previous or {}).get("key")
            if previous and previous.get("fingerprint"):
                row["fingerprint"] = previous["fingerprint"]
        elif previous:
            require(not allows_retry(previous, host, old), "Complete first enrollment first.")
        # Type=exec acknowledges execve only. The watchdog then waits on this
        # non-inherited lock. Disconnect before publication leaves it inert.
        lifetime = ACTIVATION_TIMEOUT + CONFIRM_TIMEOUT + SAVE_TIMEOUT + RESTORE_TIMEOUT + 90
        launch(row, "watch", lifetime, "_watch", attempt)
        protect(row)
        record(row, "starting", ACTIVATION_TIMEOUT)


def confirm(host, attempt, secret, approval=None):
    require(re.fullmatch(rb"[0-9a-f]{64}", secret) and HEX.fullmatch(attempt)
            and hmac.compare_digest(hashlib.sha256(secret).hexdigest(), attempt),
            "Incorrect deployment confirmation.")
    with locked() as row:
        require(row and row["host"] == host and row["attempt"] == attempt
                and row.get("approval") == approval
                and row["phase"] == "waiting", "This trial is no longer awaiting confirmation.")
        check_system(row, "new", "old")
        remaining(row)
        record(row, "saving", SAVE_TIMEOUT)


def rebuild(row, operation, target):
    command(row, "nixos-rebuild", operation, "--store-path", row[target], timeout=remaining(row))


def run_phase(attempt, phase):
    row = read_receipt()
    require(row and row["attempt"] == attempt and row["phase"] == phase and phase in UNITS)
    remaining(row)
    if phase == "testing":
        check_system(row, "old", "old")
        rebuild(row, "test", "new")
        check_system(row, "new", "old")
        health(row)
        result = "waiting"
    elif phase == "saving":
        check_system(row, "new", "old")
        health(row)
        key_proof(row)
        rebuild(row, "boot", "new")
        result = "committed"
    else:
        # A failed test can have changed services even if both links look old.
        # Boot installation can fail after nix-env has selected the new profile.
        require(all(path in (row["old"], row["new"]) for path in paths()))
        # Restore live access before bootloader work can exhaust the deadline.
        # A normal nonzero exit can still leave the system links changed.
        live_failed = False
        try:
            rebuild(row, "test", "old")
        except subprocess.CalledProcessError as error:
            if error.returncode < 0:
                raise  # A killed rebuild may have left children in this cgroup.
            live_failed = True
        if row["restore_boot"] or paths()[1] != row["old"]:
            rebuild(row, "boot", "old")
        require(not live_failed, "Unable to restore the running system.")
        health(row, restored=True)
        result = "reverted"

    with locked() as current:
        require(current == row, "The deployment changed during activation.")
        check_system(row, "old" if result == "reverted" else "new",
                     "new" if result == "committed" else "old")
        proof = key_proof(row)
        remaining(row)
        record(row, result, CONFIRM_TIMEOUT if result == "waiting" else 0, **proof)
        if result in FINISHED:
            release(attempt)


def supervised(row):
    phase = row["phase"]
    label = UNITS[phase]
    try:
        timeout = math.ceil(remaining(row))
        launch(row, label, timeout, "_phase", row["attempt"], phase)
        while read_receipt() == row and now() < row["deadline"]:
            try:
                if idle(row, unit(row, label)):
                    break
            except subprocess.SubprocessError:
                # A manager reload may temporarily interrupt the status query.
                pass
            time.sleep(1)
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        print(f"Deployment {phase} interrupted: {error}", file=sys.stderr)
    # A signal or a lost systemd-run response is never a success receipt.
    # The worker might even have died after moving both system symlinks.


def supervise(attempt):
    with locked() as row:
        if not row or row["attempt"] != attempt or row["phase"] in FINISHED:
            # The terminal may have gone away after creating the GC roots but
            # before publishing the receipt. Preserve evidence if in review.
            if not row or row["attempt"] != attempt or row["phase"] != "review":
                release(attempt)
            return
        launch_trial = row["phase"] == "starting"
        can_save = launch_trial or row["phase"] == "waiting"
        if launch_trial:
            if now() >= row["deadline"]:
                check_system(row, "old", "old")
                record(row, "reverted", reason="starting")
                release(attempt)
                return
            row = record(row, "testing", seconds=None)
    if launch_trial:
        supervised(row)

    # A watchdog restart during a rebuild cannot safely repeat that rebuild.
    # A restart while waiting preserves the original deadline.
    while True:
        heartbeat()
        row = read_receipt()
        if row["attempt"] != attempt or row["phase"] in FINISHED:
            return
        phase = row["phase"]
        if phase == "waiting" and now() < row["deadline"]:
            can_save = True
            time.sleep(1)
            continue
        if phase == "saving" and can_save:
            can_save = False
            supervised(row)
            continue
        if phase in UNITS:
            stop(row, UNITS[phase])
        with locked() as current:
            # Confirmation and timeout compete for this same short lock.
            if current != row:
                continue
            if phase != "restoring":
                row = record(row, "restoring", RESTORE_TIMEOUT, restore_boot=phase == "saving",
                             reason="timeout" if phase == "waiting" else phase)
        # A timed-out systemd-run request might have queued the unit just as
        # we stopped it. Fence again after invalidating its phase. A delayed
        # worker will now reject the receipt before it can touch either link.
        if row["reason"] in ("testing", "saving"):
            stop(row, UNITS[row["reason"]])
        supervised(row)
        if read_receipt() == row:
            stop(row, "restore")
            raise ValueError("Recovery did not complete.")
        return


def watch(attempt):
    try:
        supervise(attempt)
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        print(f"Recovery interrupted: {error}", file=sys.stderr)
        with locked() as row:
            if row and row["attempt"] == attempt and row["phase"] not in FINISHED:
                record(row, "review", reason="recovery")


def main(args):
    require(os.geteuid() == ROOT and re.fullmatch(STORE + r"fleet_trial\.py", str(WORKER)),
            "Run the immutable deployment worker as root.")
    secure(WORKER.lstat(), stat.S_ISREG)
    if len(args) == 11 and args[0] == "signed-start":
        start(*args[1:])
    elif len(args) == 4 and args[0] == "signed-confirm":
        confirm(args[1], args[2], sys.stdin.buffer.read(65), args[3])
    elif len(args) == 8 and args[0] == "start":
        start(*args[1:])
    elif len(args) == 3 and args[0] == "confirm":
        secret = sys.stdin.buffer.read(65)
        if not secret:
            # The Mac probes this exact command with sudo -k -n and no
            # challenge. Reaching this point means no password was needed.
            sys.exit(65)
        confirm(*args[1:], secret)
    elif len(args) == 2 and args[0] == "_watch":
        watch(args[1])
    elif len(args) == 3 and args[0] == "_phase":
        run_phase(*args[1:])
    else:
        raise ValueError("Invalid deployment worker command.")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        sys.exit(str(error))

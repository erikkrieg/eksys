"""Unprivileged NixOS preparation. Only a matching root receipt can advance a changed system."""

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile

if __package__:
    from . import fleet, fleet_trial
else:
    import fleet
    import fleet_trial


SYSTEM = re.compile(r"/nix/store/[0-9a-z]{32}-[A-Za-z0-9.+_=-]+")
UNIT = re.compile(r"[a-zA-Z0-9_.@-]{1,160}\.(?:service|socket|timer)")
ACTIVE = ("starting", "testing", "waiting", "saving", "restoring")
OUTCOMES = ("committed", "reverted")
TRIAL = ("prepared", *ACTIVE, *OUTCOMES)
WORKER = Path(__file__).with_name("fleet_trial.py")
GC_LINK = "trial-system"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def identity(pin):
    # GitHub archives and the fetch service can order identical files differently.
    values = [pin[key] for key in ("revision", "source", "derivation", "system")]
    fleet.require(all(isinstance(v, str) and v for v in values)
                  and fleet.COMMIT.fullmatch(values[0]) and SYSTEM.fullmatch(values[-1]),
                  "Invalid fleet selection.")
    return digest(json.dumps(values).encode())


def approval(info):
    # Commit to the exact endpoints, revision, evaluated source and worker.
    trial = {k: v for k, v in info.items() if k not in ("phase", "reason")}
    return digest(json.dumps(trial, sort_keys=True, separators=(",", ":")).encode())


def evaluate(host, pin, raw):
    cache = fleet.evaluation_cache()
    env = fleet.nix_environment(cache)
    with tempfile.TemporaryDirectory(prefix="deploy-", dir=cache) as work:
        build, record = fleet.prepare(host, raw, Path(work), cache, env, bootstrap=True)
    candidate = dict(pin, **record)
    identity(candidate)
    fleet.require(candidate["sha256"] == digest(raw), "Fleet data digest changed.")
    return candidate, build, env


def system_paths():
    return tuple(str(Path(p).resolve(strict=True)) for p in (
        "/run/current-system", "/nix/var/nix/profiles/system"))


def installation_present():
    return any(os.path.lexists(path) for path in (
        fleet.FETCH_SOCKET, "/run/eksys-fleet-key", "/var/lib/eksys-fleet-key",
        "/etc/systemd/system/eksys-fleet-key.service",
        "/etc/systemd/system/eksys-fleet-fetch.socket"))


def changed_units(old, new):
    """Best effort. Include changed drop-ins even if the base unit didn't change."""
    def units(system):
        root = Path(system) / "etc/systemd/system"
        files = {}
        for path in root.iterdir():
            name = path.name.removesuffix(".d")
            if UNIT.fullmatch(name):
                if path.name == name:
                    files.setdefault(name, {})[name] = str(path.resolve())
                elif path.is_dir():
                    for conf in path.glob("*.conf"):
                        files.setdefault(name, {})[conf.name] = str(conf.resolve())
        return files

    before, after = units(old), units(new)
    return sorted(n for n in before.keys() | after.keys() if before.get(n) != after.get(n))


def verified_fetch(host, current):
    pin, raw = fleet.fetch_server(host, current["revision"])
    fetched, _, _ = evaluate(host, pin, raw)
    fleet.require(identity(fetched) == identity(current),
                  "Fresh fetch differs from the activated configuration.")
    return fetched, raw


def store_worker(expected):
    """Import a regular file by content, verify the fixed path and recheck its bytes."""
    fleet.require(digest(WORKER.read_bytes()) == expected, "Deployment worker changed. Review the helper.")
    nix = "/run/current-system/sw/bin/nix-store"
    env = {"PATH": "/run/current-system/sw/bin", "HOME": str(Path.home()),
           "NIX_USER_CONF_FILES": "/dev/null"}
    def store(*args):
        return subprocess.check_output([nix, *args], text=True, env=env, timeout=60).strip()

    path = store("--store", "dummy://", "--print-fixed-path", "sha256", expected, WORKER.name)
    fleet.require(re.fullmatch(r"/nix/store/[0-9a-z]{32}-fleet_trial\.py", path)
                  and store("--store", "daemon", "--add-fixed", "sha256", str(WORKER)) == path,
                  "Unexpected deployment worker store path.")
    meta = Path(path).lstat()
    fleet.require(stat.S_ISREG(meta.st_mode) and meta.st_uid == 0 and not meta.st_mode & 0o222
                  and digest(Path(path).read_bytes()) == expected, "Untrusted deployment worker.")
    return path


def privileged(info, proof=None):
    """No sudo -S. Only the one-use confirmation is on stdin. Passwords use /dev/tty."""
    fleet.require(os.isatty(0) and os.isatty(1) and os.getuid() != 0,
                  "Use an attended, non-root operator terminal for sudo.")
    name = fleet_trial.STORE + "nixos-system-" + re.escape(info["host"]) + r"-[a-zA-Z0-9+._=-]+"
    fleet.require(fleet.HOST.fullmatch(info["host"]) and all(re.fullmatch(name, info[k])
                  for k in ("old", "system")), "Unexpected NixOS output for this host.")
    worker = store_worker(info["worker"])
    env = {"PATH": "/run/current-system/sw/bin", "TERM": os.getenv("TERM", "dumb")}
    sudo = ["/run/wrappers/bin/sudo", "-k", "-H"]
    command = ["--", info["system"] + "/sw/bin/python3", "-IB", worker]
    if proof is None:
        command += ["start", info["host"], info["attempt"], info["revision"], info["identity"],
                    info["old"], info["system"], info["kind"]]
    else:
        command += ["confirm", info["host"], info["attempt"]]
        # Probe the very same sudoers command without a proof. If it runs,
        # the worker exits 65 without touching the trial. sudo -k bypasses
        # any cached timestamp on both the probe and the real invocation.
        probe = subprocess.run([*sudo, "-n", *command],
                               env=env, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
        fleet.require(probe.returncode == 1, "Cannot verify password-required sudo. Withholding confirmation.")
    subprocess.run([*sudo, *command], check=True, env=env, input=proof)


def steady(host, saved, receipt, directory):
    live, boot = system_paths()
    fleet.require(live == boot and SYSTEM.fullmatch(live), "Running system and boot profile disagree. "
                  "Inspect both generations before deploying.")
    info = dict(host=host, system=live, phase="new")
    if receipt:
        fleet.require(receipt["phase"] in OUTCOMES and receipt["host"] == host
                      and live == receipt["new" if receipt["phase"] == "committed" else "old"],
                      "System differs from its deployment receipt. Inspect the last successful generation.")
        info["receipt"] = receipt["phase"] + "-" + receipt["attempt"]
    if saved:
        current = saved["current"]
        fleet.require(not fleet_trial.allows_retry(receipt, host, live),
                      "A reverted first trial cannot authorize a saved deployment.")
        fleet.require(current["system"] == live, "System differs from the last successful deployment.")
        if saved.get("enrolling"):
            fleet.require(receipt and receipt["phase"] == "committed" and receipt["kind"] == "first"
                          and receipt["revision"] == current["revision"]
                          and receipt["identity"] == identity(current) and receipt["new"] == live,
                          "Missing or different successful first enrollment receipt. Refusing registration.")
            info["fingerprint"] = receipt["fingerprint"]
        return dict(info, phase="enrolling" if saved.get("enrolling") else "ready",
                    revision=current["revision"], identity=identity(current))
    # Missing operator state or a lost socket never authorizes a new enrollment.
    target = fleet.state_dir() / "target"
    retry = receipt and fleet_trial.allows_retry(receipt, host, live)
    fleet.require((retry or (not receipt and not installation_present()))
                  and not (directory / "pin.json").exists()
                  and not (target.exists() and target.read_bytes().startswith(b"fleet/")),
                  "Found an existing installation without a successful pin. Refusing to reseed.")
    return info


def read_json(path):
    try:
        return json.loads(fleet.read_private(path), object_pairs_hook=fleet.unique_fields)
    except FileNotFoundError:
        return None


def save_json(path, record):
    fleet.save_private(path, (json.dumps(record, sort_keys=True) + "\n").encode())


class Server:
    """One observation under the operator lock. Root can progress independently."""

    def __init__(self, host):
        self.host = host
        self.directory = fleet.private_dir(fleet.state_dir() / "fleet" / host)
        self.path = self.directory / "pending.json"
        self.saved = fleet.saved_state(self.directory)
        self.current = self.saved.get("current")
        if self.saved:
            fleet.require(type(self.saved.get("enrolling", False)) is bool
                          and isinstance(self.current.get("sha256"), str)
                          and fleet.COMMIT.fullmatch(self.current["sha256"]),
                          "Invalid enrollment state or saved data digest.")
            identity(self.current)
        self.receipt = fleet_trial.read_receipt()
        if self.receipt:
            fleet.require(self.receipt["host"] == host and self.receipt["phase"] != "review",
                          "Deployment requires manual review. Check the server receipt and journal.")
        self.pending = read_json(self.path)
        if self.pending is None:
            fleet.require(not os.path.lexists(self.path), "Invalid pending deployment.")
            self.info = steady(host, self.saved, self.receipt, self.directory)
        else:
            self.info = self.observe()

    def observe(self):
        p = self.pending
        pin = p["candidate"]
        info = dict(host=self.host, phase="prepared", revision=pin["revision"], identity=identity(pin),
                    system=pin["system"], old=p["old"], attempt=p["attempt"], kind=p["kind"],
                    worker=p["worker"], units=p["units"])
        fleet.require(all(fleet.COMMIT.fullmatch(v) for v in (
            p["attempt"], p["worker"], pin["sha256"])) and SYSTEM.fullmatch(p["old"])
            and info["system"] != p["old"] and p["kind"] in ("first", "update")
            and (p["ticket"] is None or fleet.SEED.fullmatch(p["ticket"])), "Invalid pending deployment.")
        r = self.receipt
        if not r or r["attempt"] != p["attempt"]:
            fleet.require((r and r["attempt"]) == p["predecessor"], "Unexpected deployment receipt.")
            base = steady(self.host, self.saved, r, self.directory)
            fleet.require(base["phase"] == ("new" if p["kind"] == "first" else "ready")
                          and base["system"] == p["old"], "Deployment baseline changed.")
            return info
        fleet.require(r["new"] == info["system"] and r["phase"] in (*ACTIVE, *OUTCOMES)
                      and all(r[k] == info[k] for k in ("old", "kind", "revision", "identity")),
                      "Root receipt differs from the prepared deployment.")
        info["phase"] = r["phase"]
        if r["phase"] == "reverted":
            info["reason"] = r.get("reason", "interrupted")
        if r["phase"] in ("waiting", *OUTCOMES):
            live = r["old"] if r["phase"] == "reverted" else r["new"]
            boot = r["new"] if r["phase"] == "committed" else r["old"]
            fleet.require(system_paths() == (live, boot), "Running system or boot profile differs from receipt.")
        return info

    def payload(self):
        pin = self.pending["candidate"]
        raw = fleet.read_private(self.directory / pin["sha256"])
        fleet.require(digest(raw) == pin["sha256"], "Prepared source changed.")
        return raw

    def select(self, pin, raw, *, enrolling=False):
        with fleet.stage_selection(self.directory, self.saved, pin, raw, enrolling=enrolling):
            fleet.require(system_paths() == (pin["system"], pin["system"]), "System changed during deployment.")

    def prepare(self, revision, attempt=None, expected=None):
        first = bool(fleet.SEED.fullmatch(revision))
        phase = self.info["phase"]
        fleet.require(phase in ("new", "ready"), f"Resume 'just deploy {self.host}' on the Mac.")
        if first:
            fleet.require(phase == "new" and expected and fleet.COMMIT.fullmatch(expected),
                          "First enrollment requires the Mac evaluation.")
            pin, raw = fleet.resolve("select", revision, self.directory, self.saved)
        else:
            fleet.require(phase == "ready" and expected is None,
                          f"First run 'just deploy {self.host}' on the admin Mac.")
            pin, raw = fleet.fetch_server(self.host, revision)
        candidate, build, env = evaluate(self.host, pin, raw)
        if first:
            fleet.require(identity(candidate) == expected, "The server evaluation differs from the Mac.")
        elif self.current["revision"] == candidate["revision"]:
            fleet.require(identity(self.current) == identity(candidate),
                          "A saved revision evaluated differently. Review the inputs.")

        old = self.info["system"]
        if candidate["system"] == old:
            fleet.require(not first, "Found the candidate already active without a successful pin.")
            path = self.directory / candidate["sha256"]
            target = fleet.state_dir() / "target"
            if not (candidate == self.current and path.exists() and fleet.read_private(path) == raw
                    and target.exists() and target.read_bytes() == f"fleet/{self.host}\n".encode()):
                self.select(candidate, raw)
            fleet.require(system_paths() == (old, old), "System changed during evaluation.")
            return dict(self.info, revision=candidate["revision"], identity=identity(candidate))

        # The out-link spans operator review. The detached worker installs
        # separate roots for both systems and its own code before the trial.
        if attempt:
            fleet.require(fleet.COMMIT.fullmatch(attempt), "Invalid deployment attempt.")
            index = build.index("--no-link")
            build[index:index + 1] = ["--out-link", str(self.directory / GC_LINK)]
        output = subprocess.check_output(build, text=True, env=env).strip()
        fleet.require(candidate["system"] == output, "Build differs from the evaluated system.")
        fleet.require(system_paths() == (old, old), "System changed during the build.")
        if not attempt:
            return dict(phase="built", revision=candidate["revision"], system=output)
        fleet.save_private(self.directory / candidate["sha256"], raw)
        self.pending = dict(attempt=attempt, kind="first" if first else "update",
                            predecessor=self.receipt and self.receipt["attempt"],
                            old=old, candidate=candidate, ticket=revision if first else None,
                            worker=digest(WORKER.read_bytes()), units=changed_units(old, output))
        save_json(self.path, self.pending)
        return self.observe()

    def clear(self):
        (self.directory / GC_LINK).unlink(missing_ok=True)
        ticket = self.pending["ticket"]
        if ticket:
            (fleet.state_dir() / "seeds" / ticket).unlink(missing_ok=True)
        self.path.unlink()
        fleet.sync_dir(self.directory)

    def reconcile(self):
        # Idempotent even after a crash between the pin and target renames.
        info = self.info
        if info["phase"] == "committed":
            pin = self.pending["candidate"]
            first = info["kind"] == "first"
            fleet.require((first and not self.saved)
                          or (self.saved and self.saved.get("enrolling", False) == first
                              and (identity(self.current) == info["identity"]
                                   or (not first and self.current["system"] == info["old"]))),
                          "Unexpected saved selection during reconciliation.")
            self.select(pin, self.payload(), enrolling=first)
            if not first:
                verified_fetch(self.host, pin)
        else:
            fleet.require(info["phase"] == "reverted", "Deployment is still in progress.")
            steady(self.host, self.saved, self.receipt, self.directory)
        self.clear()


@contextmanager
def server_state(host):
    fleet.require(fleet.local_server() == host and host != "eksys" and fleet.HOST.fullmatch(host),
                  "Run on the matching NixOS host.")
    with fleet.activation_lock(fleet.state_dir(), "deploy"):
        yield Server(host)

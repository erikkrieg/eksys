"""Rehearse the earlier two-step sudo handoff in the disposable recovery VM."""

import os
import re
import subprocess
import sys

sys.path.insert(0, "/etc/trial-helper")
import fleet
import fleet_trial
from fleet_plan import store_worker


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


worker, attempt, old, new, revision, identity, *confirmation = sys.argv[1:]
info = dict(
    host="server",
    kind="first",
    attempt=attempt,
    revision=revision,
    identity=identity,
    old=old,
    system=new,
    worker=worker,
)
# This number generates a reproducible test vector, never a real credential.
proof = f"{int(confirmation[0]):064x}".encode("ascii") if confirmation else None
privileged(info, proof)

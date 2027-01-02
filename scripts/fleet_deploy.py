"""One attended Tailscale deployment. The Mac witnesses access and the server owns recovery."""

from contextlib import redirect_stdout
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tarfile
import time

if __package__:
    from . import fleet, fleet_keys, fleet_plan as plan, fleet_seed, fleet_transport
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import fleet
    import fleet_keys
    import fleet_plan as plan
    import fleet_seed
    import fleet_transport


POLL = 2
RECONNECT = 360
MAX_WAIT = 1800


def validate(host, revision):
    fleet.require(fleet.HOST.fullmatch(host) and host != "eksys", "Choose a short NixOS server name.")
    fleet.require(revision == "main" or fleet.COMMIT.fullmatch(revision),
                  "Use main or the full 64-character private commit.")


def confirm(message, phrase):
    fleet.require(sys.stdin.isatty(), "Run this step in an attended terminal.")
    print(message, file=sys.stderr, flush=True)
    fleet.require(input(f"Type '{phrase}' to continue: ") == phrase, "Cancelled.")


def dispatch(server, action, args, stream):
    info = server.info
    phase, host = info["phase"], server.host
    if action == "status" and not args:
        return info
    if action == "seed" and not args and phase == "new":
        return fleet_seed.receive(stream)
    if action == "prepare" and len(args) in (2, 3) and args[1]:
        if not fleet.SEED.fullmatch(args[0]):
            validate(host, args[0])
        return server.prepare(*args)
    if action == "finish" and phase == "enrolling" and args == [info["identity"]]:
        pin, raw = plan.verified_fetch(host, server.current)
        return server.select(pin, raw)

    fleet.require(phase in plan.TRIAL and args == [info["attempt"], plan.approval(info)],
                  "Deployment changed or does not match the approved plan.")
    if action == "cancel" and phase == "prepared":
        fleet.require(not server.pending.get("submitting"), "Previous sudo handoff is unresolved. "
                      "Inspect the server receipt and journal before retrying this exact plan.")
        return server.clear()
    if action == "reconcile":
        return server.reconcile()
    if action == "apply" and phase == "prepared":
        server.payload()
        server.pending["submitting"] = True
        plan.save_json(server.path, server.pending)
        try:
            return plan.privileged(info)
        except (subprocess.CalledProcessError, ValueError, OSError) as exc:
            # An SSH loss does not prove what happened to the remote process.
            # A normal local refusal with no root receipt is safe to cancel.
            refused = not isinstance(exc, subprocess.CalledProcessError) or 0 < exc.returncode < 128
            if (refused and not isinstance(exc, fleet_transport.Disconnected)
                    and plan.fleet_trial.read_receipt() == server.receipt):
                server.pending["submitting"] = False
                plan.save_json(server.path, server.pending)
            raise
    if phase == "waiting" and action in ("proof", "confirm"):
        # Two independent SSH sessions. The one-use proof goes through
        # stdin only. The interactive session keeps the terminal for sudo.
        fleet.require(re.fullmatch(r"eksys-deploy-[0-9a-f]{32}", fleet.ROOT.name),
                      "Confirm through the disposable SSH helper.")
        proof_path = fleet.ROOT / (".proof-" + info["attempt"])
        if action == "proof":
            proof = stream.read(65)
        else:
            proof = fleet.read_private(proof_path)
            proof_path.unlink()
        fleet.require(re.fullmatch(rb"[a-f0-9]{64}", proof) and plan.digest(proof) == info["attempt"],
                      "Confirmation belongs to a different deployment.")
        if action == "proof":
            return fleet.save_private(proof_path, proof)
        server.payload()
        return plan.privileged(info, proof)
    raise ValueError("Unexpected request for this deployment phase.")


def remote_action(action, host, args, stream=None):
    """The only machine-readable responses are one complete status object per call."""
    try:
        with plan.server_state(host) as server, redirect_stdout(sys.stderr):
            result = dispatch(server, action, args, stream)
    except fleet.Busy:
        if action != "status" or args:
            raise
        result = dict(host=host, phase="busy")
    if result is not None:
        print(json.dumps(result, separators=(",", ":")))


def parse_status(reply, host):
    error = "Unexpected server status. Refusing to enroll or deploy."
    try:
        fleet.require(isinstance(reply, bytes) and len(reply) <= 256 * 1024
                      and reply.endswith(b"\n") and reply.count(b"\n") == 1, error)
        info = json.loads(reply, object_pairs_hook=fleet.unique_fields)
        fleet.require(isinstance(info, dict) and info["host"] == host, error)
        phase = info["phase"]
        fields = {"host", "phase"}
        if phase != "busy":
            fields.add("system")
            fleet.require(plan.SYSTEM.fullmatch(info["system"]), error)
        if phase not in ("new", "busy"):
            fields.update(("revision", "identity"))
            fleet.require(all(fleet.COMMIT.fullmatch(info[k]) for k in ("revision", "identity")), error)
        if phase in plan.TRIAL:
            fields.update(("kind", "old", "attempt", "worker", "units"))
            fleet.require(info["kind"] in ("first", "update") and plan.SYSTEM.fullmatch(info["old"])
                          and info["system"] != info["old"] and fleet.COMMIT.fullmatch(info["attempt"])
                          and fleet.COMMIT.fullmatch(info["worker"]) and isinstance(info["units"], list)
                          and all(plan.UNIT.fullmatch(n) for n in info["units"]), error)
            if phase == "reverted":
                fields.add("reason")
                fleet.require(info["reason"] in ("starting", "testing", "saving", "timeout", "interrupted"), error)
        else:
            fleet.require(phase in ("new", "busy", "ready", "enrolling"), error)
            if phase == "enrolling":
                fields.add("fingerprint")
                fleet_keys.validate_fingerprint(info["fingerprint"])
                fleet.require(isinstance(info["receipt"], str) and info["receipt"].startswith("committed-"), error)
            if phase != "busy" and "receipt" in info:
                fields.add("receipt")
                fleet.require(re.fullmatch(r"(?:committed|reverted)-[a-f0-9]{64}", info["receipt"]), error)
        fleet.require(set(info) == fields, error)
        return info
    except (KeyError, TypeError, ValueError, RecursionError):
        raise ValueError(error) from None


def status(remote, host):
    return parse_status(remote("status"), host)


def finish(remote, info, candidate=None):
    """Only a successfully installed first enrollment can enter key registration."""
    host, commit = info["host"], info["revision"]
    if candidate is None:
        pin, archive = fleet.download(commit, host)
        candidate, _, _ = plan.evaluate(host, pin, archive)
    expected = plan.identity(candidate)
    fleet.require(info["identity"] == expected and info["system"] == candidate["system"],
                  "The saved enrollment differs from the Mac evaluation. Stopping before registration.")
    title = "eksys-fleet/" + host
    _, fingerprint = fleet_keys.read_key(host)
    fleet.require(fingerprint == info["fingerprint"], "Deploy key differs from the successful trial.")
    if not fleet_keys.lookup(title, fingerprint):
        confirm(f"Compare {host}'s deploy key {fingerprint} with the eksys-fleet-key console message.\n"
                "If the message scrolled away, run this on the trusted console.\n"
                "  ssh-keygen -lf /run/eksys-fleet-key/id_ed25519.pub -E sha256\n"
                "Only approve a verified first enrollment. This grants read access to the private repo.",
                f"register {host}")
        fleet.require(status(remote, host) == info, "Enrollment changed. Stopping before registration.")
        fleet_keys.manage(["register", host, fingerprint])
    remote("finish", expected)
    expected_status = dict(info, phase="ready")
    del expected_status["fingerprint"]
    fleet.require(status(remote, host) == expected_status, "Could not verify enrollment.")
    print(f"Enrolled {host} at {commit}.")


def review(info):
    changes = ", ".join(info["units"]) or "none detected"
    caution = ("\nCheck console recovery, a second login and your sudo password first."
               if info["kind"] == "first" else "")
    confirm(f"Try this system on {info['host']}?\n"
            f"  Current     {info['old']}\n  Proposed    {info['system']}\n"
            f"  Commit      {info['revision']}\n  Selection   {info['identity']}\n"
            f"  Worker      {info['worker']}\n  Changed units that may restart   {changes}\n"
            "SSH may disconnect. Leave this terminal open for fresh sudo on reconnect.\n"
            "The server will try to restore the old system if unconfirmed after five minutes."
            + caution, "yes")


class Deployment:
    """State retained across fresh independent SSH connections and Mac restarts."""

    def __init__(self, host, revision, peer):
        self.host = host
        self.revision = revision
        self.peer = [peer.device_id, peer.fingerprint]
        self.path = fleet.private_dir(fleet.state_dir() / "deploy") / f"{host}.json"
        self.intent = plan.read_json(self.path)
        if os.path.lexists(self.path):
            fleet.require(isinstance(self.intent, dict), "Unreadable Mac deployment record.")
            field = "attempt" if self.intent.get("outcome") in plan.OUTCOMES else "secret"
            fleet.require(self.intent["peer"] == self.peer and fleet.COMMIT.fullmatch(self.intent[field]),
                          "The pending deployment belongs to another Tailscale identity.")
        self.preparing = False
        self.seed = None
        self.started = False
        self.confirming = False
        self.last_phase = None
        self.deadline = None
        self.reconnect_until = None

    def remember(self, **fields):
        self.intent.update(fields)
        plan.save_json(self.path, self.intent)

    def forget(self):
        self.path.unlink(missing_ok=True)
        fleet.sync_dir(self.path.parent)
        self.intent = None

    def prepare(self, remote, baseline):
        host = self.host
        self.preparing = True
        self.deadline = None
        request = self.revision
        args = []
        if baseline["phase"] == "new":
            fleet.require(all(entry["title"] != "eksys-fleet/" + host for entry in fleet_keys.entries()),
                          "A deploy key already exists for this host. Check its identity before enrollment.")
            pin, archive = fleet.download(request, host)
            candidate, _, _ = plan.evaluate(host, pin, archive)
            self.seed = candidate
            request, blob = fleet_seed.packet(host, candidate["revision"], archive)
            args = [plan.identity(candidate)]
            remote("seed", data=blob)

        self.intent = {}
        self.remember(secret=secrets.token_hex(32), peer=self.peer, requested=self.revision,
                      baseline=baseline["system"], expected=args[0] if args else None,
                      predecessor=baseline.get("receipt"),
                      seeded=[self.seed["revision"], self.seed["system"]] if self.seed else None)
        attempt = plan.digest(self.intent["secret"].encode())
        print(f"Checking and building {host} before activation…", flush=True)
        info = parse_status(remote("prepare", request, attempt, *args), host)
        fleet.require(info["phase"] in ("ready", "prepared")
                      and self.revision in ("main", info["revision"]), "Unexpected preparation result.")
        if info["phase"] == "ready":
            fleet.require(not args and baseline["system"] == info["system"] and status(remote, host) == info,
                          "Could not verify the unchanged system.")
            self.forget()
            print(f"Verified {host} at {info['revision']}. The active system is unchanged.")
            return None
        return info

    def check(self, info):
        pending = self.intent
        fleet.require(pending and "secret" in pending and info["attempt"] == plan.digest(pending["secret"].encode())
                      and pending["baseline"] == info["old"]
                      and pending["requested"] in ("main", info["revision"])
                      and pending["expected"] == (info["identity"] if info["kind"] == "first" else None)
                      and (info["kind"] != "first" or pending["seeded"] == [info["revision"], info["system"]])
                      and info["worker"] == plan.digest(plan.WORKER.read_bytes()),
                      "Trial differs from this Mac's pending deployment. Check the original Mac and helper.")
        if pending.get("approval"):
            fleet.require(pending["approval"] == plan.approval(info), "The approved deployment changed.")

    def start(self, remote, info, args):
        self.check(info)
        fleet.require(not self.started, "No handoff receipt yet. Re-run the command to inspect this "
                      "attempt before approving another handoff.")
        try:
            review(info)
        except (ValueError, KeyboardInterrupt, EOFError):
            try:
                self.remember(cancelling=True)
                remote("cancel", *args)
                self.forget()
            except (OSError, ValueError, subprocess.SubprocessError):
                print("Could not verify cancellation. Inspect the pending handoff before trying again.",
                      file=sys.stderr)
            raise
        # Store the exact reviewed transaction before asking for sudo. A
        # disconnect at any following instruction is an unknown outcome.
        self.remember(approval=args[1], revision=info["revision"], identity=info["identity"], cancelling=False,
                      system=info["system"])
        self.started = True
        print("Starting an independent local trial. Waiting for verified Tailscale access…", flush=True)
        remote("apply", *args, tty=True)

    def prove(self, remote, info, args):
        self.check(info)
        fleet.require(self.intent.get("approval") == args[1], "No approval for this deployment.")
        fleet.require(not self.confirming, "Confirmation response lost. Re-run the command to inspect "
                      "the same deadline and retry if it is still waiting.")
        print("Reconnected to the tested system. Authenticate with fresh sudo to keep it for boot.",
              flush=True)
        remote("proof", *args, data=self.intent["secret"].encode("ascii"))
        self.confirming = True
        remote("confirm", *args, tty=True)

    def record_outcome(self, info, approval=None):
        # Discard the challenge as soon as it cannot be used. Keep enough
        # to retry bookkeeping after a lost reply, even on a replacement Mac.
        enrolling = info["phase"] == "enrolling"
        self.intent = {}
        self.remember(peer=self.peer, revision=info["revision"], identity=info["identity"],
                      system=info["system"], baseline=info.get("old"), approval=approval,
                      attempt=info["receipt"].split("-")[1] if enrolling else info["attempt"],
                      outcome="committed" if enrolling else info["phase"], reason=info.get("reason"))

    def finish_trial(self, remote, info, args):
        if self.intent:
            fleet.require(self.intent.get("approval") == args[1]
                          and self.intent.get("outcome", info["phase"]) == info["phase"],
                          "The completed deployment differs from this Mac's approved system.")
        self.record_outcome(info, args[1])
        remote("reconcile", *args)
        self.completed(remote, status(remote, self.host), info)

    def completed(self, remote, result, trial):
        attempt = (plan.digest(trial["secret"].encode()) if "secret" in trial else trial["attempt"])
        reverted = trial.get("outcome", trial.get("phase")) == "reverted"
        outcome = "reverted" if reverted else "committed"
        fleet.require(result.get("receipt") == outcome + "-" + attempt,
                      "Missing or different deployment receipt. Inspect the pending attempt.")
        if reverted:
            old = trial.get("baseline", trial.get("old"))
            fleet.require(result["phase"] in ("new", "ready") and result["system"] == old,
                          "Could not verify recovery. Inspect the deployment receipt.")
            self.forget()
            cause = {"timeout": "confirmation timed out", "testing": "the temporary activation failed",
                     "saving": "the save failed"}.get(trial["reason"], "the trial was interrupted")
            raise ValueError(f"{self.host} restored {old} because {cause}. "
                             "Check the trial journal before approving a retry.")
        fleet.require(result["phase"] in ("enrolling", "ready")
                      and all(result[k] == trial[k] for k in ("revision", "identity", "system")),
                      "No matching completed deployment. Check the pending attempt before retrying.")
        if result["phase"] == "enrolling":
            finish(remote, result, self.seed)
        else:
            print(f"Verified {self.host} at {result['revision']}. Running and boot systems agree.")
        self.forget()

    def run(self, remote):
        info = status(remote, self.host)
        self.reconnect_until = None
        while True:
            phase = info["phase"]
            if phase in ("new", "ready") and self.intent and self.intent.get("cancelling"):
                fleet.require(info["system"] == self.intent["baseline"]
                              and info.get("receipt") == self.intent["predecessor"],
                              "Unexpected system after cancellation. Check the last deployment receipt.")
                self.forget()
                print("Previous trial cancelled before handoff. Run the command again for a new deployment.")
                return
            # A rolling main request may resume the already frozen revision.
            # Never let an explicit revision approve a different transaction.
            resuming = self.intent and (self.intent.get("approval") or self.intent.get("outcome"))
            if phase in (*plan.TRIAL, "enrolling") or (phase != "busy" and resuming):
                prior = self.intent["revision"] if resuming else info["revision"]
                fleet.require(fleet.COMMIT.fullmatch(prior), "Invalid pending revision.")
                fleet.require(self.revision in ("main", prior),
                              f"An earlier deployment is pending. Resume 'just deploy {self.host} {prior}' first.")
            if phase in ("new", "ready", "enrolling"):
                if resuming:
                    return self.completed(remote, info, self.intent)
                if phase == "enrolling":
                    print(f"Finishing enrollment of {self.host} at {info['revision']}.")
                    self.record_outcome(info)
                    finish(remote, info)
                    return self.forget()
                fleet.require(not self.preparing, "Connection lost during preparation. No trial was "
                              "acknowledged. Re-run the command to check before preparing again.")
                info = self.prepare(remote, info)
                if info is None:
                    return
                continue

            if phase == "prepared":
                self.start(remote, info, (info["attempt"], plan.approval(info)))
            elif phase == "waiting":
                self.prove(remote, info, (info["attempt"], plan.approval(info)))
            elif phase in plan.OUTCOMES:
                return self.finish_trial(remote, info, (info["attempt"], plan.approval(info)))
            else:
                if phase != self.last_phase:
                    print(f"{self.host} deployment is {phase}.", flush=True)
                time.sleep(POLL)
            self.last_phase = phase
            self.deadline = self.deadline or (time.monotonic() + MAX_WAIT)
            fleet.require(time.monotonic() < self.deadline,
                          "No terminal result yet. Inspect the server before retrying.")
            info = status(remote, self.host)


def mac_deploy(host, revision):
    validate(host, revision)
    peer = fleet_transport.verify(host)
    with fleet.activation_lock(fleet.state_dir(), "deploy"):
        session = Deployment(host, revision, peer)
        while True:
            finished = False
            try:
                with fleet_transport.helper(host) as remote:
                    session.run(remote)
                    finished = True
                return
            except fleet_transport.Disconnected as exc:
                if finished:  # Only temporary helper cleanup failed.
                    return
                if session.reconnect_until is None:
                    session.reconnect_until = time.monotonic() + RECONNECT
                    print(f"Connection interrupted. Reconnecting to the same Tailscale device ({host})…",
                          file=sys.stderr, flush=True)
                if time.monotonic() >= min(session.reconnect_until, session.deadline or float("inf")):
                    raise ValueError(f"Outcome unknown. Re-run 'just deploy {host}' from this Mac. "
                                     "An unconfirmed trial will attempt local recovery.") from exc
                time.sleep(POLL)


def deploy(host, revision="main"):
    validate(host, revision)
    if fleet.local_server() is not None:
        with plan.server_state(host) as server:
            result = server.prepare(revision)
        if result["phase"] == "built":
            print(f"Built {result['system']}. No system or selection changed.\n"
                  f"To activate, run 'just deploy {host} {result['revision']}' on the Mac.")
        else:
            print(f"Verified {host} at {result['revision']}. The active system is unchanged.")
        return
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
        sys.exit("Cancelled. An unconfirmed trial will attempt local recovery.")
    except subprocess.CalledProcessError as exc:
        sys.exit(f"Deployment stopped ({exc.returncode}). Re-run to check the recorded result. "
                 "An unconfirmed trial will attempt local recovery.")
    except (OSError, ValueError, KeyError, TypeError, tarfile.TarError, subprocess.SubprocessError) as exc:
        sys.exit(f"Deployment stopped. {exc}")

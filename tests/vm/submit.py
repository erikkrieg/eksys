"""Run the real operator handoff with a public approval from the VM driver."""

import json
from pathlib import Path
import sys

sys.path.insert(0, "/etc/trial-helper")
import fleet_plan
import fleet_trial


mode = sys.argv[1]
assert mode in ("pair", "start", "confirm", "tamper", "replay")
assert sys.stdin.isatty() == (mode == "pair")
packet = json.loads(Path("/run/approval.json").read_text())
signed = packet["message"]
if mode == "tamper":
    # Change the entire unprivileged plan to agree with the forged selection.
    # Only the root verifier knows that the signature no longer matches.
    signed["identity"] = "c" * 64
policy = fleet_plan.signing_policy(signed["old"], signed["system"])
info = dict(signed, phase="prepared", **policy)
receipt = fleet_trial.read_receipt()
if mode == "confirm":
    info["phase"] = "waiting"
    packet["proof"] = sys.stdin.read(65)
else:
    assert info["pair"] == (mode == "pair")
    if mode == "replay":
        # Even a caller supplying a stale receipt cannot fool the locked worker.
        phase, attempt = signed["predecessor"].split("-")
        receipt = dict(phase=phase, attempt=attempt)

fleet_plan.submit(info, receipt, fleet_plan.encode(packet))

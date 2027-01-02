"""Give the real operator-side handoff a synthetic, already built plan."""

import sys

sys.path.insert(0, "/etc/trial-helper")
import fleet_plan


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
fleet_plan.privileged(info, proof)

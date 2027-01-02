"""Mac-only approval. Neither the Swift helper nor the wrapped key goes over SSH."""

import base64
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
import time

if __package__:
    from . import fleet, fleet_plan as plan
else:
    import fleet
    import fleet_plan as plan


SOURCE = Path(__file__).with_suffix(".swift")
VALID_FOR = 300


def run(binary, action, state, env, data=b""):
    output = subprocess.run([str(binary), action, str(state)], input=data, env=env, stdout=subprocess.PIPE,
                            timeout=180)
    fleet.require(output.returncode == 0, "Touch ID authorization stopped before handoff.")
    raw = base64.b64decode(output.stdout.strip(), validate=True)
    fleet.require(base64.b64encode(raw) + b"\n" == output.stdout, "Unexpected Touch ID helper response.")
    return raw


def approve(info, predecessor):
    fleet.require(sys.platform == "darwin" and sys.stdin.isatty(),
                  "Approve the deployment in an attended terminal on the Mac.")
    expected = info["signer"]
    fleet.require((expected is None and info["pair"] is True)
                  or (isinstance(expected, str) and fleet.COMMIT.fullmatch(expected)),
                  "Missing or invalid paired Mac key.")
    fleet.require(SOURCE.is_file() and SOURCE.resolve() == SOURCE, "Check the Mac Touch ID helper.")
    state = fleet.private_dir(fleet.state_dir() / "touch-id")
    env = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": str(Path.home())}
    arch = platform.machine()
    fleet.require(arch in ("arm64", "x86_64"), "Unsupported Mac architecture.")
    # Compile from the reviewed checkout into a fresh, private directory.
    # Do not execute a cached binary from the operator's writable state.
    with tempfile.TemporaryDirectory(prefix="eksys-sign-") as directory:
        binary = Path(directory) / "fleet-touchid"
        compiler = ["/usr/bin/xcrun", "--sdk", "macosx", "swiftc", "-swift-version", "5",
                    "-target", arch + "-apple-macosx11.0", "-o", str(binary), str(SOURCE)]
        result = subprocess.run(compiler, env=env, cwd=directory, stdin=subprocess.DEVNULL, timeout=180)
        fleet.require(result.returncode == 0, "Could not compile the Touch ID helper. "
                      "Check Xcode Command Line Tools on the Mac.")
        public = run(binary, "public" if expected else "init", state, env)
        fleet.require(len(public) == 91 and (expected is None or plan.digest(public) == expected),
                      "The Mac key differs from the server's paired key. Check the console before recovery.")
        changes = ", ".join(info["units"]) or "none detected"
        print(f"Deploy {info['host']} at {info['revision'][:12]} with Touch ID\n"
              f"  Running   {info['old']}\n  Proposed  {info['system']}\n"
              f"  Services that may restart   {changes}\n"
              "Keep this Mac awake. The server will try to roll back if the Mac cannot reconnect.",
              flush=True)
        if info["pair"]:
            print("First pairing also needs the server's sudo password once.", flush=True)
        message = plan.message(info, predecessor, int(time.time()) + VALID_FOR)
        signature = run(binary, "sign", state, env, plan.encode(message))
        fleet.require(8 <= len(signature) <= 72 and time.time() < message["expires"],
                      "Invalid or expired Touch ID approval. Run the deployment again.")
        return dict(message=message, public=base64.b64encode(public).decode("ascii"),
                    signature=base64.b64encode(signature).decode("ascii"))

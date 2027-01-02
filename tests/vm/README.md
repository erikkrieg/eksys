# Rehearse a deployment in QEMU

Run from the repository root on x86_64 Linux with a local Nix builder that supports `nixos-test`.

| Command | Scenario |
| --- | --- |
| `just test-deploy-touch-vm` | Pair once and update through the signed deployment socket. |
| `just test-deploy-vm` | Exercise watchdog recovery and the older two-step sudo handoff. |

- Nix reads the public nixpkgs pin from [flake.lock](../../flake.lock). The first build can download public dependencies.
- QEMU uses KVM when available and falls back to software emulation. The guest gets two virtual CPUs, 2 GiB of memory and **no network card**.
- The guest generates a disposable SSH identity and password. A loopback proxy named `tailscaled` carries a real SSH session. Changing the service during activation terminates that session.
- The signed trial runs the [operator handoff](../../scripts/fleet_plan.py). Recovery tests keep the [original sudo handoff](attend.py) as a fixture. Both exercise the [deployment worker](../../scripts/fleet_trial.py) without contacting GitHub, joining a tailnet or registering a deploy key.

## Pairing and signed updates

```sh
nix-build tests/vm --arg touchID true --no-out-link --option builders '' --max-jobs 2 --cores 2
```

The guest generates a temporary P-256 signing key with OpenSSL. Only the
guest's root user can read it. This exercises the [installed verifier](../../scripts/fleet_authorize.nix)
with real signatures. To test the actual Secure Enclave and Touch ID prompt,
run [the optional Mac check](../../README.md#local-tests).

| Event | Expected result |
| --- | --- |
| Pair A with the signing key and try B | One interactive sudo password permits pairing. The server stores the public key under root ownership. |
| B passes health checks | A fresh SSH connection sends a one-use proof without a terminal. A wrong proof leaves B waiting. A valid proof saves B for boot. |
| The operator changes the signed selection | The verifier rejects it. B remains active and selected for boot. |
| Update B to C | The socket accepts a new signature with no terminal or sudo. A fresh connection confirms C. The same signing and GitHub deploy keys remain in place. |
| The operator replays the approval | The worker rejects the stale request. C stays active with a single live activation. |
| Ordinary sudo in A, B or C | A noninteractive command without a password fails. |

## Watchdog and older sudo handoff

Allow time for the full five-minute confirmation window to expire.

```sh
nix-build tests/vm --no-out-link --option builders '' --max-jobs 2 --cores 2
```

| Event | Expected result |
| --- | --- |
| An unapproved worker or a disconnect before handoff | No trial begins. |
| The listener restarts during `nixos-rebuild test` | The SSH client disconnects. System B runs while A remains selected for boot. |
| The supervisor exits, then its replacement freezes | PID 1 restarts it twice. The deadline stays fixed and A is restored without an SSH client. |
| The exact sudo command would run without a password | The probe sends no proof. The operator helper withholds confirmation. |
| A unit fails after the active link changes, or the trial worker dies | The host returns to A and records the failed trial. |
| Health fails during confirmation or GRUB fails after selecting B | Recovery restores both the running system and the boot selection. |
| A fresh login confirms B | The new sudo policy prompts on the terminal. The worker receives the proof separately and saves B for boot without a second live activation. The recorded fingerprint matches the public key. |
| A wrong, late or repeated confirmation arrives | The recorded result and boot choice stay intact. |

The guest uses real NixOS generations, systemd, OpenSSH, sudo and GRUB menu updates. QEMU boots the kernel directly. The test checks the first GRUB entry without embedding BIOS boot code or rebooting. The enrollment key exists only inside the guest.

## Optional recovery failures

This separate guest deliberately ends in a state requiring manual review.

```sh
nix-build tests/vm --arg recoveryFailures true --no-out-link --option builders '' --max-jobs 2 --cores 2
```

| Fault | Expected result |
| --- | --- |
| The published key changes between trial and save | The worker restores A. The next trial reproduces the original fingerprint. |
| Both boot installation and restoration fail | The worker records `review` and blocks another trial, even when the system links look correct. |

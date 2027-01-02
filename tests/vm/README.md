# Rehearse a disconnected deployment

Run from the repository root on x86_64 Linux with a local Nix builder that supports `nixos-test`.

```sh
just test-deploy-vm
```

Without `just`, use the same local build directly.

```sh
nix-build tests/vm --no-out-link --option builders '' --max-jobs 2 --cores 2
```

- Nix reads the public nixpkgs pin from [flake.lock](../../flake.lock). The first build can download public dependencies.
- QEMU uses KVM when available and falls back to software emulation. The guest gets two virtual CPUs, 2 GiB of memory and **no network card**.
- The guest generates a disposable SSH identity and password. A loopback proxy named `tailscaled` carries a real SSH session. Changing the service during activation terminates that session.
- The test uses the [operator handoff](../../scripts/fleet_plan.py) and [deployment worker](../../scripts/fleet_trial.py) unchanged. Allow time for the full five-minute confirmation window to expire.

## What the test verifies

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

The guest uses real NixOS generations, systemd, OpenSSH, sudo and GRUB menu updates. QEMU boots the kernel directly. The test checks the first GRUB entry without embedding BIOS boot code or rebooting. The enrollment key exists only inside the guest. The guest never joins a tailnet, contacts GitHub or registers a key.

## Optional recovery failures

This separate guest deliberately ends in a state requiring manual review.

```sh
nix-build tests/vm --arg recoveryFailures true --no-out-link --option builders '' --max-jobs 2 --cores 2
```

| Fault | Expected result |
| --- | --- |
| The published key changes between trial and save | The worker restores A. The next trial reproduces the original fingerprint. |
| Both boot installation and restoration fail | The worker records `review` and blocks another trial, even when the system links look correct. |

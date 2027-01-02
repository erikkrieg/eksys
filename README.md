# eksys

Run setup, checks and rebuilds from this checkout. Both Macs and the two
work VM logins use local files. Fleet targets opt into a published private
revision. No sibling checkout or link is needed.

## Choose a target

| Target | System | What a rebuild uses |
| --- | --- | --- |
| `public/eksys` | Personal Mac | [Local Mac profile](hosts/darwin/eksys/default.nix) with no fleet connections |
| `fleet/eksys` | Personal Mac | The same local profile plus a saved file of SSH, Rex and optional builder settings |
| `ek_pro` | Work Mac | [Local work profile](hosts/darwin/ek_pro/default.nix) and the private `lpu-pkgs` dependency |
| `dev_vm`, `dev_vm_agent` | Work Linux logins | [Local Home Manager profiles](hosts/linux/default.nix) using the standard or LDAP account |
| `fleet/NAME` | NixOS server | The published `nixosConfigurations.NAME` with its own public source pin and dependency lock |

`NAME` means the server's short hostname. `REV` means a full private commit ID.
Only `fleet/*` targets need a published private revision. The plain personal
Mac and work targets run independently of `eksys-fleet`.

![just b uses local profiles for work and the personal Mac. The fleet Mac adds saved connection data. NixOS reuses the selected private snapshot.](docs/diagrams/rebuild-targets.svg)

### Existing machines

- **Work Mac and VMs** — Keep the existing target and `just b`. Work profiles use this repository only.
- **Personal Mac** — An old bare `eksys` selection stops for a one-time choice. Select `fleet/eksys` to keep managed fleet access. Choosing `public/eksys` removes the managed aliases and Linux builder.
- **Servers** — Use [`just deploy NAME`](#provision-or-update-a-server) from the Mac for enrollment and later updates. Review the private migration guide before changing an existing installation.
- **Installation media** — [Console-based ISO images](iso/README.md) and [an explicit-disk layout](hosts/nixos/README.md) remain independent of machine profiles. Rebuilding never partitions a disk.

## Check before switching

```sh
just check public/eksys
just check ek_pro
just check dev_vm
just check fleet/eksys main
just check fleet/NAME main
```

These commands evaluate derivation paths. They may populate caches and
download inputs. They do not build a system, use sudo, activate a profile or
write a saved target. A workstation can check any target. On NixOS the
private fetch service accepts only the matching local host. For checks,
`main` resolves once to a commit. Omitting the revision checks the saved
copy if present, otherwise the current private `main`.

| When ready to apply | Effect |
| --- | --- |
| `just bt public/eksys` | Switch the personal Mac without fleet data |
| `just bt fleet/eksys REV` | Switch the local personal Mac with a specific connection file |
| `just deploy NAME` | Enroll or update a NixOS server at the latest published private commit |
| `just deploy NAME REV` | Use a specific full private commit for that server |
| `just bt ek_pro`, `just bt dev_vm` or `just bt dev_vm_agent` | Rebuild and remember that work target |
| `just b` | Rebuild the remembered target. On a NixOS server this only builds from the saved source. |
| `just update fleet` | Refresh the personal Mac's selected fleet data from private `main`. Supply `REV` to choose a commit. |
| `just update fleet previous` | Reapply the previous connection file on the Mac. On a server this only builds the previous saved revision. |

After a successful switch the target is remembered on that machine in
`${XDG_STATE_HOME:-~/.local/state}/eksys/target`. Without a saved target,
`just b` can match a local work profile to the hostname. A stale or invalid
selection stops the command.

**Edit locally.** Change an app, shell setting or editor module in this
checkout and run `just b` on that Mac. Tracked files include unstaged edits.
Add new files to Git before testing. A server only picks up shared changes
after they reach the public repository and its private source pin advances.

## Provision or update a server

From a trusted checkout on the **Mac**, use the same command for enrollment,
updates and recovery. Replace `NAME` with the opted-in server's short name.

```sh
just deploy NAME
```

| Situation | What you'll be asked for |
| --- | --- |
| Unchanged system | No deployment prompts. The server can still record a newer commit with the same output. |
| Update on a paired server | **One Touch ID approval** on your Mac. Reconnection and confirmation are automatic. |
| First pairing with an enrolled server | Touch ID and the **server's sudo password once**. The existing GitHub deploy key stays in place. |
| First enrollment of a server | The same pairing step, then a separate check of the server's read-only GitHub deploy key. |

**Keep the Mac awake and leave the terminal open.** A Tailscale restart can
drop SSH. Once the trial passes its local checks, the Mac has five minutes
to reconnect and confirm the change.

![Touch ID approves the exact build. The server tests it while keeping the old boot choice. The Mac reconnects over Tailscale SSH and confirms automatically. If confirmation is missing after five minutes, the server tries to restore the old system.](docs/diagrams/deploy.svg)

### Before the first deployment

- [ ] Start with [installed NixOS](hosts/nixos/README.md), Bash, tar, Nix, a working console, a second login and a known-good boot generation. Confirm the operator has a usable sudo password.
- [ ] Ensure [Tailscale SSH](https://tailscale.com/docs/features/tailscale-ssh) allows the Mac to reach the same non-root login on the server. Leave the policy and login in place during deployment.
- [ ] Use macOS 11 or later with Touch ID set up, a [Secure Enclave](https://developer.apple.com/documentation/security/protecting-keys-with-the-secure-enclave), Swift from [Xcode Command Line Tools](https://developer.apple.com/documentation/xcode/installing-the-command-line-tools/), Nix and the Tailscale app or CLI.
- [ ] Sign in to `gh` on the Mac with read access to the private repository. Only new server enrollment needs [deploy key administration](https://docs.github.com/en/rest/deploy-keys/deploy-keys#create-a-deploy-key).
- [ ] Pause other sessions sharing the operator account. Processes using that account can edit the helpers or saved source. Verify both before sudo.

### During deployment

1. **Find the server.** The Mac trusts the active tailnet on first use. It [saves the device ID and SSH host key](scripts/fleet_peer.py) for the unique matching name and checks both on each connection.
2. **Check the build.** The Mac supplies the first snapshot. An enrolled server fetches with its own key. For a change, the server builds the proposed system and the Mac independently checks the private source, derivation and output using Nix.
3. **Approve one change.** Review the host, commit and affected services. Use [Touch ID](scripts/fleet_touchid.swift) to sign a short-lived approval for this trial. During pairing, enter the server's sudo password to establish trust in this Mac's public key. Other sudo commands still require a password.
4. **Wait for confirmation.** The [server worker](scripts/fleet_trial.py) tests the system under a watchdog. Once services pass their checks, the Mac reconnects and sends a one-use proof. The server saves the boot choice and verifies both system paths.
5. **Only for a new enrollment**, compare the GitHub deploy key fingerprint on the trusted console with the Mac prompt. Enter `y` only if they match. The Mac grants read-only access and the server verifies a fresh fetch of the same commit.

The [SSH helper](scripts/fleet_transport.py) uses the Mac login and the peer's
tailnet address. It bypasses SSH aliases and proxies, disables forwarding and
connection sharing, and checks its own host key file. The server needs no
checkout or personal GitHub credential. The Nix builder key is separate.

The Mac stores the sealed signing key in
`${XDG_STATE_HOME:-$HOME/.local/state}/eksys/touch-id/deploy-key.sealed`.
The server keeps its public half in the root-owned
`/var/lib/eksys-deploy/mac.der`. After a successful trial, the Mac saves
the peer and signer in `touch-id/NAME.json` alongside the sealed key. A
paired server cannot ask the command to reopen a sudo session. Keep these
files outside Git.

### If a deployment stops

| Situation | Next step |
| --- | --- |
| Tailscale identity mismatch | Stop and check the machine at its console. A replacement machine or a new SSH key needs review. The Mac keeps the saved identity intact. |
| New Mac, lost signing key or changed Touch ID enrollment | [Adding or removing a fingerprint invalidates the key](https://developer.apple.com/documentation/security/secaccesscontrolcreateflags/biometrycurrentset). Use the server console for administrator recovery. Deployment never replaces a paired key automatically or falls back to a password. |
| Disconnected, sleeping Mac or lost response | Rerun `just deploy NAME` on the same Mac. It checks the recorded attempt before looking up a newer commit. The original deadline still applies. |
| No confirmation | The server attempts to restore the previous running system locally. If boot selection changed during a failed save it attempts to repair that too. Wait for a verified result before retrying. |
| Unfinished registration | Rerun the command. It checks the confirmed trial, fingerprint and existing read-only key before resuming. |
| Unknown outcome or failed recovery | Use the console. Inspect `/var/lib/eksys-deploy/receipt.json`, the journal and both system paths. Keep the last bootable generation available. Never delete the receipt to force enrollment. |
| Failed fetch or lost machine | Repair access explicitly. Revoke a lost host's key from the Mac with `just fleet-key revoke NAME FINGERPRINT`. Cached files and installed generations remain. |

- **Pick a commit.** `just deploy NAME` targets `main`. Use `just deploy NAME REV` for a full private commit or `just check fleet/NAME REV` for evaluation only.
- **Build while the Mac sleeps.** On an enrolled server, `just deploy NAME` checks the latest revision and builds changes. Identical outputs can advance the saved pin. Server-local `just b`, `just bt` and `just update fleet REV` only build. Use the Mac to activate a changed system.
- **Keep a rescue path.** Restoring a configuration cannot undo mutable data changes or external grants, fix a power failure or prove the next boot. Test kernel and bootloader changes with a supervised reboot.

## Fleet access and recovery

| Part | Behavior |
| --- | --- |
| Codex | Use the connected GitHub app for repository operations. Leave the server CLI signed out. The app does not authenticate terminal Git or `gh`. |
| Fetch | [Fleet helper](scripts/fleet.py) uses `gh api` on the workstation. A provisioned server requests a snapshot through its local socket. A failed service or key check stops the request. |
| Mac profile | The `fleet/eksys` profile uses only `client.json` from the private repository. The [public default](client/client.json) lists no hosts or builder. [SSH and Rex](hosts/darwin/eksys/homelab.nix) use the same validated aliases and stable IDs. |
| Server | Its service can read the entire private repository. The returned snapshot includes shared inventory, policy, only this host's directory and the fleet lock. Use a machine trusted to read the repository. |
| Local state | The `fleet/NAME` directory beside the saved target holds digests, revision records and verified data. Keep these files private. A missing or modified payload stops the rebuild. |
| Evaluation | The isolated store and cache default to `${XDG_CACHE_HOME:-~/.cache}/eksys-fleet`. `FLEET_EVAL_DIR` can select another absolute directory owned by the login with mode `0700` outside the checkout. First use can download several GiB. |
| Activation | On NixOS the verified store worker uses `nixos-rebuild test --store-path` and `boot --store-path`. A changed output requires a durable success record before the pin advances. |

- **Access** — Keep credentials, tokens and private keys outside Git and Nix evaluation. The private connection file contains operational identifiers. The [Nix store](https://nix.dev/manual/nix/2.35/store/secrets), generated files, logs and builders may expose evaluated values. Processes with the same account share access.
- **Mac aliases** — Keep local OpenSSH additions in `~/.ssh/config.local`. The managed entries set the login and disable agent forwarding before local defaults. Disable `enableBuilder` in [the Mac constructor](hosts/darwin/default.nix) to retain SSH and Rex without Linux offloading. Verify a changed builder key at the server console. Darwin builds stay local.
- **Rex for Mac** — The CLI sees every configured alias. Only entries marked `rexApp` in the private file are added to the app's **Remote Hosts** list. The [helper](hosts/darwin/eksys/rex-remote-hosts.py) preserves existing entries and skips unknown preference formats. Reopen the app after initial setup. Changing profiles does not delete entries already saved in the app.
- **Recovery** — Rebuilding a saved fleet target reuses verified local data. Uncached packages still need access to their sources. The previous private revision is distinct from a full OS rollback. If activation fails after registering a system generation, check the installed profile and recover from a known-good generation before retrying.
- **Private changes** — Test server edits in the fleet authoring checkout. Publish a reviewed commit, check it here, then update the intended machines. A server-only policy change needs no Mac update.

## Traits

| Trait | macOS | NixOS modules | Standalone Linux | What it adds |
| --- | :---: | :---: | :---: | --- |
| [devbox](traits/devbox/README.md) | ✓ | ✓ | ✓ | Shell, editor, Git and development tools |
| [guibox](traits/guibox/README.md) | ✓ | — | — | Desktop apps, keyboard preferences and Rex |
| [vpn-peer](traits/vpn-peer/README.md) | ✓ | ✓ | — | WireGuard tools |

The [Mac constructor](hosts/darwin/default.nix) loads host and user modules.
[Standalone Linux](hosts/linux/default.nix) loads user modules. The private
fleet selects shared modules and owns server, DNS, security and availability policy.

## Install macOS

1. Clone the public repository and enter the checkout.
2. For `ek_pro`, authenticate GitHub CLI for `lpu-pkgs` or supply an existing Nix access token. Its private SSH inputs also require access through your SSH keys.
3. For `fleet/eksys`, have GitHub CLI and read access ready. Verify the revision before applying.
4. Run `./bootstrap.sh public/eksys`, `./bootstrap.sh fleet/eksys REV` or `./bootstrap.sh ek_pro`. Bootstrap installs Determinate Nix and Homebrew if needed, builds the selected Mac and activates it. Resolve any reported setup problems before rerunning it.

## Rebuild and update

| Command | Effect |
| --- | --- |
| `just fetch` | Check out and pull the default release branch |
| `just update INPUT` | Update one public flake input, commit the lockfile and rebuild once |
| `just update-nvim` | Update `envim` and rebuild |
| `just upgrade-apps` | Upgrade Homebrew and installed apps on macOS |

A public input update can affect both Macs and the VM profiles. Updating
all inputs includes the private `lpu-pkgs` reference. Update server pins
in the private repository. Fleet updates never write to the public lock.

On macOS, rebuilds install and remove Homebrew casks to match the
configuration, but they do not update Homebrew or upgrade casks. brew bundle
would upgrade each outdated cask in a separate `brew upgrade` process, and each
one asks for the sudo password again. `just upgrade-apps` upgrades them in one
run, so it usually asks once. Homebrew quits running apps while it upgrades
them and reopens them afterwards. Rebuilds use Homebrew's cached cask data, so
if a newly added cask is not found, run `just upgrade-apps` and rebuild again.

macOS updates reset `/etc/zshrc` and `/etc/zprofile`, and Determinate's repair
hook then re-adds its Nix block at boot. nix-darwin replaces versions it
recognizes from its list of known file hashes, which `just update darwin`
refreshes. For any other version, activation moves the managed shell files
(`bashrc`, `shells`, `zprofile`, `zshenv`, `zshrc`) to
`/etc/NAME.before-nix-darwin` instead of stopping, and keeps an older backup
with different content under a timestamp suffix. Other unrecognized files in
`/etc` still stop activation for review.

Codex and Droid come from the `llm-agents` input. Update both on a workstation with the following commands.

```sh
just update llm-agents
codex --version
```

The pinned revision in `flake.lock` controls these versions independently of
the `unstable` input.

## Local tests

Run `just test` for local checks.

- **Workstations** — Client format, SSH and Rex settings, local edits and target selection.
- **Enrollment** — Seed verification, matching fingerprints, read-only registration and offline revocation.
- **Approval** — Checks for altered or expired requests. On a Mac, `EKSYS_TOUCHID_TEST=1 just test` also exercises [one real Touch ID approval](tests/test_fleet_touchid_swift.py) with a temporary key.
- **Recovery** — Lock handling, disconnected sessions, interrupted registration, cached builds and rollback.

Tests use disposable Nix stores, generated data, local Git repositories and
stand-ins for GitHub, SSH and privileged actions. Fleet commands and tests
use Python 3.9+ and can request a pinned interpreter from Nix when Python
is absent.

On x86_64 Linux, [the QEMU rehearsals](tests/vm/README.md) use real
NixOS generations, systemd, SSH and sudo. Run `just test-deploy-touch-vm`
for pairing and signed updates or `just test-deploy-vm` for watchdog
recovery. The guests use a loopback stand-in for Tailscale and have no
external network.

## Binary caches

All hosts use [Numtide's signed binary cache](https://github.com/numtide/llm-agents.nix#binary-cache)
to avoid compiling these tools locally. Shared settings live in
[`hosts/nix-cache-settings.nix`](hosts/nix-cache-settings.nix) and extend each
installation's existing caches and trusted keys. The official Nix cache takes
priority, and signature verification remains required. `llm-agents` keeps its
own nixpkgs pin so its package outputs match the builds in that cache.

NixOS hosts apply these settings through `nix.settings`. Darwin hosts use
Determinate Nix's `/etc/nix/nix.custom.conf`. Standalone Home Manager hosts such
as `dev_vm` configure single-user Nix
through `~/.config/nix/nix.conf`. A future Home Manager host using a shared
daemon would also need the cache URL and key configured by its administrator.

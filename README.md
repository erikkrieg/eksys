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
- **Servers** — Use [`just deploy NAME`](#provision-or-update-a-server) from the Mac for the first switch and later updates. Review the private migration guide before changing an existing installation.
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
| `just b` | Reuse the remembered target. No Git pull or fleet refresh. |
| `just update fleet` | Refresh the personal Mac's selected fleet data from private `main`. Supply `REV` to choose a commit. |
| `just update fleet previous` | Reapply the previous saved private revision with the current local entrypoint |

After a successful switch the target is remembered on that machine in
`${XDG_STATE_HOME:-~/.local/state}/eksys/target`. Without a saved target,
`just b` can match a local work profile to the hostname. A stale or invalid
selection stops the command.

**Edit locally.** Change an app, shell setting or editor module in this
checkout and run `just b` on that Mac. Tracked files include unstaged edits.
Add new files to Git before testing. A server only picks up shared changes
after they reach the public repository and its private source pin advances.

## Provision or update a server

From a trusted public checkout on the Mac, use the same command every time.
Replace `NAME` with the short hostname of an opted-in NixOS server.

```sh
just deploy NAME
```

| State | What happens |
| --- | --- |
| First deployment | The Mac stages public helpers and a filtered private snapshot over SSH. Both machines must agree on the exact source, derivation and system. |
| System change | Review the resolved commit, approve the **persistent switch** and enter the server's sudo password when prompted. |
| First key | Compare the fingerprint on the server console with the Mac prompt. Approve one read-only registration. The server verifies a fresh fetch. |
| Already enrolled | The server fetches through its own key. You can also run the same command from a current public checkout on that server. |
| System unchanged | Skip the build, switch and key registration. A newer commit producing the same output only updates saved data. |
| Interrupted | Rerun the command to resume a recorded enrollment. A failed fetch or unexpected OS rollback stops the command for review. |

### Before the first switch

- Verify console access, a second login, password sudo and a bootable rollback generation. See the private rollout guide.
- Verify the SSH host key independently and add the short name to the Mac's `known_hosts`. The helper uses the Mac login, bypasses SSH configuration and disables forwarding.
- The Mac needs `gh` with repository read and [deploy key administration](https://docs.github.com/en/rest/deploy-keys/deploy-keys#create-a-deploy-key) access for enrollment. Keep personal GitHub credentials off the server.
- A reachable NixOS installation with Bash, tar and Nix is sufficient. The Mac supplies [temporary public helpers](scripts/fleet_transport.py) without editing a remote checkout.

`just deploy NAME` resolves `main` once per deployment. For a reproducible
target, use `just deploy NAME REV`. For review without activation, use
`just check fleet/NAME REV`. A lost host's key can be revoked from the Mac
with `just fleet-key revoke NAME FINGERPRINT`. Revocation leaves cached
snapshots and installed generations intact.

## Fleet access and recovery

| Part | Behavior |
| --- | --- |
| Codex | Use the connected GitHub app for repository operations. Leave the server CLI signed out. The app does not authenticate terminal Git or `gh`. |
| Fetch | [Fleet helper](scripts/fleet.py) uses `gh api` on the workstation. A provisioned server requests a snapshot through its local socket. A failed service or key check stops the request. |
| Mac | Downloads only `client.json` as configuration data. The [public default](client/client.json) stays empty. [SSH and Rex](hosts/darwin/eksys/homelab.nix) use the same validated aliases and stable IDs. |
| Server | Its service can read the entire private repository. The returned snapshot includes shared inventory, policy, only this host's directory and the fleet lock. Use a machine trusted to read the repository. |
| Local state | The `fleet/NAME` directory beside the saved target holds digests, revision records and verified data. Keep these files private. A missing or modified payload stops the rebuild. |
| Evaluation | The isolated store and cache default to `${XDG_CACHE_HOME:-~/.cache}/eksys-fleet`. `FLEET_EVAL_DIR` can select another absolute directory owned by the login with mode `0700` outside the checkout. First use can download several GiB. |
| Activation | Build as the user and hand the exact checked system path to sudo. NixOS needs `nixos-rebuild` with `--store-path` support. Only a successful activation promotes the candidate pin. |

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
- **Recovery** — Lock handling, failed activation, cached rebuilds and previous revisions.

Tests use disposable Nix stores, generated data, local Git repositories and
stand-ins for GitHub, SSH and privileged actions. Fleet commands and tests
use Python 3.9+ and can request a pinned interpreter from Nix when Python
is absent.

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

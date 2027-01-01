# eksys - System and User Configuration

Nix configurations for macOS, NixOS, and standalone Linux Home Manager hosts.

## Install MacOS

1. Clone or download the flake source from GitHub.
2. For `ek_pro`, authenticate GitHub CLI with access to the private `lpu-pkgs`
   input (`gh auth login --hostname github.com`). An existing Nix access-token
   configuration also works. `lpu-pkgs` fetches its own private inputs over SSH
   with your SSH keys, so they need access to those repositories.
3. Run `./bootstrap.sh ek_pro` (or another target) to install Determinate Nix and
   Homebrew if needed, then build and apply the system configuration. If the
   target is omitted, the short hostname is used.

The bootstrap command builds a derivation and then activates it with nix-darwin. The bootstrap command likely won't succeed on the first run, but if it fails, there should be instructions for manual remediation. Once those are performed, you can re-run `./bootstrap.sh` (there might be a few cycles of this).

## Rebuild and update

The normal workflow, from this checkout, is `git pull` followed by `just b`.
`b` is an alias for `rebuild`. It uses the target remembered for this machine.
Failing that, it picks the configuration named after the short hostname, which
is how the NixOS hosts are named. Either way it reports which target it selected
and where that came from, so an unexpected target is visible before the build.

On macOS, the rebuild builds the system as you and uses sudo only to record that
build as the new system generation and activate it, which is what
`darwin-rebuild switch` does after its own build. Root never evaluates the
flake, so inputs fetched with your SSH keys or GitHub token work without giving
root access to them. NixOS hosts run `sudo nixos-rebuild switch`, which still
evaluates as root.

`just bt ek_pro` (`rebuild-target`) selects a target explicitly and, once the
rebuild succeeds, remembers it in
`${XDG_STATE_HOME:-~/.local/state}/eksys/target`. `./bootstrap.sh ek_pro` does
the same, so a machine is set up once and `just b` works from then on. Run
`just bt` once on a machine that predates this file, or to change which
configuration that machine rebuilds. A remembered name that is no longer
configured is reported and skipped rather than used, and `just b` stops with
instructions instead of guessing.

- `just fetch`: check out the default branch on GitHub, which moves to each new
  release branch, and pull it.
- `just update INPUT`: update one input, commit the lockfile, then rebuild.
- `just update-nvim`: run `just update envim`, rebuilding once.
- `just upgrade-apps` (macOS): update Homebrew and upgrade the apps it manages.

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

Codex and Droid come from the `llm-agents` input. To update that input, commit
the lockfile, and rebuild the current host:

```sh
just update llm-agents
codex --version
```

The pinned revision in `flake.lock` controls these versions; updating `unstable`
alone does not update Codex or Droid.

Just and bootstrap share [`scripts/nix.sh`](scripts/nix.sh) for authentication,
the file-limit workaround, and platform dispatch. It preserves `NIX_CONFIG`,
uses GitHub CLI authentication when needed, and uses the pinned Home Manager
CLI on standalone Linux. Updating all inputs also includes private `lpu-pkgs`.

Run `just test` with Python 3 installed. Real Nix locks and builds disposable
flakes in a temporary directory, while machine identity, GitHub authentication,
and root are faked. The stand-in root cannot fetch flake inputs, as with private
ones, and the system profile change and activation are recorded instead of
made. The tests cover target selection and remembering, root activating only
the system you built, rebuilding exactly once after a successful update, and
`just fetch` following the default branch, with a local Git repository
standing in for GitHub. They do not update this checkout, touch remembered
targets, or activate a host. Nix supplies any Python needed during activation.

## Homelab

The personal Mac’s normal rebuild installs the SSH aliases Codex discovers and
declares the same hosts in the Rex CLI. Both come from
[`homelab.nix`](hosts/darwin/eksys/homelab.nix). Home Manager includes
`~/.ssh/config.local` before the generated aliases. When migrating an unmanaged
SSH config, preserve its settings there and keep private keys outside the repo.

The [Rex Mac app](https://www.superlogical.com/rex/docs/linux/remote-access#adding-the-server-to-a-client)
keeps a separate host list. On the personal Mac, Home Manager adds `icecream`
to **Remote Hosts** and preserves your saved entries. It uses the undocumented
`RexSync.servers` preference tested with Rex 1.0.2 and skips unknown formats.
If Rex was open during the first rebuild, quit and reopen the Mac app once.

`rex -S icecream ls` shows sessions on the server.
For Codex, enable the SSH host under **Settings → Connections** and sign in.
The remote checkout is `/home/ek/eksys`.

The personal Mac’s [Nix configuration](hosts/darwin/eksys/default.nix) sends
eligible `x86_64-linux` builds to `icecream` via Tailscale SSH. Darwin builds
stay local. Verify the server’s public host key at the console before replacing
its pin. [The worker](hosts/nixos/icecream/default.nix) allows two concurrent
Nix jobs with three cores each. Its legacy K3s and Longhorn data remain offline.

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

To apply cache configuration changes without updating package versions:
run `just rebuild-target HOST` on that host (for example, `just rebuild-target eksys`).

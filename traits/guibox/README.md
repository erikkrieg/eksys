# guibox

The macOS desktop trait manages Homebrew apps, Finder, key repeat and Rex.
It usually accompanies [devbox](../devbox/README.md).

| I want to change… | Open | What to look for |
| --- | --- | --- |
| Apps shared by all Macs | [darwin-host.nix](darwin-host.nix) | `homebrew.casks` |
| Apps on just one Mac | [Mac profiles](../../hosts/darwin/default.nix) | The selected host's own module |
| File extensions or fallback key repeat | [darwin-host.nix](darwin-host.nix) | `system.defaults` |
| Key repeat during a session | [darwin-user.nix](darwin-user.nix) | `keyRepeat` and the launch agent |
| Rex themes and panes | [Rex settings](rex/default.nix) | App defaults shared by both Macs |
| SSH destinations in Rex | [Personal Mac](../../hosts/darwin/eksys/homelab.nix) · [Work Mac](../../hosts/darwin/ek_pro/default.nix) | The selected profile supplies its own destinations. Only the personal Mac can use the optional fleet client. |
| What opens a text file | [Open in Editor](rex/open-in-editor/default.nix) | macOS file association and `rex run` |

## App lifecycle

| Event | What happens |
| --- | --- |
| System activation | Homebrew reconciles the app list without running `brew update` or upgrading existing casks. |
| A cask disappears from the merged list | `--force-cleanup` and `--zap` can remove the app **and its preferences or other data**. |
| Explicit `just upgrade-apps` in this repo | Updates Homebrew and upgrades its apps. Save open work first. |
| Home Manager activation | Restores the declared Rex preferences, overwriting changes to those settings made in the app. |

Rex's own updater runs independently. The [Rex settings](rex/default.nix)
enable automatic app updates.

**Before removing an app**, check the shared list and the host's list.
Back up any local settings you want to keep before the next activation.

## How a file opens

![Finder and Rex pass text files to Open in Editor. It runs $EDITOR in a new Rex tab and defaults to nvim.](../../docs/diagrams/guibox.svg)

The `rex-app` cask provides the CLI and server. The user module sets
`programs.rex.package = null` to use that copy. The editor defaults to `nvim`
when `EDITOR` is unset.

## Quick checks on a configured Mac

| Check | Expected |
| --- | --- |
| `brew list --cask rex-app` | Rex is installed |
| `command -v rex` | The Homebrew CLI is on the path |
| `hidutil property --get HIDInitialKeyRepeat` | `180000000` ns, a 180 ms initial delay |
| `hidutil property --get HIDKeyRepeat` | `20000000` ns, a 20 ms interval |

The login agent applies the exact timings. Until it runs, the saved macOS
defaults use a 180 ms delay and a 15 ms interval.

[All traits](../../README.md#traits) · [Mac rebuild and app updates](../../README.md#rebuild-and-update)

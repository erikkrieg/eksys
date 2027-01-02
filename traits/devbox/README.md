# devbox

The shared command-line environment includes Zsh, Neovim, Git, direnv,
Codex and Droid. Choose the row for your platform.

| Platform | System module | Home Manager module |
| --- | --- | --- |
| macOS | [Keyboard, Touch ID and Tailscale](darwin-host.nix) | [Keychain helper, Colima and Docker CLI](darwin-user.nix) |
| NixOS | [Login shell and sudo](nixos-host.nix) | [Bubblewrap](nixos-user.nix) and [Alacritty when X is enabled](programs/alacritty/default.nix) |
| Standalone Linux | Managed by the distribution | [CLI packages and `SHELL`](linux-user.nix) |

## Where a change belongs

![macOS and NixOS share common-host.nix. Their Home Manager modules and linux-user.nix share common-user.nix and its program modules.](../../docs/diagrams/devbox.svg)

| Change | Edit | Applies to |
| --- | --- | --- |
| System shells, fonts, Git, disk tools or the `nvd` generation diff | [common-host.nix](common-host.nix) | macOS and NixOS |
| Shared CLI packages, direnv integration or program imports | [common-user.nix](common-user.nix) | All three |
| Prompt, history or key bindings | [Zsh module](programs/zsh/default.nix) · [key binding notes](programs/zsh/README.md) | All three |
| Neovim as `EDITOR`, `VISUAL` or Git editor | [Neovim module](programs/nvim/default.nix) | All three |
| Git settings | [Git module](programs/git/default.nix) | All three, with a macOS credential override |

## Before adding the trait

- **NixOS** restricts sudo to `wheel` and lets its members run commands without a password. Review group membership and overrides first.
- **macOS** maps Caps Lock to Escape and enables Tailscale by default. A host can override the service.
- **Standalone Linux** sets the session's `SHELL` variable. The account's login shell remains under the distribution's control.
- **Rex** runs through the [server module](programs/rex/server.nix) on Linux or the [desktop app](../guibox/README.md) on macOS. Choose the appropriate integration separately.
- **Custom compositions** need the `envim`, `unstable_pkgs` and `llm_agents` arguments used by Home Manager. See the [Linux constructor](../../hosts/linux/default.nix).

## Check an existing session

| Run | Expected |
| --- | --- |
| `command -v nvim direnv git just codex` | A path for each command |
| `printenv EDITOR VISUAL` | `nvim` on both lines |
| `git config --get core.editor` | `nvim` |

[All traits](../../README.md#traits) · [Mac desktop](../guibox/README.md) · [NixOS provisioning](../../hosts/nixos/README.md)

# vpn-peer

Install the WireGuard command line and userspace implementation on macOS or
NixOS. Configuring a tunnel is a separate step.

| What you need | Where it comes from |
| --- | --- |
| `wg` and related utilities | `wireguard-tools` in [common-host.nix](common-host.nix) |
| Userspace WireGuard implementation | `wireguard-go` in [common-host.nix](common-host.nix) |
| An interface, peers, addresses or routes | A separate host or network configuration |
| A private key | A protected runtime file provisioned outside Git and the Nix store |
| Tailscale enrollment or access rules | The host's Tailscale configuration and the tailnet policy |

## How it is selected

![vpn-peer installs wireguard-tools and wireguard-go on macOS and NixOS. The host still needs a tunnel configuration and a private key.](../../docs/diagrams/vpn-peer.svg)

| Platform | Host entry point | Home Manager | Also installed by [devbox](../devbox/README.md) |
| --- | --- | --- | --- |
| macOS | [darwin-host.nix](darwin-host.nix) | [Empty module](darwin-user.nix) | [Both packages](../devbox/darwin-host.nix) |
| NixOS | [nixos-host.nix](nixos-host.nix) | [Empty module](nixos-user.nix) | [`wireguard-tools` only](../devbox/common-host.nix) |

Both host modules import the same package list. To confirm that a machine
uses `vpn-peer`, check its `traits` list.

## Check an existing machine

1. Run `command -v wg wireguard-go`. Expect a path for each executable.
2. Run `wg --version` to check the CLI.
3. Run `wg show interfaces` with permission to inspect WireGuard. An empty list is normal on a machine with no active tunnels.

If a tool is missing, check the selected traits. If a tunnel is missing,
look for the host configuration that owns it. Keep keys and full tunnel
dumps out of bug reports.

[All traits](../../README.md#traits)

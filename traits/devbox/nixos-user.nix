# NixOS-specific devbox user configuration via home-manager.
# https://nix-community.github.io/home-manager/options.html
{ ... }: {
  imports = [
    ./common-user.nix
    # Only NixOS hosts have these. Macs and the dev VMs use Rex.
    ./programs/alacritty
    ./programs/zellij
  ];
}

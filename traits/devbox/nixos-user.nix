# NixOS-specific devbox user configuration via home-manager.
# https://nix-community.github.io/home-manager/options.html
{ pkgs, ... }: {
  imports = [
    ./common-user.nix
    ./programs/alacritty
  ];

  # Codex's Linux app server looks for bwrap on the login shell's PATH.
  home.packages = [ pkgs.bubblewrap ];
}

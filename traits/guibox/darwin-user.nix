# Darwin-specific guibox user configuration via home-manager.
# https://nix-community.github.io/home-manager/options.html
{ unstable_pkgs, ... }: {
  imports = [ ./rex ];

  home.packages = [
    unstable_pkgs.claude-code
    unstable_pkgs.proton-drive-cli
  ];
}

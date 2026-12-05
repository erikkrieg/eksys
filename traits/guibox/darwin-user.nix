# Darwin-specific guibox user configuration via home-manager.
# https://nix-community.github.io/home-manager/options.html
{ unstable_pkgs, rex, ... }: {
  imports = [
    rex.homeManagerModules.default
    ../devbox/programs/rex
  ];

  # The rex-app cask installs the rex command and runs the server.
  programs.rex.package = null;

  home.packages = [
    unstable_pkgs.claude-code
    unstable_pkgs.proton-drive-cli
  ];
}

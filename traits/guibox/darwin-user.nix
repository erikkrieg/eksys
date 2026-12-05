# Darwin-specific guibox user configuration via home-manager.
# https://nix-community.github.io/home-manager/options.html
{ unstable_pkgs, rex, ... }: {
  imports = [
    rex.homeManagerModules.default
    ../devbox/programs/rex
  ];

  # The rex-app cask installs the rex command and runs the server.
  programs.rex.package = null;

  # Rex for Mac keeps its settings in user defaults, which init.lua can't set.
  # These are the undocumented keys the app writes for Settings > Interface >
  # Panes, so a Rex update may rename them. Header visibility takes always,
  # onHover or never, and density takes comfortable or compact.
  targets.darwin.defaults."com.superlogical.rex" = {
    "Workspace.paneHeaderVisibility" = "never";
    "Workspace.showsPaneHeaders" = false;
    "Workspace.paneDensity" = "compact";
  };

  home.packages = [
    unstable_pkgs.claude-code
    unstable_pkgs.proton-drive-cli
  ];
}

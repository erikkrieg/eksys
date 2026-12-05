# Needs the Rex home-manager module, which only the hosts that run Rex import.
{ ... }: {
  programs.rex = {
    enable = true;
    config = ./init.lua;
  };
}

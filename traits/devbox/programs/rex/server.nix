agents:
{ config, lib, rex, ... }:
let
  agentFlags = lib.cli.toCommandLineShellGNU { } { agent = agents; };
in {
  imports = [
    rex.homeManagerModules.default
    ./default.nix
  ];

  services.rex.enable = true;

  # Rex adds its terminfo guard to the account's SSH config.
  programs.ssh = {
    enable = true;
    enableDefaultConfig = false;
  };

  # Merge Rex hooks without taking ownership of the agents' settings.
  home.activation.rexAgentSetup = lib.hm.dag.entryAfter [ "installPackages" ] ''
    run ${lib.getExe config.programs.rex.package} skill setup ${agentFlags}
  '';
}

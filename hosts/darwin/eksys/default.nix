{ client, enableBuilder }:
{ lib, ... }:
let
  inherit (import ./client.nix client) hosts builder;
  offload = enableBuilder && builder != null;
in {
  home-manager.users.ek.imports = [ (import ./homelab.nix hosts) ];

  homebrew = {
    casks = [
      "obs" # video recording and live streaming
      "shotcut" # video editing
      "appflowy" # Notion-like app that I'm testing
      "raspberry-pi-imager" # for flashing SD cards for Raspberry Pi
      "slack"
    ];
  };

  determinateNix = {
    distributedBuilds = offload;
    buildMachines = lib.optional offload {
      hostName = builder.alias;
      sshUser = hosts.${builder.alias}.user;
      protocol = "ssh-ng";
      system = "x86_64-linux";
      maxJobs = 2;
      supportedFeatures = [ "big-parallel" ];
      # The daemon connects without the user's known_hosts.
      inherit (builder) publicHostKey;
    };
    customSettings = {
      builders-use-substitutes = true;
      trusted-users = [ "root" ];
      max-jobs = "auto";
      cores = 0;
    };
    determinateNixd = {
      builder.state = "disabled";
      garbageCollector.strategy = "automatic";
    };
  };
  system.primaryUser = "ek";
  home-manager.users.ek.programs.zsh.shellAliases.mt = "myr-todo";

  # tailscaled manages this resolver and rejects symlinks outside /etc/resolver.
  environment.etc."resolver/ts.net".enable = false;
}

{ ... }: {
  home-manager.users.ek.imports = [ ./homelab.nix ];

  homebrew = {
    casks = [
      "obs" # video recording and live streaming
      "shotcut" # video editing
      "appflowy" # Notion-like app that I'm testing
      "raspberry-pi-imager" # for flashing SD cards for Raspberry Pi
      "ghostty" # terminal emulator
      "slack"
    ];
  };

  determinateNix = {
    distributedBuilds = true;
    buildMachines = [
      {
        hostName = "icecream";
        sshUser = "ek";
        protocol = "ssh-ng";
        system = "x86_64-linux";
        maxJobs = 2;
        supportedFeatures = [ "big-parallel" ];
        # The daemon connects over Tailscale SSH without the user's known_hosts.
        publicHostKey = "c3NoLWVkMjU1MTkgQUFBQUMzTnphQzFsWkRJMU5URTVBQUFBSUcyamUyR1RVbWZ4NkR6eW13Z3Q5NUc1NUlqMzRQdXpNWk1wZy9JaHZleCsK";
      }
    ];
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

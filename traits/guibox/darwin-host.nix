{ pkgs, ... }: with pkgs; {
  # Configure Finder 
  system.defaults = {
    finder.AppleShowAllExtensions = true;
    NSGlobalDomain.AppleShowAllExtensions = true;

    # How fast a held key repeats, in units of 15 ms, where lower is faster.
    # The speeds in use are the ones the key-repeat agent in darwin-user.nix
    # sets, a 180 ms delay and a repeat every 20 ms. These are the nearest
    # values macOS can save, 180 ms and 15 ms, for when the agent hasn't run.
    NSGlobalDomain.InitialKeyRepeat = 12;
    NSGlobalDomain.KeyRepeat = 1;
  };

  # Homebrew is included to install packages that are missing from nixpkgs
  homebrew = {
    enable = true;
    global.brewfile = true;
    casks = [
      "1password"
      "android-file-transfer"
      "anytype" # Notion-like app that I'm testing
      "balenaetcher"
      "brave-browser"
      "chatgpt"
      "claude"
      "discord"
      "obsidian"
      "raycast"
      "rex-app"
      "sigmaos"
      "spotify"
    ];
    onActivation = {
      cleanup = "none";
      # brew bundle upgrades each cask in its own brew process, and each one
      # resets the sudo timestamp, so upgrading here would ask for the password
      # once per outdated cask. `just upgrade-apps` upgrades them in one run.
      upgrade = false;
      autoUpdate = false;
      extraFlags = [ "--force-cleanup" "--zap" ];
    };
  };

  environment.systemPath = [ "/opt/homebrew/bin" ];

  # System packages end up in /Applications and can be opened with Spotlight
  # if `nobrowse` is removed from `/etc/fstab`
  environment.systemPackages = [ alacritty ];

  services = {
    yabai = {
      # Interested in trying this out, but going to need to spike on it a bit first.
      enable = false;
    };
  };
}

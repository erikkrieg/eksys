# Darwin-specific guibox user configuration via home-manager.
# https://nix-community.github.io/home-manager/options.html
{ unstable_pkgs, ... }:
let
  # How a held key repeats, in milliseconds: the wait before the first repeat,
  # then the gap between repeats. A delay near 110 doubled letters in normal
  # typing. macOS starts with 500 and 83.
  keyRepeat = { delay = 180; interval = 20; };
  nanoseconds = milliseconds: toString (milliseconds * 1000 * 1000);
in {
  imports = [ ./rex ];

  home.packages = [
    unstable_pkgs.claude-code
    unstable_pkgs.proton-drive-cli
  ];

  # The key repeat defaults in darwin-host.nix count in steps of 15 ms and are
  # read only at login. hidutil takes any speed and changes the running
  # session, but its change is gone at logout, so this sets it at each login.
  # A rebuild that changes the speeds reloads the agent, which sets them then.
  launchd.agents.key-repeat = {
    enable = true;
    config = {
      ProgramArguments = [
        "/usr/bin/hidutil"
        "property"
        "--set"
        ''{"HIDKeyRepeat":${nanoseconds keyRepeat.interval},"HIDInitialKeyRepeat":${nanoseconds keyRepeat.delay}}''
      ];
      RunAtLoad = true;
    };
  };
}

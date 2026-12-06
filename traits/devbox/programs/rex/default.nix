# Needs the Rex home-manager module, which only the hosts that run Rex import.
{ config, lib, osConfig ? null, ... }:
let
  # Macs have no package: the rex-app cask links rex into Homebrew's bin.
  rex = lib.escapeShellArg (
    if config.programs.rex.package != null
    then lib.getExe config.programs.rex.package
    else "${osConfig.homebrew.prefix}/bin/rex"
  );
in {
  programs.rex = {
    enable = true;
    # Read as text so a platform's module can append to it with lib.mkAfter.
    config = builtins.readFile ./init.lua;
  };

  # A running Rex server reads init.lua only when told to. REX_AUTOSTART=0
  # keeps the status check from starting a server when none is running.
  home.activation.rexConfigReload = lib.hm.dag.entryAfter [ "linkGeneration" ] ''
    if [[ -x ${rex} ]] && REX_AUTOSTART=0 ${rex} server status > /dev/null 2>&1; then
      run ${rex} config reload > /dev/null \
        || warnEcho "Rex could not reload ~/.config/rex/init.lua; run 'rex keymap' to see why."
    fi
  '';
}

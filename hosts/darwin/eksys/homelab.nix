{ lib, pkgs, ... }:
let
  # Rex remembers overrides and removals by ID, even after a config reload.
  rexHostIds = {
    chips = "host:c688aa98-7bd4-5d70-a21a-0789dbe91bb7";
    icecream = "host:8154acbf-535d-5352-a505-22cf332f631f";
    june = "host:5448a05a-b9ba-5ff7-9577-d4445ca6dbbf";
  };

  endpoint = name: "ssh://${name}";

  # The Mac app stores UUIDs without the Rex CLI's "host:" prefix.
  appServers = map (name: {
    inherit name;
    id = lib.toUpper (lib.removePrefix "host:" rexHostIds.${name});
    locators = [ (endpoint name) ];
  }) [ "icecream" ];
in {
  # Codex discovers concrete Host entries in ~/.ssh/config.
  programs.ssh = {
    enable = true;
    enableDefaultConfig = false;
    includes = [ "config.local" ];
    settings = lib.mapAttrs (host: _: {
      HostName = host;
      User = "ek";
      ForwardAgent = false;
    }) rexHostIds;
  };

  programs.rex.config = lib.mkAfter (lib.concatMapAttrsStringSep "" (host: id: ''
    rex.host{ id = "${id}", label = "${host}", endpoint = "${endpoint host}" }
  '') rexHostIds);

  # Rex owns the rest of the directory, including hosts added in the app.
  home.activation.rexRemoteHosts = lib.hm.dag.entryAfter [ "setDarwinDefaults" ] ''
    run ${lib.getExe pkgs.python3} ${./rex-remote-hosts.py} ${lib.escapeShellArg (builtins.toJSON appServers)} \
      || warnEcho "Could not update Rex Remote Hosts. Check the Mac app's saved server format."
  '';
}

{ lib, ... }:
let
  # Rex remembers overrides and removals by ID, even after a config reload.
  rexHostIds = {
    chips = "host:c688aa98-7bd4-5d70-a21a-0789dbe91bb7";
    icecream = "host:8154acbf-535d-5352-a505-22cf332f631f";
    june = "host:5448a05a-b9ba-5ff7-9577-d4445ca6dbbf";
  };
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
    rex.host{ id = "${id}", label = "${host}", endpoint = "ssh://${host}" }
  '') rexHostIds);
}

{ lib, ... }:
let
  hosts = [ "chips" "icecream" "june" ];
in {
  # Codex discovers concrete Host entries in ~/.ssh/config.
  programs.ssh = {
    enable = true;
    enableDefaultConfig = false;
    includes = [ "config.local" ];
    settings = lib.genAttrs hosts (host: {
      HostName = host;
      User = "ek";
      ForwardAgent = false;
    });
  };

  programs.rex.config = lib.mkAfter (lib.concatMapStrings (host: ''
    rex.host{ label = "${host}", endpoint = "ssh://${host}" }
  '') hosts);
}

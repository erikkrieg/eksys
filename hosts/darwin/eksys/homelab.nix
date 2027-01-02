hosts:
{ lib, pkgs, ... }:
let
  endpoint = name: "ssh://${name}";
  # The Mac app has a separate directory and stores UUIDs without "host:".
  appServers = map (name: {
    inherit name;
    id = lib.toUpper (lib.removePrefix "host:" hosts.${name}.rexId);
    locators = [ (endpoint name) ];
  }) (builtins.filter (name: hosts.${name}.rexApp or false) (builtins.attrNames hosts));
in {
  # Codex discovers concrete Host entries in ~/.ssh/config.
  programs.ssh = {
    enable = true;
    enableDefaultConfig = false;
    settings = lib.mapAttrs (alias: host: {
      HostName = alias;
      User = host.user;
      ForwardAgent = false;
    }) hosts;
  };

  # OpenSSH keeps the first matching value. Read local defaults last,
  # outside any specific Host block, including when the list is empty.
  home.file.".ssh/config".text = lib.mkAfter ''
    Host *
      Include config.local
  '';

  # Rex remembers overrides and removals by ID across config reloads.
  programs.rex.config = lib.mkAfter (lib.concatMapAttrsStringSep "" (alias: host: ''
    rex.host{ id = "${host.rexId}", label = "${alias}", endpoint = "${endpoint alias}" }
  '') hosts);

  # Preserve other servers saved in the app. A plain Mac never edits its list.
  home.activation = lib.optionalAttrs (appServers != []) {
    rexRemoteHosts = lib.hm.dag.entryAfter [ "setDarwinDefaults" ] ''
      run ${lib.getExe pkgs.python3} ${./rex-remote-hosts.py} ${lib.escapeShellArg (builtins.toJSON appServers)} \
        || warnEcho "Could not update Rex Remote Hosts. Check the Mac app's saved server format."
    '';
  };
}

# Used only by server profiles that explicitly opt in. No sudoers exception.
{
  owner,
  enable ? true,
}:
{
  config,
  lib,
  pkgs,
  ...
}:
let
  verifier = "${pkgs.python3}/bin/python3 -IB ${./fleet_authorize.py} ${pkgs.openssl}/bin/openssl";
  pair = pkgs.writeShellScriptBin "eksys-deploy-pair" ''
    exec ${verifier} pair
  '';
in
lib.mkIf enable {
  assertions = [
    {
      assertion = config.security.sudo.enable && config.security.sudo.wheelNeedsPassword;
      message = "Mac-approved deployments require password-protected sudo for administrators.";
    }
  ];

  environment.systemPackages = [ pair ];

  # Only a password-authenticated administrator can pair a Mac. The socket
  # starts the verifier in a fixed mode that can never create or replace a pin.
  systemd.sockets.eksys-deploy = {
    description = "Accept local signed deployment requests";
    wantedBy = [ "sockets.target" ];
    listenStreams = [ "/run/eksys-deploy.sock" ];
    socketConfig = {
      Accept = true;
      SocketUser = owner;
      SocketMode = "0600";
      MaxConnections = 2;
      Backlog = 4;
      RemoveOnStop = true;
    };
  };

  systemd.services."eksys-deploy@" = {
    description = "Verify a Mac-approved NixOS deployment";
    enableDefaultPath = false;
    serviceConfig = {
      Type = "exec";
      ExecStart = "${verifier} serve";
      StandardInput = "socket";
      StandardOutput = "socket";
      StandardError = "journal";
      User = "root";
      Group = "root";
      UMask = "0077";
      PrivateNetwork = true;
      RestrictAddressFamilies = [ "AF_UNIX" ];
      NoNewPrivileges = true;
      CapabilityBoundingSet = [
        "CAP_CHOWN"
        "CAP_DAC_READ_SEARCH"
      ];
      PrivateTmp = true;
      PrivateDevices = true;
      ProtectSystem = "strict";
      # Pairing creates both directories before the first socket request.
      ReadWritePaths = [
        "/var/lib/eksys-deploy"
        "/nix/var/nix/gcroots/eksys-deploy"
      ];
      ProtectHome = true;
      ProtectClock = true;
      ProtectControlGroups = true;
      ProtectKernelTunables = true;
      ProtectKernelModules = true;
      ProtectKernelLogs = true;
      RestrictNamespaces = true;
      RestrictSUIDSGID = true;
      LockPersonality = true;
      MemoryDenyWriteExecute = true;
      LimitCORE = 0;
      MemoryMax = "256M";
      TasksMax = 16;
      RuntimeMaxSec = "60s";
      TimeoutStopSec = "5s";
    };
  };
}

{ pkgs, lib, ... }:
let
  gcloud = pkgs.google-cloud-sdk.withExtraComponents [
    pkgs.google-cloud-sdk.components.gke-gcloud-auth-plugin
  ];
in
{
  homebrew = {
    casks = [ ];
  };

  environment.systemPackages = with pkgs; [
    fluxcd
    gcloud
    ipmitool
    sshpass
  ];

  services.tailscale.enable = lib.mkForce false;

  system.primaryUser = "ekrieg";

  # The plain devvm-ekrieg SSH alias starts Zellij as its RemoteCommand.
  # Rex needs an alias that leaves the command up to the client.
  home-manager.users.ekrieg.programs.rex.config = lib.mkAfter ''
    rex.host{ label = "devvm-ekrieg", endpoint = "ssh://devvm-ekrieg-codex" }
    rex.host{ label = "devvm-ekrieg-agent", endpoint = "ssh://devvm-ekrieg-agent" }
  '';
}

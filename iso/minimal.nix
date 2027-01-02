{ lib, modulesPath, ... }:
{
  imports = [ (modulesPath + "/installer/cd-dvd/installation-cd-minimal.nix") ];

  # The upstream installer starts SSH and suggests setting a password.
  services.openssh.enable = false;
  services.getty.helpLine = lib.mkForce ''
    Use the local console. This live system allows passwordless sudo.
    SSH is disabled. Run `nmtui` to set up networking.
  '';
}

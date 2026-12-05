{ ... }: {
  imports = [ ../../../traits/devbox/programs/rex ];

  # Personal Rex server that Rex for Mac reaches over SSH. It needs lingering
  # (`loginctl enable-linger`) to survive logout.
  services.rex.enable = true;

  # programs.rex adds its ssh guard only to a home-manager managed ~/.ssh/config.
  programs.ssh = {
    enable = true;
    enableDefaultConfig = false;
  };
}

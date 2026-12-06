{ config, ... }: {
  imports = [ ../../../traits/devbox/programs/rex ];

  # Personal Rex server that Rex for Mac reaches over SSH. It needs lingering
  # (`loginctl enable-linger`) to survive logout.
  services.rex.enable = true;

  # Rex opens a login shell using the VM account's /bin/bash.
  home.file.".bash_profile".text = ''
    if [[ -r ~/.bash_login ]]; then
      source ~/.bash_login
    elif [[ -r ~/.profile ]]; then
      source ~/.profile
    fi

    if [[ $0 == -bash && $- == *i* && -n ''${REX_BLOCK:-} && ! -v BASH_EXECUTION_STRING ]]; then
      export SHELL="${config.home.sessionVariables.SHELL}"
      exec "$SHELL" -l
    fi
  '';

  # programs.rex adds its ssh guard only to a home-manager managed ~/.ssh/config.
  programs.ssh = {
    enable = true;
    enableDefaultConfig = false;
  };
}

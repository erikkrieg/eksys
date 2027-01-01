{ config, ... }: {
  imports = [
    (import ../../../traits/devbox/programs/rex/server.nix [ "codex" "claude" ])
  ];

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
}

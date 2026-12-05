{ config, pkgs, ... }: with pkgs; {
  imports = [
    ./completions.nix
  ];

  programs.zsh = {
    enable = true;
    # Pin the pre-26.05 default so ~/.zshrc and friends stay in the home directory.
    dotDir = config.home.homeDirectory;
    autosuggestion.enable = true;
    history.size = 50000;
    initContent = lib.mkMerge [
      (
        lib.mkBefore ''
          # Avoid bindkey conflicts with other plugins like fzf. For more info:
          # - https://github.com/jeffreytse/zsh-vi-mode#execute-extra-commands
          # - https://github.com/jeffreytse/zsh-vi-mode#initialization-mode
          ZVM_INIT_MODE=sourcing
          source ${zsh-vi-mode}/share/zsh-vi-mode/zsh-vi-mode.plugin.zsh
          # Provide a simple option for extending the shell outside of source code.
          if [ -d ~/.config/zsh-extra/functions ]; then
            fpath=($fpath ~/.config/zsh-extra/functions)
          fi
        ''
      )
      (
        ''
          # Using zsh-fast-syntax-hightlighing instead of zsh-syntax-highlighting
          # because it works bettwe with zsh-vi-mode plugin.
          # See: https://github.com/erikkrieg/eksys/issues/8
          source ~/.config/zsh/prompt.zsh
          source ${zsh-fast-syntax-highlighting}/share/zsh/plugins/fast-syntax-highlighting/fast-syntax-highlighting.plugin.zsh
          # Provide a simple option for extending the shell outside of source code.
          if [ -f ~/.config/zsh-extra/init.zsh ]; then
            . ~/.config/zsh-extra/init.zsh
          fi
        ''
      )
      (
        # Rex terminals start with the server's rex first on PATH, but Nix
        # shell startup resets or reorders PATH, so put it back in front.
        lib.mkAfter ''
          if [ -n "$REX_BIN_DIR" ]; then
            export PATH="$REX_BIN_DIR:$PATH"
          fi
        ''
      )
    ];

    # Note: not all zsh aliases are defined here. 
    # Some aliases are defined by other user imports from ./programs, 
    # such as git aliases.
    shellAliases = {
      c = "clear";
      l = "ls -la";
    };
  };

  home.file = {
    ".config/zsh" = {
      source = ./config;
      recursive = true;
    };
  };

}

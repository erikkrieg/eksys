{ lib, osConfig, ... }: {
  config = lib.mkIf osConfig.services.xserver.enable {
    programs.alacritty.enable = true;
    home.file.".config/alacritty" = {
      source = ./config;
      recursive = true;
    };
  };
}

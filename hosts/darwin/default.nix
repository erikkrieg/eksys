{ inputs, nixpkgs, unstable, darwin, home-manager, envim, llm-agents, lpu-pkgs, ... }:
let
  darwinFixesOverlay = final: prev: {
    # Fixed following error: 
    # "unable to find dynamic system library 'ncursesw' using strategy 'paths_first'. searched paths: none"
    ncdu = prev.ncdu.overrideAttrs (oldAttrs: {
      nativeBuildInputs = (oldAttrs.nativeBuildInputs or [ ]) ++ [
        final.pkg-config
      ];
    });
    tailscale = (unstable.legacyPackages.${final.stdenv.hostPlatform.system}.tailscale).overrideAttrs (oldAttrs: {
      # These run integration tests that were not reliable.
      doCheck = false;
    });
  };
  mkHost = { system, user, traits, modules ? [ ], gids ? 350 }: (darwin.lib.darwinSystem) {
    inherit system;
    modules = modules ++ [
      inputs.determinate.darwinModules.default
      {
        determinateNix.enable = true;
        determinateNix.customSettings = import ../nix-cache-settings.nix;
      }
      {
        # GID change from 30000 to 350 was made by the Nix project to improve
        # compatibility and avoid conflicts on macOS systems.
        ids.gids.nixbld = gids;
        nixpkgs.overlays = [ darwinFixesOverlay ];
        nixpkgs.config.allowUnfree = true;
      }
      home-manager.darwinModules.home-manager
      {
        home-manager = {
          useGlobalPkgs = true;
          useUserPackages = true;
          extraSpecialArgs = {
            envim = envim.packages.${system}.default;
            llm_agents = llm-agents.packages.${system};
            rex = inputs.rex;
            unstable_pkgs = import unstable {
              inherit system;
              overlays = [ darwinFixesOverlay ];
              config.allowUnfree = true;
            };
          };
          users.${user}.imports = map (trait: ../../traits/${trait}/darwin-user.nix) traits;
        };
        users.users.${user}.home = "/Users/${user}";
      }
    ] ++ [
      {
        # macOS updates reset these files and Determinate's repair hook re-adds
        # its Nix block. nix-darwin aborts on versions missing from its known
        # hashes, and preActivation runs before that check, so move them first.
        system.activationScripts.preActivation.text = ''
          # darwin-rebuild check runs this script too, and must not change /etc.
          if [[ "''${checkActivation:-0}" -ne 1 ]]; then
            for name in bashrc shells zprofile zshenv zshrc; do
              file=/etc/$name
              backup=$file.before-nix-darwin
              if [[ -e $systemConfig/etc/$name && -f $file && ! -L $file ]]; then
                echo "moving $file to $backup, likely replaced by a macOS update" >&2
                if [[ -e $backup ]] && ! cmp -s "$file" "$backup"; then
                  mv "$backup" "$backup.$(date +%Y%m%d%H%M%S)"
                fi
                mv "$file" "$backup"
              fi
            done
          fi
        '';
      }
    ] ++ map (trait: ../../traits/${trait}/darwin-host.nix) traits;
  };
in
{
  eksys = mkHost {
    system = "aarch64-darwin";
    user = "ek";
    traits = [ "devbox" "guibox" "vpn-peer" ];
    modules = [
      (import ./eksys {
        client = builtins.fromJSON (builtins.readFile "${inputs.fleet-client}/client.json");
        # Set false to keep SSH and Rex connections without offloading builds.
        enableBuilder = true;
      })
      {
        environment.systemPackages = [ inputs.myr-apps.packages.aarch64-darwin.myr-todo ];
        # Retain the minimum version checked by the former fleet Mac profile.
        assertions = [{
          assertion = nixpkgs.lib.versionAtLeast llm-agents.packages.aarch64-darwin.codex.version "0.180.0";
          message = "The personal Mac requires Codex 0.180.0 or newer.";
        }];
      }
    ];
  };

  ek_pro = mkHost {
    system = "aarch64-darwin";
    user = "ekrieg";
    traits = [ "devbox" "guibox" ];
    modules = [
      ./ek_pro
      { environment.systemPackages = [ lpu-pkgs.packages.aarch64-darwin.internal ]; }
    ];
  };
}

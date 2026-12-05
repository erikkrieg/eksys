{ nixpkgs, unstable, home-manager, envim, llm-agents, rex, ... }:
let
  mkHost = { system, user, traits, modules ? [ ] }: (home-manager.lib.homeManagerConfiguration) {
    pkgs = import nixpkgs {
      inherit system;
    };
    extraSpecialArgs = {
      envim = envim.packages.${system}.default;
      llm_agents = llm-agents.packages.${system};
      unstable_pkgs = import unstable {
        inherit system;
      };
    };
    modules = modules ++ [
      ({ pkgs, ... }: {
        # These standalone Home Manager hosts use single-user Nix.
        nix.package = pkgs.nix;
        nix.settings = import ../nix-cache-settings.nix;
        # Talk to the distribution's user manager with its own systemctl. The
        # newer Nix one gives up when the manager's private socket refuses
        # connections, and switches then skip starting and reloading services.
        systemd.user.systemctlPath = "/usr/bin/systemctl";
      })
      {
        home = {
          username = user;
          homeDirectory = "/home/${user}";
        };
      }
    ] ++ map (trait: ../../traits/${trait}/linux-user.nix) traits;
  };
  devVm = user: mkHost {
    system = "x86_64-linux";
    inherit user;
    traits = [ "devbox" ];
    modules = [
      rex.homeManagerModules.default
      ./dev_vm
    ];
  };
in
{
  dev_vm = devVm "ekrieg_nvidia_com";
  # The same dev VM setup for VMs that log in with the LDAP account.
  dev_vm_agent = devVm "ekrieg";
}

let
  flake = builtins.getFlake (toString ../.);
  lib = flake.inputs.nixpkgs.lib;
  mac = flake.darwinConfigurations.eksys.config;
  personal = mac.home-manager.users.ek;
  work = flake.darwinConfigurations.ek_pro.config.home-manager.users.ekrieg;
  homelab = [ "chips" "icecream" "june" ];
  icecream = flake.nixosConfigurations.icecream.config;
  builder = lib.findSingle (machine: machine.hostName == "icecream") null null mac.determinateNix.buildMachines;

  checkClient = host:
    let
      endpoint = "ssh://${host}";
      ssh = personal.programs.ssh.settings.${host}.data;
    in
    assert ssh.HostName == host && ssh.User == "ek" && !ssh.ForwardAgent;
    assert lib.hasInfix "Host ${host}\n" personal.home.file.".ssh/config".text;
    assert lib.hasInfix endpoint personal.programs.rex.config;
    assert !(lib.hasInfix endpoint work.programs.rex.config);
    assert !(work.programs.ssh.settings ? ${host});
    true;

  checkServer = host:
    let
      system = flake.nixosConfigurations.${host}.config;
      home = system.home-manager.users.ek;
      rex = home.services.rex;
      packages = map lib.getName home.home.packages;
    in
    assert system.services.openssh.enable && !system.services.openssh.settings.PasswordAuthentication;
    assert system.users.users.ek.linger && rex.enable;
    assert !rex.allowAnonymous && rex.extraListen == [ ] && !rex.tailscale.enable;
    assert home.systemd.user.services.rex.Unit.X-SwitchMethod == "keep-old";
    assert lib.all (pkg: builtins.elem pkg packages) [ "codex" "bubblewrap" ];
    assert lib.hasInfix "codex" home.home.activation.rexAgentSetup.data;
    assert !home.programs.zellij.enable && !(lib.hasInfix "zellij" home.programs.zsh.initContent);
    assert home.programs.alacritty.enable == system.services.xserver.enable;
    true;
in
assert lib.all checkClient homelab;
assert lib.all checkServer (homelab ++ [ "noosh" ]);
assert lib.all (name: flake.homeConfigurations.${name}.config.services.rex.enable) [ "dev_vm" "dev_vm_agent" ];
assert mac.determinateNix.distributedBuilds && mac.determinateNix.customSettings.builders-use-substitutes;
assert builder.protocol == "ssh-ng" && builder.system == icecream.nixpkgs.hostPlatform.system;
assert builder.sshUser == "ek" && builder.sshKey == null && builder.publicHostKey != null;
assert builder.maxJobs == icecream.nix.settings.max-jobs;
assert icecream.nix.settings.min-free > 0 && icecream.nix.settings.min-free < icecream.nix.settings.max-free;
assert icecream.nix.settings.trusted-users == [ "root" ] && icecream.nix.settings.sandbox;
assert !icecream.services.k3s.enable && !icecream.services.openiscsi.enable;
true

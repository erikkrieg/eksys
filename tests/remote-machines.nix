let
  flake = builtins.getFlake (toString ../.);
  lib = flake.inputs.nixpkgs.lib;
  personal = flake.darwinConfigurations.eksys.config.home-manager.users.ek;
  work = flake.darwinConfigurations.ek_pro.config.home-manager.users.ekrieg;
  homelab = [ "chips" "icecream" "june" ];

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
    in
    assert system.services.openssh.enable && !system.services.openssh.settings.PasswordAuthentication;
    assert system.users.users.ek.linger && rex.enable;
    assert !rex.allowAnonymous && rex.extraListen == [ ] && !rex.tailscale.enable;
    assert home.systemd.user.services.rex.Unit.X-SwitchMethod == "keep-old";
    assert lib.all (pkg: builtins.elem pkg (map lib.getName home.home.packages)) [ "codex" "bubblewrap" ];
    assert lib.hasInfix "codex" home.home.activation.rexAgentSetup.data;
    assert !home.programs.zellij.enable && !(lib.hasInfix "zellij" home.programs.zsh.initContent);
    assert home.programs.alacritty.enable == system.services.xserver.enable;
    true;
in
assert lib.all checkClient homelab;
assert lib.all checkServer (homelab ++ [ "noosh" ]);
assert lib.all (name: flake.homeConfigurations.${name}.config.services.rex.enable) [ "dev_vm" "dev_vm_agent" ];
true

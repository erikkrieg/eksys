# Run with nix-instantiate --store dummy:// --eval --strict --json tests/mac.nix
# These tests inspect the module contributions without downloading inputs.
let
  validate = import ../hosts/darwin/eksys/client.nix;
  empty = builtins.fromJSON (builtins.readFile ../client/client.json);
  alpha = {
    alias = "alpha";
    user = "tester";
    rexId = "host:00000000-0000-4000-8000-000000000001";
  };
  beta = {
    alias = "beta-2";
    user = "build_user";
    rexId = "host:abcdef00-0000-4000-8000-000000000002";
    rexApp = true;
  };
  # An invented ed25519 record with bytes 0..31 as its public key.
  keyPrefix = "c3NoLWVkMjU1MTkgQUFBQUMzTnphQzFsWkRJMU5URTVBQUFBSUFBQkFnTUVCUVlIQ0FrS0N3d05EZzhRRVJJVEZCVVdGeGdaR2hzY0hSNGY";
  builder = { alias = beta.alias; publicHostKey = keyPrefix + "K"; };
  fleet = { version = 1; hosts = [ beta alpha ]; inherit builder; };

  lib = {
    inherit (builtins) mapAttrs;
    optional = cond: value: if cond then [ value ] else [];
    optionalAttrs = cond: value: if cond then value else {};
    hm.dag.entryAfter = deps: command: { inherit deps command; };
    removePrefix = prefix: value: builtins.substring (builtins.stringLength prefix) 36 value;
    toUpper = builtins.replaceStrings [ "a" "b" "c" "d" "e" "f" ] [ "A" "B" "C" "D" "E" "F" ];
    getExe = value: value;
    escapeShellArg = value: "===${value}===";
    mkAfter = text: { after = text; };
    mkForce = value: value;
    concatMapAttrsStringSep = sep: f: attrs:
      builtins.concatStringsSep sep (builtins.attrValues (builtins.mapAttrs f attrs));
  };
  render = client: enableBuilder:
    let
      mac = import ../hosts/darwin/eksys { inherit client enableBuilder; } { inherit lib; };
      home = (builtins.head mac.home-manager.users.ek.imports) { inherit lib; pkgs.python3 = "python"; };
    in {
      inherit (mac.determinateNix) distributedBuilds buildMachines;
      inherit (mac.homebrew) casks;
      inherit (home.programs) ssh;
      inherit (home.home) activation;
      shortcut = mac.home-manager.users.ek.programs.zsh.shellAliases.mt;
      resolver = mac.environment.etc."resolver/ts.net".enable;
      includes = home.home.file.".ssh/config".text.after;
      rex = home.programs.rex.config.after;
    };
  plain = render empty true;
  connected = render fleet true;
  local = render fleet false;
  work = import ../hosts/darwin/ek_pro { inherit lib; pkgs = {}; };
  shared = import ../traits/guibox/rex { rex = {}; };
  rejected = value: !(builtins.tryEval (builtins.deepSeq (validate value) true)).success;
  invalidHost = delta: rejected { version = 1; hosts = [ (alpha // delta) ]; builder = null; };
  checks = {
    publicDefault = empty == { version = 1; hosts = []; builder = null; }
      && plain.ssh.settings == {} && plain.rex == ""
      && !plain.distributedBuilds && plain.buildMachines == [] && plain.activation == {};
    personalSettings = plain.shortcut == "myr-todo" && !plain.resolver
      && connected.shortcut == "myr-todo" && !connected.resolver;
    appServers = connected.activation.rexRemoteHosts.deps == [ "setDarwinDefaults" ]
      && builtins.fromJSON (builtins.head (builtins.match ".*===(.*)===.*" connected.activation.rexRemoteHosts.command)) == [{
        id = "ABCDEF00-0000-4000-8000-000000000002";
        name = "beta-2";
        locators = [ "ssh://beta-2" ];
      }];
    settings = connected.ssh.enable && !connected.ssh.enableDefaultConfig
      && connected.ssh.settings == {
        alpha = { HostName = alpha.alias; User = alpha.user; ForwardAgent = false; };
        beta-2 = { HostName = beta.alias; User = beta.user; ForwardAgent = false; };
      };
    localDefaultsLast = (connected.ssh.includes or []) == []
      && connected.includes == "Host *\n  Include config.local\n"
      && plain.includes == connected.includes;
    stableRex = connected.rex == ''
      rex.host{ id = "${alpha.rexId}", label = "alpha", endpoint = "ssh://alpha" }
      rex.host{ id = "${beta.rexId}", label = "beta-2", endpoint = "ssh://beta-2" }
    '';
    workOnly = !(shared.programs.rex ? config)
      && work.home-manager.users.ekrieg.programs.rex.config.after == ''
        rex.host{ label = "devvm-ekrieg", endpoint = "ssh://devvm-ekrieg-codex" }
        rex.host{ label = "devvm-ekrieg-agent", endpoint = "ssh://devvm-ekrieg-agent" }
      '';
    builder = connected.distributedBuilds && connected.buildMachines == [{
      hostName = beta.alias;
      sshUser = beta.user;
      inherit (builder) publicHostKey;
      protocol = "ssh-ng";
      system = "x86_64-linux";
      maxJobs = 2;
      supportedFeatures = [ "big-parallel" ];
    }];
    independentOffload = local == (connected // { distributedBuilds = false; buildMachines = []; })
      && local == render (fleet // { builder = null; }) true && local.casks == plain.casks;
    keyWithoutFinalLF = (validate (fleet // {
      builder = builder // { publicHostKey = keyPrefix + "="; };
    })).builder.publicHostKey == keyPrefix + "=";
    strictSchema = builtins.all rejected [
      [] (fleet // { version = 2; }) (fleet // { version = 1.0; })
      (fleet // { extra = true; }) (removeAttrs fleet [ "builder" ])
      (fleet // { hosts = {}; }) (fleet // { hosts = [ null ]; })
    ];
    unsafeHost = builtins.all invalidHost [
      { alias = "a\nHost *"; } { alias = "-proxy"; } { alias = "a-"; }
      { alias = "a.b"; } { alias = "a\""; } { alias = 1; } { rexApp = "true"; }
      { user = "x y"; } { user = "x\nProxyCommand example"; }
      { rexId = "host:123"; } { rexId = alpha.rexId + "\""; } { extra = "data"; }
    ];
    duplicateAlias = rejected (fleet // { hosts = [ beta (alpha // { alias = beta.alias; }) ]; });
    duplicateId = rejected (fleet // { hosts = [ beta (alpha // { rexId = beta.rexId; }) ]; });
    invalidBuilder = builtins.all (value: rejected (fleet // { builder = value; })) [
      false {} (builder // { user = "unrelated"; }) (builder // { alias = "missing"; })
      (builder // { publicHostKey = "invalid"; }) (builder // { publicHostKey = keyPrefix + "\n"; })
    ];
  };
  failed = builtins.filter (name: !checks.${name}) (builtins.attrNames checks);
in
if failed == [] then checks else throw "Failed Mac client checks: ${builtins.concatStringsSep ", " failed}"

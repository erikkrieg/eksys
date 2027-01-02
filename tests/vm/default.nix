# Keep this test independent of private flake inputs.
{
  recoveryFailures ? false,
  touchID ? false,
}:
assert !(recoveryFailures && touchID);
let
  lock = builtins.fromJSON (builtins.readFile ../../flake.lock);
  pin = lock.nodes.${lock.nodes.root.inputs.nixpkgs}.locked;
  nixpkgs = builtins.fetchTarball {
    url = "https://github.com/${pin.owner}/${pin.repo}/archive/${pin.rev}.tar.gz";
    sha256 = pin.narHash;
  };
  pkgs = import nixpkgs { system = "x86_64-linux"; };
  worker = ../../scripts/fleet_trial.py;
  cases =
    if touchID then
      ./touch.py
    else if recoveryFailures then
      ./recovery.py
    else
      ./deploy.py;
  helper = pkgs.runCommand "trial-helper" { } ''
    mkdir "$out"
    cp ${../../scripts/fleet.py} "$out/fleet.py"
    cp ${../../scripts/fleet_plan.py} "$out/fleet_plan.py"
    cp ${worker} "$out/fleet_trial.py"
    cp ${./attend.py} "$out/attend.py"
    ${pkgs.lib.optionalString touchID ''cp ${./submit.py} "$out/submit.py"''}
  '';
in
pkgs.testers.runNixOSTest {
  name =
    if touchID then
      "eksys-deploy-touch"
    else if recoveryFailures then
      "eksys-deploy-guards"
    else
      "eksys-deploy";
  requiredFeatures.kvm = false;
  nodes.server =
    {
      config,
      lib,
      pkgs,
      ...
    }:
    {
      virtualisation = {
        cores = 2;
        memorySize = 2048;
        writableStore = true;
        vlans = [ ];
        qemu.networkingOptions = lib.mkForce [ "-nic none" ];
      };
      # This VM boots its kernel directly on an unpartitioned disk. Override
      # qemu-vm's priority 10 device to write the real GRUB menu without
      # attempting to embed BIOS boot code into the guest root filesystem.
      boot.loader.grub.device = lib.mkOverride 5 "nodev";
      # This fault deliberately leaves a terminal review receipt. Keep it in
      # a separate guest so a normal rehearsal can still end in a commit.
      boot.loader.grub.extraInstallCommands = lib.mkIf (recoveryFailures && !config.isSpecialisation) ''
        if test -e /run/fail-restore; then
          echo failed > /run/restore-triggered
          exit 1
        fi
      '';
      networking.useDHCP = false;
      networking.dhcpcd.enable = false;
      services.openssh = {
        enable = true;
        hostKeys = [
          {
            path = "/etc/ssh/ssh_host_ed25519_key";
            type = "ed25519";
          }
        ];
        settings = {
          PasswordAuthentication = false;
          PermitRootLogin = "no";
        };
      };
      users.users.operator = {
        isNormalUser = true;
        extraGroups = [ "wheel" ];
        linger = true;
      };
      security.sudo.wheelNeedsPassword = touchID;
      # Keep sudo's terminal separate from the signed packet on stdin.
      security.sudo.extraConfig = lib.mkIf touchID "Defaults use_pty";
      environment.etc."trial-helper".source = helper;
      system.activationScripts.countTests.text = ''
        echo "$systemConfig" >> /run/live-activations
      '';
      # A synthetic tailnet listener. As with Tailscale SSH, restarting the
      # service cuts the established connection even when sshd stays up.
      systemd.services.tailscaled = {
        wantedBy = [ "multi-user.target" ];
        after = [ "sshd.service" ];
        stopIfChanged = false;
        environment.GENERATION = "A";
        serviceConfig = {
          ExecStart = "${pkgs.socat}/bin/socat TCP4-LISTEN:2222,bind=127.0.0.1,reuseaddr,fork TCP4:127.0.0.1:22";
          KillMode = "control-group";
        };
      };
      # For a signed deployment, A predates pairing. Both B and C include
      # the real verifier, so the B -> C handoff must go through its socket.
      specialisation = lib.genAttrs ([ "candidate" ] ++ lib.optional touchID "update") (name: {
        configuration = {
          imports = lib.optional touchID (import ../../scripts/fleet_authorize.nix { owner = "operator"; });
          security.sudo.wheelNeedsPassword = lib.mkForce true;
          systemd.services.tailscaled.environment.GENERATION = lib.mkForce (
            if name == "candidate" then "B" else "C"
          );
          # Fail after the running link or boot profile has already changed.
          systemd.services.fault = {
            wantedBy = [ "multi-user.target" ];
            serviceConfig = {
              Type = "oneshot";
              RemainAfterExit = true;
            };
            script = ''
              if test -e /run/fail-activation; then
                readlink -f /run/current-system > /run/failed-active
                exit 1
              fi
            '';
          };
          boot.loader.grub.extraInstallCommands = ''
            if test -e /run/fail-boot; then
              ${pkgs.coreutils}/bin/readlink -f /nix/var/nix/profiles/system > /run/failed-boot
              exit 1
            fi
          '';
          systemd.services.eksys-fleet-key = {
            wantedBy = [ "multi-user.target" ];
            serviceConfig = {
              Type = "oneshot";
              RemainAfterExit = true;
              StateDirectory = "eksys-fleet-key";
              StateDirectoryMode = "0700";
              RuntimeDirectory = "eksys-fleet-key";
              RuntimeDirectoryMode = "0755";
            };
            # A disposable key remains in the guest across trial rollbacks.
            path = [ pkgs.openssh ];
            script = ''
              umask 077
              key="$STATE_DIRECTORY/id_ed25519"
              if [ ! -e "$key" ]; then
                ssh-keygen -q -t ed25519 -f "$key" -N "" -C ""
              fi
              ssh-keygen -y -f "$key" | cut -d ' ' -f1-2 > "$RUNTIME_DIRECTORY/id_ed25519.pub"
              chmod 0644 "$RUNTIME_DIRECTORY/id_ed25519.pub"
            '';
          };
          systemd.sockets.eksys-fleet-fetch = {
            wantedBy = [ "sockets.target" ];
            socketConfig.ListenStream = "/run/eksys-fleet-fetch.sock";
          };
          systemd.services.eksys-fleet-fetch.serviceConfig.ExecStart = "${pkgs.coreutils}/bin/true";
          environment.systemPackages = [
            pkgs.python3
            (pkgs.writeShellScriptBin "fleet-health" ''
              if test -e /run/hold-health; then
                echo ready > /run/health-started
                exec ${pkgs.coreutils}/bin/sleep 60
              fi
              if test -e /run/fail-health; then
                echo failed > /run/health-failed
                exit 1
              fi
              if test -e /run/retry-health; then
                ${pkgs.coreutils}/bin/mv /run/retry-health /run/health-retried
                exit 1
              fi
            '')
            (pkgs.writeScriptBin "operator-pty" ''
              #!${pkgs.python3.withPackages (ps: [ ps.pexpect ])}/bin/python3
              import sys
              from pathlib import Path

              import pexpect

              child = pexpect.spawn(sys.argv[1], sys.argv[2:], encoding="utf-8", timeout=${
                if touchID then "180" else "60"
              })
              child.expect(r"(?i)password[^\n]*:")
              child.sendline(Path("/run/operator-password").read_text().strip())
              child.expect(pexpect.EOF)
              print(child.before)
              child.close()
              sys.exit(child.exitstatus if child.exitstatus is not None else 1)
            '')
          ]
          ++ lib.optional touchID pkgs.openssl;
        };
      });
    };
  # Compute the approval independently of the guest's copy and Nix daemon.
  testScript =
    builtins.replaceStrings [ "@approved-worker@" ] [ (builtins.hashFile "sha256" worker) ]
      (builtins.readFile ./fixture.py + "\n\n" + builtins.readFile cases);
}

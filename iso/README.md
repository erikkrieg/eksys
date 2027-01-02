# NixOS installation media

Standalone x86-64 Linux images for use with a physical or KVM console.
Both use the upstream NixOS minimal installer and the [ISO flake's own
lock](flake.lock).

| Image | Use it for | Module |
| --- | --- | --- |
| `minimal` | Installing NixOS from the console | [minimal.nix](minimal.nix) |
| `trouble` | Disk rescue, filesystem checks and hardware diagnostics with tools such as TestDisk, ddrescue and lshw | [trouble.nix](trouble.nix) |

**Console access is privileged.** The live session automatically logs in
as `nixos` with passwordless sudo. SSH is disabled and neither image
authorizes personal SSH keys. Keep the console and USB media under your
control. For a remote installation, prepare console access before booting.

## Build an image

Run one of these commands from the repository root with an x86-64 Linux
builder available.

```sh
nix build ./iso#nixosConfigurations.minimal.config.system.build.isoImage
nix build ./iso#nixosConfigurations.trouble.config.system.build.isoImage
```

1. Check the filename under `result/iso/` for the selected edition.
2. Verify the target USB drive by model, serial number and capacity before writing the image. Writing overwrites that drive.
3. Boot the USB and open the console. Use `nmtui` if the network needs configuration.

## Check before installing

| In the live session | Expected |
| --- | --- |
| `id -un` | `nixos` |
| `systemctl is-active sshd` | No active SSH server |
| `lsblk -o NAME,SIZE,MODEL,SERIAL,MOUNTPOINTS` | You can distinguish the installer from the destination disk |

See [NixOS provisioning](../hosts/nixos/README.md) for the optional disk
layout and pre-installation checklist.

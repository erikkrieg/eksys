# NixOS provisioning

The public checkout provides [console installation media](../../iso/README.md)
and an optional [Disko layout](disks.nix). Machine definitions, disk IDs
and login keys belong in the target's configuration.

## Choose a starting point

**`just deploy NAME` starts after NixOS is installed.** The current
[installer](../../iso/README.md) uses the console. Automated installation
from a provisioning USB remains a proposal.

![New PCs need a console installation from USB. After NixOS boots, verify Tailscale SSH and sudo before enrolling. Existing NixOS hosts skip the installation steps.](../../docs/diagrams/nixos-provisioning.svg)

Join the installed host to the tailnet under supervision. Verify Tailscale
SSH for the Mac's operator login, password sudo and a bootable recovery
generation. Then [deploy from the Mac](../../README.md#provision-or-update-a-server).

| Task | Use |
| --- | --- |
| Inspect a machine or install locally | The `minimal` ISO |
| Recover a filesystem or inspect hardware | The `trouble` ISO |
| Prepare a new single-disk UEFI machine | A reviewed host configuration with Disko and an explicit disk |
| Update an existing system | Its selected host configuration. Skip partitioning. |

## Review the optional layout

[disks.nix](disks.nix) is a module factory. It requires one explicit device
under `/dev/`. It cannot verify that you selected the right physical disk.

| Allocation | Purpose |
| --- | --- |
| 512M | FAT boot partition mounted at `/boot` |
| 40G | ext4 root filesystem |
| 32G | Swap with a fresh random encryption key, unsuitable for hibernation |
| 40G | ext4 `/nix` with `noatime` |
| Remaining space | ext4 `/home` |

Inspect the layout from the repository root with a fictitious device.
This command evaluates Nix data without opening a disk.

```sh
nix-instantiate --eval --strict --json --expr '
  (import ./hosts/nixos/disks.nix {
    disks = [ "/dev/disk/by-id/example-only" ];
  }).disko.devices'
```

## Before any disk changes

- [ ] Verify backups and a working physical or KVM console.
- [ ] In the live session, compare `lsblk -o NAME,SIZE,MODEL,SERIAL,MOUNTPOINTS` with `/dev/disk/by-id/`. Identify the installer USB separately.
- [ ] Review partition sizes, UEFI support and existing volumes named `pool`. Applying the layout can erase the selected disk.
- [ ] Check compatibility with your pinned Disko module. The example uses Disko's legacy `table` format.
- [ ] Supply the machine's own boot settings, hardware configuration and administrator access before installing.

[Installation media](../../iso/README.md) · [Repository overview](../../README.md)

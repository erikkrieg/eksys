{ pkgs, ... }:
{
  imports = [ ./minimal.nix ];
  isoImage.edition = "trouble";

  environment.systemPackages = with pkgs; [
    # Basic utilities
    git
    curl
    wget

    # Disk utilities
    gparted
    parted
    ntfs3g

    # System recovery tools
    testdisk
    ddrescue

    # Networking tools
    inetutils
    nettools

    # Hardware inspection
    pciutils
    usbutils
    lshw

    # Text editors
    neovim

    # File system tools
    dosfstools
    e2fsprogs
  ];

  boot.supportedFilesystems = [ "btrfs" "vfat" "f2fs" "xfs" "ntfs" "cifs" ];
}

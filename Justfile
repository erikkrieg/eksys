alias b := rebuild
alias bt := rebuild-target

set positional-arguments

# List available commands.
list:
  @just -l

# Set up the interactive GitHub login on a workstation.
auth-git:
  @if test -f /etc/NIXOS; then echo "Keep personal GitHub credentials off the fleet. Use fleet-key on your Mac." >&2; exit 1; fi
  gh auth login -p ssh -w

# Provision or update a NixOS server from the Mac, or update it locally once enrolled
deploy HOST REV="main":
  @bash ./scripts/nix.sh deploy "$1" "$2"

# Stage a reviewed first revision on a server from the Mac, without activating it
fleet-seed HOST REV:
  @bash ./scripts/nix.sh fleet-seed "$1" "$2"

# Inspect, register or revoke a read-only server deploy key from the admin Mac
fleet-key ACTION HOST FINGERPRINT="":
  @bash ./scripts/nix.sh fleet-key "$1" "$2" "$3"

# Check out the remote's default branch (the current release) and pull it
fetch:
  git fetch origin
  git remote set-head origin --auto
  git checkout "$(git symbolic-ref --short refs/remotes/origin/HEAD | sed 's|^origin/||')"
  git pull

# Rebuild system, using the remembered target or the matching hostname
rebuild:
  bash ./scripts/nix.sh rebuild

# Evaluate a target without building, switching or remembering it
check TARGET REV="":
  @bash ./scripts/nix.sh check "$1" "$2"

# Rebuild and remember a target. Fleet targets accept a commit as the second argument.
rebuild-target TARGET REV="":
  @bash ./scripts/nix.sh rebuild "$1" "$2"

# Update one public input and rebuild, or refresh the selected private fleet revision
update INPUT REV="":
  @bash ./scripts/nix.sh update "$1" "$2"

# Update nvim and rebuild once
update-nvim:
  just update envim

# Update Homebrew and upgrade its apps; rebuilds only install and remove them
[macos]
upgrade-apps:
  brew update
  brew upgrade

# Test target selection, client rendering, updates and activation with stand-ins
test:
  @bash ./scripts/nix.sh test

# Write ISO to USB device. Example: just flash results/iso/nixos... /dev/sdc
flash ISO DEVICE:
  sudo dd if={{ISO}} of={{DEVICE}} bs=4M status=progress conv=fsync

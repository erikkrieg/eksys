alias b := rebuild
alias bt := rebuild-target

set positional-arguments

# List available commands.
list:
  @just -l

# Create GitHub SSH keys using web login flow.
auth-git:
  gh auth login -p ssh -w

# Check out the remote's default branch (the current release) and pull it
fetch:
  git fetch origin
  git remote set-head origin --auto
  git checkout "$(git symbolic-ref --short refs/remotes/origin/HEAD | sed 's|^origin/||')"
  git pull

# Rebuild system, using the remembered target or the matching hostname
rebuild:
  bash ./scripts/nix.sh rebuild

# Rebuild system with specific target name
rebuild-target TARGET:
  bash ./scripts/nix.sh rebuild "$1"

# Preview one homelab host, or pass boot or switch to deploy.
remote HOST ACTION='dry-activate':
  bash ./scripts/nix.sh remote "$1" "$2"

# Update one input, commit the lockfile, then rebuild
update INPUT: && rebuild
  bash ./scripts/nix.sh flake update "$1" --commit-lock-file

# Update nvim and rebuild once
update-nvim:
  just update envim

# Update Homebrew and upgrade its apps; rebuilds only install and remove them
[macos]
upgrade-apps:
  brew update
  brew upgrade

# Test target selection and update/rebuild behavior, needs python3
test:
  python3 -B -m unittest discover -s tests -p 'test_workflow.py' -v

# Evaluate remote machine profiles without connecting to any hosts.
check-remotes:
  nix eval --no-write-lock-file --file tests/remote-machines.nix

# Verify that the Mac daemon schedules and returns a fresh Linux build.
[macos]
check-builder:
  @out="$(nix build --no-write-lock-file --no-link --print-out-paths --max-jobs 0 --file tests/linux-builder.nix)" && cat "$out"

# Write ISO to USB device. Example: just flash results/iso/nixos... /dev/sdc
flash ISO DEVICE:
  sudo dd if={{ISO}} of={{DEVICE}} bs=4M status=progress conv=fsync

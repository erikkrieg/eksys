#!/usr/bin/env bash
# Take only the exact system produced by the user build across the sudo boundary.
set -eo pipefail
unset NIX_CONFIG GH_TOKEN GITHUB_TOKEN
system=$2
[[ $system =~ ^/nix/store/[a-z0-9]{32}-[a-zA-Z0-9.+_=-]+$ ]] ||
  { echo "Expected a single Nix store output." >&2; exit 1; }
activation_failed() {
  echo "Activation failed. The saved selection is unchanged. Check the active generation before retrying, as the system profile may have changed." >&2
  exit 1
}
case "$1" in
  darwin)
    # Bootstrap works even before darwin-rebuild is installed.
    sudo -H bash -c '
      export NIX_REMOTE=daemon PATH=/nix/var/nix/profiles/default/bin:$PATH
      nix-env -p /nix/var/nix/profiles/system --set "$1" &&
        exec "$1/sw/bin/darwin-rebuild" activate
    ' _ "$system" || activation_failed
    ;;
  nixos)
    echo "Deploy NixOS from the Mac with 'just deploy HOST' to verify access before saving." >&2
    exit 1
    ;;
  *) exit 1 ;;
esac

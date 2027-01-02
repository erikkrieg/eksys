#!/usr/bin/env bash

# Shared by Just and bootstrap, not an installed command.
set +x
set -eo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."

nix_flags=(--extra-experimental-features "nix-command flakes")

raise_fds() {
  # NixOS/nix#15205: tarball-cache packfiles can exhaust macOS's soft limit.
  local soft
  soft=$(ulimit -Sn)
  if [ "$soft" = unlimited ] || [ "$soft" -ge 65536 ] 2>/dev/null; then
    return
  fi
  ulimit -Sn 65536 2>/dev/null || ulimit -Sn "$(ulimit -Hn)" 2>/dev/null || true
}

configure_auth() {
  local line entry token
  local entries=()
  # Personal GitHub authentication is a workstation feature. Even a
  # direct invocation of this wrapper on a server must skip the gh probe.
  if test -f /etc/NIXOS; then return 0; fi
  # Prefer an explicit GitHub token, and preserve all other Nix settings.
  while IFS= read -r line; do
    if [[ "$line" =~ ^[[:space:]]*(extra-)?access-tokens[[:space:]]*= ]]; then
      line=${line#*=}
      read -r -a entries <<< "${line%%#*}"
      for entry in "${entries[@]}"; do
        case "$entry" in github.com=*) return ;; esac
      done
    fi
  done <<< "${NIX_CONFIG:-}"
  if token=$(gh auth token --hostname github.com 2>/dev/null) && [ -n "$token" ]; then
    [[ "$token" != *[[:space:]]* ]] || return 1
    export NIX_CONFIG="${NIX_CONFIG:+${NIX_CONFIG}
}extra-access-tokens = github.com=$token"
  fi
}

platform_namespace() {
  if [ "$(uname -s)" = Darwin ]; then
    echo darwinConfigurations
  elif test -f /etc/NIXOS; then
    echo nixosConfigurations
  else
    echo homeConfigurations
  fi
}

target_file="${XDG_STATE_HOME:-$HOME/.local/state}/eksys/target"

fail() {
  echo "$*" >&2
  exit 1
}

configured_targets() {
  nix "${nix_flags[@]}" eval --no-update-lock-file --raw ".#$1" \
    --apply 'configs: builtins.concatStringsSep "\n" (builtins.attrNames configs)'
}

# Resolve private selections before evaluating the public flake. Never let
# a missing or invalid saved target silently select a different machine.
select_target() {
  local saved host targets
  if [ -e "$target_file" ] || [ -L "$target_file" ]; then
    if [ -L "$target_file" ] || [ ! -f "$target_file" ] ||
        ! read -r saved < "$target_file" || [ -z "$saved" ]; then
      fail "Invalid saved target at $target_file. Select a target with 'just bt TARGET'."
    fi
    echo "Selected target $saved, remembered in $target_file" >&2
    case "$saved" in
      fleet/*|public/*) echo "$saved"; return ;;
    esac
    if [ "$1" != nixosConfigurations ]; then
      targets=$(configured_targets "$1")
      if ! printf '%s\n' "$targets" | grep -qxF -- "$saved"; then
        fail "Saved target $saved no longer exists. Select a target with 'just bt TARGET'."
      fi
    fi
    printf '%s\n' "$saved"
    return
  fi
  host=$(hostname -s)
  if [ "$1" = nixosConfigurations ]; then
    fail "No fleet target selected. Enroll fleet/$host with 'just deploy $host' on the Mac."
  fi
  targets=$(configured_targets "$1")
  if printf '%s\n' "$targets" | grep -qxF -- "$host"; then
    echo "Selected target $host, matching this hostname" >&2
    printf '%s\n' "$host"
    return
  fi
  fail "No $1 entry matches $host. Run 'just bt TARGET' to choose a target."
}

remember_target() (
  umask 077
  mkdir -p -- "${target_file%/*}"
  local temp
  temp=$(mktemp "$target_file.XXXXXXXX")
  printf '%s\n' "$1" > "$temp"
  mv -f -- "$temp" "$target_file"
)

# A stock machine may have Nix and no Python on PATH. Use only the public
# locked interpreter to bootstrap the fleet helper, even on a private host.
with_python() {
  local rev
  if command -v python3 >/dev/null 2>&1; then
    python3 -B "$@"
  else
    rev=$(nix "${nix_flags[@]}" eval --store dummy:// --impure --raw --expr '
      let lock = builtins.fromJSON (builtins.readFile ./flake.lock);
          inputs = (builtins.getAttr lock.root lock.nodes).inputs;
      in (builtins.getAttr inputs.nixpkgs lock.nodes).locked.rev')
    [[ $rev =~ ^[0-9a-f]{40}$ ]] || fail "No pinned public Python interpreter."
    nix "${nix_flags[@]}" shell "github:nixos/nixpkgs/$rev#python3" -c python3 -B "$@"
  fi
}

run_target() {
  local action=$1 explicit=${2:-} revision=${3:-} namespace target name system attr
  namespace=$(platform_namespace)
  target=$explicit
  if [ -z "$target" ]; then
    target=$(select_target "$namespace")
  fi
  if [ "$action" = update ] && [[ "$target" != fleet/* ]]; then
    fail "A fleet update requires a selected fleet target."
  fi
  if [ "$namespace" = darwinConfigurations ] && [ "$action" != check ]; then
    case "$target" in
      public/eksys|fleet/eksys) [ "$(id -un)" = ek ] || fail "Use the personal Mac login for $target." ;;
      ek_pro) [ "$(id -un)" = ekrieg ] || fail "Use the work Mac login for $target." ;;
    esac
  fi
  if [[ "$target" = fleet/* ]]; then
    # The helper fetches only on enrollment or explicit refresh. Do not
    # configure authentication for the public work inputs in this branch.
    if [ "$action" = rebuild ] && [ -n "$explicit" ]; then action=select; fi
    with_python -I scripts/fleet.py "$action" "$target" "$revision"
    return
  fi
  [ -z "$revision" ] || fail "Only fleet targets take a revision."
  name=$target
  if [ "$name" = public/eksys ]; then
    name=eksys
  elif [ "$name" = eksys ] && [ "$action" != check ]; then
    fail "To keep fleet connections, run 'just check fleet/eksys main' and select the printed revision. To omit them, run 'just bt public/eksys'."
  fi
  [[ "$name" =~ ^[a-zA-Z0-9_][a-zA-Z0-9_-]*$ ]] || fail "Invalid target $target."
  if [ "$action" = check ]; then
    case "$name" in
      dev_vm|dev_vm_agent) attr=homeConfigurations.$name.activationPackage ;;
      *) attr=darwinConfigurations.$name.system ;;
    esac
    if [ "$name" = ek_pro ]; then configure_auth; fi
    nix "${nix_flags[@]}" eval --no-update-lock-file --raw ".#$attr.drvPath"
    echo
    return
  fi

  case "$namespace" in
    nixosConfigurations) fail "NixOS hosts have moved. Check 'just check fleet/$name' before selecting a fleet target." ;;
    homeConfigurations)
      [[ "$target" != public/* ]] || fail "The public Mac requires macOS."
      nix "${nix_flags[@]}" run --no-update-lock-file .#home-manager -- \
        switch --flake ".#$name" --no-update-lock-file "${nix_flags[@]}"
      ;;
    darwinConfigurations)
      if [ "$name" = ek_pro ]; then configure_auth; fi
      system=$(nix "${nix_flags[@]}" build --no-update-lock-file --no-link --print-out-paths \
        ".#darwinConfigurations.$name.system")
      bash ./scripts/activate.sh darwin "$system"
      ;;
  esac
  if [ -n "$explicit" ]; then remember_target "$target"; fi
}

# Sourcing this file loads helpers without running a workflow.
[ "${BASH_SOURCE[0]}" = "$0" ] || return 0

raise_fds
case "${1:-}" in
  deploy|deploy-remote)
    with_python -I scripts/fleet_deploy.py "$@"
    ;;
  fleet-key)
    [ "$(uname -s)" = Darwin ] || fail "Run fleet-key on the admin Mac."
    with_python -I scripts/fleet_keys.py "$2" "$3" ${4:+"$4"}
    ;;
  fleet-seed)
    [ "$(uname -s)" = Darwin ] || fail "Run fleet-seed on the admin Mac."
    with_python -I scripts/fleet_seed.py send "$2" "$3"
    ;;
  receive-seed)
    with_python -I scripts/fleet_seed.py receive
    ;;
  rebuild|check)
    run_target "$@"
    ;;
  update)
    if [ "$2" = fleet ]; then
      run_target update "" "${3:-}"
    else
      [ -z "${3:-}" ] || fail "Only fleet updates take a revision."
      [ "$(platform_namespace)" != nixosConfigurations ] ||
        fail "Update server dependencies in the fleet repository, then run 'just update fleet REV'."
      [ "$2" != fleet-client ] || fail "Use 'just update fleet' for fleet data."
      configure_auth
      nix "${nix_flags[@]}" flake update "$2" --commit-lock-file
      run_target rebuild
    fi
    ;;
  test)
    nix-instantiate --store dummy:// --eval --strict --json tests/mac.nix
    echo
    with_python -m unittest discover -s tests -p 'test_*.py' -v
    ;;
  *)
    configure_auth
    nix "${nix_flags[@]}" "$@"
    ;;
esac

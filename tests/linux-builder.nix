let
  flake = builtins.getFlake (toString ../.);
  pkgs = flake.inputs.nixpkgs.legacyPackages.x86_64-linux;
in builtins.derivation {
  # A previously cached result would pass even if the builder were offline.
  name = "eksys-linux-builder-${toString builtins.currentTime}";
  system = "x86_64-linux";
  allowSubstitutes = false;
  builder = "${pkgs.bash}/bin/bash";
  args = [ "-euc" ''
    [[ $HOSTTYPE == x86_64 && $OSTYPE == linux* ]]
    printf 'Built on %s-%s with NIX_BUILD_CORES=%s\n' "$HOSTTYPE" "$OSTYPE" "$NIX_BUILD_CORES" > "$out"
  '' ];
}

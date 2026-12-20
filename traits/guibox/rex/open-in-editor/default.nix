# Makes $EDITOR in a Rex tab the Mac's default app for text files, so a file
# that is Cmd+clicked in Rex, or double-clicked in Finder, opens there and not
# in TextEdit. Rex has no setting for this: it gives a clicked file to macOS,
# which opens the default app for the file's type.
{ lib, pkgs, osConfig, ... }:
let
  appName = "Open in Editor";
  bundleId = "org.eksys.open-in-editor";
  rex = "${osConfig.homebrew.prefix}/bin/rex";

  # rex run starts the command with the login shell's environment, which is
  # where home-manager sets EDITOR and puts envim's nvim on the PATH.
  openFiles = pkgs.writeShellScript "open-files" ''
    set -e
    rex=${lib.escapeShellArg rex}
    jq=${lib.getExe pkgs.jq}
    for file in "$@"; do
      created=$("$rex" run --json --cwd "$(dirname "$file")" -- \
        sh -c 'exec ''${EDITOR:-nvim} "$1"' sh "$file")
    done
    /usr/bin/open -b com.superlogical.rex

    # Server focus alone can leave Rex.app displaying the previous tab.
    # Only select the last file, and never guess between attached Macs.
    block=$("$jq" -r '.block_ids[0]' <<< "$created")
    window=$("$jq" -r '.window_id' <<< "$created")
    if session=$("$rex" session inspect "$block" --json); then
      client=$("$jq" -r '
        [.clients[] | select(.info.kind == "app" and .info.platform == "macos") | .client_id]
        | if length == 1 then .[0] else empty end' <<< "$session")
      if [[ -n "$client" ]]; then
        id=$("$jq" -r '.session_id' <<< "$session")
        # Remote Control is optional. The editor is already running.
        "$rex" -C "$client" do session.select session_id="$id" window_id="$window" || true
      fi
    fi
  '';

  infoPlist = pkgs.writeText "Info.plist" (lib.generators.toPlist { escape = true; } {
    CFBundleName = appName;
    CFBundleDisplayName = appName;
    CFBundleIdentifier = bundleId;
    CFBundleExecutable = "open-in-editor";
    CFBundlePackageType = "APPL";
    CFBundleVersion = "2";
    CFBundleShortVersionString = "2";
    # No Dock icon or menu bar: the app only passes files on and quits.
    LSUIElement = true;
    CFBundleDocumentTypes = [{
      CFBundleTypeName = "Text";
      CFBundleTypeRole = "Editor";
      LSHandlerRank = "Alternate";
      LSItemContentTypes = [ "public.text" "public.data" ];
    }];
    UTImportedTypeDeclarations = [{
      UTTypeIdentifier = textType;
      UTTypeDescription = "Text file";
      UTTypeConformsTo = [ "public.plain-text" ];
      UTTypeTagSpecification."public.filename-extension" = unknownExtensions;
    }];
  });

  app = pkgs.stdenv.mkDerivation {
    name = "open-in-editor";
    src = ./main.m;
    dontUnpack = true;
    buildPhase = ''
      $CC -fobjc-arc -framework Cocoa -o open-in-editor $src
    '';
    installPhase = ''
      contents="$out/Applications/${appName}.app/Contents"
      mkdir -p "$contents/MacOS" "$contents/Resources"
      cp open-in-editor "$contents/MacOS/"
      cp ${openFiles} "$contents/Resources/open-files"
      cp ${infoPlist} "$contents/Info.plist"
    '';
    postFixup = ''
      ${lib.getExe pkgs.rcodesign} sign "$out/Applications/${appName}.app"
    '';
  };

  # A default set for one type doesn't cover the types that conform to it, so
  # each is named.
  contentTypes = [
    "public.text"
    "public.plain-text"
    "public.utf8-plain-text"
    "public.source-code"
    "public.script"
    "public.shell-script"
    "public.python-script"
    "public.ruby-script"
    "public.c-source"
    "public.c-header"
    "public.make-source"
    "public.json"
    "public.xml"
    "public.yaml"
    "public.css"
    "com.netscape.javascript-source"
    "com.apple.property-list"
    "com.apple.log"
    "net.daringfireball.markdown"
  ];

  # Extensions macOS has a type for, which is the type the default is set on.
  knownExtensions = [ "bash" "diff" "patch" "ts" "yml" "zsh" ];

  # Extensions macOS has no type for. A default can't be set on those, so the
  # app declares one type that covers them all.
  textType = "${bundleId}.text";
  unknownExtensions = [
    "cfg" "conf" "env" "fish" "go" "hcl" "ini" "jsonc" "jsx" "lock" "lua"
    "myr" "nix" "proto" "rs" "sql" "tf" "toml" "tsx" "vim"
  ];

  lsregister = "/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister";
in {
  home.packages = [ app ];

  # macOS has to know the app before it can be a default, and each rebuild
  # that changes the app moves it to a new store path.
  home.activation.openInEditorDefaults = lib.hm.dag.entryAfter [ "linkGeneration" ] ''
    run ${lsregister} -f ${lib.escapeShellArg "${app}/Applications/${appName}.app"}
    for type in ${lib.escapeShellArgs (contentTypes ++ [ textType ] ++ knownExtensions)}; do
      run ${lib.getExe pkgs.duti} -s ${bundleId} "$type" all \
        || warnEcho "Could not make ${appName} the default app for $type"
    done

    # A file with no extension, such as a Justfile or .gitignore, is
    # public.data. macOS refuses to set a default app for that type, but it
    # follows one that is written to its preferences, once lsd restarts and
    # reads them. Types with an app of their own, such as images, keep it.
    if [[ "$(${lib.getExe pkgs.duti} -d public.data 2> /dev/null)" != ${bundleId} ]]; then
      run /usr/bin/defaults write com.apple.LaunchServices/com.apple.launchservices.secure \
        LSHandlers -array-add '{LSHandlerContentType="public.data";LSHandlerRoleAll="${bundleId}";}'
      run /usr/bin/killall lsd || true
    fi
  '';
}

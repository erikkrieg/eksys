# Rex on Macs, via home-manager: the app's settings, the hosts it connects to,
# and the app that opens clicked files in $EDITOR.
{ lib, rex, ... }: {
  imports = [
    rex.homeManagerModules.default
    ../../devbox/programs/rex
    ./open-in-editor
  ];

  # The rex-app cask installs the rex command and runs the server.
  programs.rex.package = null;

  # Only Macs declare these hosts, because the endpoints are this Mac's SSH
  # aliases. The plain devvm-ekrieg alias runs zellij as its RemoteCommand,
  # which Rex can't connect through, so it goes through the -codex alias.
  programs.rex.config = lib.mkAfter ''
    rex.host{ label = "devvm-ekrieg", endpoint = "ssh://devvm-ekrieg-codex" }
    rex.host{ label = "devvm-ekrieg-agent", endpoint = "ssh://devvm-ekrieg-agent" }
  '';

  # Rex for Mac keeps its settings in user defaults, which init.lua can't set.
  # These are the undocumented keys and values the app writes from its Settings
  # pages, so a Rex update may rename them. A rebuild resets any of them that
  # were changed in the app since.
  targets.darwin.defaults."com.superlogical.rex" = {
    # Header visibility takes always, onHover or never, and density takes
    # comfortable or compact.
    "Workspace.paneHeaderVisibility" = "never";
    "Workspace.showsPaneHeaders" = false;
    "Workspace.paneDensity" = "compact";

    "Workspace.interfaceStyle" = "useTheme";
    "Workspace.darkThemeID" = "heliotrope-haze";
    "Workspace.lightThemeID" = "merino-light";
    "Workspace.tabStyle" = "vertical";
    "Workspace.tabBarEdge" = "top";
    "Workspace.sidebarPosition" = "left";
    "Workspace.tabIconTintMode" = "off";

    "Workspace.terminalFontPointSize" = 16.0;
    "Workspace.terminalCursorStyle" = "block";
    "Workspace.cursorShadersEnabled" = true;
    "Workspace.cursorShader" = "warp";

    "rex.agents.names-sessions" = false;
    # Install updates without asking. The bundle only turns on update checks.
    SUAutomaticallyUpdate = true;
  };
}

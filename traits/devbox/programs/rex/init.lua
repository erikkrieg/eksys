-- zellij-style modes on the keys Alacritty sent to zellij: Cmd+P pane, Cmd+T
-- tab, Cmd+H move and Cmd+R resize, plus Cmd+S for copy mode (scrollback).
-- They replace Go to Anything, New Tab, Hide Rex and Refresh Sessions, which
-- stay in the command palette. Rex shows no mode indicator: Esc, Enter, Space
-- or the mode's own key leaves a mode, and other keys do nothing inside one.

-- A key in a mode can only name an action. These let a key leave the mode
-- before it acts, the way zellij returns to normal after most mode keys.
rex.action{
  name = "mode_run",
  title = "Leave Mode and Run",
  category = "Modes",
  args = { action = "string", args = "object?" },
  run = function(ctx, args)
    rex.client.queue("client.mode.exit_all")
    rex.client.queue(args.action, args.args)
  end,
}

rex.action{
  name = "mode_switch",
  title = "Switch Mode",
  category = "Modes",
  args = { name = "string" },
  run = function(ctx, args)
    rex.client.queue("client.mode.exit_all")
    rex.client.queue("client.mode.enter", { name = args.name })
  end,
}

local modes = {
  { name = "pane", key = "cmd+p" },
  { name = "tab", key = "cmd+t" },
  { name = "move", key = "cmd+h" },
  { name = "resize", key = "cmd+r" },
}

for _, mode in ipairs(modes) do
  rex.mode(mode.name, { exclusive = true })
  rex.bind(mode.key, "client.mode.enter", { name = mode.name })
  for _, other in ipairs(modes) do
    if other.name == mode.name then
      rex.bind(mode.name .. "/" .. other.key, "client.mode.exit")
    else
      rex.bind(mode.name .. "/" .. other.key, "mode_switch", { name = other.name })
    end
  end
  rex.bind(mode.name .. "/enter", "client.mode.exit")
  rex.bind(mode.name .. "/space", "client.mode.exit")
  rex.bind(mode.name .. "/cmd+s", "mode_run", { action = "pane.copy_mode.enter" })
end

rex.bind("cmd+s", "pane.copy_mode.enter")

-- Cmd+N started sessions by accident. New Session stays in the command palette.
rex.unbind("cmd+n", "session.new")

-- Rex.app doesn't tell the server where it shows tabs, so say it here: "side"
-- for a toolbar on the left or right, "above" for tabs above or below the panes.
local tab_bar = "side"

-- The directions that run along the tab bar, and the tab each one goes to.
local tab_steps = tab_bar == "side"
  and { up = "client.tab.previous", down = "client.tab.next" }
  or { left = "client.tab.previous", right = "client.tab.next" }

local function focused_block()
  local view, err = rex.session.view{}
  if err ~= nil then error(err, 0) end
  for _, window in ipairs(view.windows or {}) do
    if window.window_id == view.active_window_id then return window.focused_block_id end
  end
end

-- zellij's MoveFocusOrTab: focus the next pane that way, or the next tab that
-- way when the focused pane is already at that edge.
rex.action{
  name = "focus_or_tab",
  title = "Focus Pane or Tab",
  category = "Pane",
  args = { direction = "string" },
  run = function(ctx, args)
    local before = focused_block()
    local _, err = rex.session.focus_direction{ direction = args.direction }
    if err ~= nil then error(err, 0) end
    local tab = tab_steps[args.direction]
    if tab ~= nil and focused_block() == before then rex.client.queue(tab) end
  end,
}

-- Option+H/J/K/L move focus everywhere, inside modes too, like zellij's Alt
-- keys. The two that run along the tab bar go on to the next or previous tab.
for key, direction in pairs({ h = "left", j = "down", k = "up", l = "right" }) do
  local action = tab_steps[direction] and "focus_or_tab" or "pane.focus"
  rex.bind("alt+" .. key, action, { direction = direction })
  for _, mode in ipairs(modes) do
    rex.bind(mode.name .. "/alt+" .. key, action, { direction = direction })
  end
end

local function once(mode, key, action, args)
  rex.bind(mode .. "/" .. key, "mode_run", { action = action, args = args })
end

-- Binds h/j/k/l and the arrow keys, whose key names are the directions.
local function directions(mode, action)
  for key, direction in pairs({ h = "left", j = "down", k = "up", l = "right" }) do
    rex.bind(mode .. "/" .. key, action, { direction = direction })
    rex.bind(mode .. "/" .. direction, action, { direction = direction })
  end
end

-- Floating layers of the active window, back to front.
local function floating_layers()
  local view, err = rex.session.view{}
  if err ~= nil then error(err, 0) end
  local layers = {}
  for _, window in ipairs(view.windows) do
    if window.window_id == view.active_window_id then
      for _, layer in ipairs(window.layers) do
        if layer.kind == "floating" then table.insert(layers, layer) end
      end
    end
  end
  return layers
end

local function any_showing(layers)
  for _, layer in ipairs(layers) do
    if layer.state ~= "minimized" then return true end
  end
  return false
end

-- zellij's pane-mode w: open a floating pane if there are none, otherwise
-- hide the floating panes, or show them again if they are hidden.
rex.action{
  name = "floating_toggle",
  title = "Toggle Floating Panes",
  category = "Modes",
  run = function(ctx, args)
    rex.client.queue("client.mode.exit_all")
    local layers = floating_layers()
    if #layers == 0 then
      rex.client.queue("pane.new_floating")
    elseif any_showing(layers) then
      for _, layer in ipairs(layers) do
        rex.session.set_layer_state{ layer_id = layer.layer_id, state = "minimized" }
      end
    else
      for i, layer in ipairs(layers) do
        rex.session.set_layer_state{
          layer_id = layer.layer_id,
          state = "normal",
          focus = i == #layers,
        }
      end
    end
  end,
}

-- zellij's pane-mode n: a floating pane while floating panes show, else tiled.
rex.action{
  name = "pane_new",
  title = "New Pane, Floating If Floating Panes Show",
  category = "Modes",
  run = function(ctx, args)
    rex.client.queue("client.mode.exit_all")
    if any_showing(floating_layers()) then
      rex.client.queue("pane.new_floating")
    else
      rex.client.queue("pane.split", { direction = "auto" })
    end
  end,
}

-- Pane mode
directions("pane", "pane.focus")
rex.bind("pane/p", "pane.focus_next")
rex.bind("pane/n", "pane_new")
once("pane", "r", "pane.split", { direction = "right" })
once("pane", "d", "pane.split", { direction = "down" })
once("pane", "x", "pane.close")
once("pane", "f", "pane.zoom")
once("pane", "e", "pane.float")
rex.bind("pane/w", "floating_toggle")
once("pane", "c", "pane.rename")

-- Tab mode
for _, key in ipairs({ "h", "k", "left", "up" }) do
  rex.bind("tab/" .. key, "client.tab.previous")
end
for _, key in ipairs({ "l", "j", "right", "down" }) do
  rex.bind("tab/" .. key, "client.tab.next")
end
once("tab", "n", "client.tab.new")
once("tab", "x", "client.tab.close")
once("tab", "r", "client.tab.rename")
for i = 1, 9 do
  once("tab", tostring(i), "client.tab.goto", { index = i })
end

-- Move mode
directions("move", "pane.move")

-- Resize mode
directions("resize", "pane.resize")
rex.bind("resize/=", "pane.balance")

-- Provide a simple option for extending Rex outside of source code. The file
-- can define actions and bind keys like this one does. It's loaded last, so
-- it can use and rebind anything above.
local extra = os.getenv("HOME") .. "/.config/rex-extra/init.lua"
local loaded, err = pcall(dofile, extra)
if not loaded and not tostring(err):find("no such file", 1, true) then
  error("rex-extra: " .. tostring(err), 0)
end

-- Volla Phone Plinius (camera-hal-bridge): the cameras only through the camera portal.
-- SPDX-License-Identifier: MIT
--
-- camera-hal-bridge offers the phone's cameras as PipeWire nodes (hal_camera_*). WirePlumber's
-- default access gave every native client of the session all permissions on them: any program
-- could watch through the camera, without the question GNOME Settings > Privacy > Camera stands
-- for. Now a native client ("unrestricted") gets no permissions on camera nodes, unless it is one
-- of the phone's own parts below. Apps get the camera through the camera portal (xdg-desktop-
-- portal, access "portal": find-portal-access.lua, unchanged), as Snapshot, Firefox and
-- Flatpak apps (Emilia) do; flatpak and restricted clients keep their rules.
--
-- The names come from the client (application.process.binary), so a hostile native program
-- could claim one of them: against native apps this is a brake, against Flatpak apps the portal
-- is the boundary (docs/PLAN-FREIGABE.md, "Grenze").
--
-- The access is no client's own word either (PipeWire 1.6.12, module-access in its legacy mode):
-- a client may give itself pipewire.client.access (PipeWire lets it add pipewire.* keys it has
-- not got), which becomes its pipewire.access: "portal" with no app id or a granted one would get
-- all of the cameras from find-portal-access.lua, any other unknown value all of them from
-- find-default-access.lua. So the access is taken as it is only from a part of the system (a
-- process outside the account's app.slice, from pipewire.sec.pid, which PipeWire took from the
-- socket: the portal, pipewire-pulse for Flatpak apps) or a Flatpak app's own connection
-- (pipewire.sec.flatpak); an app's own client gets the rules of a native client whatever access
-- it names ("restricted" and "flatpak" read and execute only, as WirePlumber gives them, and no
-- camera), and so does any client WirePlumber would give all permissions (Android's clients of
-- pipewire-pulse, access "plinius-android", among them).

log = Log.open_topic ("s-client")

-- The phone's own parts that work with the camera nodes themselves
FULL = {
  ["camera-hal-bridge"] = true,   -- makes the nodes
  ["plinius-usb-webcam"] = true,  -- the phone as a USB webcam (switched on by the user)
  ["plinius-usb"] = true,
  ["xdg-desktop-portal"] = true,  -- the camera portal: is there a camera, opens the remote
  ["wireplumber"] = true,
  ["pipewire"] = true,
}
-- Only to see that a camera is there and in use
READ = {
  ["phosh"] = true,
}

CAMERA_NODES = Interest {
  type = "node",
  Constraint { "media.role", "=", "Camera" },
  Constraint { "media.class", "=", "Video/Source" },
}

-- Below an account's app.slice: where its apps (and its own user services) run
APP_SLICE = "^/user%.slice/user%-%d+%.slice/user@%d+%.service/app%.slice/"

-- Whether the client's process (pipewire.sec.pid) is one of the account's app.slice or cannot be
-- told; a client without one is inside PipeWire
function in_app_slice (client)
  local raw = client:get_property ("pipewire.sec.pid")
  if raw == nil then
    return false
  end
  local pid = math.tointeger (tonumber (raw) or 0)
  if pid == nil or pid <= 0 then
    return true
  end
  local info = ProcUtils.get_proc_info (pid)
  local line = info and info:get_cgroup ()
  local path = type (line) == "string" and line:match ("^0::(/.*)$")
  return not path or path:match (APP_SLICE) ~= nil
end

camera_pm = PermissionManager ()
camera_pm:set_default_permissions (Perm.ALL)
camera_pm:add_interest_match (
  function (_, client, _)
    local binary = client:get_property ("application.process.binary") or ""
    if FULL[binary] then
      return Perm.ALL
    end
    if READ[binary] then
      return Perm.RX
    end
    log:info (client, string.format ("no camera for native client '%s'", binary))
    return Perm.NONE
  end,
  CAMERA_NODES
)

-- An app's own client that named "restricted" or "flatpak": read and execute, no camera
camera_restricted_pm = PermissionManager ()
camera_restricted_pm:set_default_permissions (Perm.RX)
camera_restricted_pm:add_interest_match (function () return Perm.NONE end, CAMERA_NODES)

-- Accesses WirePlumber's own scripts decide, from a part of the system
OWN_RULES = { portal = true, flatpak = true, restricted = true }

SimpleEventHook {
  name = "client/find-plinius-camera-access",
  before = { "client/find-portal-access", "client/find-flatpak-access", "client/find-default-access" },
  after = "client/find-config-access",
  interests = {
    EventInterest {
      Constraint { "event.type", "=", "select-access" },
    },
  },
  execute = function (event)
    local client = event:get_subject ()
    -- A config rule decided already
    if event:get_data ("permission-manager") ~= nil then
      return
    end
    local access = client:get_property ("pipewire.access")
    if access == nil or access == "unrestricted" or access == "default" then
      event:set_data ("permission-manager", camera_pm)
    elseif client:get_property ("pipewire.sec.flatpak") == "true" then
      return
    elseif in_app_slice (client) then
      log:info (client, string.format ("access '%s' of an app's own client: as a native client's", access))
      if access == "restricted" or access == "flatpak" then
        event:set_data ("permission-manager", camera_restricted_pm)
      else
        event:set_data ("permission-manager", camera_pm)
      end
    elseif not OWN_RULES[access] then
      event:set_data ("permission-manager", camera_pm)
    end
  end
}:register()

for name, pm in pairs ({ camera = camera_pm, ["camera-restricted"] = camera_restricted_pm }) do
  pm:activate (Features.ALL, function (_, e)
    if e then
      log:warning ("failed to activate the " .. name .. " permission manager: " .. tostring (e))
    end
  end)
end

-- Volla Phone Plinius (plinius-appaccess): what WirePlumber's hook find-plinius-microphone-access.lua
-- decides, without WirePlumber (tests/daemons-security runs it in a plain Lua).
-- SPDX-License-Identifier: MIT
--
-- plinius-appaccessd publishes the microphone's verdicts of an account in
-- /run/plinius-appaccess/microphone-<uid>.conf: "cgroups" (every cgroup of the account below
-- user@<uid>.service/app.slice: "allow", "ask", "deny" or "service"), "apps" (every app it knows)
-- and "default" (an app it does not know). A client of PipeWire is one of an app by the process
-- it runs in, the process by its cgroup. Only what the client cannot set itself tells who it is
-- (PipeWire 1.6.12):
-- - pipewire.sec.pid: PipeWire took it from the socket (SO_PEERCRED, in PipeWire's own pid
--   namespace, so a sandboxed client's host pid too) and refuses every pipewire.sec.* key a client
--   sends; pipewire.sec.flatpak = true and pipewire.access.portal.app_id come from module-access
--   for a Flatpak app's own connection. A client may add other pipewire.* keys it does not have
--   yet (impl-client.c, check_client_property_update), so pipewire.access.portal.app_id of a
--   client whose process is an app's is the app's word, never taken.
-- - A process in app.slice is that app, whatever its client says (client.api,
--   application.process.id and the app id are the client's own words).
-- - A process outside app.slice is a part of the system (Phosh, the portals, PipeWire itself)
--   and may name the app it serves: pipewire.access.portal.app_id from xdg-desktop-portal, or
--   from pipewire-pulse for a Flatpak app (it drops every pipewire.* key of a Pulse client's
--   proplist, message.c).
-- - pipewire-pulse (its service in the account's session) connects each of its Pulse clients as
--   a client of its own: pipewire.sec.pid is pipewire-pulse's for all of them, and client.api =
--   pipewire-pulse can be replaced by the Pulse client. The app's process is then only what the
--   Pulse client says, application.process.id (pipewire-pulse keeps the socket's pid to itself):
--   taken only for a process of the same account (/user.slice/user-<uid>.slice); a pid of a
--   sandbox's own pid namespace (bwrap, Flatpak, Android's container) or of the system is
--   nobody's ("unknown": no microphone). A Pulse client can still give the pid of another
--   process of the account, as a native app can start a scope under any name
--   (plinius-appaccessd.c, "Limits"); closing that needs pipewire-pulse to publish its socket's
--   pid.
-- - Android (Waydroid) reaches pipewire-pulse at an address of its own (waydroid-plinius:
--   pipewire-pulse.conf.d/50-waydroid-plinius.conf, bound into the container by its patch 0011),
--   whose clients pipewire-pulse gives pipewire.client.access = plinius-android (server.c; a
--   Pulse client cannot set pipewire.* keys, and a native client that sets it itself is no
--   client of pipewire-pulse): a part of the system, which asks per app itself (RECORD_AUDIO).
-- - The process is read once per client, when it is first decided: a pid that ends and is used
--   again in between is not seen (no pidfd from PipeWire on kernel 6.1, nor in WirePlumber's Lua).

local M = {}

-- user.slice/user-<uid>.slice/user@<uid>.service/app.slice/…: where the apps of a session run
M.APP_SLICE = "^/user%.slice/user%-%d+%.slice/user@%d+%.service/app%.slice/"

-- The FM tuner's source (audio-hal-bridge): a broadcast, no microphone
M.FM_SOURCE = "hal_fm_input"

-- The table of the published file (Conf's section), nil for none: then nothing is refused (the
-- daemon is not running, as for its other resources)
function M.parse (t)
  if type (t) ~= "table" then
    return nil
  end
  return {
    default = type (t.default) == "string" and t.default or "ask",
    apps = type (t.apps) == "table" and t.apps or {},
    cgroups = type (t.cgroups) == "table" and t.cgroups or {},
  }
end

-- The path in the first line of /proc/<pid>/cgroup ("0::/user.slice/…"), nil without
function M.cgroup_path (line)
  if type (line) ~= "string" then
    return nil
  end
  return line:match ("^0::(/.*)$") or line:match ("^(/.*)$")
end

-- The service of pipewire-pulse in an account's session (not one of an app: in app.slice, a
-- program's own pulse server, as plinius-game-sandbox starts one, is that app)
M.PULSE_SERVICE = "^(/user%.slice/user%-%d+%.slice/)user@%d+%.service/.*/pipewire%-pulse%.service$"

-- pipewire.client.access of Android's clients of pipewire-pulse (waydroid-plinius)
M.ANDROID_ACCESS = "plinius-android"

-- A pid of a property, nil for none or one that is no positive integer
function M.pid (value)
  local n = tonumber (value)
  n = n and math.tointeger (n)
  if n == nil or n <= 0 then
    return nil
  end
  return n
end

local function nonempty (s)
  return type (s) == "string" and s ~= ""
end

-- Who the client with properties @props is: { app = id }, { pid = n, cgroup = path },
-- { system = name } (a part of the system that is no process of the session: Android),
-- { unknown = why } (it tells nothing that can be trusted) or {} (no socket: a client inside
-- PipeWire); @cgroup_of (pid) gives the first line of the process's cgroup file
function M.identify (props, cgroup_of)
  local raw = props["pipewire.sec.pid"]
  local app = props["pipewire.access.portal.app_id"]

  if raw == nil then
    return nonempty (app) and { app = app } or {}
  end
  local sec = M.pid (raw)
  if sec == nil then
    return { unknown = "pipewire.sec.pid " .. tostring (raw) }
  end
  -- A Flatpak app's own connection: module-access read its app id
  if props["pipewire.sec.flatpak"] == "true" and nonempty (app) then
    return { app = app }
  end
  local cgroup = M.cgroup_path (cgroup_of (sec))
  if cgroup == nil then
    return { unknown = "no cgroup of " .. sec }
  end
  if cgroup:match (M.APP_SLICE) then
    return { pid = sec, cgroup = cgroup }
  end
  if nonempty (app) then
    return { app = app }
  end
  local account = cgroup:match (M.PULSE_SERVICE)
  if account == nil then
    return { pid = sec, cgroup = cgroup }
  end
  if props["pipewire.client.access"] == M.ANDROID_ACCESS then
    return { system = "android" }
  end
  -- A Pulse client: the process it names, if it is one of the same account
  local claimed = M.pid (props["application.process.id"])
  if claimed == nil then
    return { unknown = "a Pulse client without application.process.id" }
  end
  local path = M.cgroup_path (cgroup_of (claimed))
  if path == nil or path:sub (1, #account) ~= account then
    return { unknown = "a Pulse client naming " .. claimed .. ", no process of this account" }
  end
  return { pid = claimed, cgroup = path }
end

-- The verdict for a client @who: "allow", "ask", "deny", "service" (a user service: allowed),
-- "pending" (an app's cgroup the daemon has not published yet: refused until it has),
-- "unknown" (a client that cannot be told: refused, nobody to ask) or "off" (no verdicts: the
-- daemon is not running, nothing is refused or counted)
function M.decide (state, who)
  local path = who.cgroup

  if state == nil then
    return "off"
  end
  if who.unknown then
    return "unknown"
  end
  if who.system then
    return "service"
  end
  if who.app then
    return state.apps[who.app] or state.default
  end
  -- No process, or one outside the apps: Phosh, the keyboard, the portals, PipeWire itself …
  if path == nil or not path:match (M.APP_SLICE) then
    return "allow"
  end
  -- The cgroup or the nearest one above it that the daemon has (an app's own cgroups below its
  -- scope are the app's; a name that is no UTF-8 is left out of the file)
  while path:match (M.APP_SLICE) do
    local verdict = state.cgroups[path]

    if verdict ~= nil then
      return verdict
    end
    path = path:match ("^(.*)/[^/]*$")
  end
  return "pending"
end

-- Whether a client with @verdict may record from the audio sources
function M.allowed (verdict)
  return verdict == "allow" or verdict == "service" or verdict == "off"
end

-- What a client with @verdict gets on the audio sources: "all" (it records), "ask" (it sees only
-- the stand-in, never a real source: an app that asks first looks for a microphone, a browser
-- shows "no devices" and never records without one, so it would never be asked; with read on a
-- real source it could link it to its own stream through link-factory, which PipeWire allows
-- with read on both nodes, and receive samples before the link is destroyed) or "none" (refused,
-- or nobody to ask)
function M.access (verdict)
  if M.allowed (verdict) then
    return "all"
  end
  if verdict == "ask" or verdict == "pending" then
    return "ask"
  end
  return "none"
end

-- The stand-in source an app that is asked sees in place of the microphones: silent (a null
-- audio sink as a virtual source: nothing is linked to its input), named like the microphone,
-- listed by pipewire-pulse (Audio/Source/Virtual) and its default for that client (the highest
-- priority.session among the sources it sees). WirePlumber makes no session item of it
-- (wireplumber.is-virtual, node/create-item.lua): it is never a default source, never a target a
-- stream is linked to; a stream that names it falls back to the default source, held back until
-- its app may record. PipeWire makes it (pipewire.conf.d/60-plinius-microphone-ask.conf), not
-- WirePlumber: a node WirePlumber exports itself never appears in its own object managers
-- (measured on the phone, WirePlumber 0.5.21), so no permission manager would see it and every
-- client would have it at its manager's default.
M.PLACEHOLDER = "plinius-microphone-ask"

-- Whether a node with @props is the stand-in: its name, and made by PipeWire itself (a node of a
-- client always carries the client's client.id, PipeWire sets it; one named like the stand-in is
-- that client's source like any other)
function M.is_placeholder (props)
  return props["node.name"] == M.PLACEHOLDER and props["client.id"] == nil
end

-- What a client with @access gets on a source: @default its permission manager gives, @read_call
-- (read and call) its part of it; @placeholder: the source is the stand-in, @own: the client made
-- the node itself (only what it puts in comes out)
function M.permissions (access, placeholder, own, default, read_call)
  if own then
    return default
  end
  if placeholder then
    return access == "ask" and read_call or 0
  end
  return access == "all" and default or 0
end

-- What to tell the agent about a new capture stream (properties @props) of a client with
-- @verdict: "used", "refused" or nil (a service, a verdict still pending, a client not told, no
-- verdicts, a level meter, a recording of what plays, the radio: target.object is the source a
-- Pulse client asked for by name)
function M.report (verdict, props)
  if props["stream.monitor"] == "true" or props["stream.capture.sink"] == "true" or
      props["target.object"] == M.FM_SOURCE then
    return nil
  end
  if verdict == "allow" then
    return "used"
  end
  if verdict == "ask" or verdict == "deny" then
    return "refused"
  end
  return nil
end

-- One report as the agent reads it: "<kind> <pid> <app>", 0 and "-" for what is not known
function M.report_text (kind, who)
  return string.format ("%s %d %s", kind, who.pid or 0, who.app or "-")
end

-- The last @max reports (a list of { serial, text }, oldest first) as the state file's keys
function M.report_add (list, serial, text, max)
  table.insert (list, { serial = serial, text = text })
  while #list > max do
    table.remove (list, 1)
  end
  local props = {}
  for _, r in ipairs (list) do
    props[r.serial] = r.text
  end
  return props
end

-- The account of this WirePlumber from its runtime directory, nil if that is none of logind's
function M.uid_of (runtime_dir)
  return type (runtime_dir) == "string" and runtime_dir:match ("^/run/user/(%d+)/?$") or nil
end

return M

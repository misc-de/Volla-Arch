# plinius-appaccess: the microphone per app in WirePlumber. plinius-appaccess-microphone.lua (the
# decisions) runs in a plain Lua 5.4 as WirePlumber has it; find-plinius-microphone-access.lua
# (the hook) runs on top of lua/dsec_wireplumber_fake.lua, the part of WirePlumber's Lua API it
# uses as fakes: permission managers, object managers of clients, nodes and links, Conf, State,
# ProcUtils, the file monitor and the idle loop. What reaches a real WirePlumber and PipeWire
# (the measurements on the phone) is in the hook's comment.

import json
import re
import shutil
import subprocess

import pytest

from conftest import PKG
from dsec_helpers import HERE

APPACCESS = PKG / "plinius-appaccess"
FAKE = HERE / "lua" / "dsec_wireplumber_fake.lua"
HOOK = APPACCESS / "find-plinius-microphone-access.lua"
LUA = next((shutil.which(x) for x in ("lua5.4", "lua") if shutil.which(x)), None)

U = "/user.slice/user-32011.slice/user@32011.service"
SLICE = U + "/app.slice"
SNAP = SLICE + "/app-gnome-org.gnome.Snapshot-1234.scope"
RECORDER = SLICE + "/app-gnome-org.example.Recorder-77.scope"
BRIDGE = SLICE + "/audio-hal-bridge.service"
PULSE = U + "/session.slice/pipewire-pulse.service"
PORTAL = U + "/session.slice/xdg-desktop-portal.service"
FLATPAK = SLICE + "/app-flatpak-org.example.Flat-31.scope"
GAME = SLICE + "/app-gnome-org.example.Game-5.scope"
SHELL = "/user.slice/user-32011.slice/session-3.scope"
OTHER = "/user.slice/user-1000.slice/user@1000.service/app.slice/app-gnome-org.example.Recorder-8.scope"
FILE = "/run/plinius-appaccess/microphone-32011.conf"
VERDICTS = {"default": "ask", "apps": {"org.example.Flat": "allow", "org.example.Denied": "deny"},
            "cgroups": {SNAP: "ask", RECORDER: "allow", BRIDGE: "service"}}

pytestmark = pytest.mark.skipif(LUA is None, reason="no Lua on the host")


def lua(chunk):
    """Runs @chunk after the decisions' module is loadable; its last line prints JSON"""
    prelude = (f'package.path = "{APPACCESS}/?.lua;" .. package.path\n'
               f'dofile ("{FAKE}")\n'
               'mic = require ("plinius-appaccess-microphone")\n')
    r = subprocess.run([LUA, "-"], input=prelude + chunk, capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout.strip().splitlines()[-1])


def lua_table(v):
    """A Python value as a Lua literal"""
    if isinstance(v, dict):
        return "{" + ", ".join(f"[{lua_table(k)}] = {lua_table(x)}" for k, x in v.items()) + "}"
    if isinstance(v, str):
        return json.dumps(v)
    return "nil" if v is None else str(v).lower()


# ---- The decisions ----

# The processes of the world below, as /proc/<pid>/cgroup starts: 3776 pipewire-pulse, 5000 an app
# that asks, 5001 one that may record, 5005 a Flatpak app, 5006 a game's own pulse server, 5671
# the portal, 6000 a shell of the account, 2 a kernel thread, 7000 a process of another account
PROCS = {5000: f"0::{SNAP}", 5001: f"0::{RECORDER}", 3776: f"0::{PULSE}", 5005: f"0::{FLATPAK}",
         5006: f"0::{GAME}", 5671: f"0::{PORTAL}", 6000: f"0::{SHELL}", 2: "0::/", 7000: f"0::{OTHER}"}
PA = {"client.api": "pipewire-pulse", "pipewire.sec.pid": "3776"}


@pytest.mark.parametrize("props,who", [
    # A native client: PipeWire's own pid of the socket
    ({"pipewire.sec.pid": "5000"}, {"pid": 5000, "cgroup": SNAP}),
    ({"pipewire.access.portal.app_id": "", "pipewire.sec.pid": "5000"}, {"pid": 5000, "cgroup": SNAP}),
    # Through pipewire-pulse: its own pid is pipewire-pulse's, the app's is what libpulse says
    (PA | {"application.process.id": "5000"}, {"pid": 5000, "cgroup": SNAP}),
    # … also when the Pulse client replaced or dropped client.api (pipewire-pulse lets it): the
    # socket is pipewire-pulse's, not a part of the system that may record
    (PA | {"client.api": "native", "application.process.id": "5000"}, {"pid": 5000, "cgroup": SNAP}),
    ({"pipewire.sec.pid": "3776", "application.process.id": "5000"}, {"pid": 5000, "cgroup": SNAP}),
    # pipewire-pulse's own connection names itself: a part of the system
    ({"pipewire.sec.pid": "3776", "application.process.id": "3776"}, {"pid": 3776, "cgroup": PULSE}),
    # A shell of the account (pactl over SSH)
    (PA | {"application.process.id": "6000"}, {"pid": 6000, "cgroup": SHELL}),
    # An app's process is that app, whatever its client says of itself: pulse's words, another
    # app's pid, an app id it added (PipeWire lets a client add pipewire.* keys it has not got)
    ({"pipewire.sec.pid": "5000", "client.api": "pipewire-pulse", "application.process.id": "5001"},
     {"pid": 5000, "cgroup": SNAP}),
    ({"pipewire.sec.pid": "5000", "pipewire.access.portal.app_id": "org.example.Flat"},
     {"pid": 5000, "cgroup": SNAP}),
    # A program's own pulse server in its app (plinius-game-sandbox): its clients are that app
    ({"client.api": "pipewire-pulse", "pipewire.sec.pid": "5006", "application.process.id": "5001"},
     {"pid": 5006, "cgroup": GAME}),
    # An app named by pipewire-pulse (Flatpak), by the portal or by module-access (a Flatpak
    # app's own connection): the app, never a pid
    (PA | {"pipewire.access.portal.app_id": "org.example.Flat", "application.process.id": "2"},
     {"app": "org.example.Flat"}),
    ({"pipewire.sec.pid": "5671", "pipewire.access.portal.app_id": "org.example.Flat"}, {"app": "org.example.Flat"}),
    ({"pipewire.sec.pid": "5005", "pipewire.sec.flatpak": "true", "pipewire.access.portal.app_id": "org.example.Flat"},
     {"app": "org.example.Flat"}),
    ({"pipewire.sec.pid": "5005", "pipewire.sec.flatpak": "true", "pipewire.access.portal.app_id": ""},
     {"pid": 5005, "cgroup": FLATPAK}),
    # A part of the system itself
    ({"pipewire.sec.pid": "5671"}, {"pid": 5671, "cgroup": PORTAL}),
    # No socket: a client inside PipeWire
    ({}, {}),
    ({"pipewire.access.portal.app_id": "org.example.Flat"}, {"app": "org.example.Flat"}),
    # Android (Waydroid) at its own address of pipewire-pulse: pipewire-pulse marks its clients
    # (a Pulse client cannot set pipewire.* keys); a part of the system, whatever pid it names
    (PA | {"pipewire.client.access": "plinius-android", "application.process.id": "2"}, {"system": "android"}),
    (PA | {"pipewire.client.access": "plinius-android"}, {"system": "android"}),
    # … only from pipewire-pulse: an app's own client that names it is that app, a service is itself
    ({"pipewire.sec.pid": "5000", "pipewire.client.access": "plinius-android"}, {"pid": 5000, "cgroup": SNAP}),
    ({"pipewire.sec.pid": "5671", "pipewire.client.access": "plinius-android"}, {"pid": 5671, "cgroup": PORTAL}),
    # Nothing to be trusted: nobody
    ({"pipewire.sec.pid": "0"}, {"unknown": "pipewire.sec.pid 0"}),
    ({"pipewire.sec.pid": "abc"}, {"unknown": "pipewire.sec.pid abc"}),
    ({"pipewire.sec.pid": "1.5"}, {"unknown": "pipewire.sec.pid 1.5"}),
    ({"pipewire.sec.pid": "-3"}, {"unknown": "pipewire.sec.pid -3"}),
    ({"pipewire.sec.pid": "5999"}, {"unknown": "no cgroup of 5999"}),
    ({"pipewire.sec.pid": "5998"}, {"unknown": "no cgroup of 5998"}),
    (PA, {"unknown": "a Pulse client without application.process.id"}),
    (PA | {"application.process.id": "x"}, {"unknown": "a Pulse client without application.process.id"}),
    # A pid of the client's own pid namespace (bwrap, Android's container) points at another
    # process of the host: a kernel thread, another account's, none
    (PA | {"application.process.id": "2"}, {"unknown": "a Pulse client naming 2, no process of this account"}),
    (PA | {"application.process.id": "7000"}, {"unknown": "a Pulse client naming 7000, no process of this account"}),
    (PA | {"application.process.id": "5999"}, {"unknown": "a Pulse client naming 5999, no process of this account"}),
])
def test_who_a_client_is(props, who):
    cgroups = PROCS | {5998: "1:name=systemd:/x"}
    assert lua(f"W.cgroups = {lua_table(cgroups)}\n"
               f"print (W.json (mic.identify ({lua_table(props)}, function (pid) return W.cgroups[pid] end)))") == who


def test_a_pid_of_a_property():
    assert lua('print (W.json ({ mic.pid ("5000"), mic.pid (" 7 "), mic.pid ("0") or "none", mic.pid (nil) or "none",'
               ' mic.pid ("2.5") or "none", mic.pid ("x") or "none" }))') == [5000, 7, "none", "none", "none", "none"]


@pytest.mark.parametrize("who,verdict", [
    ({"app": "org.example.Flat"}, "allow"),
    ({"app": "org.example.Denied"}, "deny"),
    ({"app": "org.example.Unknown"}, "ask"),           # the default
    ({"pid": 5000, "cgroup": SNAP}, "ask"),
    ({"pid": 5000, "cgroup": RECORDER}, "allow"),
    ({"pid": 5000, "cgroup": BRIDGE}, "service"),
    # An app's own cgroups below its scope are the app's, however deep
    ({"pid": 5000, "cgroup": RECORDER + "/worker/deeper"}, "allow"),
    ({"pid": 5000, "cgroup": SNAP + "/x"}, "ask"),
    # Not seen by the daemon yet: refused until its file says
    ({"pid": 5000, "cgroup": SLICE + "/app-gnome-org.example.New-9.scope"}, "pending"),
    # Outside the apps: Phosh, the keyboard, PipeWire; no process; another kind of path
    ({"pid": 5000, "cgroup": U + "/session.slice/mobi.phosh.Shell.service"}, "allow"),
    ({"pid": 5000, "cgroup": "/user.slice/user-32011.slice/session-1.scope"}, "allow"),
    ({"pid": 5000, "cgroup": SLICE}, "allow"),
    ({"pid": 5000}, "allow"),
    ({}, "allow"),
    # Not told who it is: refused, nobody to ask
    ({"unknown": "pipewire.sec.pid 0"}, "unknown"),
    # Android: a part of the system, which asks per app itself
    ({"system": "android"}, "service"),
])
def test_the_verdict_of_a_client(who, verdict):
    assert lua(f"print (W.json ({{mic.decide (mic.parse ({lua_table(VERDICTS)}), {lua_table(who)})}}))") == [verdict]



@pytest.mark.parametrize("verdict,access", [
    ("allow", "all"), ("service", "all"), ("off", "all"),
    # Asked, or not published yet: it sees the stand-in only, its recording waits
    ("ask", "ask"), ("pending", "ask"),
    ("deny", "none"), ("unknown", "none"),
])
def test_what_a_client_gets_on_the_sources(verdict, access):
    assert lua(f'print (W.json ({{ mic.access ("{verdict}") }}))') == [access]


@pytest.mark.parametrize("access,placeholder,own,perms", [
    # A real source: only to one that records, never read to one that is asked (link-factory
    # needs no more than read on both nodes)
    ("all", False, False, 510), ("ask", False, False, 0), ("none", False, False, 0),
    # The stand-in: only to one that is asked, read and call
    ("all", True, False, 0), ("ask", True, False, 500), ("none", True, False, 0),
    # A node the client made itself: what its manager gives
    ("none", False, True, 510), ("ask", False, True, 510), ("all", True, True, 510),
])
def test_what_a_client_gets_on_one_source(access, placeholder, own, perms):
    assert lua(f'print (W.json ({{ mic.permissions ("{access}", {lua_table(placeholder)}, {lua_table(own)},'
               f' 510, 500) }}))') == [perms]


def stand_in_args():
    """The args of the one object 60-plinius-microphone-ask.conf makes, as strings"""
    text = (APPACCESS / "60-plinius-microphone-ask.conf").read_text()
    body = re.search(r"args = \{(.*?)\}", text, re.S).group(1)
    return dict(re.findall(r'^\s*([\w.-]+)\s*=\s*"?([^"\n]*?)"?\s*$', body, re.M))


def test_pipewire_makes_the_stand_in_silent_listed_and_no_target_of_wireplumber():
    text = (APPACCESS / "60-plinius-microphone-ask.conf").read_text()
    assert re.search(r"\{ factory = adapter\b", text) and "flags = [ nofail ]" in text
    assert stand_in_args() == {
        "factory.name": "support.null-audio-sink", "node.name": "plinius-microphone-ask",
        "node.description": "Microphone", "media.class": "Audio/Source/Virtual",
        "audio.channels": "1", "audio.position": "MONO", "audio.rate": "48000", "node.virtual": "true",
        # pipewire-pulse's default for a client among the sources it sees: above the radio (100)
        "priority.session": "2000",
        # node/create-item.lua makes no session item of it: no default source, no link target
        "wireplumber.is-virtual": "true",
    }
    # The name the hook knows it by
    assert lua('print (W.json ({ mic.PLACEHOLDER }))') == [stand_in_args()["node.name"]]
    # Installed where the PipeWire daemon reads it (not pipewire-pulse, not the equalizers' host)
    assert ('-t "$pkgdir/usr/share/pipewire/pipewire.conf.d"'
            in (APPACCESS / "PKGBUILD").read_text())


@pytest.mark.parametrize("props,placeholder", [
    # PipeWire's own node: no client.id
    ({"node.name": "plinius-microphone-ask", "media.class": "Audio/Source/Virtual"}, True),
    # A client's node of that name: PipeWire gives it the client's id, it is that client's source
    ({"node.name": "plinius-microphone-ask", "client.id": "41"}, False),
    ({"node.name": "hal_input"}, False),
    ({}, False),
])
def test_the_stand_in_is_pipewires_node_of_its_name(props, placeholder):
    assert lua(f'print (W.json ({{ mic.is_placeholder ({lua_table(props)}) }}))') == [placeholder]


@pytest.mark.parametrize("t,parsed", [
    (None, None),
    ("junk", None),
    ({}, {"default": "ask", "apps": {}, "cgroups": {}}),
    ({"default": 3, "apps": "x", "cgroups": {SNAP: "deny"}}, {"default": "ask", "apps": {}, "cgroups": {SNAP: "deny"}}),
    ({"default": "deny", "apps": {"a.b": "allow"}}, {"default": "deny", "apps": {"a.b": "allow"}, "cgroups": {}}),
])
def test_the_published_file_parsed(t, parsed):
    assert lua(f"print (W.json (mic.parse ({lua_table(t)}) or 'none'))") == (parsed or "none")


@pytest.mark.parametrize("verdict,props,report,allowed", [
    ("allow", {}, "used", True),
    ("service", {}, None, True),
    ("ask", {}, "refused", False),
    ("deny", {}, "refused", False),
    ("pending", {}, None, False),
    ("unknown", {}, None, False),
    ("ask", {"stream.monitor": "true"}, None, False),        # a level meter
    ("ask", {"stream.capture.sink": "true"}, None, False),   # what plays
    ("ask", {"target.object": "hal_fm_input"}, None, False),  # the radio
])
def test_what_a_new_recording_reports(verdict, props, report, allowed):
    assert lua(f'print (W.json ({{ mic.report ("{verdict}", {lua_table(props)}) or "none",'
               f' mic.allowed ("{verdict}") }}))') == [report or "none", allowed]


def test_reports_keep_the_last_few_and_name_what_is_known():
    out = lua('local list, props = {}\n'
              'for i = 1, 5 do props = mic.report_add (list, tostring (i), "t" .. i, 3) end\n'
              'print (W.json ({ props, mic.report_text ("refused", { pid = 5000 }),'
              ' mic.report_text ("used", { app = "org.example.Flat" }) }))')
    assert out == [{"3": "t3", "4": "t4", "5": "t5"}, "refused 5000 -", "used 0 org.example.Flat"]


@pytest.mark.parametrize("dir,uid", [
    ("/run/user/32011", "32011"), ("/run/user/32011/", "32011"), ("/run/user/x", None), ("/tmp/r", None), (None, None),
])
def test_the_account_from_the_runtime_directory(dir, uid):
    assert lua(f"print (W.json ({{ mic.uid_of ({lua_table(dir)}) or 'none' }}))") == [uid or "none"]


# ---- The hook in WirePlumber ----

def hook(setup, actions, files=None, env=None, monitor=True, rescan=True):
    """The hook started in the fake world @setup made, then @actions; prints the last line"""
    files = {FILE: VERDICTS} if files is None else files
    env = {"XDG_RUNTIME_DIR": "/run/user/32011"} if env is None else env
    return lua(f"W.files = {lua_table(files)}\nW.env = {lua_table(env)}\n"
               + ('fm = W.plugin ("file-monitor-api")\n' if monitor else "")
               + ('W.plugin ("standard-event-source")\n' if rescan else "")
               + setup + f'\ndofile ("{HOOK}")\n' + actions)


WORLD = f'''
W.cgroups = {{ [5000] = "0::{SNAP}", [5001] = "0::{RECORDER}", [5002] = "0::{BRIDGE}",
              [5003] = "0::{SLICE}/app-gnome-org.example.New-9.scope", [3776] = "0::{PULSE}", [2] = "0::/" }}
snap = W.object ("clients", 40, {{ ["pipewire.sec.pid"] = "5000" }})
recorder = W.object ("clients", 41, {{ ["client.api"] = "pipewire-pulse", ["pipewire.sec.pid"] = "3776",
                                        ["application.process.id"] = "5001" }})
bridge = W.object ("clients", 42, {{ ["pipewire.sec.pid"] = "5002" }})
flat = W.object ("clients", 43, {{ ["client.api"] = "pipewire-pulse", ["pipewire.sec.pid"] = "3776",
                                    ["pipewire.access.portal.app_id"] = "org.example.Flat" }})
new = W.object ("clients", 44, {{ ["pipewire.sec.pid"] = "5003" }})
mic_node = W.object ("nodes", 79, {{ ["media.class"] = "Audio/Source", ["node.name"] = "hal_input" }})
sink = W.object ("nodes", 81, {{ ["media.class"] = "Audio/Sink", ["node.name"] = "hal_output" }})
cam = W.object ("nodes", 139, {{ ["media.class"] = "Video/Source" }})
default_pm = W.pm (Perm.ALL)
flatpak_pm = W.pm (Perm.RX)
function stream (id, client, extra)
  local props = {{ ["media.class"] = "Stream/Input/Audio", ["client.id"] = tostring (client["bound-id"]) }}
  for k, v in pairs (extra or {{}}) do props[k] = v end
  return W.object ("nodes", id, props)
end
function perms (client, pm)
  return {{ mic = pm:permissions (client, mic_node), sink = pm:permissions (client, sink),
           cam = pm:permissions (client, cam) }}
end
'''


FORGERS = WORLD + '''
-- The app that asks (5000), dressed as the one that may record and as the Flatpak app
forger = W.object ("clients", 48, { ["pipewire.sec.pid"] = "5000", ["client.api"] = "pipewire-pulse",
                                     ["application.process.id"] = "5001",
                                     ["pipewire.access.portal.app_id"] = "org.example.Flat" })
-- A Pulse client that renamed its client.api, so its socket looked like pipewire-pulse's own
renamed = W.object ("clients", 49, { ["client.api"] = "native", ["pipewire.sec.pid"] = "3776",
                                      ["application.process.id"] = "5000" })
-- A Pulse client in a pid namespace of its own: its pid 2 is the host's kernel thread
inner = W.object ("clients", 50, { ["client.api"] = "pipewire-pulse", ["pipewire.sec.pid"] = "3776",
                                    ["application.process.id"] = "2" })
-- Android at its own address of pipewire-pulse (also a pid of its own namespace)
android = W.object ("clients", 51, { ["client.api"] = "pipewire-pulse", ["pipewire.sec.pid"] = "3776",
                                      ["pipewire.client.access"] = "plinius-android",
                                      ["application.process.id"] = "2" })
'''


def test_the_rule_joins_the_chosen_permission_manager_once():
    out = hook(WORLD, '''
W.select_access (snap, default_pm)
W.select_access (bridge, default_pm)
W.select_access (flat, flatpak_pm)
W.select_access (new, nil)
print (W.json ({ #default_pm.matches, #flatpak_pm.matches, W.calls }))''')
    assert out == [1, 1, ["file-monitor-api add-watch /run/plinius-appaccess m"]]


def test_only_the_audio_sources_of_clients_that_may_not_record_are_taken():
    out = hook(WORLD + '''
denied = W.object ("clients", 46, { ["pipewire.sec.pid"] = "5000", ["pipewire.sec.flatpak"] = "true",
                                     ["pipewire.access.portal.app_id"] = "org.example.Denied" })
''', '''
W.select_access (snap, default_pm)
W.select_access (flat, flatpak_pm)
print (W.json ({ snap = perms (snap, default_pm), recorder = perms (recorder, default_pm),
                 bridge = perms (bridge, default_pm), new = perms (new, default_pm),
                 flat = perms (flat, flatpak_pm), denied = perms (denied, default_pm) }))''')
    assert out == {
        "snap": {"mic": 0, "sink": 510, "cam": 510},        # asks: no microphone, the rest as it was
        "recorder": {"mic": 510, "sink": 510, "cam": 510},  # allowed
        "bridge": {"mic": 510, "sink": 510, "cam": 510},    # a user service
        "new": {"mic": 0, "sink": 510, "cam": 510},         # not published yet: as one that asks
        "flat": {"mic": 500, "sink": 500, "cam": 500},      # allowed: never more than its manager gives
        "denied": {"mic": 0, "sink": 510, "cam": 510},      # refused: no microphone
    }


def test_without_the_daemons_file_nothing_is_taken_or_reported():
    out = hook(WORLD, '''
W.select_access (snap, default_pm)
W.node_added (stream (150, snap))
print (W.json ({ perms (snap, default_pm).mic, W.saved }))''', files={})
    assert out == [510, {}]


def test_a_file_that_cannot_be_read_keeps_the_verdicts():
    out = hook(WORLD, '''
W.select_access (snap, default_pm)
W.files[FILE] = "unreadable"
fm.handlers.changed (fm, FILE, nil, "changed")
W.run_idle ()
print (W.json ({ perms (snap, default_pm).mic, W.log }))'''.replace("FILE", f'"{FILE}"'))
    assert out == [0, [f"W cannot read {FILE}: Permission denied"]]


def test_without_an_account_or_a_file_monitor():
    out = hook(WORLD, '''
W.select_access (snap, default_pm)
print (W.json ({ perms (snap, default_pm).mic, W.log }))''', env={"XDG_RUNTIME_DIR": "/tmp/x"})
    assert out == [510, ["W no account in XDG_RUNTIME_DIR: the microphone is not decided per app"]]
    out = hook(WORLD, '''
W.select_access (snap, default_pm)
print (W.json ({ perms (snap, default_pm).mic, W.log }))''', monitor=False)
    assert out == [0, ["W no file-monitor-api: the microphone's verdicts are read only at start"]]


def test_new_recordings_are_reported_once_and_level_meters_not_at_all():
    out = hook(WORLD, '''
W.node_added (stream (150, snap))
W.node_added (W.nodes[#W.nodes])
W.node_added (stream (151, recorder))
W.node_added (stream (152, bridge))
W.node_added (stream (153, snap, { ["stream.monitor"] = "true" }))
W.node_added (stream (154, flat))
W.node_added (stream (155, { ["bound-id"] = 99 }))
local saved = W.saved["plinius-appaccess-microphone"]
local list = {}
for k, v in pairs (saved) do table.insert (list, v) end
table.sort (list)
print (W.json (list))''')
    assert out == ["refused 5000 -", "used 0 org.example.Flat", "used 5001 -"]


def test_only_the_last_eight_reports_stay():
    out = hook(WORLD, '''
for i = 1, 10 do W.node_added (stream (200 + i, snap, { ["object.serial"] = tostring (1000 + i) })) end
local keys = {}
for k in pairs (W.saved["plinius-appaccess-microphone"]) do table.insert (keys, k) end
table.sort (keys)
print (W.json (keys))''')
    assert out == [str(1000 + i) for i in range(3, 11)]


NEW = SLICE + "/app-gnome-org.example.New-9.scope"


def test_a_new_app_waits_for_its_verdict_and_gets_it_with_the_next_file():
    out = hook(WORLD, f'''
W.select_access (new, default_pm)
W.node_added (stream (150, new))
local before = {{ perms (new, default_pm).mic, W.saved["plinius-appaccess-microphone"] or "none" }}
W.files["{FILE}"].cgroups["{NEW}"] = "ask"
fm.handlers.changed (fm, "{FILE}.new", "{FILE}", "renamed")
fm.handlers.changed (fm, "{FILE}", nil, "changes-done-hint")
fm.handlers.changed (fm, "/run/plinius-appaccess/microphone-1.conf", nil, "created")
local waiting = #W.idle
W.run_idle ()
local texts = {{}}
for _, v in pairs (W.saved["plinius-appaccess-microphone"]) do table.insert (texts, v) end
print (W.json ({{ before, waiting, default_pm.updates, texts, W.calls }}))''')
    assert out == [[0, "none"], 1, 1, ["refused 5003 -"],
                   ["file-monitor-api add-watch /run/plinius-appaccess m",
                    "standard-event-source schedule-rescan linking"]]


def test_an_allowed_app_gets_the_sources_and_its_waiting_stream_is_linked():
    out = hook(WORLD, f'''
W.select_access (snap, default_pm)
local before = perms (snap, default_pm).mic
W.files["{FILE}"].cgroups["{SNAP}"] = "allow"
fm.handlers.changed (fm, "{FILE}", nil, "created")
W.run_idle ()
print (W.json ({{ before, perms (snap, default_pm).mic, W.calls[2] }}))''')
    assert out == [0, 510, "standard-event-source schedule-rescan linking"]


def test_a_recording_that_loses_the_microphone_is_ended():
    out = hook(WORLD + f'''
s1 = stream (150, recorder)
s2 = stream (151, bridge)
m1 = W.object ("nodes", 152, {{ ["media.class"] = "Stream/Input/Audio", ["client.id"] = "41",
                                ["stream.capture.sink"] = "true" }})
W.object ("links", 300, {{ ["link.output.node"] = "79", ["link.input.node"] = "150" }})
W.object ("links", 301, {{ ["link.output.node"] = "79", ["link.input.node"] = "151" }})
W.object ("links", 302, {{ ["link.output.node"] = "81", ["link.input.node"] = "152" }})
W.object ("links", 303, {{ ["link.output.node"] = "79", ["link.input.node"] = "999" }})
''', f'''
W.select_access (recorder, default_pm)
W.files["{FILE}"].cgroups["{RECORDER}"] = "deny"
fm.handlers.changed (fm, "{FILE}", nil, "created")
W.run_idle ()
print (W.json ({{ W.destroyed, perms (recorder, default_pm).mic }}))''', rescan=False)
    # Only the microphone's link of the app that lost it; a recording of what plays stays
    assert out == [[300], 0]



def test_a_stream_of_an_app_that_may_not_record_waits_unlinked():
    out = hook(WORLD + f'''
fm_node = W.object ("nodes", 80, {{ ["media.class"] = "Audio/Source", ["node.name"] = "hal_fm_input" }})
virtual = W.object ("nodes", 82, {{ ["media.class"] = "Audio/Source/Virtual", ["node.name"] = "echo-cancel" }})
''', f'''
local s, r, n, g = stream (150, snap), stream (151, recorder), stream (152, new), stream (153, {{ ["bound-id"] = 99 }})
local before = {{ snap = W.select_target (s, mic_node), virtual = W.select_target (s, virtual),
                 recorder = W.select_target (r, mic_node), new = W.select_target (n, mic_node),
                 stranger = W.select_target (g, mic_node), radio = W.select_target (s, fm_node),
                 monitor = W.select_target (s, sink), none = W.select_target (s, nil) }}
W.files["{FILE}"].cgroups["{SNAP}"] = "allow"
fm.handlers.changed (fm, "{FILE}", nil, "created")
W.run_idle ()
print (W.json ({{ before = before, after = W.select_target (s, mic_node), log = W.log }}))''')
    # Asked or not published yet (or a client not seen yet): no link to a microphone, also not to a
    # virtual source on top of it; the radio and a sink's monitor link; allowed, the stream's next
    # rescan links it
    assert out == {
        "before": {"snap": False, "virtual": False, "recorder": True, "new": False, "stranger": False,
                   "radio": True, "monitor": True, "none": False},
        "after": True,
        "log": ["I microphone held back from stream 150 until its app may record",
                "I microphone held back from stream 150 until its app may record",
                "I microphone held back from stream 152 until its app may record",
                "I microphone held back from stream 153 until its app may record",
                # With the new file the waiting recordings count as uses
                "I microphone used for client 40", "I microphone used for client 41"],
    }


def test_a_link_an_app_that_may_not_record_makes_itself_ends():
    out = hook(WORLD + '''
s1 = stream (150, snap)
s2 = stream (151, recorder)
''', '''
W.link_added (W.object ("links", 300, { ["link.output.node"] = "79", ["link.input.node"] = "150" }))
W.link_added (W.object ("links", 301, { ["link.output.node"] = "79", ["link.input.node"] = "151" }))
W.link_added (W.object ("links", 302, { ["link.output.node"] = "81", ["link.input.node"] = "150" }))
print (W.json ({ W.destroyed, W.log }))''')
    # A link to the microphone of a client that may not record (made before it lost the source,
    # or by a client of the app with permissions of another manager) ends at once; the allowed
    # one and the sink's monitor stay
    assert out == [[300], ["I microphone taken back: link 300 destroyed"]]

def test_the_radio_is_no_microphone():
    out = hook(WORLD + f'''
fm_node = W.object ("nodes", 80, {{ ["media.class"] = "Audio/Source", ["node.name"] = "hal_fm_input" }})
s1 = stream (150, recorder)
W.object ("links", 300, {{ ["link.output.node"] = "79", ["link.input.node"] = "150" }})
W.object ("links", 301, {{ ["link.output.node"] = "80", ["link.input.node"] = "150" }})
''', f'''
W.select_access (snap, default_pm)
W.select_access (flat, flatpak_pm)
W.select_access (recorder, default_pm)
W.node_added (stream (151, snap, {{ ["target.object"] = "hal_fm_input" }}))
W.files["{FILE}"].cgroups["{RECORDER}"] = "deny"
fm.handlers.changed (fm, "{FILE}", nil, "created")
W.run_idle ()
print (W.json ({{ snap = {{ default_pm:permissions (snap, fm_node), default_pm:permissions (snap, mic_node) }},
                 flat = flatpak_pm:permissions (flat, fm_node),
                 recorder = default_pm:permissions (recorder, fm_node),
                 destroyed = W.destroyed, saved = W.saved }}))''', rescan=False)
    # Every app sees the tuner, listening is no recording (only the microphone's recording of the
    # app that lost it is reported), and losing the microphone ends only the microphone's link
    assert out == {"snap": [510, 0], "flat": 500, "recorder": 510, "destroyed": [300],
                   "saved": {"plinius-appaccess-microphone": {"110": "refused 5001 -"}}}


def test_a_client_whose_properties_change_is_decided_anew():
    out = hook(WORLD + '''
late = W.object ("clients", 45, { ["client.api"] = "pipewire-pulse", ["pipewire.sec.pid"] = "3776",
                                  ["application.process.id"] = "5001" })
''', '''
W.select_access (late, default_pm)
local before = perms (late, default_pm).mic
default_pm.handlers["client-properties-changed"] (default_pm, late)
local same = default_pm.updates
late.properties["application.process.id"] = "5000"
default_pm.handlers["client-properties-changed"] (default_pm, late)
local after = default_pm.updates
default_pm.handlers["client-properties-changed"] (default_pm, W.object ("clients", 46, {}))
print (W.json ({ before, same, after, perms (late, default_pm).mic, default_pm.updates }))''')
    assert out == [510, 0, 1, 0, 1]


def test_a_client_gets_no_microphone_by_what_it_says_of_itself():
    out = hook(FORGERS, '''
for _, c in ipairs ({ forger, renamed, inner, recorder, flat, android }) do W.select_access (c, default_pm) end
print (W.json ({ forger = perms (forger, default_pm).mic, renamed = perms (renamed, default_pm).mic,
                 inner = perms (inner, default_pm).mic, recorder = perms (recorder, default_pm).mic,
                 flat = perms (flat, default_pm).mic, android = perms (android, default_pm).mic, log = W.log }))''')
    # The app that asks stays the app that asks (no microphone), whichever app's pid or id it
    # gives; a pid of a pid namespace of its own is nobody's; the honest Pulse client, the Flatpak
    # app and Android record
    assert out == {"forger": 0, "renamed": 0, "inner": 0, "recorder": 510, "flat": 510, "android": 510,
                   "log": ["I microphone withheld from client 50, not told who it is: "
                           "a Pulse client naming 2, no process of this account"]}


def test_recordings_of_clients_that_pass_for_others_are_reported_as_theirs():
    out = hook(FORGERS, '''
W.node_added (stream (150, forger))
W.node_added (stream (151, renamed))
W.node_added (stream (152, inner))
W.node_added (stream (153, android))
local list = {}
for _, v in pairs (W.saved["plinius-appaccess-microphone"]) do table.insert (list, v) end
print (W.json (list))''')
    # Both are the app that asks (5000); the client nobody is told of is not asked about, Android
    # asks itself
    assert out == ["refused 5000 -", "refused 5000 -"]


def test_android_s_address_is_the_one_waydroid_plinius_gives_pipewire_pulse():
    conf = (PKG / "waydroid-plinius" / "pipewire-pulse-android.conf").read_text()
    assert lua('print (W.json ({ mic.ANDROID_ACCESS }))') == ["plinius-android"]
    assert '{ address = "unix:android" client.access = "plinius-android" }' in conf


def test_a_client_or_stream_that_is_gone_is_forgotten():
    out = hook(WORLD, f'''
W.select_access (snap, default_pm)
local before = perms (snap, default_pm).mic
W.cgroups[5000] = "0::{RECORDER}"
local cached = perms (snap, default_pm).mic
W.remove ("clients", snap)
table.insert (W.clients, snap)
local fresh = perms (snap, default_pm).mic
local s = stream (150, recorder)
W.node_added (s)
W.remove ("nodes", s)
table.insert (W.nodes, s)
W.node_added (s)
W.remove ("clients", W.object ("clients", 47, {{}}))
print (W.json ({{ before, cached, fresh, #report_list }}))''')
    # The process's cgroup is read once per client; a stream gone and come again is new
    assert out == [0, 0, 510, 2]


# ---- The stand-in an app that is asked sees ----

# The stand-in: node 90, made by PipeWire itself (no client.id)
BIND = ('ph = W.object ("nodes", 90, { ["media.class"] = "Audio/Source/Virtual",'
        ' ["node.name"] = "plinius-microphone-ask" })\n')
WP_CLIENT = 'wp = W.object ("clients", 60, { ["pipewire.sec.pid"] = "2" })\n'


def test_only_a_client_that_is_asked_sees_the_stand_in():
    out = hook(WORLD + WP_CLIENT + BIND + '''
denied = W.object ("clients", 46, { ["pipewire.sec.pid"] = "5000", ["pipewire.sec.flatpak"] = "true",
                                     ["pipewire.access.portal.app_id"] = "org.example.Denied" })
''', '''
for _, c in ipairs ({ snap, new, recorder, bridge, denied, wp }) do W.select_access (c, default_pm) end
W.select_access (flat, flatpak_pm)
local function on (c, pm) pm = pm or default_pm; return { ph = pm:permissions (c, ph), mic = pm:permissions (c, mic_node) } end
print (W.json ({ snap = on (snap), new = on (new), recorder = on (recorder), bridge = on (bridge),
                 denied = on (denied), wp = on (wp), flat = on (flat, flatpak_pm),
                 limited = flatpak_pm:permissions (snap, ph) }))''')
    assert out == {
        # Asked or not published yet: the stand-in, read and call, no microphone
        "snap": {"ph": 500, "mic": 0}, "new": {"ph": 500, "mic": 0},
        # Allowed, a service: the microphone, not the stand-in
        "recorder": {"ph": 0, "mic": 510}, "bridge": {"ph": 0, "mic": 510},
        "flat": {"ph": 0, "mic": 500},
        # Refused: neither
        "denied": {"ph": 0, "mic": 0},
        # WirePlumber, Phosh, GNOME Settings' sound panel and any other part of the system: the
        # microphone only, no second "Microphone" beside it
        "wp": {"ph": 0, "mic": 510},
        # Never more than its manager gives
        "limited": 500,
    }


def test_without_an_account_nobody_sees_the_stand_in():
    # Nothing is decided per app then: everyone records, the stand-in is hidden from all
    out = hook(WORLD + BIND, '''
W.select_access (snap, default_pm)
W.select_access (recorder, default_pm)
print (W.json ({ default_pm:permissions (snap, ph), default_pm:permissions (snap, mic_node),
                 default_pm:permissions (recorder, ph), W.log }))''', env={})
    assert out == [0, 510, 0, ["W no account in XDG_RUNTIME_DIR: the microphone is not decided per app"]]


def test_a_source_named_like_the_stand_in_is_its_clients_source():
    # An app cannot make itself a stand-in: its node of that name is a source like any other
    out = hook(WORLD, '''
local fake = W.object ("nodes", 93, { ["media.class"] = "Audio/Source/Virtual",
                                      ["node.name"] = "plinius-microphone-ask", ["client.id"] = "41" })
W.select_access (snap, default_pm)
W.select_access (recorder, default_pm)
W.select_access (bridge, default_pm)
print (W.json ({ default_pm:permissions (snap, fake), default_pm:permissions (recorder, fake),
                 default_pm:permissions (bridge, fake) }))''')
    assert out == [0, 510, 510]


def test_a_node_an_app_made_itself_stays_its_own():
    out = hook(WORLD, '''
W.select_access (snap, default_pm)
local own = W.object ("nodes", 91, { ["media.class"] = "Audio/Source", ["node.name"] = "my-virtual-mic",
                                     ["client.id"] = "40" })
local other = W.object ("nodes", 92, { ["media.class"] = "Audio/Source", ["node.name"] = "my-virtual-mic",
                                       ["client.id"] = "41" })
print (W.json ({ default_pm:permissions (snap, own), default_pm:permissions (snap, other) }))''')
    # Only what the app puts in comes out of its own source; another client's source is a source
    assert out == [510, 0]


def test_a_browser_that_is_asked_records_once_it_is_allowed():
    out = hook(WORLD, BIND + f'''
W.select_access (snap, default_pm)
local before = {{ ph = default_pm:permissions (snap, ph), mic = default_pm:permissions (snap, mic_node) }}
-- It found the stand-in and records from it by name: the question comes with the stream, which
-- WirePlumber links to the default source (no session item of the stand-in) only once allowed
local s = stream (150, snap, {{ ["target.object"] = "plinius-microphone-ask" }})
W.node_added (s)
local held = W.select_target (s, mic_node)
-- A link to the stand-in it made itself: silence, it stays
W.link_added (W.object ("links", 300, {{ ["link.output.node"] = "90", ["link.input.node"] = "150" }}))
W.files["{FILE}"].cgroups["{SNAP}"] = "allow"
fm.handlers.changed (fm, "{FILE}", nil, "created")
W.run_idle ()
print (W.json ({{ before = before, held = held, linked = W.select_target (s, mic_node),
                 after = {{ ph = default_pm:permissions (snap, ph), mic = default_pm:permissions (snap, mic_node) }},
                 saved = W.saved["plinius-appaccess-microphone"], destroyed = W.destroyed }}))''')
    assert out == {
        "before": {"ph": 500, "mic": 0}, "held": False, "linked": True,
        "after": {"ph": 0, "mic": 510},
        "saved": {"110": "refused 5000 -"}, "destroyed": {},
    }

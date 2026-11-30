# Waydroid's full ui ("waydroid", "waydroid show-full-ui") without the status bar hack.
#
# waydroid-plinius 0010: showFullUI () no longer opens and closes Android's status bar to have a
# frame composed; the status bar is closed to the host's uid (SecurityException), and Android's
# WayDroidService wakes Android and has the screen composed itself once active_apps is Waydroid.
# app_manager.py of the prepared tree runs against stand-ins for Waydroid's D-Bus session, its
# IPlatform service and the session manager.

import importlib.util
import logging
import re
import sys
import time
import types

import pytest

from conftest import PKG
from prepare_helper import Unavailable, run_prepare

WAYDROID = PKG / "waydroid-plinius"
FULL_UI = next(WAYDROID.glob("0010-app_manager-*.patch"))


def test_waydroid_applies_its_patch_after_the_splash():
    pkgbuild = (WAYDROID / "PKGBUILD").read_text()
    order = re.findall(r'patch -d "\$_pkgname" -Np1 -i "\$srcdir/(\d{4})-', pkgbuild)
    assert order[order.index("0009") + 1] == "0010"
    assert FULL_UI.name in pkgbuild.split("prepare()")[0]


@pytest.fixture(scope="module")
def tree(tmp_path_factory):
    work = tmp_path_factory.mktemp("waydroid-full-ui")
    try:
        r = run_prepare("waydroid-plinius", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src" / "waydroid"


class DBusException(Exception):
    pass


class Platform:
    def __init__(self):
        self.calls = []

    def setprop(self, name, value):
        self.calls.append(("setprop", name, value))

    def settingsPutString(self, mode, name, value):
        self.calls.append(("settingsPutString", mode, name, value))


class World:
    """What showFullUI () reaches: the session, the container and Android's platform service"""

    def __init__(self):
        self.platform = Platform()
        self.session_running = True
        self.started = []
        self.unfrozen = 0


def stand_ins(world):
    def module(name, **attrs):
        m = types.ModuleType(name)
        m.__dict__.update(attrs)
        return m

    def session_service():
        if not world.session_running:
            raise DBusException("no session")

    class Container:
        def Unfreeze(self):
            world.unfrozen += 1

    def start(args, launch_now, background=True):
        world.started.append(background)
        launch_now()

    ipc = module("tools.helpers.ipc", DBusSessionService=session_service,
                 DBusContainerService=Container)
    session_manager = module("tools.actions.session_manager", start=start)
    actions = module("tools.actions", session_manager=session_manager)
    platform = types.SimpleNamespace(get_service=lambda args: world.platform)
    helpers = module("tools.helpers", ipc=ipc, props=module("tools.helpers.props"))
    tools = module("tools", config=module("tools.config"), helpers=helpers, actions=actions)
    # Only IPlatform: an IStatusBarService looked up anywhere would fail the import
    interfaces = module("tools.interfaces", IPlatform=platform)
    return {
        "dbus": module("dbus", DBusException=DBusException),
        "tools": tools,
        "tools.config": tools.config,
        "tools.helpers": helpers,
        "tools.helpers.props": helpers.props,
        "tools.helpers.ipc": ipc,
        "tools.interfaces": interfaces,
        "tools.actions": actions,
        "tools.actions.session_manager": session_manager,
    }


@pytest.fixture
def run(tree, monkeypatch):
    world = World()
    for name, m in stand_ins(world).items():
        monkeypatch.setitem(sys.modules, name, m)
    spec = importlib.util.spec_from_file_location(
        "waydroid_app_manager", tree / "tools" / "actions" / "app_manager.py")
    app_manager = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(app_manager)
    world.show = lambda: app_manager.showFullUI(types.SimpleNamespace())
    return world


def test_full_ui_asks_android_for_its_window_and_nothing_else(run):
    t0 = time.monotonic()
    run.show()
    assert run.platform.calls == [
        ("setprop", "waydroid.active_apps", "Waydroid"),
        ("settingsPutString", 2, "policy_control", "null*"),
    ]
    assert run.unfrozen == 1
    # No half-second wait between opening and closing a status bar
    assert time.monotonic() - t0 < 0.4


def test_full_ui_starts_the_session_first_when_none_runs(run):
    run.session_running = False
    run.show()
    assert run.started == [False]
    assert run.platform.calls[0] == ("setprop", "waydroid.active_apps", "Waydroid")


def test_full_ui_without_androids_platform_service_says_so(run, caplog, monkeypatch):
    monkeypatch.setattr(run, "platform", None)
    with caplog.at_level(logging.ERROR):
        run.show()
    assert "Failed to access IPlatform service" in caplog.text


def test_the_hack_is_gone_from_the_whole_tree(tree):
    for source in (tree / "tools").rglob("*.py"):
        text = source.read_text()
        assert "statusBarService.expand" not in text, source

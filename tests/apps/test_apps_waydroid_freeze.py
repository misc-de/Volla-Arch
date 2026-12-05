# Waydroid freezes the container two seconds after Android asks to suspend.
#
# waydroid-plinius 0012: frozen right as Android suspends, SurfaceFlinger may still draw its last
# frame; its GPU queue then waits on a frozen thread and the Mali driver resets the whole GPU.
# The freeze Android asks for (hardware_manager suspend) now waits FREEZE_DELAY; any unfreeze
# meanwhile, also from another process through the pending file, cancels it. container_manager.py
# and hardware_manager.py of the prepared tree run against stand-ins for lxc, D-Bus and the config.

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
DELAY = 0.05


def test_waydroid_applies_the_delayed_freeze_after_the_session_paths():
    pkgbuild = (WAYDROID / "PKGBUILD").read_text()
    order = re.findall(r'patch -d "\$_pkgname" -Np1 -i "\$srcdir/(\d{4})-', pkgbuild)
    # Only the launcher's translations (0013, data/ alone) come after it
    assert order[-3:] == ["0011", "0012", "0013"]


@pytest.fixture(scope="module")
def tree(tmp_path_factory):
    work = tmp_path_factory.mktemp("waydroid-freeze")
    try:
        r = run_prepare("waydroid-plinius", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src" / "waydroid"


class World:
    """The container's state as lxc reports it, and what was asked of lxc and the session"""

    def __init__(self):
        self.state = "RUNNING"
        self.calls = []
        self.suspend_action = "freeze"


def stand_ins(world):
    def module(name, **attrs):
        m = types.ModuleType(name)
        m.__dict__.update(attrs)
        return m

    def status(args):
        return world.state

    def freeze(args):
        world.calls.append("freeze")
        world.state = "FROZEN"

    def unfreeze(args):
        world.calls.append("unfreeze")
        world.state = "RUNNING"

    def identity(f):
        return f

    lxc = module("tools.helpers.lxc", status=status, freeze=freeze, unfreeze=unfreeze)
    helpers = module("tools.helpers", lxc=lxc,
                     logging=module("tools.helpers.logging", log_exceptions=identity))
    session_manager = module("tools.actions.session_manager",
                             stop=lambda args: world.calls.append("session stop"))
    actions = module("tools.actions", session_manager=session_manager)
    config = module("tools.config", defaults={},
                    load=lambda args: {"waydroid": {"suspend_action": world.suspend_action}})
    hardware = module("tools.interfaces.IHardware")
    interfaces = module("tools.interfaces", IHardware=hardware)
    tools = module("tools", config=config, helpers=helpers, actions=actions,
                   services=module("tools.services"), interfaces=interfaces)
    dbus_service = module("dbus.service", Object=object, method=lambda *a, **k: identity)
    gi_repository = module("gi.repository", GLib=module("GLib"))
    return {
        "tools": tools, "tools.config": config, "tools.helpers": helpers,
        "tools.helpers.lxc": lxc, "tools.services": tools.services, "tools.actions": actions,
        "tools.actions.session_manager": session_manager, "tools.interfaces": interfaces,
        "dbus": module("dbus", service=dbus_service, exceptions=module("dbus.exceptions")),
        "dbus.service": dbus_service, "dbus.exceptions": module("dbus.exceptions"),
        "gi": module("gi", repository=gi_repository), "gi.repository": gi_repository,
    }


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


@pytest.fixture
def world(tree, tmp_path, monkeypatch):
    w = World()
    mods = stand_ins(w)
    for name, m in mods.items():
        monkeypatch.setitem(sys.modules, name, m)
    cm = load(tree / "tools" / "actions" / "container_manager.py", "waydroid_container_manager")
    monkeypatch.setattr(cm, "FREEZE_DELAY", DELAY)
    monkeypatch.setattr(cm, "FREEZE_PENDING", str(tmp_path / "freeze-pending"))
    mods["tools.actions"].container_manager = cm
    monkeypatch.setitem(sys.modules, "tools.actions.container_manager", cm)
    hm = load(tree / "tools" / "services" / "hardware_manager.py", "waydroid_hardware_manager")

    # The hardware service hands its callbacks to IHardware; keep them and end its loop
    def add_service(args, *callbacks):
        w.callbacks = callbacks
        hm.stopping = True
    mods["tools.interfaces"].IHardware.add_service = add_service
    args = types.SimpleNamespace(log=str(tmp_path / "waydroid.log"))
    hm.start(args)
    args.hardware_manager.join(timeout=5)
    w.suspend = w.callbacks[2]
    w.cm, w.args, w.pending = cm, args, tmp_path / "freeze-pending"
    return w


def settle():
    time.sleep(DELAY * 4)


def test_suspend_freezes_after_the_delay(world):
    world.suspend()
    # Not at once: SurfaceFlinger gets the time to finish its frame
    assert world.calls == [] and world.pending.exists()
    settle()
    assert world.calls == ["freeze"] and world.state == "FROZEN"
    assert not world.pending.exists()


def test_an_unfreeze_meanwhile_cancels_it(world):
    world.suspend()
    # An app starts (or the phone is unlocked) while the container still runs
    world.cm.unfreeze(world.args)
    settle()
    assert world.calls == [] and world.state == "RUNNING"
    assert not world.pending.exists()


def test_an_unfreeze_from_another_process_cancels_it(world):
    world.suspend()
    # "waydroid container unfreeze" in another process only removes the file
    world.pending.unlink()
    settle()
    assert world.calls == []


def test_two_suspends_freeze_once(world):
    world.suspend()
    world.suspend()
    settle()
    assert world.calls == ["freeze"]


def test_an_explicit_freeze_is_at_once_and_takes_the_pending_one(world):
    world.suspend()
    world.cm.freeze(world.args)
    assert world.calls == ["freeze"]
    settle()
    assert world.calls == ["freeze"]


def test_no_freeze_when_the_container_stopped_meanwhile(world):
    world.suspend()
    world.state = "STOPPED"
    settle()
    assert world.calls == []


def test_without_the_pending_file_it_freezes_at_once(world, monkeypatch, tmp_path, caplog):
    monkeypatch.setattr(world.cm, "FREEZE_PENDING", str(tmp_path / "missing" / "freeze-pending"))
    with caplog.at_level(logging.ERROR):
        world.suspend()
    assert world.calls == ["freeze"]
    assert "Cannot note the pending freeze" in caplog.text


def test_suspend_action_stop_still_stops_the_session(world):
    world.suspend_action = "stop"
    world.suspend()
    settle()
    assert world.calls == ["session stop"]

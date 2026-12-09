# plinius-login-keyring (pkgbuilds/plinius-login-keyring): the Password Store opens with the PIN
# or a password of its own. Tested here: the session start (the greeter's first-start choice,
# version 0.1's device key until the first PIN, the hold for unlock prompts until the lock screen
# was unlocked), the lock screen's step (lock-screen-hook and "lock-screen"), the mode for
# Settings, the old default keyring that is moved, the PAM stack of the lock screen and the
# install script's line in /etc/pam.d/passwd.
#
# The Secret Service and logind are fakes (no session bus); keys, markers, setup and mode files
# are in tmp_path; keys, PINs and secrets are dummies.

import json
import os
import re
import socket
import subprocess
import types

import pytest

from conftest import PKG, load_script

DIR = PKG / "plinius-login-keyring"
SCRIPT = DIR / "plinius-login-keyring"
BASE = "/org/freedesktop/secrets/collection/"
DUMMY_KEY = b"k" * 40
PIN = b"2580"


@pytest.fixture(scope="module")
def mod():
    pytest.importorskip("gi")
    return load_script(SCRIPT)


@pytest.fixture(autouse=True)
def private_paths(mod, tmp_path, monkeypatch):
    """Markers, mode file and the greeter's setup in tmp_path, never the real ones."""
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run-user"))
    monkeypatch.setattr(mod, "MODE_FILE", str(tmp_path / "config" / "mode"))
    monkeypatch.setattr(mod, "SETUP_ROOT", str(tmp_path / "setup"))
    monkeypatch.setattr(mod, "KEY_DIR", str(tmp_path / "keys"))
    # The keyring files' folder too: no test reads the real one
    monkeypatch.setattr(mod, "KEYRING_DIR", str(tmp_path / "keyrings"))
    monkeypatch.setattr(mod, "PINGUARD_CHECK", str(tmp_path / "no-pinguard"))
    monkeypatch.setattr(mod, "UNIX_CHKPWD", str(tmp_path / "no-chkpwd"))
    monkeypatch.setattr(mod, "tell", lambda title, body: TOLD.append((title, body)))
    TOLD.clear()


TOLD = []


# --- The device key of version 0.1 -----------------------------------------------------------

@pytest.fixture
def key_dir(mod, tmp_path):
    d = tmp_path / "keys"
    d.mkdir()
    return d / str(os.getuid())


def write_key(key_dir, key=DUMMY_KEY, mode=0o400):
    key_dir.write_bytes(key)
    key_dir.chmod(mode)


def test_read_key_accepts_a_private_key(mod, key_dir):
    write_key(key_dir, DUMMY_KEY + b"\n", 0o600)
    assert mod.read_key() == DUMMY_KEY
    key_dir.chmod(0o400)
    assert mod.read_key() == DUMMY_KEY


@pytest.mark.parametrize("mode", [0o640, 0o604, 0o620, 0o666])
def test_read_key_refuses_a_key_others_can_access(mod, key_dir, mode, capsys):
    write_key(key_dir, mode=mode)
    assert mod.read_key() is None
    assert "refusing" in capsys.readouterr().err


def test_read_key_refuses_short_missing_and_linked_keys(mod, key_dir, tmp_path):
    assert mod.read_key() is None
    write_key(key_dir, b"x" * 31 + b"\n\n", 0o600)
    assert mod.read_key() is None
    key_dir.unlink()
    target = tmp_path / "elsewhere"
    target.write_bytes(DUMMY_KEY)
    target.chmod(0o600)
    key_dir.symlink_to(target)
    assert mod.read_key() is None  # O_NOFOLLOW


def test_read_key_that_cannot_be_opened(mod, key_dir, capsys):
    write_key(key_dir, mode=0)  # not even readable by its owner
    try:
        if os.access(key_dir, os.R_OK):
            pytest.skip("running with privileges that ignore modes")
        assert mod.read_key() is None
    finally:
        key_dir.chmod(0o600)
    assert "cannot open" in capsys.readouterr().err


def test_wipe_key_empties_it_for_the_root_service(mod, key_dir, capsys):
    write_key(key_dir)
    mod.wipe_key()
    assert key_dir.read_bytes() == b"" and key_dir.stat().st_mode & 0o777 == 0o400
    assert mod.read_key() is None
    key_dir.unlink()
    mod.wipe_key()
    assert "could not empty the device key" in capsys.readouterr().err


def test_key_service_removes_only_an_emptied_key(tmp_path):
    keys = tmp_path / "keys"
    keys.mkdir()
    uid = str(os.getuid())
    env = {**os.environ, "PLINIUS_LOGIN_KEYRING_KEY_DIR": str(keys)}

    def run(*args):
        return subprocess.run([str(DIR / "plinius-login-keyring-key"), *args], env=env,
                              capture_output=True, text=True)
    assert run().returncode == 2 and run("x").returncode == 2
    assert run(uid).returncode == 0  # no key: nothing to do, nothing made
    assert list(keys.iterdir()) == []
    (keys / uid).write_bytes(DUMMY_KEY)
    assert run(uid).returncode == 0 and (keys / uid).exists()  # still needed
    (keys / uid).write_bytes(b"")
    done = run(uid)
    assert done.returncode == 0 and not (keys / uid).exists()
    assert "removed the emptied device key" in done.stdout
    (keys / "4242").write_bytes(b"")  # someone else's
    done = run("4242")
    assert (keys / "4242").exists() and "left unchanged" in done.stderr


def test_notify(mod, tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("NOTIFY_SOCKET", raising=False)
    mod.notify("READY=1")  # nothing to tell
    path = tmp_path / "notify"
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
        sock.bind(str(path))
        monkeypatch.setenv("NOTIFY_SOCKET", str(path))
        mod.notify("READY=1")
        assert sock.recv(64) == b"READY=1"
    monkeypatch.setenv("NOTIFY_SOCKET", str(tmp_path / "gone"))
    mod.notify("READY=1")
    assert "could not notify" in capsys.readouterr().err


def test_notify_to_an_abstract_socket(mod, monkeypatch):
    name = f"plinius-test-notify-{os.getpid()}"
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
        sock.bind("\0" + name)
        monkeypatch.setenv("NOTIFY_SOCKET", "@" + name)
        mod.notify("READY=1")
        assert sock.recv(64) == b"READY=1"


def test_log_also_to_syslog_when_run_as_a_program(mod, monkeypatch, capsys):
    sent = []
    monkeypatch.setattr(mod.syslog, "syslog", lambda prio, text: sent.append(text))
    mod.log("quiet")
    monkeypatch.setattr(mod, "USE_SYSLOG", True)
    mod.log("loud")
    assert sent == ["loud"] and capsys.readouterr().err == "quiet\nloud\n"


# --- Markers, mode, the greeter's choice ------------------------------------------------------

def test_markers_in_the_runtime_directory(mod, tmp_path, monkeypatch):
    assert mod.runtime_dir() == str(tmp_path / "run-user" / "plinius-login-keyring")
    assert not mod.has_marker("hold")
    mod.set_marker("hold")
    assert mod.has_marker("hold") and (tmp_path / "run-user/plinius-login-keyring").stat().st_mode & 0o777 == 0o700
    mod.clear_marker("hold")
    mod.clear_marker("hold")  # gone already: fine
    assert not mod.has_marker("hold")
    # pam_exec passes no XDG_RUNTIME_DIR
    monkeypatch.delenv("XDG_RUNTIME_DIR")
    assert mod.runtime_dir() == f"/run/user/{os.getuid()}/plinius-login-keyring"


def test_mode_file(mod, tmp_path):
    assert mod.read_mode() == "pin"  # no choice yet
    mod.write_mode("own")
    assert mod.read_mode() == "own" and (tmp_path / "config").stat().st_mode & 0o777 == 0o700
    (tmp_path / "config" / "mode").write_text("garbage\n")
    assert mod.read_mode() == "pin"


def write_setup(tmp_path, content, mode=0o600):
    d = tmp_path / "setup" / str(os.getuid())
    d.mkdir(parents=True, exist_ok=True)
    path = d / "setup"
    path.write_text(content if isinstance(content, str) else json.dumps(content))
    path.chmod(mode)
    return path


def test_read_setup_takes_the_choice_once(mod, tmp_path):
    assert mod.read_setup() is None
    path = write_setup(tmp_path, {"mode": "own", "secret": "Seven Seas"})
    assert mod.read_setup() == {"mode": "own", "secret": "Seven Seas"}
    assert not path.exists()


@pytest.mark.parametrize("content", ["not json", {"mode": "never", "secret": "x"},
                                     {"mode": "pin", "secret": ""}, {"mode": "pin", "secret": 7},
                                     ["pin", "2580"]])
def test_read_setup_ignores_what_is_no_choice(mod, tmp_path, content, capsys):
    path = write_setup(tmp_path, content)
    assert mod.read_setup() is None and not path.exists()
    assert "not a choice of the first start" in capsys.readouterr().err


def test_read_setup_refuses_a_file_others_can_read(mod, tmp_path, capsys):
    path = write_setup(tmp_path, {"mode": "pin", "secret": "2580"}, 0o644)
    assert mod.read_setup() is None and path.exists()
    assert "refusing" in capsys.readouterr().err


def test_read_setup_that_cannot_be_removed(mod, tmp_path, capsys):
    path = write_setup(tmp_path, {"mode": "pin", "secret": "2580"})
    path.parent.chmod(0o500)
    try:
        if os.access(path.parent, os.W_OK):
            pytest.skip("running with privileges that ignore modes")
        assert mod.read_setup() == {"mode": "pin", "secret": "2580"}
    finally:
        path.parent.chmod(0o700)
    assert "could not remove" in capsys.readouterr().err


# --- A fake Secret Service --------------------------------------------------------------------

class FakeSecrets:
    """Collections as {path: {"label", "locked", "password", "items": {path: item}}}."""

    def __init__(self, mod, collections, default="/"):
        self.mod, self.cols, self.default = mod, collections, default
        self.session = "/org/freedesktop/secrets/session/1"
        self.log = []
        self.create_prompt = False   # CreateItem needs a prompt
        self.delete_prompt = False   # Delete needs a prompt
        self.corrupt = None          # what get_secrets of copies returns instead
        self.wrong_attributes = False
        self.counter = 0

    secret = lambda self, value, ct="text/plain": (self.session, b"", value, ct)  # noqa: E731

    def collections(self):
        return [p for p in self.cols if p != self.mod.SESSION_COLLECTION]

    def locked(self, path):
        return self.cols[path]["locked"]

    def label(self, path):
        return self.cols[path]["label"]

    def alias(self, name):
        return self.default

    def set_alias(self, name, path):
        self.log.append(("alias", name, path))
        self.default = path

    def create(self, label, key):
        self.log.append(("create", label, key))
        path = BASE + label
        self.cols[path] = {"label": label, "locked": False, "password": key, "items": {}}
        return path

    def unlock(self, path, key):
        self.log.append(("unlock", path))
        if self.cols[path]["password"] != key:
            raise self.mod.GLib.Error("The password was invalid")
        self.cols[path]["locked"] = False

    def change(self, path, original, password):
        self.log.append(("change", path, original, password))
        if self.cols[path]["password"] != original:
            raise self.mod.GLib.Error("The password was invalid")
        self.cols[path]["password"] = password

    def items(self, path):
        return list(self.cols[path]["items"])

    def item(self, path):
        for col in self.cols.values():
            if path in col["items"]:
                return col["items"][path]
        raise KeyError(path)

    def get_secrets(self, items):
        out = {}
        for path in items:
            value = self.item(path)["secret"]
            if self.corrupt is not None and path.startswith(BASE + "login/"):
                value = self.corrupt
            # Gio unpacks "ay" as a list of ints
            out[path] = (self.session, [], list(value), self.item(path)["type"])
        return out

    def prop(self, path, interface, name):
        item = self.item(path)
        if name == "Attributes" and self.wrong_attributes and path.startswith(BASE + "login/"):
            return {**item["attributes"], "changed": "1"}
        return item[{"Label": "label", "Attributes": "attributes"}[name]]

    def call(self, path, interface, method, args=None, reply=None, timeout_ms=25000):
        self.log.append((method, path))
        if method == "CreateItem":
            if self.create_prompt:
                return "/", "/org/freedesktop/secrets/prompt/p1"
            properties, secret, replace = args.unpack()
            self.counter += 1
            item = f"{path}/{self.counter}"
            self.cols[path]["items"][item] = {
                "label": properties["org.freedesktop.Secret.Item.Label"],
                "attributes": properties["org.freedesktop.Secret.Item.Attributes"],
                "secret": bytes(secret[2]), "type": secret[3]}
            return item, "/"
        if method == "Delete":
            if self.delete_prompt:
                return ("/org/freedesktop/secrets/prompt/p2",)
            del self.cols[path]
            return ("/",)
        raise AssertionError(method)


def old_keyring(locked=False):
    return {"label": "Default keyring", "locked": locked, "password": b"user-chosen",
            "items": {BASE + "Default_keyring/1": {"label": "GOA", "attributes": {"goa-id": "acc1"},
                                                   "secret": b"dummy-secret-1", "type": "text/plain"},
                      BASE + "Default_keyring/2": {"label": "WiFi", "attributes": {"ssid": "x"},
                                                   "secret": b"\x00\xffbinary", "type": "application/octet-stream"}}}


def login(locked=True, password=DUMMY_KEY):
    return {"label": "login", "locked": locked, "password": password, "items": {}}


@pytest.fixture
def keyring_files(mod, tmp_path, monkeypatch):
    keyrings = tmp_path / "keyrings"
    keyrings.mkdir()
    (keyrings / "Default_keyring.keyring").write_bytes(b"encrypted")
    (keyrings / "login.keyring").write_bytes(b"encrypted too")
    (keyrings / "subdir").mkdir()
    monkeypatch.setattr(mod, "KEYRING_DIR", str(keyrings))
    monkeypatch.setattr(mod, "BACKUP_ROOT", str(tmp_path / "backup"))
    return tmp_path / "backup"


# --- Login keyring: create, unlock, leave alone ------------------------------------------------

def test_open_with_creates_it_when_missing(mod):
    s = FakeSecrets(mod, {mod.SESSION_COLLECTION: {"label": "session", "locked": False, "items": {}}})
    assert mod.open_with(s, PIN, create=False) is None and s.log == []
    assert mod.open_with(s, PIN) == BASE + "login"
    assert s.log == [("create", "login", PIN)]


def test_open_with_unlocks(mod):
    s = FakeSecrets(mod, {BASE + "login": login()})
    assert mod.open_with(s, DUMMY_KEY) == BASE + "login"
    assert not s.cols[BASE + "login"]["locked"]


def test_open_with_finds_it_by_label(mod):
    s = FakeSecrets(mod, {BASE + "login_1": login(locked=False)})
    assert mod.open_with(s, DUMMY_KEY) == BASE + "login_1"
    assert s.log == []


def test_open_with_never_replaces_a_keyring_with_another_password(mod, capsys):
    s = FakeSecrets(mod, {BASE + "login": login(password=b"hand-set password")})
    assert mod.open_with(s, DUMMY_KEY) is None
    assert s.cols[BASE + "login"]["locked"]
    assert [entry[0] for entry in s.log] == ["unlock"]
    assert "password does not open" in capsys.readouterr().err


# --- Moving the old default keyring ----------------------------------------------------------

def test_move_items_copies_checks_backs_up_and_removes(mod, keyring_files):
    old = BASE + "Default_keyring"
    s = FakeSecrets(mod, {old: old_keyring(), BASE + "login": login(locked=False)})
    assert mod.move_items(s, old, BASE + "login") is True
    copied = s.cols[BASE + "login"]["items"].values()
    assert sorted((i["label"], i["secret"], i["type"]) for i in copied) == [
        ("GOA", b"dummy-secret-1", "text/plain"), ("WiFi", b"\x00\xffbinary", "application/octet-stream")]
    assert old not in s.cols
    (backup,) = keyring_files.iterdir()
    assert sorted(p.name for p in backup.iterdir()) == ["Default_keyring.keyring", "login.keyring"]
    assert backup.stat().st_mode & 0o777 == 0o700


@pytest.mark.parametrize("failure", ["create_prompt", "corrupt", "wrong_attributes"])
def test_move_items_keeps_the_old_keyring_on_any_doubt(mod, keyring_files, failure):
    old = BASE + "Default_keyring"
    s = FakeSecrets(mod, {old: old_keyring(), BASE + "login": login(locked=False)})
    setattr(s, failure, b"other" if failure == "corrupt" else True)
    assert mod.move_items(s, old, BASE + "login") is False
    assert old in s.cols and len(s.cols[old]["items"]) == 2
    assert ("Delete", old) not in s.log
    assert not keyring_files.exists()  # nothing to back up: nothing was removed


def test_move_items_delete_needing_a_prompt_keeps_it(mod, keyring_files):
    old = BASE + "Default_keyring"
    s = FakeSecrets(mod, {old: old_keyring(), BASE + "login": login(locked=False)})
    s.delete_prompt = True
    assert mod.move_items(s, old, BASE + "login") is False
    assert old in s.cols
    assert len(list(keyring_files.iterdir())) == 1  # the copy of the files stays


# --- The Secrets wrapper against a fake session bus ------------------------------------------

class FakeBus:
    """call_sync answers from replies {method: (type, value)}; every call is recorded with
    its argument type and value, the reply type and the timeout."""

    def __init__(self, mod, replies):
        self.mod, self.replies = mod, dict(replies)
        self.calls = []
        self.subscriptions = []

    def call_sync(self, name, path, iface, method, args, reply_type, flags, timeout, cancel):
        assert name == self.mod.BUS_NAME and cancel is None
        key = method if method != "Get" else ("Get", path, args.unpack()[1])
        self.calls.append((path, iface, method,
                           args.get_type_string() if args is not None else None,
                           args.unpack() if args is not None else None,
                           reply_type.dup_string() if reply_type is not None else None,
                           timeout))
        answer = self.replies[key]
        if isinstance(answer, BaseException):
            raise answer
        if answer is None:
            return None
        if callable(answer):
            answer = answer()
        return self.mod.GLib.Variant(*answer)

    def signal_subscribe(self, sender, iface, member, path, arg0, flags, callback):
        self.subscriptions.append((sender, iface, member, path, callback))
        return len(self.subscriptions)


SESSION = "/org/freedesktop/secrets/session/s1"


@pytest.fixture
def bus_secrets(mod, monkeypatch):
    def make(replies):
        bus = FakeBus(mod, {"OpenSession": ("(vo)", (mod.GLib.Variant("s", ""), SESSION)),
                            **replies})
        monkeypatch.setattr(mod.Gio, "bus_get_sync", lambda kind, cancel: bus)
        secrets = mod.Secrets()
        return secrets, bus
    return make


def test_secrets_opens_a_plain_session(mod, bus_secrets):
    secrets, bus = bus_secrets({})
    assert secrets.session == SESSION and secrets.bus is bus
    (path, iface, method, sig, args, reply, timeout), = bus.calls
    assert (path, iface, method) == (mod.SERVICE_PATH, mod.SERVICE, "OpenSession")
    assert sig == "(sv)" and args == ("plain", "") and reply == "(vo)" and timeout == 25000


def test_secrets_properties_and_aliases(mod, bus_secrets):
    login_path = BASE + "login"
    secrets, bus = bus_secrets({
        ("Get", mod.SERVICE_PATH, "Collections"): ("(v)", (mod.GLib.Variant(
            "ao", [mod.SESSION_COLLECTION, login_path, BASE + "other"]),)),
        ("Get", login_path, "Locked"): ("(v)", (mod.GLib.Variant("b", True),)),
        ("Get", login_path, "Label"): ("(v)", (mod.GLib.Variant("s", "login"),)),
        ("Get", login_path, "Items"): ("(v)", (mod.GLib.Variant("ao", [login_path + "/1"]),)),
        "ReadAlias": ("(o)", (login_path,)),
        "SetAlias": None,
    })
    # The session collection (unlocked in memory, never a keyring) is no candidate
    assert secrets.collections() == [login_path, BASE + "other"]
    assert secrets.locked(login_path) is True
    assert secrets.label(login_path) == "login"
    assert secrets.items(login_path) == [login_path + "/1"]
    assert secrets.alias("default") == login_path
    assert secrets.set_alias("default", login_path) is None
    by_method = {c[2]: c for c in bus.calls}
    assert by_method["Get"][1] == mod.PROPERTIES and by_method["Get"][3] == "(ss)"
    assert bus.calls[2][4] == (mod.COLLECTION, "Locked")
    assert by_method["ReadAlias"][3:6] == ("(s)", ("default",), "(o)")
    assert by_method["SetAlias"][3:6] == ("(so)", ("default", login_path), None)


def test_secrets_create_and_unlock_with_the_master_password(mod, bus_secrets):
    secrets, bus = bus_secrets({"CreateWithMasterPassword": ("(o)", (BASE + "login",)),
                                "UnlockWithMasterPassword": None})
    assert secrets.create("login", DUMMY_KEY) == BASE + "login"
    secrets.unlock(BASE + "login", DUMMY_KEY)
    create, unlock = bus.calls[1:]
    assert create[1:4] == (mod.INTERNAL, "CreateWithMasterPassword", "(a{sv}(oayays))")
    properties, secret = create[4]
    assert properties == {"org.freedesktop.Secret.Collection.Label": "login"}
    # Gio unpacks "ay" as a list of ints
    assert secret == (SESSION, [], list(DUMMY_KEY), "text/plain")
    assert unlock[1:4] == (mod.INTERNAL, "UnlockWithMasterPassword", "(o(oayays))")
    assert unlock[4] == (BASE + "login", (SESSION, [], list(DUMMY_KEY), "text/plain"))


def test_secrets_change_with_the_master_password(mod, bus_secrets):
    secrets, bus = bus_secrets({"ChangeWithMasterPassword": None})
    secrets.change(BASE + "login", DUMMY_KEY, PIN)
    change = bus.calls[1]
    assert change[1:4] == (mod.INTERNAL, "ChangeWithMasterPassword", "(o(oayays)(oayays))")
    assert change[4] == (BASE + "login", (SESSION, [], list(DUMMY_KEY), "text/plain"),
                         (SESSION, [], list(PIN), "text/plain"))


def test_secrets_on_a_given_bus(mod):
    bus = FakeBus(mod, {"OpenSession": ("(vo)", (mod.GLib.Variant("s", ""), SESSION))})
    assert mod.Secrets(bus).bus is bus


def test_secrets_get_secrets(mod, bus_secrets):
    item = BASE + "login/1"
    secrets, bus = bus_secrets({"GetSecrets": ("(a{o(oayays)})", (
        {item: (SESSION, b"", b"dummy", "text/plain")},))})
    assert secrets.get_secrets([]) == {} and len(bus.calls) == 1  # no call for nothing
    assert secrets.get_secrets([item]) == {item: (SESSION, [], list(b"dummy"), "text/plain")}
    assert bus.calls[1][3:5] == ("(aoo)", ([item], SESSION))


def test_find_login_skips_other_keyrings(mod):
    s = FakeSecrets(mod, {BASE + "Default_keyring": old_keyring(),
                          BASE + "login_2": login(locked=False)})
    assert mod.find_login(s) == BASE + "login_2"
    assert mod.find_login(FakeSecrets(mod, {BASE + "Default_keyring": old_keyring()})) is None


# --- Waiting for the user to unlock the old keyring once -------------------------------------

class WaitingSecrets(FakeSecrets):
    """FakeSecrets with a bus that records signal subscriptions (main loop is GLib's own)."""

    def __init__(self, mod, collections):
        super().__init__(mod, collections)
        self.bus = FakeBus(mod, {})
        self.fail = False

    def collections(self):
        if self.fail:
            raise self.mod.GLib.Error("Secret Service gone")
        return super().collections()


def emit_later(mod, secrets, change):
    """After the loop started: change the keyring, then gnome-keyring's signal arrives."""
    def fire():
        change()
        for _sender, _iface, _member, _path, callback in secrets.bus.subscriptions[:1]:
            callback(None, ":1.5", mod.SERVICE_PATH, mod.SERVICE, "CollectionChanged", None)
        return False
    mod.GLib.timeout_add(10, fire)
    # A test never hangs: the loop is ended after 5 s whatever happens
    guard = mod.GLib.timeout_add_seconds(5, lambda: pytest.fail("loop did not end"))
    return guard


def test_wait_until_open_returns_at_once_for_an_open_keyring(mod):
    old = BASE + "Default_keyring"
    s = WaitingSecrets(mod, {old: old_keyring(locked=False)})
    assert mod.wait_until_open(s, old) is True
    assert [sub[2] for sub in s.bus.subscriptions] == ["CollectionChanged", "CollectionDeleted"]
    assert all(sub[:2] == (mod.BUS_NAME, mod.SERVICE) for sub in s.bus.subscriptions)


def test_wait_until_open_waits_for_the_unlock(mod):
    old = BASE + "Default_keyring"
    s = WaitingSecrets(mod, {old: old_keyring(locked=True)})
    guard = emit_later(mod, s, lambda: s.cols[old].update(locked=False))
    try:
        assert mod.wait_until_open(s, old) is True
    finally:
        mod.GLib.source_remove(guard)


def test_wait_until_open_ends_when_the_keyring_is_deleted(mod):
    old = BASE + "Default_keyring"
    s = WaitingSecrets(mod, {old: old_keyring(locked=True)})
    guard = emit_later(mod, s, lambda: s.cols.pop(old))
    try:
        assert mod.wait_until_open(s, old) is False
    finally:
        mod.GLib.source_remove(guard)


def test_wait_until_open_ends_when_the_service_goes_away(mod, capsys):
    old = BASE + "Default_keyring"
    s = WaitingSecrets(mod, {old: old_keyring(locked=True)})

    def gone():
        s.fail = True
    guard = emit_later(mod, s, gone)
    try:
        assert mod.wait_until_open(s, old) is False
    finally:
        mod.GLib.source_remove(guard)
    assert "keyring went away while waiting: Secret Service gone" in capsys.readouterr().err


def test_wait_until_open_for_a_keyring_already_gone(mod):
    s = WaitingSecrets(mod, {})
    assert mod.wait_until_open(s, BASE + "Default_keyring") is False


# --- The session start -----------------------------------------------------------------------

@pytest.fixture
def session(mod, key_dir, keyring_files, monkeypatch):
    notified = []
    monkeypatch.setattr(mod, "notify", notified.append)
    state = {"secrets": None, "waited": [], "held": 0, "notified": notified, "opened": True}

    def wait(secrets, collection):
        state["waited"].append(collection)
        secrets.cols[collection]["locked"] = not state["opened"]
        return state["opened"]
    monkeypatch.setattr(mod, "wait_until_open", wait)

    def hold(bus):
        assert mod.has_marker("hold") and notified[-1] == "READY=1"
        state["held"] += 1
    monkeypatch.setattr(mod, "hold_until_unlocked", hold)

    def run(collections, default="/"):
        s = state["secrets"] = (FakeSecrets(mod, collections, default)
                                if not isinstance(collections, BaseException) else None)

        def factory():
            if isinstance(collections, BaseException):
                raise collections
            return s
        monkeypatch.setattr(mod, "Secrets", factory)
        return mod.session(system_bus=object()), s
    state["run"] = run
    return state


def test_session_first_start_creates_the_keyring_with_the_chosen_password(mod, session, tmp_path):
    write_setup(tmp_path, {"mode": "own", "secret": "Seven Seas"})
    code, s = session["run"]({})
    assert code == 0 and session["notified"] == ["READY=1"] and session["held"] == 0
    assert s.cols[BASE + "login"]["password"] == "Seven Seas" and s.default == BASE + "login"
    assert mod.read_mode() == "own"


def test_session_first_start_gives_a_keyring_of_the_device_key_the_choice(mod, session, key_dir,
                                                                         tmp_path):
    write_key(key_dir)
    write_setup(tmp_path, {"mode": "pin", "secret": "2580"})
    code, s = session["run"]({BASE + "login": login(locked=False)}, default=BASE + "login")
    assert code == 0 and s.cols[BASE + "login"]["password"] == "2580"
    assert key_dir.read_bytes() == b"" and mod.read_mode() == "pin"


@pytest.mark.parametrize("with_key", [True, False])
def test_session_first_start_keeps_a_keyring_with_another_password(mod, session, key_dir, tmp_path,
                                                                  with_key, capsys):
    # A home directory brought along: its keyring and its password stay
    if with_key:
        write_key(key_dir)
    write_setup(tmp_path, {"mode": "own", "secret": "Seven Seas"})
    code, s = session["run"]({BASE + "login": login(password=b"brought along")})
    assert code == 0 and s.cols[BASE + "login"]["password"] == b"brought along"
    assert mod.read_mode() == "pin"  # nothing written
    assert "exists with another password" in capsys.readouterr().err


def test_session_opens_a_keyring_of_version_0_1_until_the_first_pin(mod, session, key_dir):
    write_key(key_dir)
    cols = {BASE + "login": login(), BASE + "Default_keyring": old_keyring()}
    code, s = session["run"](cols, default=BASE + "Default_keyring")
    assert code == 0 and session["notified"] == ["READY=1"] and session["held"] == 0
    assert not s.cols[BASE + "login"]["locked"] and mod.has_marker("migrate")
    assert not mod.has_marker("hold")
    # The old default keyring of before 0.1 is still taken over
    assert s.default == BASE + "login" and BASE + "Default_keyring" not in s.cols


def test_session_moves_a_locked_old_default_once_it_is_open(mod, session, key_dir):
    write_key(key_dir)
    cols = {BASE + "login": login(), BASE + "Default_keyring": old_keyring(locked=True)}
    code, s = session["run"](cols, default=BASE + "Default_keyring")
    assert code == 0 and session["waited"] == [BASE + "Default_keyring"]
    assert BASE + "Default_keyring" not in s.cols


def test_session_old_default_that_stays_locked(mod, session, key_dir, capsys):
    write_key(key_dir)
    session["opened"] = False
    cols = {BASE + "login": login(), BASE + "Default_keyring": old_keyring(locked=True)}
    code, s = session["run"](cols, default=BASE + "Default_keyring")
    assert code == 0 and BASE + "Default_keyring" in s.cols
    assert "stayed locked; nothing moved" in capsys.readouterr().err


def test_session_with_login_already_the_default(mod, session, key_dir):
    write_key(key_dir)
    code, s = session["run"]({BASE + "login": login()}, default=BASE + "login")
    assert code == 0 and not any(e[0] == "alias" for e in s.log)


def test_session_never_touches_the_session_collection(mod, session, key_dir):
    write_key(key_dir)
    cols = {BASE + "login": login(), mod.SESSION_COLLECTION: {"label": "session", "locked": False,
                                                              "items": {}}}
    code, s = session["run"](cols, default=mod.SESSION_COLLECTION)
    assert code == 0 and mod.SESSION_COLLECTION in s.cols
    assert not any(e[0] in ("Delete", "CreateItem") for e in s.log)


def test_session_failed_backup_keeps_the_old_keyring(mod, session, key_dir, keyring_files,
                                                     monkeypatch):
    write_key(key_dir)
    monkeypatch.setattr(mod, "KEYRING_DIR", str(keyring_files.parent / "no-such-dir"))
    cols = {BASE + "login": login(), BASE + "Default_keyring": old_keyring()}
    code, s = session["run"](cols, default=BASE + "Default_keyring")
    assert code == 1 and BASE + "Default_keyring" in s.cols


def test_session_holds_prompts_of_a_locked_keyring(mod, session, key_dir):
    # Mode pin or own, or a device key that no longer opens it: prompts wait for the lock screen
    code, s = session["run"]({BASE + "login": login(password=PIN)})
    assert code == 0 and session["held"] == 1 and s.cols[BASE + "login"]["locked"]
    write_key(key_dir)
    code, s = session["run"]({BASE + "login": login(password=PIN)})
    assert code == 0 and session["held"] == 2 and not mod.has_marker("migrate")


def test_session_without_a_keyring_yet(mod, session, key_dir, capsys):
    code, s = session["run"]({})
    assert code == 0 and session["held"] == 1 and s.log == []
    write_key(key_dir)
    session["run"]({})
    assert "the lock screen's PIN creates it" in capsys.readouterr().err


def test_session_with_the_keyring_open_already(mod, session):
    code, s = session["run"]({BASE + "login": login(locked=False)})
    assert code == 0 and session["held"] == 0 and session["notified"] == ["READY=1"]


def test_session_without_secret_service(mod, session):
    code, _s = session["run"](mod.GLib.Error("org.freedesktop.DBus.Error.ServiceUnknown"))
    assert code == 1 and session["notified"] == ["READY=1"] and session["held"] == 0


# --- The hold until the lock screen is unlocked ----------------------------------------------

USER = "/org/freedesktop/login1/user/_1000"
SEAT_SESSION = "/org/freedesktop/login1/session/_31"


class Logind:
    """The system bus as far as logind goes: GetUser, User.Display, Session.LockedHint."""

    def __init__(self, mod, locked=True, display=SEAT_SESSION, fail=None):
        self.mod, self.locked, self.display, self.fail = mod, locked, display, fail
        self.callbacks = []

    def call_sync(self, name, path, iface, method, args, reply_type, flags, timeout, cancel):
        V = self.mod.GLib.Variant
        if self.fail == method:
            raise self.mod.GLib.Error("gone")
        if method == "GetUser":
            return V("(o)", (USER,))
        prop = args.unpack()[1]
        if prop == "Display":
            return V("(v)", (V("(so)", ("31", self.display)),))
        if self.fail == "LockedHint":
            raise self.mod.GLib.Error("session gone")
        return V("(v)", (V("b", self.locked),))

    def signal_subscribe(self, sender, iface, member, path, arg0, flags, callback):
        assert (sender, member, path) == (self.mod.LOGIN1, "PropertiesChanged", SEAT_SESSION)
        self.callbacks.append(callback)

    def change(self, locked):
        self.locked = locked
        for callback in self.callbacks:
            callback(None, ":1.2", SEAT_SESSION, self.mod.PROPERTIES, "PropertiesChanged", None)


def run_hold(mod, bus, steps, grace=0, no_lock=30):
    """hold_until_unlocked with steps [(ms, callable)] fired from its main loop."""
    mod.set_marker("hold")
    for ms, step in steps:
        mod.GLib.timeout_add(ms, lambda s=step: (s(), False)[1])
    # A test never hangs: the hold ends after 5 s whatever happens
    guard = mod.GLib.timeout_add_seconds(5, lambda: (mod.clear_marker("hold"), False)[1])
    mod.hold_until_unlocked(bus, grace=grace, no_lock=no_lock)
    mod.GLib.source_remove(guard)


def test_hold_ends_after_the_first_unlock(mod, capsys):
    bus = Logind(mod, locked=False)
    run_hold(mod, bus, [(20, lambda: bus.change(True)), (40, lambda: bus.change(False))])
    assert not mod.has_marker("hold")
    assert "unlock prompts go ahead: the lock screen was unlocked" in capsys.readouterr().err


def test_hold_waits_for_the_lock_before_the_unlock(mod, capsys):
    # Unlocked at first (Phosh locks a little later), locked again before the grace ends
    bus = Logind(mod, locked=False)
    run_hold(mod, bus, [(20, lambda: bus.change(False)), (40, lambda: bus.change(True)),
                        (60, lambda: bus.change(False)), (70, lambda: bus.change(True))], grace=0)
    assert not mod.has_marker("hold")


def test_hold_unlocked_twice_within_the_grace(mod, capsys):
    # Locked again and unlocked again before the grace ended: the grace starts anew, once
    bus = Logind(mod, locked=True)
    run_hold(mod, bus, [(20, lambda: bus.change(False)), (40, lambda: bus.change(True)),
                        (60, lambda: bus.change(False))], grace=1)
    assert capsys.readouterr().err.count("go ahead") == 1


def test_hold_ends_when_lock_screen_removes_it(mod, capsys):
    bus = Logind(mod, locked=True)
    run_hold(mod, bus, [(20, lambda: mod.clear_marker("hold"))])
    assert "go ahead" not in capsys.readouterr().err


def test_hold_ends_without_a_lock(mod, capsys):
    bus = Logind(mod, locked=False)
    run_hold(mod, bus, [], no_lock=0)
    assert "the lock screen never locked" in capsys.readouterr().err


@pytest.mark.parametrize("fail,display", [("GetUser", SEAT_SESSION), (None, "/")])
def test_hold_without_a_session(mod, fail, display, capsys):
    bus = Logind(mod, display=display, fail=fail)
    run_hold(mod, bus, [], no_lock=0)
    assert not bus.callbacks and "never locked" in capsys.readouterr().err


def test_hold_when_the_session_goes_away(mod, capsys):
    bus = Logind(mod, fail="LockedHint")
    run_hold(mod, bus, [])
    err = capsys.readouterr().err
    assert "session went away: session gone" in err and "go ahead: no session" in err


def test_hold_already_gone(mod):
    bus = Logind(mod)
    mod.GLib.timeout_add(1, lambda: (mod.clear_marker("hold"), False)[1])
    mod.set_marker("hold")
    mod.clear_marker("hold")
    mod.hold_until_unlocked(bus, grace=0, no_lock=30)


# --- The lock screen -------------------------------------------------------------------------

class Stream:
    def __init__(self, data):
        self.data = data

    def read(self, limit):
        return self.data[:limit]


def test_read_secret(mod):
    assert mod.read_secret(Stream(b"2580\0")) == PIN
    assert mod.read_secret(Stream(b"Seven Seas ")) == b"Seven Seas "
    assert mod.read_secret(Stream(b"x" * (mod.SECRET_MAX + 1))) == b""


@pytest.fixture
def lock(mod, monkeypatch):
    state = {}

    def run(collections, method="pin", secret=PIN + b"\0", default="/"):
        s = state["secrets"] = (FakeSecrets(mod, collections, default)
                                if not isinstance(collections, BaseException) else None)

        def factory():
            if isinstance(collections, BaseException):
                raise collections
            return s
        monkeypatch.setattr(mod, "Secrets", factory)
        mod.set_marker("hold")
        return mod.lock_screen(method, Stream(secret)), s
    return run


def test_lock_screen_pin_opens_the_keyring(mod, lock):
    code, s = lock({BASE + "login": login(password=PIN)}, default=BASE + "login")
    assert code == 0 and not s.cols[BASE + "login"]["locked"] and not mod.has_marker("hold")


def test_lock_screen_pin_creates_a_missing_keyring(mod, lock):
    code, s = lock({})
    assert code == 0 and s.cols[BASE + "login"]["password"] == PIN and s.default == BASE + "login"


def test_lock_screen_wrong_pin_for_the_keyring(mod, lock, capsys):
    # A PIN changed without passwd: the keyring stays locked, prompts go ahead
    code, s = lock({BASE + "login": login(password=b"1111")})
    assert code == 0 and s.cols[BASE + "login"]["locked"] and not mod.has_marker("hold")


def test_lock_screen_own_password_is_left_to_its_prompt(mod, lock):
    mod.write_mode("own")
    code, s = lock({BASE + "login": login(password=b"Seven Seas")})
    assert code == 0 and s.log == [] and not mod.has_marker("hold")


def keyring_file(tmp_path, hash_byte, name="login.keyring"):
    """A keyring file's start: header, major, minor, crypto, hash byte, then dummy bytes."""
    d = tmp_path / "keyrings"
    d.mkdir(exist_ok=True)
    (d / name).write_bytes(b"GnomeKeyring\n\r\0\n" + bytes([0, 0, 0, hash_byte]) + b"x" * 40)
    return d / name


def test_lock_screen_writes_an_old_keyring_anew_with_scrypt(mod, lock, tmp_path):
    """A keyring file with SHA-256 rounds gets the same PIN once more: gnome-keyring writes it
    anew, with scrypt (gnome-keyring-plinius 0003)."""
    keyring_file(tmp_path, 0)
    code, s = lock({BASE + "login": login(password=PIN)})
    assert code == 0 and ("change", BASE + "login", PIN, PIN) in s.log
    assert s.cols[BASE + "login"]["password"] == PIN


@pytest.mark.parametrize("content", ["scrypt", "short", "other", "missing", "link", "dir"])
def test_lock_screen_leaves_other_files_alone(mod, lock, tmp_path, content):
    """Already scrypt, not a keyring file, too short, missing, a link or a folder: no change."""
    d = tmp_path / "keyrings"
    if content == "scrypt":
        keyring_file(tmp_path, 1)
    elif content == "short":
        d.mkdir()
        (d / "login.keyring").write_bytes(b"GnomeKeyring\n\r\0\n\0\0\0")
    elif content == "other":
        d.mkdir()
        (d / "login.keyring").write_bytes(b"[keyring]\ndisplay-name=login\n" + b"\0" * 20)
    elif content == "link":
        target = keyring_file(tmp_path, 0, "elsewhere.keyring")
        (d / "login.keyring").symlink_to(target)
    elif content == "dir":
        (d / "login.keyring").mkdir(parents=True)
    code, s = lock({BASE + "login": login(password=PIN)})
    assert code == 0 and not any(entry[0] == "change" for entry in s.log)


def test_lock_screen_keeps_going_when_writing_anew_fails(mod, lock, tmp_path, monkeypatch,
                                                         capsys):
    keyring_file(tmp_path, 0)

    def refuse(self, path, original, password):
        raise mod.GLib.Error("busy")
    monkeypatch.setattr(FakeSecrets, "change", refuse)
    code, s = lock({BASE + "login": login(password=PIN)})
    assert code == 0 and not s.cols[BASE + "login"]["locked"] and not mod.has_marker("hold")
    assert "could not write" in capsys.readouterr().err


def test_lock_screen_does_not_rewrite_a_keyring_it_could_not_open(mod, lock, tmp_path):
    keyring_file(tmp_path, 0)
    code, s = lock({BASE + "login": login(password=b"1111")})
    assert code == 0 and not any(entry[0] == "change" for entry in s.log)


@pytest.mark.parametrize("method,secret", [("pattern", b""), ("pin", b"")])
def test_lock_screen_without_a_pin(mod, lock, method, secret):
    code, s = lock({BASE + "login": login(password=PIN)}, method=method, secret=secret)
    assert code == 0 and s.log == [] and not mod.has_marker("hold")


def test_lock_screen_moves_version_0_1_to_the_pin(mod, lock, key_dir):
    write_key(key_dir)
    mod.set_marker("migrate")
    code, s = lock({BASE + "login": login(locked=False)})
    assert code == 0 and s.cols[BASE + "login"]["password"] == PIN
    assert key_dir.read_bytes() == b"" and mod.read_mode() == "pin"
    assert not mod.has_marker("migrate") and not mod.has_marker("hold")
    (title, body), = TOLD
    assert title == "Password Store" and "PIN" in body and "Settings" in body


@pytest.mark.parametrize("with_key,cols", [
    (False, {BASE + "login": None}), (True, {}), (True, {BASE + "login": b"changed elsewhere"})])
def test_lock_screen_move_that_cannot_happen(mod, lock, key_dir, with_key, cols, capsys):
    if with_key:
        write_key(key_dir)
    cols = {path: login(locked=False, password=pw or DUMMY_KEY) for path, pw in cols.items()}
    mod.set_marker("migrate")
    code, s = lock(cols)
    # Tried once: the marker goes, nothing is lost
    assert code == 0 and not mod.has_marker("migrate") and TOLD == []
    assert all(c["password"] != PIN for c in s.cols.values())


def test_lock_screen_without_secret_service(mod, lock, capsys):
    code, _s = lock(mod.GLib.Error("gone"))
    assert code == 1 and not mod.has_marker("hold")
    assert "Secret Service unavailable: gone" in capsys.readouterr().err


def test_tell_sends_a_notification(mod, monkeypatch, capsys):
    real = load_script(SCRIPT, "plinius_login_keyring_tell")
    calls = []

    class Bus:
        def call_sync(self, *args):
            calls.append(args)
            if len(calls) > 1:
                raise real.GLib.Error("no notification daemon")
    monkeypatch.setattr(real.Gio, "bus_get_sync", lambda kind, cancel: Bus())
    real.tell("Title", "Body")
    (name, path, iface, method, args, *_rest), = calls
    assert method == "Notify" and args.unpack()[3:5] == ("Title", "Body")
    real.tell("Title", "Body")
    assert "could not show a notification: no notification daemon" in capsys.readouterr().err


# --- The mode for Settings -------------------------------------------------------------------

def request(current, new):
    return Stream(json.dumps({"current": current, "new": new}).encode())


@pytest.fixture
def settings(mod, monkeypatch):
    state = {"pin_right": True}
    monkeypatch.setattr(mod, "pin_is_right", lambda pin: state["pin_right"])

    def run(collections, mode, stream):
        s = (FakeSecrets(mod, collections, BASE + "login")
             if not isinstance(collections, BaseException) else None)

        def factory():
            if isinstance(collections, BaseException):
                raise collections
            return s
        monkeypatch.setattr(mod, "Secrets", factory)
        return mod.set_mode(mode, stream), s
    state["run"] = run
    return state


def test_set_mode_own_password(mod, settings):
    code, s = settings["run"]({BASE + "login": login(password=PIN)}, "own", request("2580", "North Wind"))
    assert code == 0 and s.cols[BASE + "login"]["password"] == b"North Wind"
    assert mod.read_mode() == "own"


def test_set_mode_back_to_the_pin(mod, settings):
    mod.write_mode("own")
    code, s = settings["run"]({BASE + "login": login(password=b"North Wind")}, "pin",
                              request("North Wind", "2580"))
    assert code == 0 and s.cols[BASE + "login"]["password"] == PIN and mod.read_mode() == "pin"


def test_set_mode_wrong_current_password(mod, settings, capsys):
    code, s = settings["run"]({BASE + "login": login(password=PIN)}, "own", request("1111", "North Wind"))
    assert code == 3 and s.cols[BASE + "login"]["password"] == PIN and mod.read_mode() == "pin"
    assert "changing" in capsys.readouterr().err


def test_set_mode_wrong_pin(mod, settings):
    settings["pin_right"] = False
    mod.write_mode("own")
    code, s = settings["run"]({BASE + "login": login(password=b"North Wind")}, "pin",
                              request("North Wind", "1111"))
    assert code == 4 and s.log == [] and mod.read_mode() == "own"


def test_set_mode_without_a_keyring_creates_it(mod, settings):
    code, s = settings["run"]({}, "own", request("", "North Wind"))
    assert code == 0 and s.cols[BASE + "login"]["password"] == b"North Wind"


@pytest.mark.parametrize("text", [b"not json", b"[]", b'{"current": "x"}', b'{"current": 1, "new": "x"}',
                                  b'{"current": "x", "new": ""}'])
def test_set_mode_bad_request(mod, settings, text, capsys):
    code, _s = settings["run"]({}, "own", Stream(text))
    assert code == 2 and "bad request" in capsys.readouterr().err


def test_set_mode_without_secret_service(mod, settings):
    code, _s = settings["run"](mod.GLib.Error("gone"), "own", request("2580", "North Wind"))
    assert code == 5 and mod.read_mode() == "pin"


class Run:
    """subprocess.run for pin_is_right: exit codes by program, OSError for a missing one."""

    def __init__(self, codes):
        self.codes, self.calls = codes, []

    def __call__(self, cmd, input, capture_output):
        self.calls.append((cmd, input))
        code = self.codes[os.path.basename(cmd[0])]
        if code is None:
            raise OSError("missing")
        return types.SimpleNamespace(returncode=code)


@pytest.mark.parametrize("pinguard,chkpwd,right", [
    (0, None, True), (1, None, False), (2, None, False),  # pinguard decides (2: a wait runs)
    (3, 0, True), (3, 1, False), (None, 0, True), (None, None, False)])
def test_pin_is_right(mod, monkeypatch, pinguard, chkpwd, right, capsys):
    real = load_script(SCRIPT, "plinius_login_keyring_pin")
    run = Run({"no-pinguard": pinguard, "no-chkpwd": chkpwd})
    monkeypatch.setattr(real, "PINGUARD_CHECK", "/x/no-pinguard")
    monkeypatch.setattr(real, "UNIX_CHKPWD", "/x/no-chkpwd")
    monkeypatch.setattr(real.subprocess, "run", run)
    assert real.pin_is_right(PIN) is right
    assert run.calls[0] == (["/x/no-pinguard"], PIN + b"\0")
    if pinguard in (3, None):
        name = real.pwd.getpwuid(os.getuid()).pw_name
        assert run.calls[1] == (["/x/no-chkpwd", name, "nonull"], PIN + b"\0")
    if pinguard is None and chkpwd is None:
        assert "cannot check the PIN" in capsys.readouterr().err


# --- The program -----------------------------------------------------------------------------

def test_main_commands(mod, monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(mod, "session", lambda: calls.append("session") or 0)
    monkeypatch.setattr(mod, "lock_screen", lambda method, stream: calls.append(("lock", method)) or 0)
    monkeypatch.setattr(mod, "set_mode", lambda mode, stream: calls.append(("mode", mode)) or 3)
    assert mod.main(["session"]) == 0
    assert mod.main(["lock-screen", "pattern"]) == 0
    assert mod.main(["mode", "own"]) == 3
    mod.write_mode("own")
    assert mod.main(["mode"]) == 0 and capsys.readouterr().out == "own\n"
    assert calls == ["session", ("lock", "pattern"), ("mode", "own")]
    for wrong in ([], ["lock-screen", "face"], ["mode", "never"], ["unlock"]):
        assert mod.main(wrong) == 2
    assert "usage" in capsys.readouterr().err


def test_as_a_program(monkeypatch, capsys):
    import runpy
    import sys
    monkeypatch.setattr(sys, "argv", [str(SCRIPT)])
    with pytest.raises(SystemExit) as exit_:
        runpy.run_path(str(SCRIPT), run_name="__main__")
    assert exit_.value.code == 2 and "usage" in capsys.readouterr().err


# --- lock-screen-hook (pam_exec) -------------------------------------------------------------

def test_hook_reads_the_pin_and_returns_at_once(tmp_path):
    # Without markers (none in this test's runtime directory) it only reads stdin to the end
    marker_dir = f"/run/user/{os.getuid()}/plinius-login-keyring"
    if os.path.exists(marker_dir):
        pytest.skip("this machine has a session with the Password Store")
    for args in (["pin"], ["pattern"], ["face"], []):
        done = subprocess.run([str(DIR / "lock-screen-hook"), *args], input=b"2580\0",
                              capture_output=True, timeout=10)
        assert done.returncode == 0 and done.stdout == b"" and done.stderr == b""


def test_hook_is_listed_after_the_pin_and_the_pattern():
    """/etc/pam.d/phosh: simulated with Linux-PAM's rules, the hook only runs after a right PIN
    (with the PIN) or a right pattern, and the result is the same as before it was there."""
    rule = re.compile(r"^(auth)\s+(\[[^]]*\]|\S+)\s+(\S+)\s*(.*)$")
    lines = [list(rule.match(line).groups())
             for line in (PKG / "phosh-plinius" / "phosh.pam").read_text().splitlines()
             if line.startswith("auth")]

    def controls(text):
        if text.startswith("["):
            return dict(pair.split("=") for pair in text[1:-1].split())
        return {"optional": {"success": "ok", "default": "ignore"},
                "sufficient": {"success": "done", "default": "ignore"},
                "include": None}[text]

    def simulate(results):
        """results: module -> return ("success", "auth_err", "ignore", "authinfo_unavail").
        Returns (final result, modules run, hook arguments)."""
        state, ran, hooks, i = None, [], [], 0
        while i < len(lines):
            _type, control, module, args = lines[i]
            if control == "include":
                return ("fallback", ran, hooks)
            ran.append(module)
            if module == "pam_exec.so":
                hooks.append(args.split()[-1] + (" with PIN" if "expose_authtok" in args else ""))
                ret = "success"
            elif module == "pam_permit.so":
                ret = "success"
            else:
                ret = results[module]
            c = controls(control)
            action = c.get(ret, c.get("default"))
            if action == "die":
                return ("fail", ran, hooks)
            if action in ("ok", "done"):
                state = state or ret
                if action == "done":
                    return (state, ran, hooks)
            elif action not in ("ignore",):
                i += int(action)
            i += 1
        return (state, ran, hooks)

    pattern, pinguard = "pam_plinius_pattern.so", "pam_plinius_pinguard.so"
    # A right pattern: the pattern hook, then done
    assert simulate({pattern: "success"})[0::2] == ("success", ["pattern"])
    # A wrong pattern (or a PIN while a pattern is set): refused, no hook
    assert simulate({pattern: "auth_err"})[0::2] == ("fail", [])
    # No pattern, a right PIN: the hook gets the PIN
    assert simulate({pattern: "ignore", pinguard: "success"})[0::2] == ("success", ["pin with PIN"])
    # A wrong PIN: refused, no hook
    assert simulate({pattern: "ignore", pinguard: "auth_err"})[0::2] == ("fail", [])
    # Without plinius-pinguard: pam_unix as before, no hook
    for missing in ("authinfo_unavail", "ignore", "module_unknown"):
        assert simulate({pattern: "ignore", pinguard: missing})[0::2] == ("fallback", [])


def test_gnome_keyring_waits_for_the_same_marker(mod):
    """gnome-keyring-plinius holds unlock prompts while this program's "hold" exists."""
    patch = (PKG / "gnome-keyring-plinius" /
             "0002-secret-unlock-Wait-for-the-lock-screen-instead-of-pr.patch").read_text()
    assert ('g_build_filename (g_get_user_runtime_dir (), "plinius-login-keyring", "hold", NULL)'
            in patch)
    assert mod.marker("hold").endswith("/plinius-login-keyring/hold")
    pkgbuild = (PKG / "gnome-keyring-plinius" / "PKGBUILD").read_text()
    assert "replaces=(gnome-keyring)" in pkgbuild
    assert "gnome-keyring-plinius" in (DIR / "PKGBUILD").read_text()


# --- The install script: pam_gnome_keyring in /etc/pam.d/passwd -------------------------------

PASSWD = ("#%PAM-1.0\nauth\t\tinclude\t\tsystem-auth\naccount\t\tinclude\t\tsystem-auth\n"
          "password\trequisite\tpam_plinius_crypt.so\npassword\tinclude\t\tsystem-auth\n"
          "password\toptional\tpam_plinius_secstate.so\n")


def install_script(tmp_path, *calls):
    f = tmp_path / "passwd"
    script = (DIR / "plinius-login-keyring.install").read_text().replace("/etc/pam.d/passwd", str(f))
    (tmp_path / "install.sh").write_text(script + "\n" + "\n".join(calls) + "\n")
    subprocess.run(["bash", str(tmp_path / "install.sh")], check=True)
    return f


def test_install_lists_pam_gnome_keyring_after_the_password_stack(tmp_path):
    (tmp_path / "passwd").write_text(PASSWD)
    f = install_script(tmp_path, "post_install", "post_upgrade")
    lines = f.read_text().splitlines()
    i = lines.index("password\tinclude\t\tsystem-auth")
    assert lines[i + 1].startswith("# plinius-login-keyring")
    assert lines[i + 2] == "password\toptional\tpam_gnome_keyring.so"
    assert f.read_text().count("pam_gnome_keyring") == 1
    install_script(tmp_path, "pre_remove")
    assert f.read_text() == PASSWD


def test_install_without_a_system_auth_line_or_file(tmp_path):
    (tmp_path / "passwd").write_text("password\trequired\tpam_unix.so\n")
    f = install_script(tmp_path, "post_install")
    assert f.read_text().splitlines()[-1] == "password\toptional\tpam_gnome_keyring.so"
    f.unlink()
    install_script(tmp_path, "post_install", "pre_remove")
    assert not f.exists()

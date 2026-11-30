# plinius-dos-installer's sandbox for games (sandbox.py, plinius-game-sandbox): the Wayland socket
# of a security context, made with a fake compositor that speaks the wire protocol; bubblewrap's
# command line; the real bubblewrap around a probe that reports what it sees inside (home folder,
# network, D-Bus, devices, the socket); the folders ScummVM's games may use, from scummvm.ini.
#
# HOME and XDG_RUNTIME_DIR point into tmp_path; nothing reaches the desktop of the person running
# the tests.

import array
import importlib.util
import json
import os
import runpy
import select
import socket
import struct
import subprocess
import sys
import threading
import types
from pathlib import Path

import pytest

from conftest import PKG

DOS = PKG / "plinius-dos-installer"
SECURITY_CONTEXT = "wp_security_context_manager_v1"


@pytest.fixture(scope="module")
def sb():
    spec = importlib.util.spec_from_file_location("plinius_game_sandbox", DOS / "sandbox.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def env(tmp_path, monkeypatch):
    """A home folder and a runtime folder of their own below tmp_path."""
    h = tmp_path / "home"
    run = tmp_path / "run"
    h.mkdir()
    run.mkdir(mode=0o700)
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(run))
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-test")
    for var in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME"):
        monkeypatch.delenv(var, raising=False)
    return types.SimpleNamespace(home=h, run=run)


# ----- a compositor that knows the registry and security contexts -----

def u32(n):
    return struct.pack("=I", n)


def string(text):
    data = text.encode() + b"\0"
    return u32(len(data)) + data + b"\0" * (-len(data) % 4)


def unstring(body, offset):
    length, = struct.unpack_from("=I", body, offset)
    text = body[offset + 4:offset + 4 + length - 1].decode()
    return text, offset + 4 + length + (-length % 4)


class Compositor:
    """Accepts one client on $XDG_RUNTIME_DIR/wayland-test and answers it. With a security
    context it then serves the context's socket (b"hello" to each client) and notes when the
    pipe's other end is closed."""

    def __init__(self, run, offer=True, fail_commit=False, drop=False, mute=False, garble=False):
        self.offer, self.fail_commit, self.drop = offer, fail_commit, drop
        # mute: no answer after commit; garble: a message shorter than its header
        self.mute, self.garble = mute, garble
        self.requests = []
        self.strings = {}
        self.listen_fd = self.close_fd = None
        self.closed = threading.Event()
        self.served = 0
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(str(run / "wayland-test"))
        self.sock.listen(1)
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _send(self, conn, obj, opcode, payload=b""):
        conn.sendall(u32(obj) + u32((8 + len(payload)) << 16 | opcode) + payload)

    def _serve(self):
        conn, _ = self.sock.accept()
        buf, fds = b"", []
        registry = manager = context = None
        while True:
            data, anc, _flags, _addr = conn.recvmsg(65536, socket.CMSG_SPACE(16 * 4))
            for level, kind, raw in anc:
                if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
                    a = array.array("i")
                    a.frombytes(raw[:len(raw) - len(raw) % a.itemsize])
                    fds += list(a)
            if not data:
                break
            buf += data
            while len(buf) >= 8:
                obj, word = struct.unpack_from("=II", buf)
                size, opcode = word >> 16, word & 0xffff
                if len(buf) < size:
                    break
                body, buf = buf[8:size], buf[size:]
                self.requests.append((obj, opcode))
                if obj == 1 and opcode == 1:
                    registry, = struct.unpack("=I", body)
                    if self.drop:
                        conn.close()
                        return
                    if self.garble:
                        conn.sendall(u32(registry) + u32(4 << 16))
                        return self._done(conn)
                    self._send(conn, registry, 0, u32(1) + string("wl_compositor") + u32(6))
                    if self.offer:
                        self._send(conn, registry, 0, u32(7) + string(SECURITY_CONTEXT) + u32(1))
                elif obj == 1 and opcode == 0:
                    callback, = struct.unpack("=I", body)
                    if not (self.mute and self.listen_fd is not None):
                        self._send(conn, callback, 0, u32(0))
                elif obj == registry and opcode == 0:
                    name, = struct.unpack_from("=I", body)
                    interface, offset = unstring(body, 4)
                    version, manager = struct.unpack_from("=II", body, offset)
                    self.bound = (name, interface, version)
                elif obj == manager and opcode == 1:
                    context, = struct.unpack("=I", body)
                    self.listen_fd, self.close_fd = fds[:2]
                    fds = fds[2:]
                elif obj == context and opcode in (1, 2, 3):
                    self.strings[opcode] = unstring(body, 0)[0]
                elif obj == context and opcode == 4 and self.fail_commit:
                    # As libwayland does: the error, then the client is cut off
                    self._send(conn, 1, 0, u32(context) + u32(1) + string("already committed"))
                    return self._done(conn)
        self._done(conn)

    def _done(self, conn):
        conn.close()
        if self.listen_fd is not None:
            threading.Thread(target=self._listen, daemon=True).start()

    def _listen(self):
        poll = select.poll()
        poll.register(self.listen_fd, select.POLLIN)
        poll.register(self.close_fd, select.POLLIN)
        listener = socket.socket(fileno=self.listen_fd)
        while True:
            for fd, _ev in poll.poll(10000):
                if fd == self.close_fd:
                    self.closed.set()
                    return
                client, _ = listener.accept()
                client.sendall(b"hello")
                client.close()
                self.served += 1

    def wait(self):
        self.thread.join(5)


# ----- the security context -----

def test_security_context_asks_phoc_for_a_socket_of_its_own(sb, env, tmp_path):
    comp = Compositor(env.run)
    path, write_end = sb.security_context(tmp_path, "org.plinius.ScummVM.tentacle", "42")
    comp.wait()
    assert path == tmp_path / "wayland-0" and path.is_socket()
    assert comp.bound == (7, SECURITY_CONTEXT, 1)
    assert comp.strings == {1: "org.plinius.GameSandbox", 2: "org.plinius.ScummVM.tentacle",
                            3: "42"}
    # Registry and roundtrip, bind (manager 4), create_listener (context 5), its three names,
    # commit, both objects destroyed, the last roundtrip
    assert comp.requests == [(1, 1), (1, 0), (2, 0), (4, 1), (5, 1), (5, 2), (5, 3), (5, 4),
                             (5, 0), (4, 0), (1, 0)]
    # The socket works through the compositor, until the pipe's end is closed
    c = socket.socket(socket.AF_UNIX)
    c.connect(str(path))
    assert c.recv(16) == b"hello"
    c.close()
    assert not comp.closed.wait(0.2)
    os.close(write_end)
    assert comp.closed.wait(5)


def test_security_context_with_an_absolute_display(sb, env, tmp_path, monkeypatch):
    comp = Compositor(env.run)
    monkeypatch.setenv("WAYLAND_DISPLAY", str(env.run / "wayland-test"))
    _path, write_end = sb.security_context(tmp_path, "a", "1")
    os.close(write_end)
    comp.wait()
    assert comp.strings[2] == "a"


def test_no_security_context_no_sandbox(sb, env, tmp_path):
    comp = Compositor(env.run, offer=False)
    with pytest.raises(sb.SandboxError, match="no security contexts"):
        sb.security_context(tmp_path, "a", "1")
    comp.wait()
    assert not (tmp_path / "wayland-0").exists()


def test_compositor_refuses_the_context(sb, env, tmp_path):
    comp = Compositor(env.run, fail_commit=True)
    with pytest.raises(sb.SandboxError, match="Wayland error 1: already committed"):
        sb.security_context(tmp_path, "a", "1")
    comp.wait()
    # The pipe's end is closed here: the compositor would stop listening
    assert comp.closed.wait(5)


def test_compositor_goes_away(sb, env, tmp_path):
    comp = Compositor(env.run, drop=True)
    with pytest.raises(sb.SandboxError, match="closed the connection"):
        sb.security_context(tmp_path, "a", "1")
    comp.wait()


def test_compositor_does_not_answer(sb, env, tmp_path, monkeypatch):
    comp = Compositor(env.run, mute=True)
    monkeypatch.setattr(sb, "TIMEOUT", 0.3)
    with pytest.raises(sb.SandboxError, match="Wayland: timed out"):
        sb.security_context(tmp_path, "a", "1")
    comp.wait()
    assert comp.closed.wait(5)


def test_compositor_garbles(sb, env, tmp_path):
    comp = Compositor(env.run, garble=True)
    with pytest.raises(sb.SandboxError, match="broken message"):
        sb.security_context(tmp_path, "a", "1")
    comp.wait()


def test_socket_folder_missing(sb, env, tmp_path):
    comp = Compositor(env.run)
    with pytest.raises(sb.SandboxError, match="Wayland: No such file"):
        sb.security_context(tmp_path / "missing", "a", "1")
    comp.wait()


def test_no_compositor(sb, env, tmp_path):
    with pytest.raises(sb.SandboxError, match="no Wayland compositor"):
        sb.security_context(tmp_path, "a", "1")


def test_without_wayland_display_the_default_socket(sb, env, tmp_path, monkeypatch):
    monkeypatch.delenv("WAYLAND_DISPLAY")
    with pytest.raises(sb.SandboxError, match=r"wayland-0"):
        sb.security_context(tmp_path, "a", "1")


# ----- what a game may see -----

@pytest.mark.parametrize("rel, ok", [
    ("Games/dos/Doom", True),
    ("Games", True),
    ("", False),
    (".ssh", False),
    (".local/share/scummvm", False),
    ("missing", False),
])
def test_allowed_below_home(sb, env, rel, ok):
    for d in ("Games/dos/Doom", ".ssh", ".local/share/scummvm"):
        (env.home / d).mkdir(parents=True, exist_ok=True)
    p = env.home / rel
    assert (sb.allowed(str(p)) == p.resolve()) is ok if ok else sb.allowed(str(p)) is None


def test_allowed_follows_links_to_where_they_lead(sb, env):
    (env.home / ".ssh").mkdir()
    (env.home / "Games").mkdir()
    (env.home / "Games/keys").symlink_to(env.home / ".ssh")
    (env.home / "Games/up").symlink_to("/etc")
    assert sb.allowed(str(env.home / "Games/keys")) is None
    assert sb.allowed(str(env.home / "Games/up")) is None


def test_allowed_elsewhere(sb, env, monkeypatch, tmp_path):
    assert sb.allowed("/etc") is None
    assert sb.allowed("/") is None
    assert sb.allowed("relative/path") is None
    assert sb.allowed("~") is None
    (env.home / "Games").mkdir()
    assert sb.allowed("~/Games") == (env.home / "Games").resolve()
    media = tmp_path / "media"
    (media / "plinius/CARD").mkdir(parents=True)
    monkeypatch.setattr(sb, "MEDIA", ((str(media), 2),))
    assert sb.allowed(str(media / "plinius/CARD")) == media / "plinius/CARD"
    # All of one user's disks at once: no
    assert sb.allowed(str(media / "plinius")) is None
    assert sb.allowed(str(media)) is None


def test_allowed_with_a_loop_of_links(sb, env):
    (env.home / "a").symlink_to(env.home / "b")
    (env.home / "b").symlink_to(env.home / "a")
    assert sb.allowed(str(env.home / "a")) is None


# ----- bubblewrap's command line -----

def test_bwrap_args(sb, env, tmp_path):
    (env.run / "pulse").mkdir()
    (env.run / "pulse/native").touch()
    args = sb.bwrap_args(["dosbox", "-conf", "x"], tmp_path / "w0",
                         rw=[(Path("/r"), Path("/r"))], ro=[(Path("/r/f"), Path("/r/f"))])
    line = " ".join(args)
    words = set(args)
    assert args[0] == "bwrap" and args[-4:] == ["--", "dosbox", "-conf", "x"]
    assert "--unshare-all --die-with-parent --new-session" in line
    assert f"--tmpfs {env.home}" in line
    assert f"--bind {tmp_path / 'w0'} {env.run / 'wayland-0'}" in line
    assert f"--ro-bind {env.run / 'pulse/native'} {env.run / 'pulse/native'}" in line
    # The game's folder writable, a file in it read-only after it
    assert line.index("--bind /r /r") < line.index("--ro-bind-try /r/f /r/f")
    # Nothing of the session but these: no bus, no X11, no Android
    for absent in ("/run/dbus", "/tmp/.X11-unix", "/dev/binderfs", "/dev/dri", "/vendor",
                   "/system", "/apex", "--share-net", "--dev-bind"):
        assert absent not in words
    assert not any("bus" in w or "X11" in w for w in args)


def test_bwrap_args_without_pulse_and_root_links(sb, env, tmp_path, monkeypatch):
    args = sb.bwrap_args(["x"], tmp_path / "w0")
    assert not any(a.endswith("pulse/native") for a in args)
    root = Path("/")
    links = [args[i + 1:i + 3] for i, a in enumerate(args) if a == "--symlink"]
    for name in ("bin", "sbin", "lib", "lib64"):
        p = root / name
        if p.is_symlink():
            assert [os.readlink(p), str(p)] in links


def test_root_links_of_a_system_without_merged_usr(sb, monkeypatch):
    real = Path.is_symlink
    monkeypatch.setattr(Path, "is_symlink", lambda p: False if p.parent == Path("/") else real(p))
    monkeypatch.setattr(Path, "is_dir", lambda p: p.name in ("bin", "lib"))
    assert sb._root_links() == ["--ro-bind", "/bin", "/bin", "--ro-bind", "/lib", "/lib"]


def test_sandbox_env(sb, env):
    out = sb.sandbox_env({"PATH": "/usr/bin", "LANG": "de_DE.UTF-8", "LC_TIME": "C",
                          "SDL_APP_ID": "dosbox", "DBUS_SESSION_BUS_ADDRESS": "unix:path=/x",
                          "DISPLAY": ":0", "WAYLAND_DISPLAY": "wayland-1", "SSH_AUTH_SOCK": "/s",
                          "HYBRIS_LD_LIBRARY_PATH": "/system/lib64"})
    assert out["PATH"] == "/usr/bin" and out["LC_TIME"] == "C" and out["SDL_APP_ID"] == "dosbox"
    assert out["WAYLAND_DISPLAY"] == "wayland-0" and out["HOME"] == str(env.home)
    assert out["PULSE_SERVER"] == f"unix:{env.run}/pulse/native"
    assert out["__EGL_VENDOR_LIBRARY_FILENAMES"] == sb.MESA_EGL
    for absent in ("DBUS_SESSION_BUS_ADDRESS", "DISPLAY", "SSH_AUTH_SOCK", "HYBRIS_LD_LIBRARY_PATH"):
        assert absent not in out


def test_sandbox_env_from_the_process(sb, env, monkeypatch):
    monkeypatch.setenv("LANG", "fr_FR.UTF-8")
    assert sb.sandbox_env()["LANG"] == "fr_FR.UTF-8"


# ----- the real bubblewrap -----

PROBE = r'''
import json, os, socket, sys
out = {}
home = os.environ["HOME"]
out["home"] = sorted(os.listdir(home))
out["secret"] = os.path.exists(os.path.join(home, "secret.txt"))
game = sys.argv[1]
with open(os.path.join(game, "save.dat"), "w") as f:
    f.write("saved")
try:
    open(os.path.join(game, "plinius-game.json"), "a").close()
    out["json_writable"] = True
except OSError:
    out["json_writable"] = False
out["json"] = open(os.path.join(game, "plinius-game.json")).read()
with open("/proc/net/dev") as f:
    out["net"] = sorted(line.split(":")[0].strip() for line in f.readlines()[2:])
out["dev"] = sorted(os.listdir("/dev"))
out["pids"] = sorted(int(p) for p in os.listdir("/proc") if p.isdigit())
out["env"] = {k: os.environ.get(k) for k in ("DBUS_SESSION_BUS_ADDRESS", "DISPLAY", "SDL_APP_ID",
                                             "WAYLAND_DISPLAY", "LIBGL_ALWAYS_SOFTWARE")}
run = os.environ["XDG_RUNTIME_DIR"]
out["run"] = sorted(os.listdir(run))
s = socket.socket(socket.AF_UNIX)
s.connect(os.path.join(run, os.environ["WAYLAND_DISPLAY"]))
out["wayland"] = s.recv(16).decode()
out["tmp"] = sorted(os.listdir("/tmp"))
with open(os.path.join(game, "probe.json"), "w") as f:
    json.dump(out, f)
sys.exit(7)
'''


def bwrap_works():
    try:
        return subprocess.run(["bwrap", "--unshare-all", "--ro-bind", "/usr", "/usr", "--symlink",
                               "usr/lib", "/lib", "--symlink", "usr/lib", "/lib64", "--",
                               "/usr/bin/true"], capture_output=True, timeout=30).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


needs_bwrap = pytest.mark.skipif(not bwrap_works(), reason="bubblewrap cannot make a sandbox here")


@needs_bwrap
def test_a_game_in_the_sandbox(sb, env, tmp_path):
    comp = Compositor(env.run)
    (env.home / "secret.txt").write_text("key")
    game = env.home / "Games/dos/Doom"
    game.mkdir(parents=True)
    (game / "plinius-game.json").write_text("{}")
    probe = tmp_path / "probe.py"
    probe.write_text(PROBE)
    (env.run / "plinius-game-sandbox").mkdir()
    stale = env.run / "plinius-game-sandbox/999999999"
    stale.mkdir()
    code = sb.run(["/usr/bin/python3", "-I", str(probe), str(game)], "org.plinius.DOSGame.Doom",
                  rw=[game], ro=[game / "plinius-game.json", probe],
                  env={"PATH": "/usr/bin", "SDL_APP_ID": "dosbox",
                       "DBUS_SESSION_BUS_ADDRESS": "unix:path=/x", "DISPLAY": ":0"})
    assert code == 7
    out = json.loads((game / "probe.json").read_text())
    assert (game / "save.dat").read_text() == "saved"
    assert out["home"] == ["Games"] and not out["secret"]
    assert not out["json_writable"] and out["json"] == "{}"
    assert out["net"] == ["lo"]
    assert "binderfs" not in out["dev"] and "dri" not in out["dev"] and "input" not in out["dev"]
    assert out["pids"][0] <= 2 and len(out["pids"]) <= 3
    assert out["env"] == {"DBUS_SESSION_BUS_ADDRESS": None, "DISPLAY": None, "SDL_APP_ID": "dosbox",
                          "WAYLAND_DISPLAY": "wayland-0", "LIBGL_ALWAYS_SOFTWARE": "1"}
    # Of the runtime folder only the game's own Wayland socket, and it reaches the compositor
    assert out["run"] == ["wayland-0"] and out["wayland"] == "hello"
    assert comp.strings[2] == "org.plinius.DOSGame.Doom"
    # The compositor stops listening, the socket's folder is gone, the stale one too
    assert comp.closed.wait(5)
    assert list((env.run / "plinius-game-sandbox").iterdir()) == []


def test_run_without_bubblewrap(sb, env, monkeypatch):
    monkeypatch.setattr(sb.shutil, "which", lambda _name: None)
    with pytest.raises(sb.SandboxError, match="bubblewrap"):
        sb.run(["x"], "a")


def test_run_without_compositor_starts_nothing(sb, env, monkeypatch):
    monkeypatch.setattr(sb.shutil, "which", lambda _name: "/usr/bin/bwrap")

    def never(*_a, **_kw):
        raise AssertionError("bubblewrap started without a security context")
    monkeypatch.setattr(sb.subprocess, "run", never)
    with pytest.raises(sb.SandboxError):
        sb.run(["x"], "a")
    assert list((env.run / "plinius-game-sandbox").iterdir()) == []


def test_run_hands_over_pairs_and_closes_the_pipe(sb, env, monkeypatch, tmp_path):
    comp = Compositor(env.run)
    monkeypatch.setattr(sb.shutil, "which", lambda _name: "/usr/bin/bwrap")
    seen = {}

    def fake_run(args, env):
        seen["args"], seen["env"] = args, env
        return types.SimpleNamespace(returncode=3)
    monkeypatch.setattr(sb.subprocess, "run", fake_run)
    real, inside = tmp_path / "real", tmp_path / "inside"
    assert sb.run(["scummvm", "x"], "a", rw=[(real, inside)], ro=[real]) == 3
    line = " ".join(seen["args"])
    assert f"--bind {real} {inside}" in line and f"--ro-bind-try {real} {real}" in line
    assert seen["env"]["WAYLAND_DISPLAY"] == "wayland-0"
    assert comp.closed.wait(5)


# ----- ScummVM -----

def scummvm_ini(env, text):
    ini = env.home / ".config/scummvm/scummvm.ini"
    ini.parent.mkdir(parents=True, exist_ok=True)
    ini.write_text(text)
    return ini


def test_scummvm_paths(sb, env, tmp_path):
    for d in ("Games/dos/DOTT", "Games/dos/DOTT/MANIAC", "Games/sf2", "Pictures/shots", ".ssh"):
        (env.home / d).mkdir(parents=True)
    (env.home / "Games/sf2/GeneralUser.sf2").touch()
    (env.home / "Games/link").symlink_to(env.home / "Games/dos/DOTT")
    scummvm_ini(env, f"""[scummvm]
soundfont={env.home}/Games/sf2/GeneralUser.sf2
screenshotpath={env.home}/Pictures/shots
extrapath={env.home}/.ssh
savepath={env.home}

[tentacle-de]
gameid=tentacle
path={env.home}/Games/link

[maniac-v2-de]
gameid=maniac
path={env.home}/Games/dos/DOTT/MANIAC
savepath=/etc

[broken]
gameid=x
path=
""")
    rw, ro = sb.scummvm_paths("tentacle-de")
    own = [env.home / ".config/scummvm", env.home / ".local/share/scummvm", env.home / ".cache/scummvm"]
    assert rw == [(d, d) for d in own] + [(env.home / "Pictures/shots", env.home / "Pictures/shots")]
    assert all(d.is_dir() for d in own)
    assert ro == [(env.home / "Games/sf2/GeneralUser.sf2", env.home / "Games/sf2/GeneralUser.sf2"),
                  (env.home / "Games/dos/DOTT", env.home / "Games/link"),
                  (env.home / "Games/dos/DOTT/MANIAC", env.home / "Games/dos/DOTT/MANIAC")]


def test_scummvm_paths_follow_xdg(sb, env, tmp_path, monkeypatch):
    for var, d in (("XDG_CONFIG_HOME", "c"), ("XDG_DATA_HOME", "d"), ("XDG_CACHE_HOME", "k")):
        monkeypatch.setenv(var, str(tmp_path / d))
    ini = tmp_path / "c/scummvm/scummvm.ini"
    ini.parent.mkdir(parents=True)
    ini.write_text("[a]\ngameid=a\npath=~/Games/a\n")
    (env.home / "Games/a").mkdir(parents=True)
    rw, ro = sb.scummvm_paths("a")
    assert [p for p, _ in rw] == [tmp_path / "c/scummvm", tmp_path / "d/scummvm", tmp_path / "k/scummvm"]
    assert ro == [(env.home / "Games/a", env.home / "Games/a")]


@pytest.mark.parametrize("ini, error", [
    (None, "cannot read"),
    ("no section here\n", "cannot read"),
    ("[scummvm]\nversionstring=x\n", "no game 'scummvm'"),
    ("[other]\ngameid=o\n", "no game 'scummvm'"),
])
def test_scummvm_paths_errors(sb, env, ini, error):
    if ini is not None:
        scummvm_ini(env, ini)
    with pytest.raises(sb.SandboxError, match=error):
        sb.scummvm_paths("scummvm")


def test_scummvm_paths_unknown_target(sb, env):
    scummvm_ini(env, "[other]\ngameid=o\n")
    with pytest.raises(sb.SandboxError, match="no game 'tentacle'"):
        sb.scummvm_paths("tentacle")


def test_scummvm_runs_the_target_in_the_sandbox(sb, env, monkeypatch):
    scummvm_ini(env, "[tentacle]\ngameid=tentacle\n")
    seen = {}
    monkeypatch.setattr(sb, "run", lambda argv, app_id, rw, ro: seen.update(
        argv=argv, app_id=app_id, rw=rw, ro=ro) or 0)
    assert sb.scummvm("tentacle") == 0
    assert seen["argv"] == ["scummvm", "tentacle"] and seen["app_id"] == "org.plinius.ScummVM.tentacle"


# ----- the command -----

def test_main(sb, env, monkeypatch, capsys):
    assert sb.main([]) == 2 and "usage" in capsys.readouterr().err
    assert sb.main(["dosbox", "x"]) == 2
    assert sb.main(["scummvm", "tentacle"]) == 1
    assert "plinius-game-sandbox: cannot read" in capsys.readouterr().err
    monkeypatch.setattr(sb, "scummvm", lambda target: 5)
    assert sb.main(["scummvm", "tentacle"]) == 5


def test_command_line_script(sb, monkeypatch):
    package = types.ModuleType("dosinstall")
    package.sandbox = sb
    monkeypatch.setitem(sys.modules, "dosinstall", package)
    monkeypatch.setitem(sys.modules, "dosinstall.sandbox", sb)
    monkeypatch.setattr(sb, "main", lambda argv: 40 + len(argv))
    monkeypatch.setattr(sys, "argv", ["plinius-game-sandbox", "scummvm", "x"])
    path = list(sys.path)
    with pytest.raises(SystemExit) as e:
        runpy.run_path(str(DOS / "plinius-game-sandbox"), run_name="__main__")
    sys.path[:] = path
    assert e.value.code == 42

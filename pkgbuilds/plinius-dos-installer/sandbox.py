"""Games in a sandbox of their own (bubblewrap).

ScummVM and DOSBox read game files nobody checked, and a flaw in one of their many engines and
formats would otherwise run with everything the user may do. In the sandbox a game sees:

- the system's programs and settings (/usr, /etc), read-only;
- of the home folder only the files of its own: a DOS game's folder, ScummVM's settings, saved
  games and cache, and read-only the folders of ScummVM's games in ~/Games/dos
  (sandbox.scummvm). Nothing writable comes from a file the game can change;
- no network (a network namespace of its own with only lo), no D-Bus, no other process, of /dev
  only null, zero, random, tty and the like: no Android binder, no GPU, no camera, no input;
- one Wayland socket made for it through wp_security_context_v1: phoc keeps the privileged
  protocols from the clients of such a socket (virtual keyboard and pointer, screencopy, layer
  shell, foreign toplevels, data control ...), so a game cannot type into another app, read the
  screen or the clipboard of the others. Without a compositor that offers it the game does not
  start: the plain socket would give all of that back.
- for sound the socket of a PulseAudio server of its own (pulse_server): a pipewire-pulse
  started for this game with plinius-game-pulse.conf, which loads no modules for its clients
  and refuses every recording (microphone or what others play); its clients reach PipeWire with
  restricted access, as Flatpak apps do. The session's pulse socket stays outside: there every
  client may load modules, module-native-protocol-tcp with auth-anonymous=1 for one, and so give
  the microphone to the network. Without that server the game runs without sound.

Drawing goes through Mesa in software (llvmpipe): the Mali GPU is only reached through libhybris
and the Android binder, which stays outside. ScummVM's and DOSBox's pictures are small and only
scaled up, the CPU does that easily.

GNOME Settings shows these games as sandboxed (cc_plinius_appaccess_is_sandboxed_game): the
launchers of plinius-scummvm-launchers start them through plinius-game-sandbox, those of DOS
games through plinius-dos-installer --play, which starts DOSBox through run().

Installing reads the same unchecked files and runs their installers: a DOS installer runs in
DOSBox in such a sandbox too (started(); the floppy watcher finds DOSBox through descendants()),
and ScummVM looks at a game's files and adds it in one without a display and without sound
(output()), with nothing but ScummVM's settings writable.
"""

import array
import configparser
import contextlib
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import time
from pathlib import Path

BWRAP = "bwrap"
ENGINE = "org.plinius.GameSandbox"
# Mesa's EGL only: libhybris' would look for the Android side that is not in the sandbox
MESA_EGL = "/usr/share/glvnd/egl_vendor.d/50_mesa.json"
# Removable disks: a game may lie on a memory card
MEDIA = (("/run/media", 2), ("/media", 1), ("/mnt", 1))
# Of the environment only what a game needs; SDL_* (DOSBox' app id) passes as well
KEEP_ENV = ("PATH", "LANG", "LANGUAGE", "TZ", "USER", "LOGNAME", "XDG_DATA_DIRS",
            "XDG_CONFIG_DIRS", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME",
            "XDG_STATE_HOME", "GLIBC_TUNABLES", "XCURSOR_THEME", "XCURSOR_SIZE")
SECURITY_CONTEXT = "wp_security_context_manager_v1"
# How long the compositor may take to answer, and the game's pulse server to start or end
TIMEOUT = 5
# The game's own pulse server: pipewire with this configuration (/usr/share/pipewire), ended
# with its parent through setpriv should that die without clearing up
PIPEWIRE = "pipewire"
PULSE_CONF = "plinius-game-pulse.conf"
SETPRIV = "setpriv"
# Of the environment not for the pulse server: sockets or a readiness notification meant for
# the process that starts the game
PULSE_DROP_ENV = ("LISTEN_FDS", "LISTEN_PID", "LISTEN_FDNAMES", "NOTIFY_SOCKET", "PULSE_SERVER")


class SandboxError(Exception):
    pass


def home():
    return Path(os.environ.get("HOME") or Path.home())


def runtime_dir():
    return Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")


def allowed(path):
    """path as a real path when a game may see it: below the home folder but neither the home
    folder itself nor in one of its hidden folders (settings, keys, the browser's profile), or on
    a removable disk; None for anything else, also for a path that does not exist."""
    try:
        p = Path(path).expanduser()
        if not p.is_absolute():
            return None
        p = p.resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    h = home().resolve()
    if p.is_relative_to(h):
        parts = p.relative_to(h).parts
        return p if parts and not parts[0].startswith(".") else None
    for base, depth in MEDIA:
        if p.is_relative_to(base) and len(p.relative_to(base).parts) >= depth:
            return p
    return None


# ----- Wayland: a socket of a security context -----

def _u32(n):
    return struct.pack("=I", n)


def _string(text):
    data = text.encode() + b"\0"
    return _u32(len(data)) + data + b"\0" * (-len(data) % 4)


class _Wayland:
    """Just enough of the Wayland wire protocol for the registry and a security context."""

    def __init__(self, path):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM | socket.SOCK_CLOEXEC)
        self.sock.settimeout(TIMEOUT)
        try:
            self.sock.connect(str(path))
        except OSError:
            self.sock.close()
            raise
        self.next_id = 2
        self.buf = b""
        self.globals = {}

    def close(self):
        self.sock.close()

    def new_id(self):
        self.next_id += 1
        return self.next_id - 1

    def send(self, obj, opcode, payload=b"", fds=()):
        msg = _u32(obj) + _u32((8 + len(payload)) << 16 | opcode) + payload
        anc = [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", fds).tobytes())] if fds else []
        try:
            self.sock.sendmsg([msg], anc)
        except (BrokenPipeError, ConnectionResetError):
            # The compositor cut us off, after an error it sent: roundtrip reads it
            pass

    def roundtrip(self, registry=None):
        """Waits until the compositor handled everything sent so far; notes the globals the
        registry announces. A protocol error raises SandboxError."""
        callback = self.new_id()
        self.send(1, 0, _u32(callback))  # wl_display.sync
        while True:
            while len(self.buf) >= 8:
                obj, word = struct.unpack_from("=II", self.buf)
                size, opcode = word >> 16, word & 0xffff
                if size < 8:
                    raise SandboxError("the compositor sent a broken message")
                if len(self.buf) < size:
                    break
                body, self.buf = self.buf[8:size], self.buf[size:]
                if obj == callback and opcode == 0:
                    return
                if obj == 1 and opcode == 0:  # wl_display.error
                    _obj, code, length = struct.unpack_from("=III", body)
                    message = body[12:12 + length - 1].decode(errors="replace")
                    raise SandboxError(f"Wayland error {code}: {message}")
                if obj == registry and opcode == 0:  # wl_registry.global
                    name, length = struct.unpack_from("=II", body)
                    interface = body[8:8 + length - 1].decode(errors="replace")
                    self.globals[interface] = name
            try:
                data = self.sock.recv(65536)
            except ConnectionResetError:
                data = b""
            if not data:
                raise SandboxError("the compositor closed the connection")
            self.buf += data


def security_context(directory, app_id, instance_id):
    """A Wayland socket in directory whose clients phoc treats as sandboxed. Returns its path and
    the write end of the pipe that keeps it open: the compositor listens on it until that end
    is closed."""
    display = os.environ.get("WAYLAND_DISPLAY") or "wayland-0"
    path = Path(display) if os.path.isabs(display) else runtime_dir() / display
    try:
        wl = _Wayland(path)
    except OSError as e:
        raise SandboxError(f"no Wayland compositor at {path}: {e.strerror or e}") from e
    listener = None
    read_end = write_end = None
    try:
        registry = wl.new_id()
        wl.send(1, 1, _u32(registry))  # wl_display.get_registry
        wl.roundtrip(registry)
        if SECURITY_CONTEXT not in wl.globals:
            raise SandboxError("the compositor has no security contexts for sandboxes")
        manager = wl.new_id()
        wl.send(registry, 0, _u32(wl.globals[SECURITY_CONTEXT]) + _string(SECURITY_CONTEXT)
                + _u32(1) + _u32(manager))  # wl_registry.bind
        socket_path = Path(directory) / "wayland-0"
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM | socket.SOCK_CLOEXEC)
        listener.bind(str(socket_path))
        listener.listen(16)
        read_end, write_end = os.pipe2(os.O_CLOEXEC)
        context = wl.new_id()
        wl.send(manager, 1, _u32(context), fds=(listener.fileno(), read_end))  # create_listener
        wl.send(context, 1, _string(ENGINE))  # set_sandbox_engine
        wl.send(context, 2, _string(app_id))  # set_app_id
        wl.send(context, 3, _string(instance_id))  # set_instance_id
        wl.send(context, 4)  # commit
        wl.send(context, 0)  # destroy: the listener stays
        wl.send(manager, 0)  # destroy
        wl.roundtrip()
    except OSError as e:
        if write_end is not None:
            os.close(write_end)
        raise SandboxError(f"Wayland: {e.strerror or e}") from e
    except BaseException:
        if write_end is not None:
            os.close(write_end)
        raise
    finally:
        if listener:
            listener.close()
        if read_end is not None:
            os.close(read_end)
        wl.close()
    return socket_path, write_end


# ----- sound: a pulse server of the game's own -----

def _listening(path):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM | socket.SOCK_CLOEXEC)
    try:
        s.connect(str(path))
        return True
    except OSError:
        return False
    finally:
        s.close()


def stop_pulse_server(process):
    process.terminate()
    try:
        process.wait(TIMEOUT)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def pulse_server(directory):
    """Starts the game's PulseAudio server (plinius-game-pulse.conf) with its socket "native"
    and its pid file in directory, the game's socket folder. Returns the process and the socket
    once it listens; None when there is no such server (no pipewire, or it did not start in
    time), named on stderr: the game then runs without sound, never with the session's socket."""
    program = shutil.which(PIPEWIRE)
    if program is None:
        print("plinius-game-sandbox: no pipewire, the game runs without sound", file=sys.stderr)
        return None
    path = Path(directory) / "native"
    env = {k: v for k, v in os.environ.items() if k not in PULSE_DROP_ENV}
    env["PULSE_RUNTIME_PATH"] = str(directory)
    argv = [program, "-c", PULSE_CONF]
    setpriv = shutil.which(SETPRIV)
    if setpriv:
        argv = [setpriv, "--pdeathsig", "TERM", "--", *argv]
    try:
        process = subprocess.Popen(argv, env=env, stdin=subprocess.DEVNULL)
    except OSError as e:
        print(f"plinius-game-sandbox: pipewire: {e.strerror or e}, the game runs without sound",
              file=sys.stderr)
        return None
    deadline = time.monotonic() + TIMEOUT
    while process.poll() is None and time.monotonic() < deadline:
        if _listening(path):
            return process, path
        time.sleep(0.02)
    print("plinius-game-sandbox: the game's pulse server did not start, the game runs without "
          "sound", file=sys.stderr)
    if process.poll() is None:
        stop_pulse_server(process)
    return None


# ----- bubblewrap -----

def _root_links():
    """/bin, /lib and the like as on the system: links into /usr (Arch), else bound."""
    args = []
    for name in ("bin", "sbin", "lib", "lib64"):
        p = Path("/") / name
        if p.is_symlink():
            args += ["--symlink", os.readlink(p), str(p)]
        elif p.is_dir():
            args += ["--ro-bind", str(p), str(p)]
    return args


def bwrap_args(argv, wayland, rw=(), ro=(), pulse=None):
    """bubblewrap's command line for argv. rw and ro are (real path, path in the sandbox) pairs,
    rw first, so a file of ro can lie read-only in a folder of rw; a path in ro that does not
    exist is left out. pulse: the socket of the game's pulse server, where PulseAudio's clients
    look for it ($XDG_RUNTIME_DIR/pulse/native); None for no sound. wayland None: no display at
    all."""
    run = runtime_dir()
    args = [BWRAP, "--unshare-all", "--die-with-parent", "--new-session",
            "--ro-bind", "/usr", "/usr", *_root_links(),
            "--ro-bind", "/etc", "/etc",
            "--ro-bind-try", "/var/cache/fontconfig", "/var/cache/fontconfig",
            "--proc", "/proc", "--dev", "/dev",
            # How many cores there are, for llvmpipe's threads
            "--ro-bind-try", "/sys/devices/system/cpu", "/sys/devices/system/cpu",
            "--tmpfs", "/tmp", "--tmpfs", str(home()),
            "--perms", "0700", "--dir", str(run)]
    if wayland is not None:
        args += ["--bind", str(wayland), str(run / "wayland-0")]
    if pulse is not None:
        args += ["--ro-bind", str(pulse), str(run / "pulse/native")]
    for real, inside in rw:
        args += ["--bind", str(real), str(inside)]
    for real, inside in ro:
        args += ["--ro-bind-try", str(real), str(inside)]
    return args + ["--chdir", str(home()), "--", *argv]


def sandbox_env(env=None, display=True):
    """The environment in the sandbox; display False: no window and no sound (SDL's dummy
    drivers), for a program that only looks at files."""
    env = os.environ if env is None else env
    out = {k: v for k, v in env.items()
           if k in KEEP_ENV or k.startswith(("LC_", "SDL_"))}
    run = runtime_dir()
    if not display:
        out.update(HOME=str(home()), XDG_RUNTIME_DIR=str(run),
                   SDL_VIDEODRIVER="dummy", SDL_VIDEO_DRIVER="dummy",
                   SDL_AUDIODRIVER="dummy", SDL_AUDIO_DRIVER="dummy")
        return out
    out.update(HOME=str(home()), XDG_RUNTIME_DIR=str(run), WAYLAND_DISPLAY="wayland-0",
               PULSE_SERVER=f"unix:{run / 'pulse/native'}",
               # SDL 2 (and sdl2-compat) and SDL 3 name these differently
               SDL_VIDEODRIVER="wayland", SDL_VIDEO_DRIVER="wayland",
               SDL_AUDIODRIVER="pulseaudio", SDL_AUDIO_DRIVER="pulseaudio",
               __EGL_VENDOR_LIBRARY_FILENAMES=MESA_EGL, LIBGL_ALWAYS_SOFTWARE="1")
    return out


def _sockets_dir():
    """$XDG_RUNTIME_DIR/plinius-game-sandbox/<pid>; folders of sandboxes that ended without
    clearing up are removed."""
    base = runtime_dir() / "plinius-game-sandbox"
    base.mkdir(mode=0o700, exist_ok=True)
    for d in base.iterdir():
        if d.name.isdigit() and not Path("/proc", d.name).exists():
            shutil.rmtree(d, ignore_errors=True)
    d = base / str(os.getpid())
    shutil.rmtree(d, ignore_errors=True)
    d.mkdir(mode=0o700)
    return d


def _pairs(paths):
    return [p if isinstance(p, tuple) else (p, p) for p in paths]


@contextlib.contextmanager
def _prepared(argv, app_id, rw, ro):
    """bubblewrap's command line for argv with the game's Wayland socket and pulse server, which
    last until the block ends. SandboxError when the sandbox cannot be made."""
    if not shutil.which(BWRAP):
        raise SandboxError("bubblewrap (bwrap) is missing")
    directory = _sockets_dir()
    write_end = None
    pulse = None
    try:
        wayland, write_end = security_context(directory, app_id, str(os.getpid()))
        pulse = pulse_server(directory)
        yield bwrap_args(argv, wayland, _pairs(rw), _pairs(ro), pulse and pulse[1])
    finally:
        if pulse is not None:
            stop_pulse_server(pulse[0])
        if write_end is not None:
            os.close(write_end)
        shutil.rmtree(directory, ignore_errors=True)


def run(argv, app_id, rw=(), ro=(), env=None):
    """Runs argv in the sandbox and returns its exit code. rw and ro: paths (or (real, inside)
    pairs) the game may change or only read. SandboxError when the sandbox cannot be made."""
    with _prepared(argv, app_id, rw, ro) as args:
        return subprocess.run(args, env=sandbox_env(env)).returncode


@contextlib.contextmanager
def started(argv, app_id, rw=(), ro=(), env=None):
    """As run(), but yields the running bubblewrap (a Popen) for the block, to follow it while
    it runs (descendants); ended when the block leaves it running."""
    with _prepared(argv, app_id, rw, ro) as args:
        process = subprocess.Popen(args, env=sandbox_env(env))
        try:
            yield process
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(TIMEOUT)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


def output(argv, rw=(), ro=(), env=None, timeout=None):
    """Runs argv in a sandbox without a display and without sound; returns its
    subprocess.CompletedProcess with stdout and stderr as text. SandboxError without bubblewrap,
    subprocess.TimeoutExpired after timeout seconds."""
    if not shutil.which(BWRAP):
        raise SandboxError("bubblewrap (bwrap) is missing")
    return subprocess.run(bwrap_args(argv, None, _pairs(rw), _pairs(ro)),
                          env=sandbox_env(env, display=False), capture_output=True, text=True,
                          timeout=timeout)


def descendants(pid):
    """The processes below pid, nearest first: a program in the sandbox runs below bubblewrap's
    own processes (its pid namespace). Reads each process's parent from /proc."""
    children = {}
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            with open(f"/proc/{entry}/stat", "rb") as f:
                stat = f.read()
            # The name in parentheses may hold spaces and parentheses itself
            ppid = int(stat[stat.rindex(b")") + 2:].split()[1])
        except (OSError, ValueError, IndexError):
            continue
        children.setdefault(ppid, []).append(int(entry))
    found, todo = [], [pid]
    while todo:
        for child in sorted(children.get(todo.pop(0), ())):
            found.append(child)
            todo.append(child)
    return found


# ----- ScummVM -----

def _config_home():
    return Path(os.environ.get("XDG_CONFIG_HOME") or home() / ".config")


def _data_home():
    return Path(os.environ.get("XDG_DATA_HOME") or home() / ".local/share")


def _cache_home():
    return Path(os.environ.get("XDG_CACHE_HOME") or home() / ".cache")


# Keys of scummvm.ini that name a game's folders: bound read-only when they lie in one of the
# folders of ~/Games/dos (scummvm_paths)
SCUMMVM_GAME_PATHS = ("path", "extrapath")
# Keys of scummvm.ini that name folders or files of games or of ScummVM's own (named on stderr
# when they lie outside what the sandbox has)
SCUMMVM_PATHS = ("path", "extrapath", "themepath", "iconspath", "soundfont", "savepath",
                 "screenshotpath")
# The DOS Installer's games (library.GAMES and library.RECORD; this module stands alone, as
# plinius-game-sandbox loads it)
RECORD = "plinius-game.json"


def _games_dir():
    return Path(os.environ.get("PLINIUS_DOS_GAMES") or home() / "Games/dos")


def installed_scummvm_games():
    """The folders of the ScummVM games the DOS Installer installed, as (real path, path)
    pairs: the folders directly in ~/Games/dos whose record (plinius-game.json) says "scummvm".
    No sandbox can make one: ScummVM's sees these folders only read-only, a DOS game's its own
    folder with its record read-only, and neither sees ~/Games/dos itself."""
    base = _games_dir()
    try:
        real_base = base.resolve(strict=True)
        folders = sorted(base.iterdir())
    except (OSError, RuntimeError):
        return []
    found = []
    for folder in folders:
        record = folder / RECORD
        try:
            if record.is_symlink() or not record.is_file():
                continue
            kind = json.loads(record.read_text(encoding="utf-8")).get("kind")
        except (OSError, ValueError, AttributeError):
            continue
        real = allowed(folder)
        # Not through a link to somewhere else
        if kind == "scummvm" and real and real.parent == real_base:
            found.append((real, folder))
    return found


def games_folder(value):
    """The folder directly in ~/Games/dos that the path value of scummvm.ini leads into, as a
    (real path, path) pair; None for anything else: ~/Games/dos itself, a hidden folder there
    (an installation going on), a folder that is a link, or a path that leads out of it (through
    "..", or a link to ~/Documents)."""
    base = _games_dir()
    real = allowed(value)
    try:
        real_base = base.resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    if real is None or not real.is_relative_to(real_base) or real == real_base:
        return None
    name = real.relative_to(real_base).parts[0]
    folder = base / name
    if name.startswith(".") or folder.is_symlink() or not folder.is_dir():
        return None
    return real_base / name, folder


def _within(path, folders):
    return any(path == f or path.is_relative_to(f) for f in folders)


def scummvm_paths(target):
    """What ScummVM may change and read for target, as two lists of (real path, path) pairs:
    its own folders (settings, saved games, cache) writable, and read-only the folders of all
    its games, so its launcher can start another one.

    ScummVM writes scummvm.ini inside the sandbox, so a game that took over an engine could name
    ~/Documents as its savepath there. Hence nothing writable comes from that file: saved games
    and screenshots stay in ScummVM's own folders, as by default. The games' folders are those
    the DOS Installer's records name, and those a game's path or extrapath in scummvm.ini leads
    into, but only folders directly in ~/Games/dos (games_folder), each as a whole and
    read-only: ~/Games/dos only holds games, so the worst a rewritten scummvm.ini reaches is
    reading another game, never anything outside ~/Games/dos and never writing (games
    installed by hand or by older versions have no record). Any other folder scummvm.ini names
    is left out and named on stderr. SandboxError for a target that is not in
    scummvm.ini."""
    own = [_config_home() / "scummvm", _data_home() / "scummvm", _cache_home() / "scummvm"]
    ini = own[0] / "scummvm.ini"
    parser = configparser.RawConfigParser(strict=False, interpolation=None,
                                          comment_prefixes=("#",), inline_comment_prefixes=None)
    try:
        with open(ini, encoding="utf-8", errors="replace") as f:
            parser.read_file(f)
    except (OSError, configparser.Error) as e:
        raise SandboxError(f"cannot read {ini}: {e}") from e
    if target == "scummvm" or not parser.has_section(target):
        raise SandboxError(f"no game {target!r} in {ini}")
    for d in own:
        d.mkdir(parents=True, exist_ok=True)
    rw, ro = [(d, d) for d in own], installed_scummvm_games()
    for section in parser.sections():
        for key in SCUMMVM_GAME_PATHS:
            value = parser.get(section, key, fallback="").strip()
            pair = games_folder(value) if value else None
            if pair and pair[0] not in [real for real, _ in ro]:
                ro.append(pair)
    # What ScummVM finds in the sandbox, at the paths it knows
    inside = [d for d, _ in rw] + [d for _, d in ro]
    for section in (target, "scummvm"):
        for key in SCUMMVM_PATHS:
            value = parser.get(section, key, fallback="").strip()
            if not value:
                continue
            path = Path(os.path.normpath(Path(value).expanduser()))
            if not path.is_absolute() or not _within(path, inside):
                print(f"plinius-game-sandbox: {key}={value} of [{section}] in scummvm.ini is "
                      "not in the sandbox: neither one of ScummVM's own folders nor in a game's "
                      "folder in ~/Games/dos", file=sys.stderr)
    return rw, ro


def scummvm(target):
    rw, ro = scummvm_paths(target)
    return run(["scummvm", target], f"org.plinius.ScummVM.{target}", rw=rw, ro=ro)


USAGE = "usage: plinius-game-sandbox scummvm TARGET"


def main(argv):
    if len(argv) != 2 or argv[0] != "scummvm":
        print(USAGE, file=sys.stderr)
        return 2
    try:
        return scummvm(argv[1])
    except SandboxError as e:
        print(f"plinius-game-sandbox: {e}", file=sys.stderr)
        return 1

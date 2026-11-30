"""Games in a sandbox of their own (bubblewrap).

ScummVM and DOSBox read game files nobody checked, and a flaw in one of their many engines and
formats would otherwise run with everything the user may do. In the sandbox a game sees:

- the system's programs and settings (/usr, /etc), read-only;
- of the home folder only the files of its own: a DOS game's folder, ScummVM's settings, saved
  games and cache, and the folders of ScummVM's games, read-only (sandbox.scummvm);
- no network (a network namespace of its own with only lo), no D-Bus, no other process, of /dev
  only null, zero, random, tty and the like: no Android binder, no GPU, no camera, no input;
- one Wayland socket made for it through wp_security_context_v1: phoc keeps the privileged
  protocols from the clients of such a socket (virtual keyboard and pointer, screencopy, layer
  shell, foreign toplevels, data control ...), so a game cannot type into another app, read the
  screen or the clipboard of the others. Without a compositor that offers it the game does not
  start: the plain socket would give all of that back.
- PulseAudio's socket (PipeWire's pulse server) for sound.

Drawing goes through Mesa in software (llvmpipe): the Mali GPU is only reached through libhybris
and the Android binder, which stays outside. ScummVM's and DOSBox's pictures are small and only
scaled up, the CPU does that easily.

GNOME Settings shows these games as sandboxed (cc_plinius_appaccess_is_sandboxed_game): the
launchers of plinius-scummvm-launchers start them through plinius-game-sandbox, those of DOS
games through plinius-dos-installer --play, which starts DOSBox through run().
"""

import array
import configparser
import os
import shutil
import socket
import struct
import subprocess
import sys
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
# How long the compositor may take to answer
TIMEOUT = 5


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


def bwrap_args(argv, wayland, rw=(), ro=()):
    """bubblewrap's command line for argv. rw and ro are (real path, path in the sandbox) pairs,
    rw first, so a file of ro can lie read-only in a folder of rw; a path in ro that does not
    exist is left out."""
    run = runtime_dir()
    args = [BWRAP, "--unshare-all", "--die-with-parent", "--new-session",
            "--ro-bind", "/usr", "/usr", *_root_links(),
            "--ro-bind", "/etc", "/etc",
            "--ro-bind-try", "/var/cache/fontconfig", "/var/cache/fontconfig",
            "--proc", "/proc", "--dev", "/dev",
            # How many cores there are, for llvmpipe's threads
            "--ro-bind-try", "/sys/devices/system/cpu", "/sys/devices/system/cpu",
            "--tmpfs", "/tmp", "--tmpfs", str(home()),
            "--perms", "0700", "--dir", str(run),
            "--bind", str(wayland), str(run / "wayland-0")]
    pulse = run / "pulse/native"
    if pulse.exists():
        args += ["--ro-bind", str(pulse), str(pulse)]
    for real, inside in rw:
        args += ["--bind", str(real), str(inside)]
    for real, inside in ro:
        args += ["--ro-bind-try", str(real), str(inside)]
    return args + ["--chdir", str(home()), "--", *argv]


def sandbox_env(env=None):
    env = os.environ if env is None else env
    out = {k: v for k, v in env.items()
           if k in KEEP_ENV or k.startswith(("LC_", "SDL_"))}
    run = runtime_dir()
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


def run(argv, app_id, rw=(), ro=(), env=None):
    """Runs argv in the sandbox and returns its exit code. rw and ro: paths (or (real, inside)
    pairs) the game may change or only read. SandboxError when the sandbox cannot be made."""
    if not shutil.which(BWRAP):
        raise SandboxError("bubblewrap (bwrap) is missing")
    directory = _sockets_dir()
    write_end = None
    try:
        wayland, write_end = security_context(directory, app_id, str(os.getpid()))
        args = bwrap_args(argv, wayland, _pairs(rw), _pairs(ro))
        return subprocess.run(args, env=sandbox_env(env)).returncode
    finally:
        if write_end is not None:
            os.close(write_end)
        shutil.rmtree(directory, ignore_errors=True)


# ----- ScummVM -----

def _config_home():
    return Path(os.environ.get("XDG_CONFIG_HOME") or home() / ".config")


def _data_home():
    return Path(os.environ.get("XDG_DATA_HOME") or home() / ".local/share")


def _cache_home():
    return Path(os.environ.get("XDG_CACHE_HOME") or home() / ".cache")


# Keys of scummvm.ini that name folders or files of games: read-only, or for saved games and
# screenshots, writable
SCUMMVM_READ = ("path", "extrapath", "themepath", "iconspath", "soundfont")
SCUMMVM_WRITE = ("savepath", "screenshotpath")


def scummvm_paths(target):
    """What ScummVM may change and read for target, as two lists of paths: its own folders
    (settings, saved games, cache) and the folders of all its games, so its launcher can start
    another one. Paths of scummvm.ini outside allowed() are left out. SandboxError for a target
    that is not in scummvm.ini."""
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
    rw, ro = [(d, d) for d in own], []
    for section in parser.sections():
        for keys, out in ((SCUMMVM_READ, ro), (SCUMMVM_WRITE, rw)):
            for key in keys:
                value = parser.get(section, key, fallback="").strip()
                real = allowed(value) if value else None
                # At the path ScummVM knows, also when a link leads there
                pair = (real, Path(value).expanduser())
                if real and pair not in out:
                    out.append(pair)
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

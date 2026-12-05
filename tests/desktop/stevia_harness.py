# Host build of the on-screen keyboard Stevia with our patches (pkgbuilds/stevia-plinius), for
# tests that drive its own code, and the run of such a test program.
#
# - The source tree is Stevia at the pinned commit with our prepare() applied, configured and
#   compiled with meson into build/test-cache/stevia/<key> (key: commit, PKGBUILD, every local
#   source, the packages below, BUILD_STEPS). Only Stevia's internal static libraries (libpos.a,
#   the completers) and the generated enums of its schema are built, once, in a few seconds.
#   A test program includes one of the tree's .c files, as Stevia's own tests/ do, and links
#   those libraries (c/stevia_dictation_harness.c, c/stevia_osk_access.c).
# - The host lacks a few things the build needs; they come from the build's package cache
#   (build/cache/pacman), unpacked into build/test-cache/stevia-deps/<key>: libfeedback
#   (feedbackd) and gmobile (libgmobile), x86_64 builds, with their .pc files' prefix moved
#   there, and glib-mkenums and gdbus-codegen (glib2-devel: Python scripts, so the aarch64
#   package will do).
# - A run gets a display (gtk3's broadwayd on unix sockets only, one per test module), a private
#   session bus per run (no service files: nothing is activated) and GSettings in memory with
#   schemas compiled into the module's directory.
# Without the mirror of Stevia, one of these packages or a tool the tests skip with the reason.

import fcntl
import functools
import hashlib
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from conftest import PKG, REPO, compile_c

HERE = Path(__file__).resolve().parent
CDIR = HERE / "c"
NAME = "stevia-plinius"
STEVIA = PKG / NAME
DICTATE = PKG / "plinius-dictate"
CACHE = REPO / "build" / "test-cache" / "stevia"
DEPS_CACHE = REPO / "build" / "test-cache" / "stevia-deps"
PACMAN = REPO / "build" / "cache" / "pacman"
# Package name, architecture (None: any); the newest version in the cache is taken
DEP_PACKAGES = (("feedbackd", "x86_64"), ("libgmobile", "x86_64"), ("glib2-devel", None))
# pkg-config modules the build and the test programs need from the host
HOST_PKGS = ("dconf", "gio-2.0", "gio-unix-2.0", "gnome-desktop-3.0",
             "gsettings-desktop-schemas", "gstreamer-1.0", "gstreamer-app-1.0", "gtk+-3.0",
             "gtk+-wayland-3.0", "json-glib-1.0", "libhandy-1", "libsystemd", "libsoup-3.0",
             "wayland-client", "wayland-protocols", "xkbcommon", "hunspell")
# Changes when the way the tree is built changes (part of the cache key)
BUILD_STEPS = "meson -Dtests=false; ninja: static libraries, schema enums; v1"
HOST_SCHEMAS = Path("/usr/share/glib-2.0/schemas")


class Unavailable(Exception):
    """Something the build needs is missing on the host or in the caches: the tests skip."""


def _git(*args, cwd=None):
    # The mirror belongs to the build's user namespace: allow it for this call only
    return subprocess.run(["git", "-c", "safe.directory=*", *args], cwd=cwd, check=True,
                          capture_output=True, text=True)


# ----- Packages from the build's cache -----

def _newest(name, arch):
    """The newest cached package file of name (any architecture when arch is None)."""
    pattern = re.compile(rf"^{re.escape(name)}-([^-]+-[^-]+)-({arch or '[a-z0-9_]+'})"
                         r"\.pkg\.tar\.(zst|xz)$")
    found = [p for p in PACMAN.glob(f"{name}-*") if pattern.match(p.name)] \
        if PACMAN.is_dir() else []
    if not found:
        raise Unavailable(f"no {name} ({arch or 'any arch'}) package in {PACMAN}")
    if shutil.which("vercmp"):
        def cmp(a, b):
            va, vb = pattern.match(a.name).group(1), pattern.match(b.name).group(1)
            out = subprocess.run(["vercmp", va, vb], capture_output=True, text=True).stdout
            return int(out.strip() or 0)
        found.sort(key=functools.cmp_to_key(cmp))
    else:
        found.sort()
    return found[-1]


def deps():
    """Directory with the unpacked packages (usr/...), made once per set of package files."""
    files = [_newest(name, arch) for name, arch in DEP_PACKAGES]
    if not shutil.which("bsdtar"):
        raise Unavailable("no bsdtar on the host")
    key = hashlib.sha256("\n".join(f.name for f in files).encode()).hexdigest()[:16]
    root = DEPS_CACHE / key
    DEPS_CACHE.mkdir(parents=True, exist_ok=True)
    with open(DEPS_CACHE / ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if (root / "done").exists():
            return root
        # Only the newest set is kept
        for old in DEPS_CACHE.iterdir():
            if old.is_dir():
                shutil.rmtree(old, ignore_errors=True)
        root.mkdir()
        for f in files:
            subprocess.run(["bsdtar", "-xf", str(f), "-C", str(root), "--exclude", ".*"],
                           check=True, capture_output=True)
        for pc in (root / "usr" / "lib" / "pkgconfig").glob("*.pc"):
            pc.write_text(re.sub(r"^prefix=.*$", f"prefix={root / 'usr'}", pc.read_text(),
                                 flags=re.M))
        (root / "done").write_text("\n".join(f.name for f in files) + "\n")
    return root


def deps_env(root, base=None):
    """Environment for building and running against the unpacked packages."""
    env = dict(os.environ if base is None else base)
    env["PKG_CONFIG_PATH"] = ":".join(filter(None, (str(root / "usr" / "lib" / "pkgconfig"),
                                                    env.get("PKG_CONFIG_PATH"))))
    env["LD_LIBRARY_PATH"] = ":".join(filter(None, (str(root / "usr" / "lib"),
                                                    env.get("LD_LIBRARY_PATH"))))
    return env


# ----- The prepared and compiled tree -----

def _plan():
    """[(kind, name in srcdir, location, commit)] of the PKGBUILD's sources."""
    import prepare_helper
    sources, _noextract, _ = prepare_helper.read(NAME)
    plan = []
    for entry in sources:
        fname, kind, loc, fragment = prepare_helper.parse(entry)
        if kind == "local":
            plan.append(("local", Path(loc).name, STEVIA / loc, None))
            continue
        if kind != "git":
            raise Unavailable(f"{entry}: not a git source")
        ref = fragment.partition("=")[2] if fragment else "HEAD"
        found = None
        for mirror in (prepare_helper.SRCDEST / fname, STEVIA / fname):
            if not mirror.is_dir():
                continue
            try:
                commit = _git("rev-parse", "-q", "--verify", f"{ref}^{{commit}}",
                              cwd=mirror).stdout.strip()
            except subprocess.CalledProcessError:
                continue
            found = (mirror, commit)
            break
        if not found:
            raise Unavailable(f"{fname}: {ref} is in no mirror ({prepare_helper.SRCDEST})")
        plan.append(("git", fname, found[0], found[1]))
    return plan


def _key(plan, extra):
    h = hashlib.sha256()
    h.update((STEVIA / "PKGBUILD").read_bytes())
    h.update(BUILD_STEPS.encode())
    for kind, fname, loc, commit in plan:
        h.update(f"{kind} {fname} {commit}\n".encode())
        if kind == "local":
            h.update(Path(loc).read_bytes())
    h.update(extra.encode())
    return h.hexdigest()[:16]


class Build:
    """The prepared tree (src), its meson build (build) and the unpacked packages (deps)."""

    def __init__(self, work, deps_root):
        self.work = Path(work)
        self.src = self.work / "src" / "stevia"
        self.build = self.work / "build"
        self.deps = Path(deps_root)

    def env(self, base=None):
        return deps_env(self.deps, base)

    def cflags(self):
        """Compiler flags of a test program that includes a .c file of src/."""
        src, b = self.src, self.build
        incs = [src, src / "src", src / "src" / "contrib", src / "src" / "completers", b,
                b / "src", b / "src" / "dbus", b / "protocol", b / "src" / "completers"]
        # As the project's meson.build
        return [*(f"-I{p}" for p in incs), "-DLIBFEEDBACK_USE_UNSTABLE_API",
                "-DG_LOG_USE_STRUCTURED", "-DGMOBILE_USE_UNSTABLE_API",
                "-DGLIB_VERSION_MIN_REQUIRED=GLIB_VERSION_2_80",
                "-DGLIB_VERSION_MAX_REQUIRED=GLIB_VERSION_2_80"]

    def libs(self):
        """The static libraries to link: libpos and the completers it uses."""
        b = self.build / "src"
        return [b / "libpos.a", *sorted((b / "completers").glob("*.a"))]

    def pkg_flags(self, *pkgs):
        r = subprocess.run(["pkg-config", "--cflags", "--libs", *pkgs], env=self.env(),
                           capture_output=True, text=True)
        if r.returncode != 0:
            raise Unavailable(f"pkg-config: {r.stderr.strip()}")
        return r.stdout.split()


def _run(cmd, env, timeout=900):
    r = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise AssertionError(f"{' '.join(map(str, cmd))} failed:\n{r.stdout[-4000:]}\n"
                             f"{r.stderr[-4000:]}")
    return r


def prepared_build():
    """Stevia with our prepare() applied and its libraries compiled; made once per key under
    build/test-cache/stevia/<key>, only the newest kept."""
    for tool in ("meson", "ninja", "wayland-scanner", "glib-compile-resources",
                 "glib-compile-schemas", "pkg-config", "cc", "git"):
        if not shutil.which(tool):
            raise Unavailable(f"no {tool} on the host")
    deps_root = deps()
    env = deps_env(deps_root)
    missing = [p for p in (*HOST_PKGS, "libfeedback-0.0", "gmobile")
               if subprocess.run(["pkg-config", "--exists", p], env=env).returncode != 0]
    if missing:
        raise Unavailable(f"missing on the host: {', '.join(missing)}")
    import prepare_helper
    plan = _plan()
    key = _key(plan, deps_root.name)
    work = CACHE / key
    CACHE.mkdir(parents=True, exist_ok=True)
    with open(CACHE / ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if (work / "done").exists():
            return Build(work, deps_root)
        for old in CACHE.iterdir():
            if old.is_dir():
                shutil.rmtree(old, ignore_errors=True)
        srcdir = work / "src"
        srcdir.mkdir(parents=True)
        for kind, fname, loc, commit in plan:
            if kind == "local":
                os.symlink(loc, srcdir / fname)
                continue
            _git("clone", "-q", "-s", "--no-checkout", str(loc), str(srcdir / fname))
            _git("checkout", "-q", "--detach", commit, cwd=srcdir / fname)
        real = prepare_helper.populate
        prepare_helper.populate = lambda name, srcdir: None
        try:
            r = prepare_helper.run_prepare(NAME, work)
        finally:
            prepare_helper.populate = real
        if r.returncode != 0:
            shutil.rmtree(work, ignore_errors=True)
            raise AssertionError(f"prepare() failed:\n{r.stdout[-3000:]}\n{r.stderr[-3000:]}")
        # The links to pkgbuilds/ are not needed any more: the tree has its copies
        for kind, fname, _loc, _c in plan:
            if kind == "local":
                (srcdir / fname).unlink()
        tools = deps_root / "usr" / "bin"
        native = work / "native.ini"
        native.write_text(
            "[binaries]\n"
            f"glib-mkenums = ['{sys.executable}', '{tools / 'glib-mkenums'}']\n"
            f"gdbus-codegen = ['{sys.executable}', '{tools / 'gdbus-codegen'}']\n")
        build = work / "build"
        try:
            _run(["meson", "setup", "--native-file", str(native), "-Dtests=false",
                  "-Duim=disabled", "-Dgovarnam=disabled", "-Dgtk_doc=false",
                  "-Dbuildtype=debug", str(build), str(srcdir / "stevia")], env)
            targets = _run(["ninja", "-C", str(build), "-t", "targets", "all"], env).stdout
            libs = re.findall(r"^(src/(?:completers/)?lib[\w-]+\.a):", targets, re.M)
            _run(["ninja", "-C", str(build), *libs, "data/mobi.phosh.osk.enums.xml"], env)
        except AssertionError:
            # Never a half build in the cache
            shutil.rmtree(work, ignore_errors=True)
            raise
        (work / "done").write_text("")
    return Build(work, deps_root)


def harness_program(build, out_dir):
    """c/stevia_dictation_harness.c with c/stevia_osk_access.c and c/stevia_emoji_access.c,
    linked against the build. The words completer (0015) is compiled in from the tree once more,
    ahead of the libraries, so their copy stays out: its lists come from
    $PLINIUS_TEST_WORDS_DIR instead of /usr/share/plinius-words (Session.run(words=...))."""
    flags = [f"-I{CDIR}", *build.cflags(), '-DPOS_WORDS_DIR=g_getenv ("PLINIUS_TEST_WORDS_DIR")']
    pc = build.pkg_flags(*HOST_PKGS, "libfeedback-0.0", "gmobile")
    libs = [str(p) for p in build.libs()]
    # The static libraries need each other: name them twice
    return compile_c(Path(out_dir) / "stevia_dictation_harness",
                     [CDIR / "stevia_dictation_harness.c", CDIR / "stevia_osk_access.c",
                      CDIR / "stevia_emoji_access.c",
                      build.src / "src" / "completers" / "pos-completer-words.c"],
                     flags=[*flags, *libs, *libs, *pc, "-lm"])


# ----- What the program runs in: display, schemas, bus -----

def dictate_interface():
    """The introspection XML of the real dictation service (plinius-dictated.c)."""
    sys.path.insert(0, str(HERE.parent / "gcc"))
    try:
        from gcc_harness import interface_xml
    finally:
        sys.path.pop(0)
    return interface_xml(DICTATE / "plinius-dictated.c", "org.plinius.Dictate1")


def installed_overrides():
    """The .gschema.override files our packages install (package() puts them into
    usr/share/glib-2.0/schemas)."""
    found = []
    for f in sorted(PKG.glob("*/*.gschema.override")):
        pkgbuild = (f.parent / "PKGBUILD").read_text()
        body = pkgbuild[pkgbuild.find("package()"):]
        if re.search(rf"install\b[^\n]*{re.escape(f.name)}[^\n]*glib-2\.0/schemas", body):
            found.append(f)
    return found


def compile_schemas(build, out, *, dictate_schema=True, overrides=()):
    """The host's schemas (GNOME's desktop settings), Stevia's, every schema of ours (without
    plinius-dictate's if dictate_schema is False) and the given overrides, compiled into out."""
    out.mkdir(parents=True)
    for pattern in ("*.gschema.xml", "*.enums.xml"):
        for f in HOST_SCHEMAS.glob(pattern):
            shutil.copy(f, out / f.name)
    shutil.copy(build.src / "data" / "mobi.phosh.osk.gschema.xml", out)
    shutil.copy(build.build / "data" / "mobi.phosh.osk.enums.xml", out)
    for f in PKG.glob("*/*.gschema.xml"):
        if dictate_schema or f.name != "org.plinius.dictate.gschema.xml":
            shutil.copy(f, out / f.name)
    for f in overrides:
        shutil.copy(f, out / f.name)
    r = subprocess.run(["glib-compile-schemas", str(out)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return out


BUS_CONFIG = """<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig>
  <type>session</type>
  <listen>unix:path={socket}</listen>
  <auth>EXTERNAL</auth>
  <servicedir>{services}</servicedir>
  <policy context="default">
    <allow send_destination="*" eavesdrop="true"/>
    <allow eavesdrop="true"/>
    <allow own="*"/>
  </policy>
</busconfig>
"""

# Noise of the host, not of the code under test: icons are SVG, which the host's gdk-pixbuf
# loads through glycin only in a sandbox (the keys are drawn without them); logind is on the
# system bus, which points at nothing during the tests; Stevia's own speech input finds no
# GStreamer plugins (on purpose: it would open the host's sound server); the host may lack
# hunspell's en_US dictionary and has no plinius-words (the completer of 50_stevia-plinius)
NOISE = re.compile(r"^(CRITICAL|WARNING) (Gtk|Gdk): (gtk_icon_info_load_symbolic_for_context|"
                   r"gdk_cairo_surface_create_from_pixbuf|gtk_css_style_render_icon_surface)|"
                   r"^WARNING pos-logind-session: Failed to get logind manager proxy|"
                   r"^(CRITICAL|WARNING) pos-speech-input: (Failed to create audio source "
                   r"pipeline: no element|No audio pipeline)|"
                   r"^(CRITICAL|WARNING) pos-completer-manager: Failed to init default "
                   r"completer '(hunspell': Failed to find dictionary|words': No word list)")


class Result:
    def __init__(self, stdout, returncode):
        self.text = stdout
        self.returncode = returncode
        self.lines = stdout.splitlines()
        self.stderr = ""
        # [(step, [lines])] in order
        self.blocks = []
        for line in self.lines:
            if line.startswith("> "):
                self.blocks.append((line[2:], []))
            elif self.blocks and line != "END":
                self.blocks[-1][1].append(line)

    def after(self, index):
        """Lines of the index-th step (0 is the first)."""
        return self.blocks[index][1]

    def block(self, step, n=0):
        """Lines of the n-th step that is exactly step."""
        return [lines for s, lines in self.blocks if s == step][n]

    def index(self, step, n=0):
        """Position of the n-th step that is exactly step."""
        return [i for i, (s, _l) in enumerate(self.blocks) if s == step][n]

    def index_of(self, line):
        """Position of the step during which line was printed first."""
        return next(i for i, (_s, lines) in enumerate(self.blocks) if line in lines)

    def problems(self):
        """Warnings and criticals that are not the host's noise, and errors on stderr."""
        return [line for line in self.lines
                if line.startswith(("CRITICAL", "WARNING", "UNKNOWN", "emit ", "touch NOKEY",
                                    "keymap INVALID")) and not NOISE.search(line)] + \
            [line for line in self.stderr.splitlines() if "ERROR" in line or "CRITICAL" in line]

    def states(self, kind):
        """The values of every "<kind> a=1 b=2" line, as dicts, in order."""
        out = []
        for line in self.lines:
            if line.startswith(kind + " "):
                out.append(dict(kv.split("=", 1) for kv in line.split()[1:] if "=" in kv))
        return out


class Session:
    """Per test module: the program, a display, the interface file and schema directories."""

    def __init__(self, build, base):
        self.build = build
        self.base = Path(base)
        self.program = harness_program(build, self.base)
        self.interface = self.base / "org.plinius.Dictate1.xml"
        self.interface.write_text(dictate_interface())
        self._schemas = {}
        (self.base / "no-gst-plugins").mkdir()
        # Unix socket paths are short: a directory of our own in /tmp
        self.short = Path(tempfile.mkdtemp(prefix="stevia-", dir="/tmp"))
        self.broadwayd = None
        self._start_display()

    def _start_display(self):
        tool = shutil.which("broadwayd")
        if tool is None:
            raise Unavailable("no broadwayd (gtk3) on the host")
        run = self.short / "run"
        run.mkdir(mode=0o700)
        self.runtime = run
        # HTTP on a unix socket: no TCP port; the program's socket is named after this directory
        self.broadwayd = subprocess.Popen([tool, "-u", str(run / "http"), ":5"],
                                          env=dict(os.environ, XDG_RUNTIME_DIR=str(run)),
                                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                          text=True)
        deadline = time.monotonic() + 10
        while not (run / "http").exists():
            if self.broadwayd.poll() is not None or time.monotonic() > deadline:
                out = self.broadwayd.stdout.read() if self.broadwayd.poll() is not None else ""
                self.close()
                raise Unavailable(f"broadwayd did not start: {out}")
            time.sleep(0.01)

    def schemas(self, variant):
        """plain: our schemas without overrides; shipped: with every override our packages
        install; no-dictate: without plinius-dictate's schema."""
        if variant not in self._schemas:
            out = self.base / f"schemas-{variant}"
            if variant == "plain":
                compile_schemas(self.build, out)
            elif variant == "shipped":
                compile_schemas(self.build, out, overrides=installed_overrides())
            elif variant == "no-dictate":
                compile_schemas(self.build, out, dictate_schema=False)
            else:
                raise ValueError(variant)
            self._schemas[variant] = out
        return self._schemas[variant]

    def run(self, *steps, schemas="plain", service=True, bus=True, words=None, timeout=60):
        """Runs the program with the steps (see c/stevia_dictation_harness.c) on a private
        session bus (none with bus=False), with the dictation service unless service is
        False. words: a directory of word lists (<lang>.words) for the words completer;
        without it the completer finds none, as on a host without plinius-words."""
        work = Path(tempfile.mkdtemp(dir=self.short))
        (work / "services").mkdir()
        (work / "home").mkdir()
        socket = work / "bus"
        (work / "bus.conf").write_text(BUS_CONFIG.format(socket=socket,
                                                         services=work / "services"))
        daemon = subprocess.Popen(["dbus-daemon", "--nofork", "--config-file",
                                   str(work / "bus.conf")], stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + 10
            while not socket.exists():
                if daemon.poll() is not None or time.monotonic() > deadline:
                    raise AssertionError("dbus-daemon did not start")
                time.sleep(0.01)
            env = {
                "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                "HOME": str(work / "home"),
                "XDG_RUNTIME_DIR": str(self.runtime),
                "XDG_DATA_DIRS": "/usr/share",
                "XDG_CONFIG_HOME": str(work / "home" / ".config"),
                "XDG_CACHE_HOME": str(work / "home" / ".cache"),
                "GDK_BACKEND": "broadway",
                "BROADWAY_DISPLAY": ":5",
                "DBUS_SESSION_BUS_ADDRESS": f"unix:path={socket}" if bus else
                "unix:path=/nonexistent/plinius-tests/session-bus",
                "DBUS_SYSTEM_BUS_ADDRESS": "unix:path=/nonexistent/plinius-tests/system-bus",
                "GSETTINGS_BACKEND": "memory",
                "GSETTINGS_SCHEMA_DIR": str(self.schemas(schemas)),
                "NO_AT_BRIDGE": "1",
                # Stevia's speech input starts GStreamer: no plugins, so no scan of the host's
                # on every start (the microphone key does not use it)
                "GST_PLUGIN_SYSTEM_PATH_1_0": str(self.base / "no-gst-plugins"),
                "GST_PLUGIN_PATH_1_0": str(self.base / "no-gst-plugins"),
                "GST_REGISTRY_1_0": str(self.base / "gst-registry.bin"),
                "LC_ALL": "C.UTF-8",
                "PLINIUS_TEST_WORDS_DIR": str(words) if words else
                "/nonexistent/plinius-tests/words",
            }
            for name in ("PLINIUS_TEST_GCOV", "GCOV_PREFIX", "GCOV_PREFIX_STRIP"):
                if name in os.environ:
                    env[name] = os.environ[name]
            env = self.build.env(env)
            args = ([f"service:{self.interface}"] if service else []) + list(steps)
            r = subprocess.run([str(self.program), *args], env=env, capture_output=True,
                               text=True, timeout=timeout)
            result = Result(r.stdout, r.returncode)
            result.stderr = r.stderr
            if r.returncode == 77:
                raise Unavailable("the program found no display")
            assert r.returncode == 0 and result.lines[-1:] == ["END"], \
                f"exit {r.returncode}:\n{result.text[-4000:]}\n{r.stderr[-2000:]}"
            return result
        finally:
            daemon.send_signal(signal.SIGTERM)
            try:
                daemon.wait(5)
            except subprocess.TimeoutExpired:
                daemon.kill()
            shutil.rmtree(work, ignore_errors=True)

    def close(self):
        if self.broadwayd and self.broadwayd.poll() is None:
            self.broadwayd.terminate()
            try:
                self.broadwayd.wait(5)
            except subprocess.TimeoutExpired:
                self.broadwayd.kill()
        if self.broadwayd and self.broadwayd.stdout:
            self.broadwayd.stdout.close()
        shutil.rmtree(self.short, ignore_errors=True)

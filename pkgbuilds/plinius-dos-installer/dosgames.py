"""DOS games that ScummVM does not know: a launcher that starts them in DOSBox."""

import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

from . import gameicon, keyboard, library, presets, sandbox
from .dosbox import ENV, PHONE_CONFIG, _quote
from .scummvm import DATA

APPS = DATA / "applications"
ICONS = DATA / "plinius-dos-installer/icons"
PREFIX = "org.plinius.DOSGame."
MARKER = "X-Plinius-DOS-Game"
# Which way the launcher's icon was chosen: launchers without it (from 0.1-16 and older, the PC
# icon for every game) get theirs anew when the app starts (update_icons)
ICON_KEY, ICON_VERSION = "X-Plinius-DOS-Icon", "2"
SCUMMVM_PACK = Path("/usr/share/scummvm/gui-icons.dat")

PROGRAM_EXTS = (".EXE", ".COM", ".BAT")
# Never the game itself: installers, sound setup, uninstallers, DOS extenders
NOT_THE_GAME = re.compile(r"^(INSTALL|SETUP|UNINST|UNINSTAL|SETSOUND|SOUND|SNDSETUP|CONFIG|"
                          r"DOS4GW|DOS32A|PMODEW|CWSDPMI|README|VESA|UNIVBE|IMS|MIDPAK|"
                          r"DIGPAK|LOADPATS|CATALOG)\b", re.I)


def drive(folder):
    """The folder that is C: for the game: c/ after an installer, game/ otherwise."""
    return folder / "c" if (folder / "c").is_dir() else folder / "game"


def candidates(root):
    """Possible start files below root as (DOS folder, file), the likely ones first: a file
    named like its folder, then .BAT before .EXE before .COM, then by size."""
    found = []
    for dirpath, _dirs, files in os.walk(root):
        rel = os.path.relpath(dirpath, root)
        depth = 0 if rel == "." else rel.count(os.sep) + 1
        if depth > 2:
            continue
        dos_dir = "" if rel == "." else rel.replace(os.sep, "\\").upper()
        for f in files:
            stem, ext = os.path.splitext(f.upper())
            if ext not in PROGRAM_EXTS or NOT_THE_GAME.match(stem):
                continue
            size = os.path.getsize(os.path.join(dirpath, f))
            folder_name = os.path.basename(dos_dir)
            score = (stem != folder_name[:8], depth, {".BAT": 0, ".EXE": 1, ".COM": 2}[ext], -size)
            found.append((score, dos_dir, f.upper()))
    return [(d, f) for _s, d, f in sorted(found)]


def _app_id(game):
    base = re.sub(r"[^A-Za-z0-9]+", "_", game.folder.name).strip("_")[:40] or "game"
    digest = hashlib.sha256(game.folder.name.encode()).hexdigest()[:8]
    return f"{PREFIX}{base}_{digest}"


def _pc_icon():
    try:
        with zipfile.ZipFile(SCUMMVM_PACK) as z:
            return z.read("icons/platforms/pc.png")
    except (OSError, KeyError, zipfile.BadZipFile):
        return None


def icon_files(game):
    """The icon files of the game's launcher: <app id>-<hash>.png, <app id>.png up to 0.1-16."""
    app_id = _app_id(game)
    try:
        return sorted(p for p in ICONS.iterdir()
                      if p.name == f"{app_id}.png" or p.name.startswith(f"{app_id}-"))
    except OSError:
        return []


def _icon(game):
    """The game's own picture (gameicon), else ScummVM's PC icon, as a file of the game's own;
    the DOSBox icon without either. The content's hash is in the file name: a new picture
    changes the launcher too, so Phosh loads it instead of keeping the old one for the path."""
    data = gameicon.find(drive(game.folder), game.dir, within=game.folder) or _pc_icon()
    old = icon_files(game)
    path = None
    if data:
        path = ICONS / f"{_app_id(game)}-{hashlib.sha256(data).hexdigest()[:12]}.png"
        if path not in old:
            ICONS.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name("." + path.name + ".tmp")
            tmp.write_bytes(data)
            os.replace(tmp, path)
    for p in old:
        if p != path:
            p.unlink(missing_ok=True)
    return str(path) if path else "dosbox"


def _escape(text):
    return text.replace("\\", "\\\\").replace("\n", " ").replace("\r", "")


def write_launcher(game):
    """Writes the game's launcher, only when it changed; returns its path."""
    app_id = _app_id(game)
    icon = _icon(game)
    # Exec goes through the DOS Installer: the folder name may hold spaces and quotes
    content = (
        "[Desktop Entry]\n"
        "Type=Application\n"
        f"Name={_escape(game.title)}\n"
        "Comment=MS-DOS game\n"
        "Comment[de]=MS-DOS-Spiel\n"
        f"Exec=plinius-dos-installer --play {app_id[len(PREFIX):]}\n"
        f"Icon={_escape(icon)}\n"
        "Terminal=false\n"
        "StartupNotify=false\n"
        "Categories=Game;\n"
        "X-Purism-FormFactor=Workstation;Mobile;\n"
        f"{MARKER}={game.folder.name}\n"
        f"{ICON_KEY}={ICON_VERSION}\n"
    )
    path = APPS / f"{app_id}.desktop"
    try:
        if path.read_text(encoding="utf-8") == content:
            return path
    except (OSError, UnicodeError):
        pass
    APPS.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("." + path.name + ".tmp")
    tmp.write_text(content, encoding="utf-8")
    os.replace(tmp, path)
    return path


def update_icons(games):
    """The launchers written before the games' own icons get theirs; returns how many."""
    done = 0
    for game in games:
        if game.kind != "dosbox" or not game.folder:
            continue
        path = APPS / f"{_app_id(game)}.desktop"
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            continue
        if f"\n{ICON_KEY}={ICON_VERSION}\n" not in text:
            write_launcher(game)
            done += 1
    return done


def remove_launcher(game):
    if not game.folder:
        return
    for p in (APPS / f"{_app_id(game)}.desktop", *icon_files(game)):
        try:
            p.unlink()
        except FileNotFoundError:
            pass


def find_by_launcher(key, games):
    for g in games:
        if g.folder and _app_id(g)[len(PREFIX):] == key:
            return g
    return None


# plinius-scummvm-launchers' launchers: org.plinius.ScummVM.<target>.desktop
SCUMMVM_PREFIX = "org.plinius.ScummVM."


def find_by_app_id(app_id, games):
    """The game of a launcher in the app grid (its desktop id, ".desktop" optional): a DOS game's
    own or plinius-scummvm-launchers' of a ScummVM target; None for any other."""
    if app_id.endswith(".desktop"):
        app_id = app_id[:-len(".desktop")]
    if app_id.startswith(PREFIX):
        return find_by_launcher(app_id[len(PREFIX):], games)
    if app_id.startswith(SCUMMVM_PREFIX):
        target = app_id[len(SCUMMVM_PREFIX):].lower()
        return next((g for g in games if target in (t.lower() for t in g.targets)), None) if target else None
    return None


def removal(game):
    """What removing the game deletes: "folder" (a DOS game's folder, saved games included),
    "files" (a ScummVM game the DOS Installer installed; ScummVM keeps the saved games) or "list"
    (a game added in ScummVM some other way: only taken off the list)."""
    if game.folder is None:
        return "list"
    return "folder" if game.kind == "dosbox" else "files"


# The game's own setup for sound and controls, the likeliest name first; INSTALL last, as some
# games install again with it
SETUP_NAMES = ("SETUP", "SETSOUND", "SNDSETUP", "SOUND", "CONFIG", "INSTALL")


def setup_program(game):
    """The game's setup as (DOS folder, file): beside the game, else in the
    top folder of C:; None without one."""
    if not game.folder:
        return None
    c = drive(game.folder)
    for dos_dir in dict.fromkeys((game.dir, "")):
        host = presets._host_file(c, dos_dir) if dos_dir else c
        try:
            files = {f.upper() for f in os.listdir(host) if (host / f).is_file()}
        except OSError:
            continue
        for name in SETUP_NAMES:
            for ext in PROGRAM_EXTS:
                if name + ext in files:
                    return dos_dir, name + ext
    return None


def play(game, setup=False):
    """Starts the game in DOSBox and waits until it is closed; with setup its setup instead
    (setup_program), when it has one."""
    c = drive(game.folder)
    folder, program = (setup and setup_program(game)) or (game.dir, game.program)
    # The mouse driver's sensitivity: a small program, on a drive of its own only until it ran
    mouse = presets.mouse_speed(game.mouse)
    tools = tempfile.mkdtemp(prefix="plinius-dos-mouse-") if mouse else None
    if tools:
        Path(tools, "MOUSE.COM").write_bytes(presets.mouse_program(mouse))
    with tempfile.NamedTemporaryFile("w", prefix="plinius-dos-game-", suffix=".conf",
                                     delete=False) as f:
        f.write(PHONE_CONFIG)
        if game.dosbox:
            f.write("\n" + presets.dosbox_conf(game.dosbox))
        f.write("\n[autoexec]\n")
        f.write(f"mount c {_quote(str(c))}\n")
        if tools:
            f.write(f"mount y {_quote(tools)}\ny:\\mouse.com\nmount -u y\n")
        if game.cd:
            f.write(f"imgmount d {_quote(str(game.folder / game.cd))} -t iso\n")
        f.write("c:\n")
        if folder:
            f.write(f"cd \\{folder}\n")
        f.write(f"{program}\nexit\n")
        conf = f.name
    controls = touch_controls(game)
    try:
        return _run_in_sandbox(game, conf, tools)
    finally:
        os.unlink(conf)
        stop_touch_controls(controls)
        if tools:
            shutil.rmtree(tools, ignore_errors=True)


def _run_in_sandbox(game, conf, tools):
    """DOSBox in the game's sandbox (sandbox.py): the game's folder writable, its record
    (plinius-game.json) only readable, so a game cannot change what the next start runs; the
    configuration, the mouse program and DOSBox's own settings only readable. Returns DOSBox's
    exit code, 1 when there is no sandbox for it: the game does not start without one."""
    real = sandbox.allowed(game.folder)
    if real is None:
        print(f"{game.folder}: a game's folder must lie in the home folder or on a memory card",
              file=sys.stderr)
        return 1
    ro = [(real / library.RECORD, game.folder / library.RECORD), conf, Path.home() / ".dosbox"]
    if tools:
        ro.append(tools)
    try:
        return sandbox.run(["dosbox", "-userconf", "-conf", conf], _app_id(game),
                           rw=[(real, game.folder)], ro=ro, env=ENV)
    except sandbox.SandboxError as e:
        print(f"no sandbox for {game.title}: {e}", file=sys.stderr)
        return 1


# Stick and buttons on the screen beside the picture, shown while DOSBox's window is active
TOUCH_CONTROLS = "plinius-touch-controls"


def touch_controls(game):
    """Starts the touch controls for the game; None when they are off for it or not
    installed."""
    exe = shutil.which(TOUCH_CONTROLS)
    if not game.controls or not exe:
        return None
    try:
        return subprocess.Popen([exe, "--app-id", keyboard.APP_ID,
                                 *presets.touch_args(game.touch, game.program)])
    except OSError:
        return None


def stop_touch_controls(proc):
    if proc is None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=2)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()

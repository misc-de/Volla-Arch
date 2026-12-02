"""Runs a DOS installer in DOSBox 0.74 with the phone's settings.

The installer comes with the game, nobody checked it: DOSBox runs it in the games' sandbox
(sandbox.py), where it may change only drive C: (the game's new folder) and its own drive, A:
(the floppies, in the work folder) or D: (an unpacked folder), and only read the CD image, the
configuration and DOSBox's own settings; no network, no D-Bus, nothing else of the home folder.
"""

import contextlib
import os
import shutil
import tempfile
import threading
from pathlib import Path

from . import keyboard, presets, sandbox, sources
from .floppies import FloppySet

# DOSBox's window gets a fixed app id, under which Stevia keeps the Terminal layout for it. ALARM's
# SDL 1.2 is sdl12-compat on SDL 3 (Wayland), older stacks use SDL 2 or X11: one name for each.
ENV = dict(os.environ, SDL_APP_ID=keyboard.APP_ID, SDL_VIDEO_WAYLAND_WMCLASS=keyboard.APP_ID,
           SDL_VIDEO_X11_WMCLASS=keyboard.APP_ID)
# The installers' sandbox, for the compositor (its security context)
SANDBOX_APP_ID = "org.plinius.DOSInstaller.Setup"


def _userconf():
    """DOSBox's own settings (-userconf), read-only in the sandbox."""
    return Path.home() / ".dosbox"

# Fullscreen in a 4:3 mode, the shape of the picture: sdl12-compat keeps the mode a fixed
# logical size and scales it into the window, and does not tell DOSBox when the phone turns.
# With the desktop size the mode had the shape of the orientation DOSBox started in, and the
# other one squeezed it small into the middle; a 4:3 mode fills the screen's width upright and
# its height lying, also after a turn. 1440x1080 is 1:1 lying on the 1080 px panel.
# Keysyms instead of scancodes: Stevia sends made-up keycodes with its own keymap, which
# SDL 1.2 cannot turn into scancodes.
PHONE_CONFIG = """\
[sdl]
fullscreen=true
fullresolution=1440x1080
output=opengl
usescancodes=false

[render]
aspect=true
"""


def _quote(path):
    # DOSBox's MOUNT takes a path in double quotes; it has no escape for a quote inside
    if '"' in path:
        raise ValueError(f"path with a double quote: {path}")
    return f'"{path}"'


def write_config(path, autoexec, settings=None):
    """settings: further DOSBox settings ({section: {key: value}}, see presets)."""
    with open(path, "w") as f:
        f.write(PHONE_CONFIG)
        if settings:
            f.write("\n" + presets.dosbox_conf(settings))
        f.write("\n[autoexec]\n")
        f.write("\n".join(autoexec) + "\n")


INSTALLER_NAMES = ("INSTALL", "SETUP", "INSTALAR", "INSTALLA", "INSTALLE")
PROGRAM_EXTS = (".BAT", ".COM", ".EXE")


def find_installer(files):
    """The installer among the files of disk 1 (DOS paths, upper case), or None. A batch file
    goes first: it is how many disks start the real installer with the right options."""
    for name in INSTALLER_NAMES:
        for ext in PROGRAM_EXTS:
            if name + ext in files:
                return name + ext
    programs = [p for p in files if "/" not in p and p.endswith(PROGRAM_EXTS)]
    return programs[0] if len(programs) == 1 else None


# Installing on its own (a preset's commands): as fast as DOSBox goes, nobody types
AUTOMATIC = {"cpu": {"cycles": "max"}}


def install_from_floppies(images, target, program=None, log=print, work=None, started=None,
                          plan=None):
    """Mounts the floppy images as A: and target as C:, runs program on A: (found by itself
    when None) and waits until DOSBox is closed. Returns DOSBox's exit code and the disks.
    started(disks) is called once DOSBox runs, so a disk can also be inserted by hand.
    plan (a presets.InstallPlan) prepares the drives first; with commands of its own they run
    instead of the installer, without the keyboard. sandbox.SandboxError when DOSBox has no
    sandbox: it does not run without one."""
    os.makedirs(target, exist_ok=True)
    # Real paths: bound at the same place in the sandbox, where the watcher finds them again in
    # DOSBox's open files
    target = os.path.realpath(target)
    work = os.path.realpath(work or tempfile.mkdtemp(prefix="plinius-dos-installer-"))
    drive = os.path.join(work, "a")
    disks = FloppySet(images, drive, log=log)
    automatic = bool(plan and plan.automatic)
    if plan and plan.program:
        program = plan.program
    if program is None and not automatic:
        program = find_installer(disks.disks[0].files)
        if program is None:
            shutil.rmtree(work, ignore_errors=True)
            raise FileNotFoundError("no installer on disk 1")
        log(f"installer: {program}")
    disks.build()
    disks.insert(0)
    if plan:
        presets.prepare_drive(plan, drive, target, log=log)
    config = os.path.join(work, "install.conf")
    mount_a = f"mount a {_quote(drive)} -t floppy"
    if disks.label:
        mount_a += f" -label {disks.label[:11].replace(' ', '_')}"
    steps = plan.commands if automatic else ["a:", program]
    write_config(config, [
        f"mount c {_quote(target)}",
        mount_a,
        *steps,
        # Back to the app once the installer is done
        "exit",
    ], AUTOMATIC if automatic else None)
    stop = threading.Event()
    watcher = None
    try:
        with sandbox.started(["dosbox", "-userconf", "-conf", config], SANDBOX_APP_ID,
                             rw=[target, drive], ro=[config, _userconf()], env=ENV) as proc:
            # DOSBox runs below bubblewrap's processes
            watcher = threading.Thread(target=disks.watch,
                                       args=(stop, lambda: sandbox.descendants(proc.pid)),
                                       name="floppies", daemon=True)
            watcher.start()
            if started and not automatic:
                started(disks)
            with keyboard.ForDosbox(log) if not automatic else contextlib.nullcontext():
                code = proc.wait()
    finally:
        stop.set()
        if watcher:
            watcher.join(timeout=2)
        shutil.rmtree(work, ignore_errors=True)
    log(f"DOSBox ended with {code}")
    return code, disks


def install_from_drive(target, program, cd=None, folder=None, log=print, plan=None):
    """Runs program from D:, which is the CD image cd or the folder, with target as C:.
    Returns DOSBox's exit code once it is closed. plan as for install_from_floppies.
    sandbox.SandboxError when DOSBox has no sandbox."""
    os.makedirs(target, exist_ok=True)
    target = os.path.realpath(target)
    rw, ro = [target], []
    if cd:
        # The image and a .cue's tracks only readable, where DOSBox looks for them
        cd = os.path.abspath(cd)
        for f in sources.cd_files(cd):
            real = os.path.realpath(f)
            if not os.path.isfile(real):
                raise FileNotFoundError(f"no CD image at {f}")
            ro.append((real, os.path.abspath(f)))
    else:
        folder = os.path.realpath(folder)
        rw.append(folder)
    work = tempfile.mkdtemp(prefix="plinius-dos-installer-")
    if plan:
        presets.prepare_drive(plan, None, target, log=log)
    automatic = bool(plan and plan.automatic)
    config = os.path.join(work, "install.conf")
    mount_d = f"imgmount d {_quote(cd)} -t iso" if cd else f"mount d {_quote(folder)}"
    if plan and plan.program:
        program = plan.program
    steps = plan.commands if automatic else ["d:", program]
    write_config(config, [f"mount c {_quote(target)}", mount_d, *steps,
                          "exit"], AUTOMATIC if automatic else None)
    try:
        with keyboard.ForDosbox(log) if not automatic else contextlib.nullcontext():
            code = sandbox.run(["dosbox", "-userconf", "-conf", config], SANDBOX_APP_ID,
                               rw=rw, ro=[config, _userconf(), *ro], env=ENV)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    log(f"DOSBox ended with {code}")
    return code

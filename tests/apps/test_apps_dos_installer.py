# plinius-dos-installer: what the user picked (sources), the FAT reader, the floppy set that swaps
# its disks by itself, the DOSBox configuration and installer runs, the signed list of presets
# and its rules, ScummVM detection and icons, the game library, the DOSBox launchers, the whole
# installation flow, the command line and plinius-scummvm-launchers.
#
# The modules form the package "dosinstall" (as below /usr/lib/plinius-dos-installer); it is
# imported from the repository with every path it keeps (~/.local/share, ~/.config, ~/Games/dos,
# the cache, the keyring) pointed into tmp_path. DOSBox, ScummVM, 7z, innoextract and the network
# are fakes; the signature tests use throw-away keys (apps_gpgkeys).

import base64
import contextlib
import hashlib
import importlib
import importlib.util
import io
import json
import os
import struct
import subprocess
import sys
import tempfile
import threading
import time
import types
import urllib.error
import zipfile
import zlib
from pathlib import Path

import pytest

from apps_gpgkeys import gpg_keys  # noqa: F401  (fixture)
from conftest import PKG, load_script

DOS = PKG / "plinius-dos-installer"


# ----- the package -----

def dosinstall(tmp_root):
    """The package from the repository (once per process); its import-time paths point below
    tmp_root, each test points them at its own tmp_path again (fixture home)."""
    if "dosinstall" not in sys.modules:
        with pytest.MonkeyPatch.context() as mp:
            for var in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME",
                        "PLINIUS_DOS_GAMES"):
                mp.setenv(var, str(tmp_root / var.lower()))
            spec = importlib.util.spec_from_file_location(
                "dosinstall", DOS / "__init__.py", submodule_search_locations=[str(DOS)])
            pkg = importlib.util.module_from_spec(spec)
            sys.modules["dosinstall"] = pkg
            spec.loader.exec_module(pkg)
            for name in ("sources", "fat", "floppies", "keyboard", "presets", "dosbox",
                         "scummvm", "sandbox", "library", "gameicon", "dosgames", "finish",
                         "install", "__main__"):
                importlib.import_module(f"dosinstall.{name}")
    return types.SimpleNamespace(**{n: sys.modules[f"dosinstall.{n}"] for n in (
        "sources", "fat", "floppies", "keyboard", "presets", "dosbox", "scummvm", "sandbox",
        "library", "gameicon", "dosgames", "finish", "install")},
        main=sys.modules["dosinstall.__main__"])


@pytest.fixture(scope="module")
def m(tmp_path_factory):
    return dosinstall(tmp_path_factory.mktemp("dosinstall-import"))


@pytest.fixture(autouse=True)
def private_tempdir(tmp_path, monkeypatch):
    """tempfile's files and folders (DOSBox configurations, work folders) go below tmp_path."""
    tmp = tmp_path / "tmp"
    tmp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp))
    return tmp


class Home(types.SimpleNamespace):
    pass


@pytest.fixture(autouse=True)
def sandboxes(m, tmp_path, monkeypatch):
    """The games' sandbox (sandbox.run, started and output, tested in test_apps_game_sandbox.py)
    as a list of what it was asked for; inside it the command runs through subprocess, which the
    tests fake. The home folder is tmp_path, where the games lie."""
    monkeypatch.setenv("HOME", str(tmp_path))
    calls = []

    def run(argv, app_id, rw=(), ro=(), env=None):
        calls.append(types.SimpleNamespace(how="run", argv=argv, app_id=app_id, rw=rw, ro=ro))
        return m.dosgames.subprocess.run(argv, env=env).returncode

    @contextlib.contextmanager
    def started(argv, app_id, rw=(), ro=(), env=None):
        calls.append(types.SimpleNamespace(how="started", argv=argv, app_id=app_id, rw=rw, ro=ro))
        yield m.dosgames.subprocess.Popen(argv, env=env)

    def output(argv, rw=(), ro=(), env=None, timeout=None):
        calls.append(types.SimpleNamespace(how="output", argv=argv, app_id=None, rw=rw, ro=ro))
        return m.dosgames.subprocess.run(argv, env=env, capture_output=True, text=True,
                                         timeout=timeout)
    monkeypatch.setattr(m.sandbox, "run", run)
    monkeypatch.setattr(m.sandbox, "started", started)
    monkeypatch.setattr(m.sandbox, "output", output)
    return calls


@pytest.fixture
def home(m, tmp_path, monkeypatch):
    """Every path the package writes to, below tmp_path; no network, temp files in tmp_path."""
    h = Home(data=tmp_path / "data", config=tmp_path / "config", games=tmp_path / "Games/dos",
             cache=tmp_path / "cache", keys=tmp_path / "keys")
    monkeypatch.setattr(m.scummvm, "DATA", h.data)
    monkeypatch.setattr(m.scummvm, "CONFIG", h.config)
    monkeypatch.setattr(m.scummvm, "INI", h.config / "scummvm/scummvm.ini")
    monkeypatch.setattr(m.scummvm, "ICONS", h.data / "plinius-dos-installer/scummvm-icons-fetched")
    monkeypatch.setattr(m.dosgames, "APPS", h.data / "applications")
    monkeypatch.setattr(m.dosgames, "ICONS", h.data / "plinius-dos-installer/icons")
    monkeypatch.setattr(m.dosgames, "SCUMMVM_PACK", tmp_path / "share/gui-icons.dat")
    monkeypatch.setattr(m.library, "GAMES", h.games)
    monkeypatch.setattr(m.presets, "CACHE", h.cache)
    monkeypatch.setattr(m.presets, "KEYRING", str(h.keys / "plinius.gpg"))
    monkeypatch.setattr(m.presets, "TRUSTED", str(h.keys / "plinius-trusted"))
    monkeypatch.setattr(m.presets, "REVOKED", str(h.keys / "plinius-revoked"))
    monkeypatch.setattr(m.finish, "LAUNCHERS", str(tmp_path / "no-launchers"))

    def no_network(*_a, **_kw):
        raise AssertionError("network access in a test")
    monkeypatch.setattr(m.presets.urllib.request, "urlopen", no_network)
    return h


class Log(list):
    def __call__(self, text):
        self.append(text)

    def has(self, part):
        return any(part in line for line in self)


@pytest.fixture
def log():
    return Log()


# ----- FAT images -----

def name11(name):
    stem, _, ext = name.rpartition(".") if "." in name.lstrip(".") else (name, "", "")
    return stem.encode("cp437").ljust(8, b" ")[:8] + ext.encode("cp437").ljust(3, b" ")[:3]


def dir_entry(raw_name, attr, first, size):
    return raw_name + bytes([attr]) + b"\0" * 14 + struct.pack("<HI", first, size)


def fat_image(path, tree, *, label=None, fat16=False, total32=False, patch=None):
    """Writes a FAT12 (or FAT16) floppy image of tree: name -> bytes (a file) or dict (a
    folder); a name starting with "!" maps to a raw 32-byte directory entry. patch: cluster ->
    FAT value applied at the end (broken chains)."""
    if fat16:
        bps, spc, reserved, fats, root_entries, total, spf = 512, 1, 1, 2, 512, 8400, 33
    else:
        bps, spc, reserved, fats, root_entries, total, spf = 512, 1, 1, 2, 224, 2880, 9
    data = bytearray(total * bps)
    struct.pack_into("<HBHBHHBH", data, 11, bps, spc, reserved, fats, root_entries,
                     0 if total32 else total, 0xF0, spf)
    if total32:
        struct.pack_into("<I", data, 32, total)
    fat_start = reserved * bps
    root_start = fat_start + fats * spf * bps
    data_start = root_start + root_entries * 32
    cs = spc * bps
    table = {}
    state = {"next": 2}

    def store(content):
        if not content:
            return 0
        n = (len(content) + cs - 1) // cs
        first = state["next"]
        for i in range(n):
            c = first + i
            table[c] = c + 1 if i < n - 1 else (0xFFFF if fat16 else 0xFFF)
            off = data_start + (c - 2) * cs
            data[off:off + cs] = content[i * cs:(i + 1) * cs].ljust(cs, b"\0")
        state["next"] += n
        return first

    def entries(subtree, top):
        out = b""
        if top and label:
            out += dir_entry(label.encode().ljust(11, b" "), 0x08, 0, 0)
        if not top:
            out += dir_entry(b".          ", 0x10, 0, 0) + dir_entry(b"..         ", 0x10, 0, 0)
        for name, value in subtree.items():
            if name.startswith("!"):
                out += value
            elif isinstance(value, dict):
                out += dir_entry(name11(name), 0x10, store(entries(value, False)), 0)
            else:
                out += dir_entry(name11(name), 0x20, store(value), len(value))
        return out

    root = entries(tree, True)
    data[root_start:root_start + len(root)] = root
    for c, v in {**table, **(patch or {})}.items():
        if fat16:
            struct.pack_into("<H", data, fat_start + c * 2, v)
        else:
            off = fat_start + c + c // 2
            if c & 1:
                data[off] = (data[off] & 0x0F) | ((v & 0x0F) << 4)
                data[off + 1] = (v >> 4) & 0xFF
            else:
                data[off] = v & 0xFF
                data[off + 1] = (data[off + 1] & 0xF0) | ((v >> 8) & 0x0F)
    Path(path).write_bytes(bytes(data))
    return str(path)


# ----- sources: what was picked -----

@pytest.mark.parametrize("kind, path, name", [
    ("floppies", "/x/dott_disk1.img", "dott"),
    ("floppies", "/x/Game (Disk 1 of 7).img", "Game"),
    ("floppies", "/x/mi2-1.img", "mi2"),
    # "disk1.img" says nothing: the folder does
    ("floppies", "/x/Monkey_Island/disk1.img", "Monkey Island"),
    ("gog", "/x/setup_day_of_the_tentacle_1.0.2_(12345).exe", "day of the tentacle"),
    ("cd", "/x/Game_CD.iso", "Game"),
    ("zip", "/x/keen.zip", "keen"),
    ("folder", "/x/My Game/", "My Game"),
    ("zip", "/x/.zip", "DOS Game"),
])
def test_source_name(m, kind, path, name):
    assert m.sources.Source(kind, [path]).name == name


def touch(path, data=b"x"):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return str(path)


def test_floppy_set_brings_the_other_disks_in_disk_order(m, tmp_path):
    d = tmp_path / "game"
    disks = [touch(d / f"game_disk{n}.img") for n in (1, 2, 9, 10)]
    touch(d / "other_disk1.img")          # another set
    touch(d / "game_disk3.txt")           # not an image
    (d / "game_disk4.img").mkdir()        # not a file
    assert m.sources.floppy_set([disks[0]]) == disks


def test_floppy_set_without_a_number_or_folder(m, tmp_path):
    single = touch(tmp_path / "game.img")
    assert m.sources.floppy_set([single]) == [single]
    gone = str(tmp_path / "missing/disk1.img")
    assert m.sources.floppy_set([gone]) == [gone]


def test_floppy_set_counts_a_disk_once(m, tmp_path):
    d1 = touch(tmp_path / "set/disk1.img")
    d2 = touch(tmp_path / "set/disk2.img")
    link = tmp_path / "set/link1.img"
    link.symlink_to(d1)
    # The same file chosen twice under two names: one disk
    found = m.sources.floppy_set([d1, str(link)])
    assert [os.path.realpath(p) for p in found] == [d1, d2]


def test_classify(m, tmp_path):
    s = m.sources
    folder = tmp_path / "folder"
    folder.mkdir()
    assert s.classify([str(folder)]) == s.Source("folder", [str(folder)])
    one = touch(tmp_path / "f/disk1.IMG")
    touch(tmp_path / "f/disk2.img")
    assert s.classify([one]).kind == "floppies"
    assert s.classify([one]).paths == [one, str(tmp_path / "f/disk2.img")]
    assert s.classify(["/x/b_cd2.iso", "/x/b_cd1.cue"]) == \
        s.Source("cd", ["/x/b_cd1.cue", "/x/b_cd2.iso"])
    assert s.classify(["/x/a.ZIP"]).kind == "zip"
    assert s.classify(["/x/setup_a.exe"]).kind == "gog"
    for bad in ([], ["/x/a.zip", "/x/b.zip"], ["/x/a.img", "/x/a.iso"], ["/x/readme.txt"]):
        with pytest.raises(s.SourceError):
            s.classify(bad)


def make_zip(path, members):
    with zipfile.ZipFile(path, "w") as z:
        for name, data in members.items():
            if name.endswith("/"):
                z.writestr(zipfile.ZipInfo(name), b"")
            else:
                z.writestr(name, data)
    return str(path)


def test_unpack_zip(m, tmp_path, log):
    src = make_zip(tmp_path / "game.zip", {"GAME/": b"", "GAME/GAME.EXE": b"MZ", "README": b"hi",
                                           "GAME/DATA/LEVEL1": b"1"})
    work = tmp_path / "work"
    out = m.sources.unpack(m.sources.Source("zip", [src]), str(work), log=log)
    assert out == str(work)
    assert (work / "GAME/GAME.EXE").read_bytes() == b"MZ"
    assert (work / "GAME/DATA/LEVEL1").read_bytes() == b"1"
    assert (work / "README").read_bytes() == b"hi"
    assert log == [f"unpacked {src}"]


@pytest.mark.parametrize("evil", ["../outside.txt", "a/../../outside.txt", "/abs/outside.txt",
                                  "./"])
def test_unpack_zip_refuses_entries_outside_the_folder(m, tmp_path, evil):
    src = make_zip(tmp_path / "evil.zip", {evil: b"pwned"})
    work = tmp_path / "deep/work"
    with pytest.raises(m.sources.SourceError):
        m.sources.unpack(m.sources.Source("zip", [src]), str(work))
    assert not (tmp_path / "deep/outside.txt").exists()
    assert not (tmp_path / "outside.txt").exists()
    assert not Path("/abs/outside.txt").exists()


def test_unpack_zip_refuses_a_symlinked_folder_out(m, tmp_path):
    # A folder in the work directory that is a link elsewhere does not let entries through
    work = tmp_path / "work"
    work.mkdir()
    (tmp_path / "elsewhere").mkdir()
    (work / "link").symlink_to(tmp_path / "elsewhere")
    src = make_zip(tmp_path / "evil.zip", {"link/x": b"pwned"})
    with pytest.raises(m.sources.SourceError):
        m.sources.unpack(m.sources.Source("zip", [src]), str(work))
    assert list((tmp_path / "elsewhere").iterdir()) == []


def test_unpack_folder_and_images(m, tmp_path):
    s = m.sources
    assert s.unpack(s.Source("folder", ["/some/folder"]), str(tmp_path / "w")) == "/some/folder"
    with pytest.raises(s.SourceError, match="floppies is not unpacked"):
        s.unpack(s.Source("floppies", ["/x/a.img"]), str(tmp_path / "w"))


class Run:
    """Stands in for subprocess.run: records the commands, answers from a list."""

    def __init__(self, *answers, effect=None):
        self.answers = list(answers)
        self.calls = []
        self.effect = effect

    def __call__(self, cmd, **kw):
        self.calls.append((cmd, kw))
        if self.effect:
            self.effect(cmd, kw)
        code, out, err = self.answers.pop(0) if self.answers else (0, "", "")
        return types.SimpleNamespace(returncode=code, stdout=out, stderr=err)


def which(*present):
    return lambda name: f"/usr/bin/{name}" if name in present else None


def test_unpack_gog(m, tmp_path, monkeypatch, log):
    s = m.sources
    src = s.Source("gog", ["/x/setup_game.exe"])
    monkeypatch.setattr(s.shutil, "which", which())
    with pytest.raises(s.SourceError, match="innoextract is missing"):
        s.unpack(src, str(tmp_path / "w"))
    monkeypatch.setattr(s.shutil, "which", which("innoextract"))
    run = Run((0, "", ""), (1, "", "not an Inno Setup installer\n"), (1, "", ""))
    monkeypatch.setattr(s.subprocess, "run", run)
    assert s.unpack(src, str(tmp_path / "w"), log=log) == str(tmp_path / "w")
    assert run.calls[0][0] == ["innoextract", "--gog", "--silent", "--progress=0", "-d",
                               str(tmp_path / "w"), "/x/setup_game.exe"]
    assert log == ["unpacked /x/setup_game.exe"]
    with pytest.raises(s.SourceError, match="not an Inno Setup installer"):
        s.unpack(src, str(tmp_path / "w"))
    with pytest.raises(s.SourceError, match="innoextract failed"):
        s.unpack(src, str(tmp_path / "w"))


def test_unpack_cd(m, tmp_path, monkeypatch, log):
    s = m.sources
    monkeypatch.setattr(s.shutil, "which", which())
    with pytest.raises(s.SourceError, match="7z is missing"):
        s.unpack_cd("/x/a.iso", str(tmp_path / "cd"))
    monkeypatch.setattr(s.shutil, "which", which("7z"))
    run = Run((0, "", ""), (2, "", ""), (2, "", "Can not open the file as archive"))
    monkeypatch.setattr(s.subprocess, "run", run)
    assert s.unpack_cd("/x/a.iso", str(tmp_path / "cd"), log=log) == str(tmp_path / "cd")
    assert run.calls[0][0] == ["7z", "x", "-y", f"-o{tmp_path / 'cd'}", "/x/a.iso"]
    with pytest.raises(s.SourceError, match="7z failed"):
        s.unpack_cd("/x/a.iso", str(tmp_path / "cd"))
    with pytest.raises(s.SourceError, match="Can not open"):
        s.unpack_cd("/x/a.iso", str(tmp_path / "cd"))


def unpacked_with_links(work, outside):
    """What 7-Zip or innoextract might leave: links into and out of the unpacked files."""
    touch(work / "DATA/X", b"x")
    touch(outside / "secret", b"key")
    (work / "out").symlink_to(outside / "secret")
    (work / "DATA/updir").symlink_to(outside)
    (work / "abs").symlink_to("/etc")
    (work / "in").symlink_to("DATA/X")
    (work / "DATA/back").symlink_to("..")


def check_links_dropped(work, outside, log):
    assert sorted(p.name for p in work.iterdir()) == ["DATA", "in"]
    assert sorted(p.name for p in (work / "DATA").iterdir()) == ["X", "back"]
    assert (work / "in").read_bytes() == b"x"
    # Only the links went, not what they pointed at
    assert (outside / "secret").read_bytes() == b"key"
    assert sorted(t for t in log if t.startswith("left out")) == [
        "left out DATA/updir: a link out of the unpacked files",
        "left out abs: a link out of the unpacked files",
        "left out out: a link out of the unpacked files"]


def test_unpack_cd_drops_links_out_of_the_cd(m, tmp_path, monkeypatch, log):
    s = m.sources
    work = tmp_path / "cd"
    monkeypatch.setattr(s.shutil, "which", which("7z"))
    monkeypatch.setattr(s.subprocess, "run", Run(
        effect=lambda cmd, kw: unpacked_with_links(work, tmp_path / "home")))
    assert s.unpack_cd("/x/a.iso", str(work), log=log) == str(work)
    check_links_dropped(work, tmp_path / "home", log)
    assert log[-1] == "unpacked /x/a.iso"


def test_unpack_gog_drops_links_out_of_the_installer(m, tmp_path, monkeypatch, log):
    s = m.sources
    work = tmp_path / "w"
    monkeypatch.setattr(s.shutil, "which", which("innoextract"))
    monkeypatch.setattr(s.subprocess, "run", Run(
        effect=lambda cmd, kw: unpacked_with_links(work, tmp_path / "home")))
    s.unpack(s.Source("gog", ["/x/setup_game.exe"]), str(work), log=log)
    check_links_dropped(work, tmp_path / "home", log)


def test_cd_files_of_a_cue_stay_in_its_folder(m, tmp_path):
    d = tmp_path / "cd"
    touch(d / "track01.bin")
    touch(d / "Track 02.wav")
    touch(tmp_path / "outside.bin")
    cue = d / "game.cue"
    cue.write_text('FILE "track01.bin" BINARY\n  TRACK 01 MODE1/2352\n'
                   'FILE "Track 02.wav" WAVE\nfile track01.bin binary\n', encoding="latin-1")
    assert m.sources.cd_files(str(cue)) == [str(cue), str(d / "track01.bin"),
                                            str(d / "Track 02.wav"), str(d / "track01.bin")]
    # A path in the .cue only names a file next to it, never one elsewhere
    cue.write_text('FILE "../outside.bin" BINARY\n')
    with pytest.raises(m.sources.SourceError, match="names a missing file"):
        m.sources.cd_files(str(cue))
    assert m.sources.cd_files("/x/game.iso") == ["/x/game.iso"]


# ----- fat -----

def test_fat12_files_folders_and_label(m, tmp_path):
    big = bytes(range(256)) * 9  # 2304 bytes, five clusters
    img = fat_image(tmp_path / "d.img", {
        "INSTALL.EXE": b"MZ" + b"\1" * 600, "EMPTY.TXT": b"", "NOEXT": b"n",
        "SOUND": {"SB.DRV": big, "DEEP": {"X.DAT": b"x"}},
        "!deleted": dir_entry(b"\xe5ONE    TXT", 0x20, 0, 1),
        "!lfn": dir_entry(b"Along name\0", 0x0F, 0, 0),
        "!e5": dir_entry(b"\x05BC     TXT", 0x20, 0, 0),
    }, label="GAME DISK 1")
    image = m.fat.read_image(img)
    assert image.label == "GAME DISK 1"
    assert image.files["INSTALL.EXE"] == b"MZ" + b"\1" * 600
    assert image.files["EMPTY.TXT"] == b"" and image.files["NOEXT"] == b"n"
    assert image.files["SOUND/SB.DRV"] == big
    assert image.files["SOUND/DEEP/X.DAT"] == b"x"
    # 0x05 stands for a name starting with 0xE5 (σ in code page 437)
    assert "ΣBC.TXT" in image.files
    assert image.dirs == ["SOUND", "SOUND/DEEP"]
    assert set(image.files) == {"INSTALL.EXE", "EMPTY.TXT", "NOEXT", "SOUND/SB.DRV",
                                "SOUND/DEEP/X.DAT", "ΣBC.TXT"}


def test_fat_full_folder_and_a_label_below_the_root(m, tmp_path):
    # 14 files and "." and "..": the folder's cluster is full, no end entry follows
    sub = {f"F{i:02}.TXT": bytes([i]) for i in range(13)}
    sub["!label"] = dir_entry(b"NOT A LABEL", 0x08, 0, 0)
    img = fat_image(tmp_path / "d.img", {"SUB": sub})
    image = m.fat.read_image(img)
    assert sorted(image.files) == [f"SUB/F{i:02}.TXT" for i in range(13)]
    assert image.label == ""


def test_fat16_and_a_32_bit_sector_count(m, tmp_path):
    img = fat_image(tmp_path / "hd.img", {"GAME.EXE": b"g" * 1500}, fat16=True, total32=True)
    assert m.fat.read_image(img).files == {"GAME.EXE": b"g" * 1500}


def test_fat_listing_ends_at_an_empty_entry(m, tmp_path):
    img = fat_image(tmp_path / "d.img", {"A.TXT": b"a", "!end": b"\0" * 32, "B.TXT": b"b"})
    assert set(m.fat.read_image(img).files) == {"A.TXT"}


def test_fat_errors(m, tmp_path):
    fat = m.fat
    small = tmp_path / "small.img"
    small.write_bytes(b"\0" * 100)
    with pytest.raises(fat.FatError, match="too small"):
        fat.read_image(str(small))
    blank = tmp_path / "blank.img"
    blank.write_bytes(b"\0" * 2048)
    with pytest.raises(fat.FatError, match="no FAT file system"):
        fat.read_image(str(blank))
    # A chain that runs into itself, and one that points past the disk
    loop = fat_image(tmp_path / "loop.img", {"A.DAT": b"a" * 1200}, patch={4: 2})
    with pytest.raises(fat.FatError, match="broken cluster chain"):
        fat.read_image(loop)
    past = fat_image(tmp_path / "past.img", {"A.DAT": b"a" * 600}, patch={3: 0xF00})
    with pytest.raises(fat.FatError, match="broken cluster chain"):
        fat.read_image(past)


def test_fat_folder_that_contains_itself(m, tmp_path):
    # A folder entry pointing back at the folder's own cluster: no endless recursion
    img = fat_image(tmp_path / "self.img", {"LOOP": {"!self": dir_entry(name11("LOOP"), 0x10, 2, 0)}})
    with pytest.raises(m.fat.FatError, match="nested too deep"):
        m.fat.read_image(img)


# ----- floppies: one drive A: for all disks -----

BIG = 64 * 1024


def floppy_disks(tmp_path, n=2):
    """n disks: DISK.ID differs, README.TXT is the same, each has a large file of its own."""
    images = []
    for i in range(1, n + 1):
        images.append(fat_image(tmp_path / f"disk{i}.img", {
            "DISK.ID": f"disk {i}".encode(), "README.TXT": b"same",
            f"DATA{i}.PAK": bytes([i]) * BIG, f"SMALL{i}.TXT": b"s",
            **({"INSTALL.EXE": b"MZ", "SUB": {"S.TXT": b"x"}} if i == 1 else {})},
            label=f"DISK{i}"))
    return images


def test_floppy_set_build_and_insert(m, tmp_path, log):
    disks = m.floppies.FloppySet(floppy_disks(tmp_path, 3), str(tmp_path / "a"), log=log)
    assert disks.label == "DISK1"
    assert set(disks.varying) == {"DISK.ID"}
    assert disks.owned == [{"DATA1.PAK"}, {"DATA2.PAK"}, {"DATA3.PAK"}]
    disks.build()
    a = tmp_path / "a"
    assert (a / "DISK.ID").read_bytes() == b"disk 1"
    assert (a / "DATA3.PAK").read_bytes() == b"\3" * BIG
    assert (a / "SUB/S.TXT").read_bytes() == b"x"
    assert log[-1] == "3 disks, 10 files, 1 differ between disks: DISK.ID"
    inode = (a / "DISK.ID").stat().st_ino
    disks.insert(2)
    assert (a / "DISK.ID").read_bytes() == b"disk 3"
    # In place: DOSBox keeps the directory cached
    assert (a / "DISK.ID").stat().st_ino == inode
    assert disks.current == 2 and log[-1] == "disk 3 of 3 inserted"
    disks.insert(3)
    disks.insert(-1)
    assert disks.current == 2


def test_insert_keeps_a_file_the_disk_does_not_have(m, tmp_path):
    images = [fat_image(tmp_path / "d1.img", {"DISK.ID": b"1"}),
              fat_image(tmp_path / "d2.img", {"DISK.ID": b"2"}),
              fat_image(tmp_path / "d3.img", {"OTHER": b"3"})]
    disks = m.floppies.FloppySet(images, str(tmp_path / "a"), log=lambda _t: None)
    disks.build()
    disks.insert(1)
    disks.insert(2)
    # Disk 3 has no DISK.ID: the one in the drive stays as it was
    assert (tmp_path / "a/DISK.ID").read_bytes() == b"2" and disks.current == 2


def test_floppy_set_moves_on_when_the_disk_was_read(m, tmp_path, log):
    disks = m.floppies.FloppySet(floppy_disks(tmp_path), str(tmp_path / "a"), log=log)
    disks.build()
    disks._file_read("DATA2.PAK")   # another disk's file: nothing
    disks._file_read("SMALL1.TXT")  # too small to count
    assert disks.current == 0
    disks._file_read("DATA1.PAK")
    assert disks.current == 1 and "disk 1 read" in log
    # The last disk stays in the drive
    disks._file_read("DATA2.PAK")
    assert disks.current == 1


@pytest.mark.parametrize("name", ["../X.TXT", "A\\..\\X", "A\0B"])
def test_floppy_image_cannot_write_outside_its_drive(m, tmp_path, name):
    # A crafted image: DOS never puts "/", "\\" or NUL into a name, the reader refuses it
    img = fat_image(tmp_path / "evil.img", {name: b"pwned", "INSTALL.EXE": b"MZ"})
    with pytest.raises(m.fat.FatError, match="not a DOS file name"):
        m.fat.read_image(img)
    with pytest.raises(m.fat.FatError):
        m.floppies.FloppySet([img], str(tmp_path / "work/a")).build()
    assert not (tmp_path / "work/X.TXT").exists() and not (tmp_path / "work/a").exists()


@pytest.mark.parametrize("path", ["../X.TXT", "SUB/../../X.TXT", "/X.TXT", "SUB//X", ".",
                                  "A\\X", "A\0B"])
def test_floppy_set_refuses_a_path_out_of_its_drive(m, tmp_path, monkeypatch, path):
    # Whatever a reader hands over: the drive folder is the only place written to
    image = m.fat.FatImage("x.img", files={path: b"pwned", "OK.TXT": b"ok"})
    monkeypatch.setattr(m.floppies, "read_image", lambda _p: image)
    disks = m.floppies.FloppySet(["x.img"], str(tmp_path / "work/a"), log=lambda _t: None)
    with pytest.raises(m.fat.FatError, match="not a file of the drive"):
        disks.build()
    assert not (tmp_path / "work/X.TXT").exists() and not Path("/X.TXT").exists()


def test_floppy_set_refuses_a_folder_out_of_its_drive(m, tmp_path, monkeypatch):
    image = m.fat.FatImage("x.img", files={"OK.TXT": b"ok"}, dirs=["../OUT"])
    monkeypatch.setattr(m.floppies, "read_image", lambda _p: image)
    with pytest.raises(m.fat.FatError, match="not a file of the drive"):
        m.floppies.FloppySet(["x.img"], str(tmp_path / "work/a")).build()
    assert not (tmp_path / "work/OUT").exists()


def test_floppy_set_does_not_follow_a_link_out_of_its_drive(m, tmp_path, monkeypatch):
    (tmp_path / "work/a").mkdir(parents=True)
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "work/a/SUB").symlink_to(tmp_path / "elsewhere")
    image = m.fat.FatImage("x.img", files={"SUB/X.TXT": b"pwned"}, dirs=[])
    monkeypatch.setattr(m.floppies, "read_image", lambda _p: image)
    with pytest.raises(m.fat.FatError, match="not a file of the drive"):
        m.floppies.FloppySet(["x.img"], str(tmp_path / "work/a")).build()
    assert list((tmp_path / "elsewhere").iterdir()) == []


class FakeProc:
    """/proc/<pid>/fd and fdinfo below tmp_path; floppies' os and open see it at /proc."""

    def __init__(self, m, tmp_path, monkeypatch):
        self.root = tmp_path / "proc"
        real_os = m.floppies.os

        def mapped(path):
            path = os.fspath(path)
            return str(self.root) + path[len("/proc"):] if path.startswith("/proc/") else path

        fake_os = types.SimpleNamespace(**{k: getattr(real_os, k) for k in dir(real_os)
                                           if not k.startswith("__")})
        fake_os.listdir = lambda p: real_os.listdir(mapped(p))
        fake_os.readlink = lambda p: real_os.readlink(mapped(p))
        monkeypatch.setattr(m.floppies, "os", fake_os)
        monkeypatch.setattr(m.floppies, "open", lambda p, *a, **kw: open(mapped(p), *a, **kw),
                            raising=False)

    def fd(self, pid, fd, target, pos):
        (self.root / str(pid) / "fd").mkdir(parents=True, exist_ok=True)
        (self.root / str(pid) / "fdinfo").mkdir(parents=True, exist_ok=True)
        link = self.root / str(pid) / "fd" / str(fd)
        if not link.is_symlink():
            link.symlink_to(target)
        (self.root / str(pid) / "fdinfo" / str(fd)).write_text(f"pos:\t{pos}\nflags:\t0100000\n")


def test_sample_notes_the_furthest_position(m, tmp_path, monkeypatch):
    proc = FakeProc(m, tmp_path, monkeypatch)
    disks = m.floppies.FloppySet(floppy_disks(tmp_path), str(tmp_path / "a"))
    disks.build()
    proc.fd(7, 3, tmp_path / "a/DATA1.PAK", 40000)
    proc.fd(7, 4, tmp_path / "disk1.img", 99)        # not on the drive
    proc.fd(7, 5, tmp_path / "a/SUB/S.TXT", 1)
    (proc.root / "7/fdinfo/5").write_text("garbage\n")  # unreadable position
    proc.fd(7, 6, tmp_path / "a/DISK.ID", 5)
    (proc.root / "7/fdinfo/6").unlink()                 # closed meanwhile
    disks._sample(lambda: [7, 8])                       # 8 is gone
    assert disks._pos == {"DATA1.PAK": 40000}
    proc.fd(7, 3, tmp_path / "a/DATA1.PAK", 100)        # back to the start: the furthest stays
    disks._sample(lambda: [7])
    assert disks._pos == {"DATA1.PAK": 40000}


def wait_for(cond, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return cond()


def run_watch(disks):
    stop = threading.Event()
    errors = []

    def target():
        try:
            disks.watch(stop, lambda: [7])
        except Exception as e:  # noqa: BLE001 - reported by the test
            errors.append(e)
    t = threading.Thread(target=target, daemon=True)
    t.start()
    time.sleep(0.1)  # the watches are in place
    return stop, t, errors


def read_through(path):
    with open(path, "rb") as f:
        f.read()


def test_watch_inserts_the_next_disk_once_its_file_was_read(m, tmp_path, monkeypatch, log):
    proc = FakeProc(m, tmp_path, monkeypatch)
    disks = m.floppies.FloppySet(floppy_disks(tmp_path), str(tmp_path / "a"), log=log)
    disks.build()
    stop, t, errors = run_watch(disks)
    try:
        # DOSBox listing the drive: an event without a file name
        os.listdir(tmp_path / "a")
        # A peek at the header (DOTT's installer): the disk stays in
        proc.fd(7, 3, tmp_path / "a/DATA1.PAK", 1000)
        read_through(tmp_path / "a/DATA1.PAK")
        time.sleep(0.2)
        assert disks.current == 0
        # The files that differ between the disks are only "checked"
        read_through(tmp_path / "a/DISK.ID")
        assert wait_for(lambda: log.has("installer checked DISK.ID"))
        # Read through: disk 2 goes in
        proc.fd(7, 3, tmp_path / "a/DATA1.PAK", BIG)
        read_through(tmp_path / "a/DATA1.PAK")
        assert wait_for(lambda: disks.current == 1)
        assert (tmp_path / "a/DISK.ID").read_bytes() == b"disk 2"
    finally:
        stop.set()
        t.join(timeout=2)
    assert not t.is_alive() and errors == []


def test_watch_fails_without_inotify(m, tmp_path, monkeypatch):
    disks = m.floppies.FloppySet(floppy_disks(tmp_path), str(tmp_path / "a"))
    disks.build()
    libc = types.SimpleNamespace(inotify_init1=lambda flags: -1)
    monkeypatch.setattr(m.floppies.ctypes, "CDLL", lambda *a, **kw: libc)
    with pytest.raises(OSError, match="inotify_init1"):
        disks.watch(threading.Event(), lambda: [])
    closed = []
    libc = types.SimpleNamespace(inotify_init1=lambda flags: 99,
                                 inotify_add_watch=lambda fd, path, mask: -1)
    monkeypatch.setattr(m.floppies.ctypes, "CDLL", lambda *a, **kw: libc)
    monkeypatch.setattr(m.floppies.os, "close", closed.append)
    with pytest.raises(OSError, match="inotify_add_watch"):
        disks.watch(threading.Event(), lambda: [])


# ----- keyboard: Stevia for DOSBox -----

class FakeSettings:
    store = {}

    def __init__(self, schema, path):
        self.key = (schema, path)

    def get_value(self, name):
        from gi.repository import GLib
        return GLib.Variant("(ss)", self.store.get((self.key, name), ("", "")))

    def set_value(self, name, value):
        self.store[(self.key, name)] = value.unpack()


class FakeBus:
    def __init__(self, visible=True, fail=False):
        self.calls = []
        self.visible = visible
        self.fail = fail

    def call_sync(self, name, path, iface, method, args, reply, flags, timeout, cancel):
        from gi.repository import GLib
        self.calls.append((name, path, iface, method, args.unpack()))
        if self.fail:
            raise GLib.Error("no such name")
        if method == "Get":
            return GLib.Variant("(v)", (GLib.Variant("b", self.visible),))
        return GLib.Variant("()", ())


@pytest.fixture
def fake_gio(m, monkeypatch):
    from gi.repository import Gio
    state = types.SimpleNamespace(schema=True, synced=0, bus=FakeBus())
    FakeSettings.store = {}

    class Source:
        def lookup(self, schema, recursive):
            return object() if state.schema and schema == m.keyboard.SCHEMA else None

    def sync():
        state.synced += 1

    fake = types.SimpleNamespace(
        SettingsSchemaSource=types.SimpleNamespace(get_default=lambda: Source()),
        Settings=types.SimpleNamespace(new_with_path=FakeSettings, sync=sync),
        bus_get_sync=lambda bus_type, cancel: state.bus,
        BusType=Gio.BusType, DBusCallFlags=Gio.DBusCallFlags)
    monkeypatch.setattr(m.keyboard, "Gio", fake)
    return state


def test_terminal_layout_for_dosbox(m, fake_gio, log):
    key = ((m.keyboard.SCHEMA, "/mobi/phosh/osk/application/dosbox/"), "override-layout")
    m.keyboard.use_terminal_layout(log)
    assert FakeSettings.store[key] == ("terminal", "") and fake_gio.synced == 1
    assert log == ["keyboard: Terminal layout for DOSBox"]
    m.keyboard.use_terminal_layout(log)   # set already: not written again
    assert fake_gio.synced == 1 and len(log) == 1
    fake_gio.schema = False               # Stevia not installed
    FakeSettings.store.clear()
    m.keyboard.use_terminal_layout(log)
    assert FakeSettings.store == {}


def test_osk_visibility_over_dbus(m, fake_gio):
    k = m.keyboard
    assert k.set_visible(True) is True
    assert fake_gio.bus.calls[-1] == ("sm.puri.OSK0", "/sm/puri/OSK0", "sm.puri.OSK0",
                                      "SetVisible", (True,))
    assert k.is_visible() is True
    assert fake_gio.bus.calls[-1][2:] == ("org.freedesktop.DBus.Properties", "Get",
                                          ("sm.puri.OSK0", "Visible"))
    fake_gio.bus = FakeBus(visible=False)
    assert k.is_visible() is False
    fake_gio.bus = FakeBus(fail=True)
    assert k.set_visible(False) is False and k.is_visible() is False


def test_for_dosbox_unfolds_and_folds_the_keyboard(m, fake_gio, monkeypatch, log):
    monkeypatch.setattr(m.keyboard, "SHOW_AFTER", 0.01)
    monkeypatch.setattr(m.keyboard, "RETRY_AFTER", 0.01)
    fake_gio.bus = FakeBus(visible=False)
    with m.keyboard.ForDosbox(log) as kb:
        kb._thread.join(timeout=2)
    methods = [(c[3], c[4]) for c in fake_gio.bus.calls]
    # Shown, not visible after the retry time: shown again; folded at the end
    assert methods == [("SetVisible", (True,)), ("Get", ("sm.puri.OSK0", "Visible")),
                       ("SetVisible", (True,)), ("SetVisible", (False,))]


def test_for_dosbox_keyboard_that_stayed_up(m, fake_gio, monkeypatch, log):
    monkeypatch.setattr(m.keyboard, "SHOW_AFTER", 0.01)
    monkeypatch.setattr(m.keyboard, "RETRY_AFTER", 0.01)
    with m.keyboard.ForDosbox(log) as kb:
        kb._thread.join(timeout=2)
    assert [c[3] for c in fake_gio.bus.calls] == ["SetVisible", "Get", "SetVisible"]
    assert fake_gio.bus.calls[-1][4] == (False,)


def test_for_dosbox_without_a_keyboard(m, fake_gio, monkeypatch, log):
    monkeypatch.setattr(m.keyboard, "SHOW_AFTER", 0.01)
    fake_gio.bus = FakeBus(fail=True)

    def broken(_log):
        from gi.repository import GLib
        raise GLib.Error("dconf is gone")
    monkeypatch.setattr(m.keyboard, "use_terminal_layout", broken)
    with m.keyboard.ForDosbox(log) as kb:
        kb._thread.join(timeout=2)
    assert log == ["keyboard: dconf is gone", "keyboard: no on-screen keyboard on the session bus"]


def test_for_dosbox_ending_before_the_keyboard_shows(m, fake_gio, monkeypatch, log):
    monkeypatch.setattr(m.keyboard, "SHOW_AFTER", 30)
    with m.keyboard.ForDosbox(log):
        pass
    # Only folded: DOSBox was gone before the keyboard was due
    assert [c[3:] for c in fake_gio.bus.calls] == [("SetVisible", (False,))]


# ----- dosbox -----

def test_quote_and_config(m, tmp_path):
    d = m.dosbox
    assert d._quote("/home/u/My Game") == '"/home/u/My Game"'
    with pytest.raises(ValueError):
        d._quote('/home/u/say "hi"')
    conf = tmp_path / "c.conf"
    d.write_config(conf, ["mount c x", "c:"], {"cpu": {"cycles": "max"}, "evil": {"x": "y"}})
    text = conf.read_text()
    assert text.startswith(d.PHONE_CONFIG)
    assert "usescancodes=false" in text and "fullresolution=1440x1080" in text
    assert "\n[cpu]\ncycles=max\n" in text and "evil" not in text
    assert text.endswith("\n[autoexec]\nmount c x\nc:\n")
    d.write_config(conf, ["exit"])
    assert conf.read_text() == d.PHONE_CONFIG + "\n[autoexec]\nexit\n"


@pytest.mark.parametrize("files, found", [
    ({"SETUP.BAT": 1, "INSTALL.EXE": 1}, "INSTALL.EXE"),
    ({"INSTALL.EXE": 1, "INSTALL.BAT": 1}, "INSTALL.BAT"),
    ({"INSTALAR.COM": 1}, "INSTALAR.COM"),
    ({"GAME.EXE": 1, "README.TXT": 1, "SUB/OTHER.EXE": 1}, "GAME.EXE"),
    ({"GAME.EXE": 1, "EDITOR.EXE": 1}, None),
    ({"README.TXT": 1}, None),
])
def test_find_installer(m, files, found):
    assert m.dosbox.find_installer(files) == found


class Popen:
    """subprocess.Popen for DOSBox: notes the command and the configuration it was given."""

    instances = []

    def __init__(self, cmd, env=None, **_kw):
        self.cmd = cmd
        self.env = env
        self.pid = 4242
        self.config = Path(cmd[-1]).read_text()
        self.code = 0
        Popen.instances.append(self)

    def wait(self):
        return self.code


@pytest.fixture
def dosbox_run(m, monkeypatch):
    """DOSBox, the keyboard and the drive watcher as fakes."""
    Popen.instances = []
    state = types.SimpleNamespace(keyboard=[], watched=[], runs=[], code=0)

    class Keyboard:
        def __init__(self, log):
            pass

        def __enter__(self):
            state.keyboard.append("enter")

        def __exit__(self, *exc):
            state.keyboard.append("exit")

    def watch(disks, stop, pids):
        state.watched.append(pids())
        stop.wait(5)

    def run(cmd, env=None, **_kw):
        state.runs.append((cmd, Path(cmd[-1]).read_text(), env))
        return types.SimpleNamespace(returncode=state.code)

    monkeypatch.setattr(m.dosbox.keyboard, "ForDosbox", Keyboard)
    monkeypatch.setattr(m.floppies.FloppySet, "watch", watch)
    # In the sandbox (fixture sandboxes) DOSBox runs below bubblewrap's processes
    monkeypatch.setattr(m.sandbox, "descendants", lambda pid: [pid + 1, pid + 2])
    monkeypatch.setattr(m.dosgames.subprocess, "Popen", Popen)
    monkeypatch.setattr(m.dosgames.subprocess, "run", run)
    return state


def autoexec(config):
    return config.split("[autoexec]\n", 1)[1].splitlines()


def test_install_from_floppies(m, tmp_path, dosbox_run, log, sandboxes):
    images = floppy_disks(tmp_path)
    target = tmp_path / "game/c"
    work = tmp_path / "work"
    seen = []
    code, disks = m.dosbox.install_from_floppies(images, str(target), log=log, work=str(work),
                                                 started=seen.append)
    assert code == 0 and seen == [disks] and disks.current == 0
    p = Popen.instances[0]
    assert p.cmd[:3] == ["dosbox", "-userconf", "-conf"]
    assert p.env["SDL_APP_ID"] == "dosbox" and p.env["SDL_VIDEO_WAYLAND_WMCLASS"] == "dosbox"
    assert autoexec(p.config) == [f'mount c "{target}"',
                                  f'mount a "{work / "a"}" -t floppy -label DISK1',
                                  "a:", "INSTALL.EXE", "exit"]
    assert "[cpu]" not in p.config
    # The installer in the sandbox: drive C: and the floppy drive writable, the configuration
    # and DOSBox's settings only readable, nothing else
    s, = sandboxes
    assert s.how == "started" and s.app_id == "org.plinius.DOSInstaller.Setup"
    assert s.argv == p.cmd
    assert s.rw == [str(target), str(work / "a")]
    assert s.ro == [p.cmd[-1], tmp_path / ".dosbox"]
    # The watcher follows the processes below bubblewrap's, where DOSBox runs
    assert dosbox_run.keyboard == ["enter", "exit"] and dosbox_run.watched == [[4243, 4244]]
    assert "installer: INSTALL.EXE" in log and log[-1] == "DOSBox ended with 0"
    assert target.is_dir() and not work.exists()


def test_install_from_floppies_label_and_program(m, tmp_path, dosbox_run, log):
    img = fat_image(tmp_path / "d.img", {"GO.BAT": b"x", "RUN.EXE": b"y"},
                    label="MY  GAME  1")
    code, _ = m.dosbox.install_from_floppies([img], str(tmp_path / "c"), "GO.BAT", log=log)
    lines = autoexec(Popen.instances[0].config)
    # At most 11 characters, no spaces
    assert lines[1].endswith("-t floppy -label MY__GAME__1") and lines[3] == "GO.BAT"
    # The temporary work folder went into tempfile's directory and is gone again
    assert list(Path(tempfile.gettempdir()).iterdir()) == []


def test_install_from_floppies_without_an_installer(m, tmp_path, dosbox_run):
    img = fat_image(tmp_path / "d.img", {"A.EXE": b"1", "B.EXE": b"2"})
    work = tmp_path / "work"
    with pytest.raises(FileNotFoundError, match="no installer on disk 1"):
        m.dosbox.install_from_floppies([img], str(tmp_path / "c"), work=str(work))
    assert not work.exists() and Popen.instances == []


def test_install_from_floppies_with_a_plan(m, tmp_path, dosbox_run, log):
    img = fat_image(tmp_path / "d.img", {"A.EXE": b"1", "B.EXE": b"2", "GO.BAT": b"a\r\nb\r\n"})
    plan = m.presets.InstallPlan(commands=["C:", "cd \\GAME", "GAME.EXE"],
                                 files={"GAME/GAME.EXE": b"MZ"}, mkdirs=["SAVE"],
                                 drop={"GO.BAT": ["b"]})
    started = []
    m.dosbox.install_from_floppies([img], str(tmp_path / "c"), log=log, plan=plan,
                                   started=started.append, work=str(tmp_path / "w"))
    p = Popen.instances[0]
    assert autoexec(p.config)[2:] == ["C:", "cd \\GAME", "GAME.EXE", "exit"]
    assert "[cpu]\ncycles=max" in p.config
    # Automatic: no keyboard, nothing to insert by hand
    assert dosbox_run.keyboard == [] and started == []
    assert (tmp_path / "c/GAME/GAME.EXE").read_bytes() == b"MZ"
    assert (tmp_path / "c/SAVE").is_dir()
    assert "presets: GO.BAT without b" in log
    # A plan's program replaces the one found on the disk
    Popen.instances.clear()
    plan = m.presets.InstallPlan(program="B.EXE")
    m.dosbox.install_from_floppies([img], str(tmp_path / "c"), "A.EXE", plan=plan)
    assert autoexec(Popen.instances[0].config)[2:] == ["a:", "B.EXE", "exit"]


def test_install_from_floppies_cleans_up_when_dosbox_fails(m, tmp_path, dosbox_run, monkeypatch):
    img = fat_image(tmp_path / "d.img", {"INSTALL.EXE": b"1"})

    class Broken(Popen):
        def wait(self):
            raise KeyboardInterrupt
    monkeypatch.setattr(m.dosgames.subprocess, "Popen", Broken)
    with pytest.raises(KeyboardInterrupt):
        m.dosbox.install_from_floppies([img], str(tmp_path / "c"), work=str(tmp_path / "w"))
    assert not (tmp_path / "w").exists() and dosbox_run.keyboard == ["enter", "exit"]


def test_install_from_drive(m, tmp_path, dosbox_run, log, sandboxes):
    dosbox_run.code = 3
    iso = tmp_path / "Downloads/game.iso"
    iso.parent.mkdir()
    iso.write_bytes(b"CD001")
    code = m.dosbox.install_from_drive(str(tmp_path / "c"), "INSTALL.EXE", cd=str(iso), log=log)
    assert code == 3 and log == ["DOSBox ended with 3"]
    cmd, config, env = dosbox_run.runs[0]
    assert autoexec(config) == [f'mount c "{tmp_path / "c"}"', f'imgmount d "{iso}" -t iso',
                                "d:", "INSTALL.EXE", "exit"]
    assert dosbox_run.keyboard == ["enter", "exit"] and env["SDL_APP_ID"] == "dosbox"
    # In the sandbox: C: writable, the image only readable, nothing else of the home folder
    s = sandboxes[0]
    assert s.how == "run" and s.app_id == "org.plinius.DOSInstaller.Setup" and s.argv == cmd
    assert s.rw == [str(tmp_path / "c")]
    assert s.ro == [cmd[-1], tmp_path / ".dosbox", (str(iso), str(iso))]
    plan = m.presets.InstallPlan(commands=["d:", "COPY X C:\\"], files={"A/B": b"1"})
    folder = tmp_path / "unpacked"
    folder.mkdir()
    m.dosbox.install_from_drive(str(tmp_path / "c"), "SETUP.EXE", folder=str(folder), plan=plan)
    _cmd, config, _env = dosbox_run.runs[1]
    assert autoexec(config)[1:] == [f'mount d "{folder}"', "d:", "COPY X C:\\", "exit"]
    assert "cycles=max" in config and dosbox_run.keyboard == ["enter", "exit"]
    assert (tmp_path / "c/A/B").read_bytes() == b"1"
    # An unpacked folder is D:, writable as the installer's own drive
    assert sandboxes[1].rw == [str(tmp_path / "c"), str(folder)]
    m.dosbox.install_from_drive(str(tmp_path / "c"), "SETUP.EXE", folder=str(folder),
                                plan=m.presets.InstallPlan(program="GO.BAT"))
    assert autoexec(dosbox_run.runs[2][1])[2:] == ["d:", "GO.BAT", "exit"]
    assert list(Path(tempfile.gettempdir()).iterdir()) == []


def test_install_from_a_cue_binds_its_tracks_where_dosbox_looks(m, tmp_path, dosbox_run,
                                                                  sandboxes):
    # The .cue lies behind a link: DOSBox finds the tracks beside the path it was given
    real = tmp_path / "store"
    real.mkdir()
    (real / "game.bin").write_bytes(b"track")
    (real / "game.cue").write_text('FILE "game.bin" BINARY\n  TRACK 01 MODE1/2352\n')
    (tmp_path / "cds").symlink_to(real)
    cue = tmp_path / "cds/game.cue"
    m.dosbox.install_from_drive(str(tmp_path / "c"), "INSTALL.EXE", cd=str(cue))
    assert autoexec(dosbox_run.runs[0][1])[1] == f'imgmount d "{cue}" -t iso'
    assert sandboxes[0].ro[2:] == [(str(real / "game.cue"), str(cue)),
                                   (str(real / "game.bin"), str(tmp_path / "cds/game.bin"))]


def test_install_from_a_cd_that_is_no_file(m, tmp_path, dosbox_run, sandboxes):
    (tmp_path / "dir.iso").mkdir()
    for cd in (tmp_path / "missing.iso", tmp_path / "dir.iso"):
        with pytest.raises(FileNotFoundError, match="no CD image"):
            m.dosbox.install_from_drive(str(tmp_path / "c"), "INSTALL.EXE", cd=str(cd))
    assert sandboxes == [] and dosbox_run.runs == []


# ----- presets: the signed list -----

@pytest.fixture
def keyring(m, home, gpg_keys):
    keys, trusted, attacker = gpg_keys
    home.keys.mkdir()
    Path(m.presets.KEYRING).write_bytes(keys.export(trusted, attacker))
    Path(m.presets.TRUSTED).write_text(f"# trusted\n{trusted}:4:\n")
    Path(m.presets.REVOKED).write_text("")
    return types.SimpleNamespace(keys=keys, trusted=trusted, attacker=attacker)


def preset_list(updated, games=()):
    return json.dumps({"schema": 1, "updated": updated, "games": list(games)}).encode()


def test_verify(m, keyring):
    p = m.presets
    data = preset_list(5)
    good = keyring.keys.sign(keyring.trusted, data)
    assert p.verify(data, good)
    assert not p.verify(data + b" ", good)
    assert not p.verify(data, b"garbage")
    assert not p.verify(data, keyring.keys.sign(keyring.attacker, data))
    Path(p.REVOKED).write_text(f"{keyring.trusted}\n")
    assert not p.verify(data, good)


def test_verify_without_trust_keyring_or_gpgv(m, keyring, monkeypatch):
    p = m.presets
    data = preset_list(5)
    good = keyring.keys.sign(keyring.trusted, data)
    Path(p.KEYRING).write_text("not armored\n")
    assert not p.verify(data, good)
    Path(p.KEYRING).unlink()
    assert not p.verify(data, good)
    Path(p.KEYRING).write_bytes(keyring.keys.export(keyring.trusted))

    def no_gpgv(*_a, **_kw):
        raise FileNotFoundError("gpgv")
    monkeypatch.setattr(p.subprocess, "run", no_gpgv)
    assert not p.verify(data, good)
    Path(p.TRUSTED).unlink()
    assert not p.verify(data, good)


def test_dearmor(m):
    body = base64.b64encode(b"\x99keydata").decode()
    text = (f"-----BEGIN PGP PUBLIC KEY BLOCK-----\nComment: x\n\n{body}\n=abcd\n"
            "-----END PGP PUBLIC KEY BLOCK-----\n")
    assert m.presets._dearmor(text) == b"\x99keydata"
    bare = f"-----BEGIN PGP PUBLIC KEY BLOCK-----\n{body}\n-----END PGP PUBLIC KEY BLOCK-----"
    assert m.presets._dearmor(bare) == b"\x99keydata"
    with pytest.raises(StopIteration):
        m.presets._dearmor("no key here")


@pytest.mark.parametrize("data", [b"{", b"[]", b'{"schema": 2, "games": []}',
                                  b'{"schema": 1, "games": {}}'])
def test_parse_refuses_other_lists(m, data):
    with pytest.raises(m.presets.PresetError):
        m.presets._parse(data)


class Server:
    """urllib.request.urlopen for the list and its signature."""

    def __init__(self, files=None, error=None):
        self.files = files or {}
        self.error = error
        self.reads = []

    def __call__(self, req, timeout=None):
        assert req.get_header("User-agent") == "Plinius Arch Linux"
        url = req.full_url
        if self.error:
            raise self.error
        server = self

        class Answer(io.BytesIO):
            def read(self, n=-1):
                server.reads.append((url, n, timeout))
                return super().read(n)
        return Answer(self.files[url])


def serve(m, monkeypatch, keyring, data, signer=None):
    sig = keyring.keys.sign(signer or keyring.trusted, data)
    server = Server({m.presets.URL: data, m.presets.URL + ".sig": sig})
    monkeypatch.setattr(m.presets.urllib.request, "urlopen", server)
    return server


def test_load_fetches_a_newer_signed_list_and_keeps_it(m, home, keyring, monkeypatch, log):
    p = m.presets
    data = preset_list(2_000_000_000, [{"id": "new"}])
    server = serve(m, monkeypatch, keyring, data)
    best = p.load(log=log)
    assert best["games"] == [{"id": "new"}]
    assert (home.cache / "presets.json").read_bytes() == data
    assert p.verify(data, (home.cache / "presets.json.sig").read_bytes())
    assert log[-1] == "presets: 1 games, list of 2000000000"
    # Limited reads, the short timeout
    assert [(n, t) for _u, n, t in server.reads] == [(4 << 20, 6), (64 << 10, 6)]
    # Without a network the kept copy is used
    monkeypatch.setattr(p.urllib.request, "urlopen", Server(error=urllib.error.URLError("down")))
    log.clear()
    assert p.load(log=log)["games"] == [{"id": "new"}]
    assert log[0].startswith("presets: not fetched")
    assert p.load(fetch=False, log=log)["games"] == [{"id": "new"}]


def test_load_refuses_bad_or_older_lists(m, home, keyring, monkeypatch, log):
    p = m.presets
    bundled = p._parse(p.BUNDLED.read_bytes())
    # Signed by someone else
    serve(m, monkeypatch, keyring, preset_list(2_000_000_000, [{"id": "evil"}]), keyring.attacker)
    assert p.load(log=log) == bundled
    assert "presets: the fetched list fails the signature check, not used" in log
    assert not home.cache.exists()
    # Signed, but not a list of games
    serve(m, monkeypatch, keyring, b'{"schema": 9}')
    assert p.load(log=log) == bundled and log.has("the fetched list is not usable")
    # Newer kept copy than the fetched one: the kept one stays
    newer = preset_list(2_100_000_000, [{"id": "kept"}])
    home.cache.mkdir()
    (home.cache / "presets.json").write_bytes(newer)
    (home.cache / "presets.json.sig").write_bytes(keyring.keys.sign(keyring.trusted, newer))
    serve(m, monkeypatch, keyring, preset_list(2_000_000_000, [{"id": "older"}]))
    assert p.load(log=log)["games"] == [{"id": "kept"}]
    assert "presets: the fetched list is older than the kept one, not used" in log
    assert (home.cache / "presets.json").read_bytes() == newer
    # A list older than the bundled one loses against it
    serve(m, monkeypatch, keyring, preset_list(1, [{"id": "ancient"}]))
    (home.cache / "presets.json").unlink()
    assert p.load(log=log) == bundled


def test_kept_copy_is_checked_again(m, home, keyring, log):
    p = m.presets
    home.cache.mkdir()
    data = preset_list(2_000_000_000, [{"id": "kept"}])
    (home.cache / "presets.json").write_bytes(data + b" ")
    (home.cache / "presets.json.sig").write_bytes(keyring.keys.sign(keyring.trusted, data))
    assert p.load(fetch=False, log=log) == p._parse(p.BUNDLED.read_bytes())
    signed_junk = b"not json"
    (home.cache / "presets.json").write_bytes(signed_junk)
    (home.cache / "presets.json.sig").write_bytes(keyring.keys.sign(keyring.trusted, signed_junk))
    assert p._read_cache() is None


def test_load_without_any_list(m, home, monkeypatch, tmp_path, log):
    monkeypatch.setattr(m.presets, "BUNDLED", tmp_path / "missing.json")
    assert m.presets.load(fetch=False, log=log) == {"schema": 1, "updated": 0, "games": []}
    assert log[0].startswith("presets: bundled list not readable")


def test_bundled_list(m):
    bundled = m.presets._parse(m.presets.BUNDLED.read_bytes())
    for game in bundled["games"]:
        assert game["id"] and game["title"]


# ----- presets: what a preset may ask for -----

@pytest.mark.parametrize("path, parts", [
    ("GAME\\X.EXE", ["GAME", "X.EXE"]), ("\\GAME//SUB\\.\\X", ["GAME", "SUB", "X"]),
    ("  a/b  ", ["a", "b"]),
])
def test_dos_path(m, path, parts):
    assert m.presets._dos_path(path) == parts


@pytest.mark.parametrize("path", ["..\\X", "GAME\\..\\..\\X", "C:\\X", "Z:X", "", "\\", "."])
def test_dos_path_refuses_paths_outside_c(m, path):
    with pytest.raises(m.presets.PresetError):
        m.presets._dos_path(path)


def test_host_file_matches_any_case(m, tmp_path):
    touch(tmp_path / "Game/Sound.Cfg")
    assert m.presets._host_file(tmp_path, "GAME\\SOUND.CFG") == tmp_path / "Game/Sound.Cfg"
    assert m.presets._host_file(tmp_path, "game/new/x.cfg") == tmp_path / "Game/NEW/X.CFG"
    assert m.presets._host_file(tmp_path / "none", "a") == tmp_path / "none/A"


@pytest.mark.parametrize("line", ["cd \\DUKE1", "DUKEZIP1.EXE", "del DUKEZIP1.EXE", "C:",
                                  "copy a:\\*.* c:\\game", "  setup /s  "])
def test_check_command_allows_the_drives_of_the_installer(m, line):
    assert m.presets.check_command(line) == line.strip()


@pytest.mark.parametrize("line", ["mount d /home", "IMGMOUNT d x.iso", "boot a.img",
                                  "config -set cpu cycles=1", "z:", "copy x z:\\",
                                  "copy a:x+z:y c:", "keyb gr", "mixer master 0",
                                  "serial 1 nullmodem", "dir\nmount d /"])
def test_check_command_refuses_others(m, line):
    with pytest.raises(m.presets.PresetError):
        m.presets.check_command(line)


@pytest.mark.parametrize("line", ["@mount d /", "mount.com d /", "lh mount d /",
                                  "loadhigh imgmount d /x.iso -t iso", "Z:\\MOUNT.COM d /",
                                  "\\MOUNT d /", "..\\mount.exe d /", "MoUnT d /",
                                  "call mount.bat d /", "lh @ mount d /", "mount. d /",
                                  "mount/u d", "mount,d /", '"mount" d /', "dir | mount d /",
                                  "> nul mount d /", "dir >nul|imgmount d x.iso",
                                  "@\tboot a.img", "copy x @z:"])
def test_check_command_refuses_mount_in_disguise(m, line):
    with pytest.raises(m.presets.PresetError, match="command not allowed"):
        m.presets.check_command(line)


@pytest.mark.parametrize("line", ["copy a:\\config.sys c:\\", "type mount.txt",
                                  "lh game.exe", "dir > list.txt", "@echo off",
                                  "a:\\install.exe /auto", "copy a:\\mixer.dat c:\\game"])
def test_check_command_allows_these_words_as_arguments(m, line):
    # The refused names count as the program a line runs, not as a file named after them
    assert m.presets.check_command(line) == line


def test_command_names(m):
    names = m.presets._command_names
    assert names("@lh Z:\\MOUNT.COM d /") == ["MOUNT"]
    assert names("dir /w | more") == ["DIR", "MORE"]
    assert names("lh") == [] and names("") == [] and names("@") == []


def test_dosbox_settings_only_known_keys_and_plain_values(m):
    p = m.presets
    settings = {"cpu": {"cycles": 20000, "core": "dynamic", "evil": "x"},
                "sdl": {"fullscreen": "false", "sensitivity": 250},
                "dos": {"ems": "true\n[autoexec]\nmount d /"},
                "render": {"frameskip": "x" * 41}, "speaker": None, "sblaster": {"sbtype": "sb16"}}
    assert p.dosbox_settings(settings) == {"cpu": {"cycles": "20000", "core": "dynamic"},
                                           "sdl": {"sensitivity": "250"},
                                           "sblaster": {"sbtype": "sb16"}}
    assert p.dosbox_settings(None) == {}
    assert p.dosbox_conf(settings) == ("[cpu]\ncycles=20000\ncore=dynamic\n\n[sdl]\n"
                                       "sensitivity=250\n\n[sblaster]\nsbtype=sb16\n")
    assert p.merge_dosbox({"cpu": {"cycles": "max"}}, None, {"cpu": {"core": "auto"},
                                                             "dos": {"xms": "true"}}) == \
        {"cpu": {"cycles": "max", "core": "auto"}, "dos": {"xms": "true"}}


def test_set_keyvalue(m):
    old = "snd_sfxdevice\t\t0\r\nmouse_sensitivity   5\r\nsnd_musicdevice 1\r\n"
    out = m.presets._set_keyvalue(old, {"snd_sfxdevice": "3", "snd_musicdevice": "3",
                                        "use_mouse": "1"})
    assert out == ("snd_sfxdevice\t\t3\r\nmouse_sensitivity   5\r\nsnd_musicdevice 3\r\n"
                   "use_mouse\t\t1\r\n")
    assert m.presets._set_keyvalue("", {"a": "1"}) == "a\t\t1\r\n"


def test_set_ini(m):
    old = "; settings\n[Sound]\nCard = 0\nPort=200\n\n[Video]\nMode = vga\n"
    out = m.presets._set_ini(old, {"sound": {"Card": "6", "Irq": "7"}, "Mouse": {"On": "1"}})
    assert out.split("\r\n") == ["; settings", "[Sound]", "Card = 6", "Port=200", "Irq = 7", "",
                                 "[Video]", "Mode = vga", "", "[Mouse]", "On = 1", ""]
    assert m.presets._set_ini("", {"A": {"k": "v"}}) == "[A]\r\nk = v\r\n"


def test_write_file(m, tmp_path, log):
    p = m.presets
    p.write_file(tmp_path, "GAME\\README.TXT", {"text": "Ä line\nnext\r\nend"}, log)
    assert (tmp_path / "GAME/README.TXT").read_bytes() == "Ä line\r\nnext\r\nend".encode("cp437")
    p.write_file(tmp_path, "game/logo.bin", {"base64": base64.b64encode(b"\0\1").decode()})
    assert (tmp_path / "GAME/LOGO.BIN").read_bytes() == b"\0\1"
    touch(tmp_path / "Game/Default.cfg", b"use_mouse 0\r\n")
    p.write_file(tmp_path, "GAME\\DEFAULT.CFG", {"format": "keyvalue", "set": {"use_mouse": "1"}})
    assert (tmp_path / "Game/Default.cfg").read_bytes() == b"use_mouse 1\r\n"
    p.write_file(tmp_path, "GAME\\SOUND.INI", {"format": "ini", "set": {"SB": {"Irq": "7"}}})
    assert (tmp_path / "Game/SOUND.INI").read_bytes() == b"[SB]\r\nIrq = 7\r\n"
    assert log == ["presets: wrote GAME\\README.TXT"]
    with pytest.raises(p.PresetError, match="nothing to write"):
        p.write_file(tmp_path, "X", {"format": "xml"})
    with pytest.raises(p.PresetError, match="outside C:"):
        p.write_file(tmp_path / "c", "..\\escape.txt", {"text": "x"})
    assert not (tmp_path / "escape.txt").exists() and not (tmp_path / "ESCAPE.TXT").exists()


# ----- presets: rules for families of games -----

def deice_files(dat, pieces=(b"ab", b"cde"), extra=None):
    files = {"DEICE.EXE": b"MZ", "DOOMS.DAT": dat.encode("cp437"), "README.TXT": b"r",
             "SUB/OTHER.DAT": b"PATH=X\r\nSIZE=1\r\n"}
    for i, piece in enumerate(pieces, 1):
        files[f"DOOMS.{i}"] = piece
    files.update(extra or {})
    return files


def test_deice(m):
    p = m.presets
    plan = p._deice(deice_files("PATH=\\DOOM\r\nSIZE=5\r\nLINE0=***  DOOM v1.9  ***\r\n"))
    assert plan == {"folder": "DOOM", "archive": "DOOMS.EXE", "data": b"abcde", "title": "Doom"}
    assert p._deice(deice_files("PATH=ID\\WOLF3D\r\nSIZE=5\r\nLINE0=WOLFENSTEIN 3D v1.4\r\n"))[
        "title"] == "Wolfenstein 3D"
    assert p._deice(deice_files("PATH=DOOM2\r\nSIZE=5\r\nLINE0=DOOM II: Hell on Earth\r\n"))[
        "title"] == "DOOM II: Hell on Earth"
    assert p._deice(deice_files("PATH=D\r\nSIZE=5\r\nLINE0=DOOM II\r\n"))["title"] == "Doom II"
    assert p._deice(deice_files("PATH=D\r\nSIZE=5\r\n"))["title"] is None


def test_deice_refuses_what_does_not_fit(m):
    p = m.presets
    assert p._deice({"DOOMS.DAT": b"PATH=D\r\nSIZE=5\r\n"}) is None        # no DEICE.EXE
    assert p._deice(deice_files("PATH=D\r\nSIZE=6\r\n")) is None           # pieces too short
    assert p._deice(deice_files("PATH=D\r\nSIZE=5\r\n", pieces=())) is None
    assert p._deice(deice_files("SIZE=5\r\n")) is None                     # no PATH
    with pytest.raises(p.PresetError):                                     # beyond C:
        p._deice(deice_files("PATH=..\\..\\X\r\nSIZE=5\r\n"))


@pytest.mark.parametrize("size", ["five", "", "5.0", "0x5"])
def test_deice_with_a_size_that_is_no_number(m, size):
    # Not the DEICE disk the rule knows: no plan, the disk's own installer runs
    assert m.presets._deice(deice_files(f"PATH=DOOM\r\nSIZE={size}\r\n")) is None
    assert m.presets.install_plan({"games": []}, deice_files(
        f"PATH=DOOM\r\nSIZE={size}\r\n"), log=lambda _t: None) is None


def sfx(data=b"x"):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
        z.writestr("GAME.EXE", data * (40 * 1024))
    return buf.getvalue()


def test_sfx_zips(m):
    p = m.presets
    files = {"DUKEZIP1.EXE": sfx(), "ZIP.EXE": sfx(), "SMALL.EXE": b"MZ", "NOTZIP.EXE": b"M" * 40000,
             "README.TXT": b"r", "SUB/DEEPZIP.EXE": sfx()}
    assert p._sfx_zips(files) == [("DUKE1", "DUKEZIP1.EXE", files["DUKEZIP1.EXE"]),
                                  ("ZIP", "ZIP.EXE", files["ZIP.EXE"])]
    assert p._sfx_zips(dict(files, **{"INSTALL.BAT": b"x"})) is None
    assert p._sfx_zips({"README.TXT": b"r"}) is None


def test_idtech1_and_wolf3d_are_found_and_configured(m, tmp_path, log):
    p = m.presets
    root = tmp_path / "c"
    touch(root / "DOOM/doom.wad")
    touch(root / "DOOM/DOOM.EXE")
    touch(root / "DOOM.WAD")          # no program next to it
    touch(root / "A/B/C/D/DOOM2.WAD")
    touch(root / "A/B/C/D/DOOM2.EXE")  # too deep
    assert p._idtech1(str(root)) == [("DOOM", "DOOM.EXE", "DEFAULT.CFG")]
    touch(root / "WOLF3D/VSWAP.WL6")
    touch(root / "WOLF3D/WOLF3D.EXE")
    touch(root / "SPEAR/vswap.sod")
    touch(root / "SPEAR/SPEAR.EXE")
    touch(root / "SPEAR/CONFIG.SOD", b"\0" * 100)     # not the known layout: left alone
    found = p._wolf3d(str(root), log)
    assert sorted(found) == [("SPEAR", "SPEAR.EXE"), ("WOLF3D", "WOLF3D.EXE")]
    cfg = (root / "WOLF3D/CONFIG.WL6").read_bytes()
    assert len(cfg) == p.WOLF3D_SIZE
    assert struct.unpack_from("<4h", cfg, p.WOLF3D_MOUSE) == p.WOLF3D_BUTTONS
    assert cfg.startswith(b"id software-'92\0")
    assert (root / "SPEAR/CONFIG.SOD").read_bytes() == b"\0" * 100
    assert log == ["presets: wrote WOLF3D/CONFIG.WL6"]
    # A configuration the game wrote keeps everything but the mouse buttons
    written = bytearray(cfg)
    written[0:4] = b"ME\0\0"
    struct.pack_into("<4h", written, p.WOLF3D_MOUSE, 0, 1, -1, -1)
    (root / "WOLF3D/CONFIG.WL6").write_bytes(written)
    p._wolf3d(str(root), log)
    again = (root / "WOLF3D/CONFIG.WL6").read_bytes()
    assert again[:4] == b"ME\0\0" and struct.unpack_from("<4h", again, 502) == (3, 1, 0, -1)


def test_find_by_source_or_installed_files(m, tmp_path):
    p = m.presets
    games = {"games": [{"id": "none"},
                       {"id": "v1", "source": {"GAME.EXE": 3}},
                       {"id": "v2", "source": {"game.exe": 4, "sub\\x": None}},
                       {"id": "inst", "installed": ["GAME\\RUN.EXE"]}]}
    assert p.find(games, source_files={"GAME.EXE": b"abc"})["id"] == "v1"
    assert p.find(games, source_files={"GAME.EXE": b"abcd", "SUB/X": b""})["id"] == "v2"
    assert p.find(games, source_files={"GAME.EXE": b"abcd"}) is None
    run = touch(tmp_path / "RUN.EXE")
    assert p.find(games, installed={"GAME/RUN.EXE": run})["id"] == "inst"
    assert p.find(games, installed={}) is None
    assert p.find({}, source_files={}) is None


def test_install_plan_from_a_preset(m, log):
    p = m.presets
    presets = {"games": [{"id": "g", "title": "Game", "source": ["DISK.ID"], "install": {
        "commands": ["C:", "cd \\GAME"], "program": "SETUP.EXE /auto",
        "drop": {"go.bat": ["pause"]}, "mkdirs": ["GAME\\SAVE"]}}]}
    plan = p.install_plan(presets, {"DISK.ID": b"1"}, log=log)
    assert plan.title == "Game" and plan.commands == ["C:", "cd \\GAME"] and plan.automatic
    assert plan.program == "SETUP.EXE /auto" and plan.drop == {"GO.BAT": ["pause"]}
    assert plan.mkdirs == ["GAME/SAVE"] and plan.preset is presets["games"][0]
    assert log == ["presets: installing g as the list says"]
    bad = {"games": [{"id": "b", "source": ["DISK.ID"], "install": {"commands": ["mount d /"]}}]}
    with pytest.raises(p.PresetError):
        p.install_plan(bad, {"DISK.ID": b"1"})
    bad = {"games": [{"id": "b", "source": ["DISK.ID"], "install": {"program": "z:\\x"}}]}
    with pytest.raises(p.PresetError):
        p.install_plan(bad, {"DISK.ID": b"1"})
    only = {"games": [{"id": "o", "source": ["DISK.ID"], "install": {"commands": ["C:"]}}]}
    plan = p.install_plan(only, {"DISK.ID": b"1"})
    assert plan.commands == ["C:"] and plan.program is None and plan.title is None
    # A preset without install steps names the game only
    plain = {"games": [{"id": "p", "title": "Plain", "source": ["DISK.ID"]}]}
    plan = p.install_plan(plain, {"DISK.ID": b"1"})
    assert plan.title == "Plain" and not plan.automatic and plan.program is None
    assert p.install_plan(plain, {"OTHER": b"1"}) is None


def test_install_plan_from_the_rules(m, log):
    p = m.presets
    plan = p.install_plan({"games": []}, deice_files("PATH=ID\\DOOM\r\nSIZE=5\r\nLINE0=DOOM\r\n"),
                          log=log)
    assert plan.title == "Doom" and plan.files == {"ID/DOOM/DOOMS.EXE": b"abcde"}
    assert plan.commands == ["C:", "cd \\ID\\DOOM", "DOOMS.EXE", "del DOOMS.EXE"]
    assert log == ["presets: DEICE floppies, DOOMS.EXE into C:\\ID/DOOM"]
    named = {"games": [{"id": "duke", "title": "Duke Nukem", "source": ["DUKEZIP1.EXE"]}]}
    files = {"DUKEZIP1.EXE": sfx(b"1"), "DUKEZIP2.EXE": sfx(b"2")}
    plan = p.install_plan(named, files, log=log)
    assert plan.title == "Duke Nukem" and plan.preset["id"] == "duke"
    assert plan.files == {"DUKE1/DUKEZIP1.EXE": files["DUKEZIP1.EXE"],
                          "DUKE2/DUKEZIP2.EXE": files["DUKEZIP2.EXE"]}
    assert plan.commands == ["C:", "cd \\DUKE1", "DUKEZIP1.EXE", "del DUKEZIP1.EXE",
                             "cd \\DUKE2", "DUKEZIP2.EXE", "del DUKEZIP2.EXE"]
    assert log[-1] == "presets: self-extracting ZIP archives into DUKE1, DUKE2"


def test_bundled_duke_nukem_preset_matches_its_disk(m):
    p = m.presets
    bundled = p._parse(p.BUNDLED.read_bytes())
    sizes = bundled["games"][0]["source"]
    files = {name: b"\0" * size for name, size in sizes.items()}
    assert p.find(bundled, source_files=files)["id"] == "duke-nukem-1"
    files["DUKEZIP1.EXE"] += b"\0"
    assert p.find(bundled, source_files=files) is None


def test_prepare_drive(m, tmp_path, log):
    p = m.presets
    a, c = tmp_path / "a", tmp_path / "c"
    touch(a / "Install.Bat", b"@echo off\r\nPAUSE\r\ncd x\r\n  pause  \r\ninstall.exe\r\n")
    plan = p.InstallPlan(mkdirs=["GAME/SAVE"], files={"GAME/X.EXE": b"MZ"},
                         drop={"INSTALL.BAT": ["pause", "cd X"], "MISSING.BAT": ["x"]})
    p.prepare_drive(plan, str(a), str(c), log=log)
    assert (c / "GAME/SAVE").is_dir() and (c / "GAME/X.EXE").read_bytes() == b"MZ"
    assert (a / "Install.Bat").read_bytes() == b"@echo off\r\ninstall.exe\r\n"
    assert log == ["presets: INSTALL.BAT without pause, cd X"]
    # Without A: (a CD or folder) nothing is dropped
    p.prepare_drive(p.InstallPlan(drop={"INSTALL.BAT": ["@echo off"]}), None, str(c))
    assert (a / "Install.Bat").read_bytes() == b"@echo off\r\ninstall.exe\r\n"


def test_after_install_rules(m, tmp_path, log):
    p = m.presets
    root = tmp_path / "c"
    touch(root / "DOOM/DOOM.WAD")
    touch(root / "DOOM/DOOM.EXE")
    touch(root / "DOOM2/DOOM2.WAD")
    touch(root / "DOOM2/DOOM2.EXE")
    touch(root / "WOLF/VSWAP.WL1")
    touch(root / "WOLF/WOLF3D.EXE")
    result = p.after_install({"games": []}, str(root), log=log)
    # Both get their configuration, the first one found (in the folder's order) is the start file
    assert (root / "DOOM2/DEFAULT.CFG").exists()
    assert result.program in {("DOOM", "DOOM.EXE"), ("DOOM2", "DOOM2.EXE")}
    # Swiping turns them faster than the mouse they were made for
    assert result.dosbox == {"cpu": {"cycles": "max"}, "sdl": {"sensitivity": "300"}}
    assert result.mouse == [100, 50]
    cfg = (root / "DOOM/DEFAULT.CFG").read_bytes().decode()
    assert "snd_sbport\t\t544\r\n" in cfg and "mouseb_fire\t\t2\r\n" in cfg
    assert "mouse_sensitivity\t\t9\r\n" in cfg
    # Wolfenstein alone
    root2 = tmp_path / "c2"
    touch(root2 / "VSWAP.WL1")
    touch(root2 / "WOLF3D.EXE")
    result = p.after_install({"games": []}, str(root2))
    assert result.program == ("", "WOLF3D.EXE")
    assert result.dosbox == {"sdl": {"sensitivity": "300"}}
    # The rule's settings are copies: a game's own do not change them
    result.dosbox["sdl"]["sensitivity"] = "1"
    assert p.TOUCH_TURN == {"sdl": {"sensitivity": "300"}}
    # Turning faster than walking: the mouse driver's sideways sensitivity
    assert result.mouse == [100, 50]
    result.mouse[0] = 1
    assert p.TOUCH_MOUSE == [100, 50]


def test_after_install_preset(m, tmp_path, log):
    p = m.presets
    root = tmp_path / "c"
    touch(root / "Game/Run.exe")
    preset = {"id": "g", "title": "The Game", "installed": ["GAME\\RUN.EXE"],
              "program": "game\\run.exe", "dosbox": {"cpu": {"cycles": "3000"}, "bad": {"a": "b"}},
              "files": {"GAME\\SOUND.CFG": {"text": "sb 220"}, "..\\X": {"text": "x"},
                        "GAME\\EURO.TXT": {"text": "€"}, "GAME\\B64": {"base64": "!!"}}}
    result = p.after_install({"games": [preset]}, str(root), log=log)
    assert result.program == ("GAME", "RUN.EXE") and result.title == "The Game"
    assert result.dosbox == {"cpu": {"cycles": "3000"}}
    assert (root / "Game/SOUND.CFG").read_bytes() == b"sb 220"
    # Files that cannot be written are noted, the rest goes on
    assert log.has("presets: ..\\X not written") and log.has("presets: GAME\\EURO.TXT not written")
    assert log.has("presets: GAME\\B64 not written")
    assert not (tmp_path / "X").exists()
    # The program a preset names must be there
    preset["program"] = "GAME\\MISSING.EXE"
    assert p.after_install({"games": [preset]}, str(root)).program is None
    # The plan's preset and title when no preset matches the installed files
    plan = p.InstallPlan(title="From The Plan")
    assert p.after_install({"games": []}, str(root), plan).title == "From The Plan"
    plan = p.InstallPlan(title="Plan", preset={"title": "Preset", "files": {}})
    assert p.after_install({"games": []}, str(root), plan).title == "Preset"


# ----- scummvm -----

DETECT = """\
GameID                         Description                                          Full Path
------------------------------ ---------------------------------------------------- ---------
scumm:tentacle                 Day of the Tentacle (DOS/English)                    /g/DOTT
scumm:maniac                   Maniac Mansion (Enhanced/DOS/English)                /g/DOTT
scumm:maniac                   Maniac Mansion (Enhanced/DOS/English)                /g/DOTT/MANIAC
scumm:maniac                   Maniac Mansion (Enhanced/DOS/English)                /g
not a row
"""


def test_detect_and_choose(m, monkeypatch, sandboxes):
    s = m.scummvm
    monkeypatch.setattr(s.shutil, "which", which())
    assert s.detect("/g") == []
    monkeypatch.setattr(s.shutil, "which", which("scummvm"))
    run = Run((0, DETECT, ""))
    monkeypatch.setattr(m.dosgames.subprocess, "run", run)
    found = s.detect("/g")
    assert run.calls[0][0] == ["scummvm", "--detect", "--recursive", "--path=/g"]
    assert run.calls[0][1]["env"]["SDL_VIDEODRIVER"] == "dummy"
    assert run.calls[0][1]["timeout"] == 300
    # ScummVM looks at the files in a sandbox without a display that only reads them
    sb, = sandboxes
    assert sb.how == "output" and not sb.rw and sb.ro == [("/g", "/g")]
    assert found[0] == s.Detection("scumm", "tentacle", "Day of the Tentacle (DOS/English)", "/g/DOTT")
    assert len(found) == 4
    # One per game, the one in the deepest folder
    assert [(d.gameid, d.path) for d in s.choose(found)] == [("tentacle", "/g/DOTT"),
                                                              ("maniac", "/g/DOTT/MANIAC")]


def test_detect_binds_the_real_folder_where_it_was_named(m, tmp_path, monkeypatch, sandboxes):
    s = m.scummvm
    (tmp_path / "real").mkdir()
    (tmp_path / "games").symlink_to(tmp_path / "real")
    monkeypatch.setattr(s.shutil, "which", which("scummvm"))
    monkeypatch.setattr(m.dosgames.subprocess, "run", Run((0, "", "")))
    monkeypatch.chdir(tmp_path)
    assert s.detect("games") == []
    assert sandboxes[0].ro == [(str(tmp_path / "real"), str(tmp_path / "games"))]
    assert sandboxes[0].argv[-1] == f"--path={tmp_path / 'games'}"


def test_add(m, home, monkeypatch, sandboxes):
    s = m.scummvm
    s.INI.parent.mkdir(parents=True)
    s.INI.write_text("[scummvm]\nversionLanguage=en\n\n[tentacle]\ngameid=tentacle\n"
                     "engineid=scumm\npath=/old/DOTT\n")
    d = s.Detection("scumm", "tentacle", "DOTT", "/g/DOTT")

    def adds(cmd, kw):
        if "--path=/g/new" in cmd:
            with open(s.INI, "a") as f:
                f.write("\n[tentacle-1]\ngameid=tentacle\nengineid=scumm\npath=/g/new\n")
    run = Run(effect=adds)
    monkeypatch.setattr(m.dosgames.subprocess, "run", run)
    assert s.add(d) == ("tentacle", False)  # ScummVM skipped it: the entry it has
    assert run.calls[0][0] == ["scummvm", "--add", "--game=scumm:tentacle", "--path=/g/DOTT"]
    # Only ScummVM's settings writable, the game only readable
    assert sandboxes[0].how == "output"
    assert sandboxes[0].rw == [(str(s.INI.parent), str(s.INI.parent))]
    assert sandboxes[0].ro == [("/g/DOTT", "/g/DOTT")]
    assert s.add(s.Detection("scumm", "tentacle", "DOTT", "/g/new")) == ("tentacle-1", True)
    assert s.add(s.Detection("scumm", "monkey", "MI", "/g/mi")) == (None, False)
    s.INI.write_text("[broken\n")
    assert s._targets() == {}


def png(width=1, height=1):
    import gi
    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf
    pixbuf = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, True, 8, width, height)
    pixbuf.fill(0x1793d1ff)
    ok, data = pixbuf.save_to_bufferv("png", [], [])
    return bytes(data)


def test_fetch_icon(m, home, monkeypatch, log):
    s = m.scummvm
    d = s.Detection("SCUMM", "Tentacle", "DOTT", "/g")
    server = Server({s.ICON_URL.format("scumm-tentacle"): png()})
    monkeypatch.setattr(s.urllib.request, "urlopen", server)
    assert s.fetch_icon(d, log=log)
    assert (s.ICONS / "scumm-tentacle.png").read_bytes() == png()
    assert server.reads == [(s.ICON_URL.format("scumm-tentacle"), 4 << 20, 20)]
    assert log == ["icon scumm-tentacle fetched"]
    assert s.fetch_icon(d, log=log) and len(server.reads) == 1   # once
    other = s.Detection("scumm", "monkey", "MI", "/g")
    monkeypatch.setattr(s.urllib.request, "urlopen",
                        Server({s.ICON_URL.format("scumm-monkey"): b"<html>404</html>"}))
    assert not s.fetch_icon(other, log=log) and log[-1] == "no icon for scumm-monkey: not a PNG"
    monkeypatch.setattr(s.urllib.request, "urlopen", Server(error=urllib.error.URLError("down")))
    assert not s.fetch_icon(other, log=log) and log[-1].startswith("no icon for scumm-monkey:")
    assert sorted(p.name for p in s.ICONS.iterdir()) == ["scumm-tentacle.png"]


# ----- finish -----

def test_finish(m, home, monkeypatch, fake_bin, log):
    f = m.finish
    monkeypatch.setattr(f.shutil, "which", which())
    assert f.finish("/g", log=log) == [] and log == ["ScummVM is not installed"]
    monkeypatch.setattr(f.shutil, "which", which("scummvm"))
    found = [m.scummvm.Detection("scumm", "tentacle", "DOTT", "/g/DOTT"),
             m.scummvm.Detection("scumm", "maniac", "MM", "/g/DOTT/MANIAC"),
             m.scummvm.Detection("scumm", "zak", "Zak", "/g/ZAK")]
    monkeypatch.setattr(f.scummvm, "detect", lambda path: found if path == "/g" else [])
    added = {"tentacle": ("tentacle", True), "maniac": ("maniac", False), "zak": (None, False)}
    monkeypatch.setattr(f.scummvm, "add", lambda d: added[d.gameid])
    icons = []
    monkeypatch.setattr(f.scummvm, "fetch_icon", lambda d, log: icons.append(d.gameid))
    stub = fake_bin.stub("plinius-scummvm-launchers", "echo '2 games, 3 files changed'")
    monkeypatch.setattr(f, "LAUNCHERS", str(stub))
    log.clear()
    assert f.finish("/g", log=log) == ["tentacle", "maniac"]
    assert icons == ["tentacle", "maniac"]
    assert log == ["DOTT: ScummVM target tentacle", "MM: ScummVM target maniac (was there already)",
                   "ScummVM did not add Zak", "2 games, 3 files changed"]
    assert fake_bin.calls("plinius-scummvm-launchers") == [[]]
    # Silent launcher writer: its exit status is noted instead
    monkeypatch.setattr(f, "LAUNCHERS", str(fake_bin.stub("quiet", "exit 4")))
    log.clear()
    assert f.finish("/g", log=log, fetch_icons=False) == ["tentacle", "maniac"]
    assert log[-1].endswith("quiet ended with 4") and icons == ["tentacle", "maniac"]
    assert f.finish("/other", log=log) == []


# ----- library -----

@pytest.mark.parametrize("title, folder", [
    ("Day of the Tentacle", "Day of the Tentacle"), ("../../.ssh", "ssh"), ("..", "DOS Game"),
    ("A/B\\C:D*?\"<>|", "ABCD"), ("Commander Keen: Goodbye, Galaxy!", "Commander Keen Goodbye, Galaxy"),
    ("x" * 100, "x" * 80), ("Über (DE) & more+", "Über (DE) & more+"),
])
def test_slug(m, title, folder):
    assert m.library.slug(title) == folder


def test_new_folder_never_takes_an_existing_one(m, home):
    lib = m.library
    assert lib.new_folder("Doom") == home.games / "Doom"
    (home.games / "Doom").mkdir()
    (home.games / "Doom (2)").mkdir()
    assert lib.new_folder("Doom") == home.games / "Doom (3)"


def test_save_and_load(m, home):
    lib = m.library
    folder = home.games / "Doom"
    folder.mkdir(parents=True)
    game = lib.Game("Doom", "dosbox", folder, [], "DOOM", "DOOM.EXE", "cd/doom.cue",
                    {"cpu": {"cycles": "max"}})
    lib.save(game)
    assert lib.load(folder) == game
    assert game.id == "Doom" and lib.Game("x", "scummvm", targets=["t1"]).id == "t1"
    (folder / lib.RECORD).write_text("{}")
    assert lib.load(folder) == lib.Game("Doom", "dosbox", folder, [], "", "", "", {})
    (folder / lib.RECORD).write_text("{broken")
    assert lib.load(folder) is None
    assert lib.load(home.games / "missing") is None


def test_games_lists_own_and_scummvm_games(m, home):
    lib = m.library
    for title, kind, targets in (("zork", "dosbox", []), ("Day of the Tentacle", "scummvm",
                                                          ["tentacle", "maniac"])):
        folder = home.games / title
        folder.mkdir(parents=True)
        lib.save(lib.Game(title, kind, folder, targets))
    (home.games / "not a game").mkdir()
    (home.games / "file").write_text("")
    m.scummvm.INI.parent.mkdir(parents=True)
    m.scummvm.INI.write_text(
        "[scummvm]\ngameid=x\n[tentacle]\ngameid=tentacle\n[maniac]\ngameid=maniac\n"
        "[monkey]\ngameid=monkey\ndescription=The Secret of Monkey Island (VGA/DOS/English)\n"
        "[loom]\ngameid=loom\n[nogame]\npath=/x\n")
    assert [(g.title, g.kind, g.targets) for g in lib.games()] == [
        ("Day of the Tentacle", "scummvm", ["tentacle", "maniac"]),
        ("loom", "scummvm", ["loom"]),
        ("The Secret of Monkey Island", "scummvm", ["monkey"]),
        ("zork", "dosbox", [])]
    m.scummvm.INI.write_text("[broken\n")
    home.games.joinpath("zork", lib.RECORD).unlink()
    assert [g.title for g in lib.games()] == ["Day of the Tentacle"]


def test_games_without_anything(m, home):
    assert m.library.games() == []


def test_remove_targets_keeps_the_rest_of_the_file(m, home):
    lib = m.library
    m.scummvm.INI.parent.mkdir(parents=True)
    text = ("; my settings\n[scummvm]\nlastselectedgame=tentacle\n\n[Tentacle]\ngameid=tentacle\n\n"
            "[monkey]\ngameid=monkey\n  [maniac]  \ngameid=maniac\n")
    m.scummvm.INI.write_text(text)
    lib.remove_targets(["tentacle", "maniac"])
    assert m.scummvm.INI.read_text() == ("; my settings\n[scummvm]\nlastselectedgame=tentacle\n\n"
                                         "[monkey]\ngameid=monkey\n")
    lib.remove_targets([])
    m.scummvm.INI.unlink()
    lib.remove_targets(["monkey"])
    assert not m.scummvm.INI.exists()


def test_remove_deletes_only_its_own_folders(m, home, tmp_path):
    lib = m.library
    own = home.games / "Doom"
    own.mkdir(parents=True)
    game = lib.Game("Doom", "dosbox", own, [])
    lib.save(game)
    m.dosgames.write_launcher(game)
    lib.remove(game, delete_files=False)
    assert own.exists() and not list(m.dosgames.APPS.iterdir())
    lib.remove(game)
    assert not own.exists()
    # Without the record file: not the DOS Installer's
    foreign = home.games / "Mine"
    foreign.mkdir()
    lib.remove(lib.Game("Mine", "dosbox", foreign, []))
    assert foreign.exists()
    # A record outside ~/Games/dos, or a link pointing there from it
    outside = tmp_path / "elsewhere/Quake"
    outside.mkdir(parents=True)
    lib.save(lib.Game("Quake", "dosbox", outside, []))
    lib.remove(lib.Game("Quake", "dosbox", outside, []))
    (home.games / "Link").symlink_to(outside)
    lib.remove(lib.Game("Link", "dosbox", home.games / "Link", []))
    assert (outside / lib.RECORD).exists()
    # A ScummVM game added elsewhere: only its targets go
    m.scummvm.INI.parent.mkdir(parents=True)
    m.scummvm.INI.write_text("[loom]\ngameid=loom\n")
    lib.remove(lib.Game("Loom", "scummvm", targets=["loom"]))
    assert m.scummvm.INI.read_text() == ""


def test_remove_leftovers(m, home, monkeypatch, tmp_path, log):
    lib = m.library
    for name in (".installing-100-11", ".installing-100-22", ".installing-100-33", "Doom",
                 ".installing-x-1"):
        (home.games / name).mkdir(parents=True)
    proc = tmp_path / "proc"
    touch(proc / "22/cmdline", b"python3\0-I\0/usr/bin/plinius-dos-installer\0")
    touch(proc / "33/cmdline", b"firefox\0")   # the number came back for another program
    monkeypatch.setattr(lib, "open", lambda p, *a: open(str(p).replace("/proc", str(proc), 1), *a),
                        raising=False)
    lib.remove_leftovers(log=log)
    assert sorted(p.name for p in home.games.iterdir()) == [".installing-100-22",
                                                            ".installing-x-1", "Doom"]
    assert sorted(log) == ["removed the leftover .installing-100-11",
                           "removed the leftover .installing-100-33"]
    monkeypatch.setattr(lib, "GAMES", tmp_path / "none")
    lib.remove_leftovers(log=log)


# ----- dosgames: launchers for DOSBox -----

def test_candidates_likely_ones_first(m, tmp_path):
    root = tmp_path / "c"
    for name, size in (("KEEN/KEEN.EXE", 10), ("KEEN/KEEN.BAT", 1), ("KEEN/EDIT.EXE", 900),
                       ("KEEN/INSTALL.EXE", 5), ("KEEN/SETSOUND.EXE", 5), ("KEEN/DOS4GW.EXE", 5),
                       ("KEEN/readme.txt", 5), ("TOOLS/BIG.EXE", 500), ("TOOLS/SMALL.COM", 1),
                       ("GO.BAT", 1), ("A/B/C/DEEP.EXE", 1), ("A/B/NEAR.EXE", 1)):
        touch(root / name, b"x" * size)
    assert m.dosgames.candidates(root) == [
        ("KEEN", "KEEN.BAT"), ("KEEN", "KEEN.EXE"), ("", "GO.BAT"), ("KEEN", "EDIT.EXE"),
        ("TOOLS", "BIG.EXE"), ("TOOLS", "SMALL.COM"), ("A\\B", "NEAR.EXE")]


def test_drive(m, tmp_path):
    assert m.dosgames.drive(tmp_path) == tmp_path / "game"
    (tmp_path / "c").mkdir()
    assert m.dosgames.drive(tmp_path) == tmp_path / "c"


def test_write_and_find_launcher(m, home):
    dg = m.dosgames
    folder = home.games / "Commander Keen: Vol. 1 (2)"
    folder.mkdir(parents=True)
    game = m.library.Game("Keen\nExec=rm -rf ~ \\o/", "dosbox", folder, [], "KEEN", "KEEN.EXE")
    path = dg.write_launcher(game)
    app_id = dg._app_id(game)
    assert app_id.startswith("org.plinius.DOSGame.Commander_Keen_Vol_1_2_")
    assert path == dg.APPS / f"{app_id}.desktop"
    entry = dict(line.split("=", 1) for line in path.read_text().splitlines()[1:])
    # One line per key: the title cannot add an Exec= of its own
    assert entry["Name"] == "Keen Exec=rm -rf ~ \\\\o/"
    assert entry["Exec"] == f"plinius-dos-installer --play {app_id[len(dg.PREFIX):]}"
    assert entry["Icon"] == "dosbox" and entry[dg.MARKER] == folder.name
    assert sum(line.startswith("Exec=") for line in path.read_text().splitlines()) == 1
    key = app_id[len(dg.PREFIX):]
    other = m.library.Game("x", "scummvm", targets=["t"])
    assert dg.find_by_launcher(key, [other, game]) is game
    assert dg.find_by_launcher("nothing", [other, game]) is None
    # The same title in another folder gets another id
    assert dg._app_id(m.library.Game("x", "dosbox", home.games / "Commander Keen Vol. 1 (2)")) \
        != app_id
    assert dg._app_id(m.library.Game("x", "dosbox", home.games / "???")).startswith(
        "org.plinius.DOSGame.game_")


def test_launcher_icon_from_scummvm_pack(m, home):
    dg = m.dosgames
    dg.SCUMMVM_PACK.parent.mkdir(parents=True)
    with zipfile.ZipFile(dg.SCUMMVM_PACK, "w") as z:
        z.writestr("icons/platforms/pc.png", png())
    folder = home.games / "Keen"
    folder.mkdir(parents=True)
    game = m.library.Game("Keen", "dosbox", folder)
    path = dg.write_launcher(game)
    [icon] = dg.icon_files(game)
    assert icon.name == f"{dg._app_id(game)}-{hashlib.sha256(png()).hexdigest()[:12]}.png"
    assert f"Icon={icon}\n" in path.read_text() and icon.read_bytes() == png()
    assert path.read_text().endswith(f"\n{dg.ICON_KEY}={dg.ICON_VERSION}\n")
    dg.remove_launcher(game)
    dg.remove_launcher(game)
    assert not path.exists() and not icon.exists()
    dg.remove_launcher(m.library.Game("x", "scummvm", targets=["t"]))
    dg.SCUMMVM_PACK.write_bytes(b"not a zip")
    assert dg._icon(game) == "dosbox" and dg.icon_files(game) == []


# ----- the games' own icons (gameicon) -----

def palette():
    """Index i is the colour (i, 255 - i, 7)."""
    return b"".join(bytes((i, 255 - i, 7)) for i in range(256))


def rgb(i):
    return (i, 255 - i, 7, 255)


def wad(lumps, ident=b"IWAD"):
    """A WAD of (name, data) lumps, the directory at its end."""
    body, entries = b"", b""
    for name, data in lumps:
        entries += struct.pack("<II8s", 12 + len(body), len(data), name)
        body += data
    return struct.pack("<4sII", ident, len(lumps), 12 + len(body)) + body + entries


def patch(width, height, columns):
    """The Doom engine's column format; columns: per column a list of (top, [indices])."""
    head = struct.pack("<HHhh", width, height, 0, 0)
    offsets, data = [], b""
    start = len(head) + 4 * width
    for runs in columns:
        offsets.append(start + len(data))
        for top, pixels in runs:
            data += bytes((top, len(pixels), 0, *pixels, 0))
        data += b"\xff"
    return head + struct.pack(f"<{width}I", *offsets) + data


def decoded(data):
    """An icon PNG as GdkPixbuf reads it: (width, height, pixel(x, y))."""
    import gi
    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf
    loader = GdkPixbuf.PixbufLoader.new_with_type("png")
    loader.write(data)
    loader.close()
    pb = loader.get_pixbuf()
    assert pb.get_has_alpha()
    px, stride = pb.get_pixels(), pb.get_rowstride()
    return pb.get_width(), pb.get_height(), \
        lambda x, y: tuple(px[y * stride + 4 * x:y * stride + 4 * x + 4])


def test_gameicon_doom_title_picture(m, tmp_path):
    g = m.gameicon
    # 4 x 2: the middle square is columns 1 and 2, enlarged 128 times to 256
    title = patch(4, 2, [[(0, [1, 1])], [(0, [10, 11])], [(0, [20, 21])], [(0, [3, 3])]])
    touch(tmp_path / "c/DOOM/doom.wad", wad([(b"PLAYPAL", palette()), (b"M_DOOM", b"x" * 9),
                                            (b"TITLEPIC", title)]))
    w, h, pixel = decoded(g.find(tmp_path / "c", "DOOM", within=tmp_path))
    assert (w, h) == (256, 256)
    assert pixel(0, 0) == rgb(10) and pixel(0, 255) == rgb(11)
    assert pixel(255, 0) == rgb(20) and pixel(255, 255) == rgb(21)


def test_gameicon_heretic_raw_title_and_the_logo(m, tmp_path):
    g = m.gameicon
    raw = bytearray(320 * 200)
    raw[60] = 5        # x 60: the first column of the middle square
    raw[259] = 6       # x 259: its last
    raw[1 * 320 + 100] = 250
    touch(tmp_path / "game/HERETIC.WAD", wad([(b"PLAYPAL", palette()), (b"TITLE", bytes(raw))]))
    w, h, pixel = decoded(g.find(tmp_path / "game"))
    assert (w, h) == (200, 200)
    assert pixel(0, 0) == rgb(5) and pixel(199, 0) == rgb(6) and pixel(40, 1) == rgb(250)
    # Without a title picture the logo, as it is: transparent between its runs, runs below the
    # picture left out; a higher than wide one lies in the middle of its square
    logo = patch(2, 4, [[(0, [7]), (2, [8, 9, 9])], [(3, [12])]])
    touch(tmp_path / "logo/DOOM2.WAD", wad([(b"PLAYPAL", palette()), (b"M_DOOM", logo)]))
    w, h, pixel = decoded(g.find(tmp_path / "logo"))
    assert (w, h) == (256, 256)    # 4 x 4, enlarged 64 times; the logo from x 64 to 191
    assert pixel(0, 0)[3] == 0 and pixel(64, 0) == rgb(7) and pixel(64, 64)[3] == 0
    assert pixel(64, 128) == rgb(8) and pixel(64, 255) == rgb(9)
    assert pixel(128, 0)[3] == 0 and pixel(128, 192) == rgb(12) and pixel(192, 192)[3] == 0
    # A picture wider than SIZE stays as it is
    assert g.middle(3, 4, b"p" * 48) == (3, 4, b"p" * 48)
    assert g.square(300, 1, b"q" * 1200)[:2] == (300, 300)


def test_gameicon_broken_wads(m, tmp_path):
    g = m.gameicon
    pal = (b"PLAYPAL", palette())
    good = patch(1, 1, [[(0, [3])]])

    def icon(data, name="DOOM.WAD"):
        folder = tmp_path / f"w{len(list(tmp_path.iterdir()))}"
        touch(folder / name, data)
        return g.find(folder)
    assert icon(wad([pal, (b"TITLEPIC", good)], ident=b"ZWAD")) is None
    assert icon(b"IWAD") is None
    assert icon(struct.pack("<4sII", b"IWAD", g.WAD_LUMPS_MAX + 1, 12)) is None
    assert icon(struct.pack("<4sII", b"IWAD", 2, 12) + b"x" * 16) is None   # short directory
    assert icon(wad([(b"TITLEPIC", good)])) is None                        # no palette
    assert icon(wad([(b"PLAYPAL", b"\0" * 767), (b"TITLEPIC", good)])) is None
    # A lump beyond the end of the file, or larger than FILE_MAX
    data = bytearray(wad([pal, (b"TITLEPIC", good)]))
    struct.pack_into("<I", data, len(data) - 12, 10 ** 6)
    assert icon(bytes(data)) is None
    data = bytearray(wad([pal, (b"TITLEPIC", good)]))
    struct.pack_into("<I", data, len(data) - 12, g.FILE_MAX + 1)
    assert icon(bytes(data)) is None
    # Broken pictures: the next one is taken
    for broken in (struct.pack("<HHhh", 0, 1, 0, 0),                  # no width
                   struct.pack("<HHhh", 2, 1, 0, 0) + b"\0" * 4,       # offsets cut off
                   struct.pack("<HHhhI", 1, 1, 0, 0, 99),              # column beyond the end
                   patch(1, 1, [[(0, [3])]])[:-3],                     # run cut off
                   patch(1, 1, [[]]),                                  # nothing drawn
                   b"\x01"):                                           # header cut off
        w, h, pixel = decoded(icon(wad([pal, (b"TITLEPIC", broken), (b"M_DOOM", good)])))
        assert pixel(0, 0) == rgb(3), broken
    # The last lump of a name counts, as in the engine
    assert decoded(icon(wad([pal, (b"M_DOOM", b"x"), (b"M_DOOM", good)], ident=b"PWAD")))[0] \
        == 256


def bmp_entry(width, height, bpp, rows, colours=(), mask=None, header=40):
    """An icon's bitmap: rows top down as bytes (padded here), colours as (r, g, b)."""
    stride = (width * bpp + 31) // 32 * 4
    mask_stride = (width + 31) // 32 * 4
    head = struct.pack("<IiiHHIIiiII", header, width, 2 * height, 1, bpp, 0, 0, 0, 0,
                       len(colours), 0) + b"\0" * (header - 40)
    pal = b"".join(bytes((b, g, r, 0)) for r, g, b in colours)
    body = b"".join(r.ljust(stride, b"\0") for r in reversed(rows))
    masks = b"".join(r.ljust(mask_stride, b"\0") for r in reversed(mask or [b""] * height))
    return head + pal + body + masks


def ico_file(entries):
    """A .ico of (width, height, bpp, body) entries."""
    out = struct.pack("<HHH", 0, 1, len(entries))
    at = 6 + 16 * len(entries)
    data = b""
    for w, h, bpp, body in entries:
        out += struct.pack("<BBBBHHII", w % 256, h % 256, 0, 0, 1, bpp, len(body), at + len(data))
        data += body
    return out + data


def png_raw(width, height, kind, rows, plte=b"", trns=b"", depth=8, interlace=0):
    """A PNG from filtered rows as they are (each with its filter byte)."""
    def chunk(k, d):
        return struct.pack(">I", len(d)) + k + d + struct.pack(">I", zlib.crc32(k + d))
    out = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, depth,
                                                           kind, 0, 0, interlace))
    if plte:
        out += chunk(b"PLTE", plte)
    if trns:
        out += chunk(b"tRNS", trns)
    return out + chunk(b"IDAT", zlib.compress(b"".join(rows))) + chunk(b"IEND", b"") \
        + chunk(b"tEXt", b"after the end")


def test_gameicon_bitmaps(m):
    g = m.gameicon
    red, green, blue = (255, 0, 0), (0, 255, 0), (0, 0, 255)
    # 4 bits per pixel with its mask: the second pixel transparent; index 5 has no colour
    four = bmp_entry(4, 1, 4, [b"\x15\x20"], [red, green, blue], mask=[b"\x40"])
    assert g.dib(four) == (4, 1, bytes((0, 255, 0, 255, 0, 0, 0, 0,
                                        0, 0, 255, 255, 255, 0, 0, 255)))
    # 1 bit, the mask cut off: no transparency
    one = bmp_entry(2, 1, 1, [b"\x40"], [red, blue])[:-4]
    assert g.dib(one) == (2, 1, bytes((255, 0, 0, 255, 0, 0, 255, 255)))
    # 32 bits with alpha: the mask does not count; without alpha it does
    alpha = bmp_entry(2, 1, 32, [b"\x01\x02\x03\x80\x04\x05\x06\x00"], mask=[b"\xc0"])
    assert g.dib(alpha) == (2, 1, bytes((3, 2, 1, 128, 6, 5, 4, 0)))
    solid = bmp_entry(2, 1, 32, [b"\x01\x02\x03\x00\x04\x05\x06\x00"], mask=[b"\x40"])
    assert g.dib(solid) == (2, 1, bytes((3, 2, 1, 255, 6, 5, 4, 0)))
    assert g.dib(bmp_entry(1, 2, 24, [b"\x01\x02\x03", b"\x04\x05\x06"])) == \
        (1, 2, bytes((3, 2, 1, 255, 6, 5, 4, 255)))
    # What is not read
    assert g.dib(bmp_entry(1, 1, 16, [b"\0\0"])) is None
    assert g.dib(bmp_entry(1, 1, 8, [b"\0"], header=12)) is None
    assert g.dib(bmp_entry(g.SIZE + 1, 1, 24, [b"\0" * 800])) is None
    assert g.dib(bmp_entry(1, 1, 1, [b"\0"], [red] * 3)) is None            # too many colours
    assert g.dib(bmp_entry(1, 1, 8, [b"\0"], [red] * 3)[:50]) is None      # colours cut off
    assert g.dib(bmp_entry(1, 1, 24, [b"\0"])[:42]) is None                # pixels cut off
    packed = bytearray(bmp_entry(1, 1, 24, [b"\0"]))
    packed[16] = 1                                                         # compressed
    assert g.dib(bytes(packed)) is None


def test_gameicon_pngs(m):
    g = m.gameicon
    # Every filter: Sub, Up, Average, Paeth, on RGBA
    rows = [b"\x01" + bytes((10, 20, 30, 255, 1, 1, 1, 0)),
            b"\x02" + bytes((1, 1, 1, 0, 2, 2, 2, 0)),
            b"\x03" + bytes((2, 2, 2, 0, 4, 4, 4, 0)),
            b"\x04" + bytes((1, 1, 1, 0, 1, 1, 1, 0))]
    w, h, px = g.png(png_raw(2, 4, 6, rows))
    assert (w, h) == (2, 4)
    assert px[:8] == bytes((10, 20, 30, 255, 11, 21, 31, 255))
    assert px[8:16] == bytes((11, 21, 31, 255, 13, 23, 33, 255))
    assert px[16:24] == bytes((7, 12, 17, 127, 14, 21, 29, 191))
    assert px[24:32] == bytes((8, 13, 18, 127, 15, 22, 30, 191))
    assert g.png(png_raw(1, 1, 2, [b"\0\x01\x02\x03"]))[2] == bytes((1, 2, 3, 255))
    assert g.png(png_raw(1, 1, 0, [b"\0\x09"]))[2] == bytes((9, 9, 9, 255))
    assert g.png(png_raw(1, 1, 4, [b"\0\x09\x80"]))[2] == bytes((9, 9, 9, 128))
    assert g.png(png_raw(2, 1, 3, [b"\0\x00\x01"], plte=b"\1\2\3\4\5\6", trns=b"\x10"))[2] \
        == bytes((1, 2, 3, 16, 4, 5, 6, 255))
    # What is not read
    assert g.png(png_raw(1, 1, 3, [b"\0\x02"], plte=b"\1\2\3")) is None    # no such colour
    assert g.png(png_raw(1, 1, 6, [b"\x05" + b"\0" * 4])) is None          # no such filter
    assert g.png(png_raw(1, 1, 6, [b"\0" * 9], depth=16)) is None
    assert g.png(png_raw(1, 1, 6, [b"\0" * 5], interlace=1)) is None
    assert g.png(png_raw(1, 1, 5, [b"\0" * 5])) is None
    assert g.png(png_raw(g.SIZE + 1, 1, 0, [b"\0" * 258])) is None
    assert g.png(png_raw(2, 1, 6, [b"\0" * 5])) is None                    # pixels missing
    assert g.png(b"\x89PNG\r\n\x1a\n") is None                             # no header
    assert g.png(png_raw(1, 1, 6, [b"\0" * 5])[:30]) is None               # chunk cut off


def test_gameicon_ico_takes_the_largest_picture_it_can_read(m):
    g = m.gameicon
    small = bmp_entry(1, 1, 24, [b"\x01\x02\x03"])
    big = g.encode(2, 2, bytes((9, 8, 7, 255)) * 4)
    assert g.ico(ico_file([(1, 1, 24, small), (2, 2, 32, big)]))[:2] == (2, 2)
    # A broken PNG and a bitmap that cannot be read: the small one; 0 is 256
    broken = big[:-20]
    assert g.ico(ico_file([(256, 256, 32, broken), (2, 2, 16, b"\0" * 8),
                           (1, 1, 24, small)])) == (1, 1, bytes((3, 2, 1, 255)))
    # An entry beyond the end, a directory cut off, not an icon
    data = ico_file([(1, 1, 24, small)])
    assert g.ico(data[:-1]) is None
    assert g.ico(data[:6 + 8]) is None
    assert g.ico(struct.pack("<HHH", 0, 2, 1) + data[6:]) is None
    assert g.ico(struct.pack("<HHH", 1, 1, 1) + data[6:]) is None
    assert g.ico(b"\0\0") is None


def test_gameicon_find_order_and_untrusted_files(m, tmp_path):
    g = m.gameicon
    folder = tmp_path / "Game"
    c = folder / "c"
    red = ico_file([(1, 1, 24, bmp_entry(1, 1, 24, [b"\0\0\xff"]))])
    blue = ico_file([(1, 1, 24, bmp_entry(1, 1, 24, [b"\xff\0\0"]))])
    green = ico_file([(1, 1, 24, bmp_entry(1, 1, 24, [b"\0\xff\0"]))])

    def colour(**kw):
        data = g.find(c, **kw)
        return data and decoded(data)[2](0, 0)
    assert colour() is None
    touch(c / "DATA/DOOM.WAD", wad([(b"PLAYPAL", palette()),
                                    (b"TITLEPIC", patch(1, 1, [[(0, [4])]]))]))
    touch(c / "OTHER/DOOM2.WAD", wad([(b"PLAYPAL", palette()),
                                      (b"TITLEPIC", patch(1, 1, [[(0, [5])]]))]))
    assert colour() == rgb(4)                       # DOOM.WAD before DOOM2.WAD
    assert colour(dos_dir="OTHER") == rgb(5)        # the start folder first
    touch(c / "OTHER/gfw_high.ico", green)
    assert colour() == (0, 255, 0, 255)             # GOG's icon before the WADs
    touch(c / "goggame-1207658930.ico", red)
    assert colour(dos_dir="OTHER") == (0, 255, 0, 255)
    assert colour() == (255, 0, 0, 255)             # goggame before gfw_high
    # Too deep, too large, a link, not a regular file: left out
    touch(c / "A/B/C/goggame-1.ico", blue)
    (c / "goggame-1207658930.ico").write_bytes(red + b"\0" * g.FILE_MAX)
    assert colour() == (0, 255, 0, 255)
    (c / "goggame-1207658930.ico").unlink()
    secret = touch(tmp_path / "secret.ico", blue)
    (c / "goggame-2.ico").symlink_to(secret)                    # out of the folder
    (c / "goggame-3.ico").symlink_to(c / "OTHER/gfw_high.ico")  # a link inside it
    os.mkfifo(c / "goggame-4.ico")
    assert colour() == (0, 255, 0, 255)
    (c / "DOOM1.WAD").symlink_to(secret)
    assert g.read_wad(str(c / "DOOM1.WAD"), str(c)) is None
    # A drive C: that leads out of the game's folder is not looked at
    (folder / "d").symlink_to(tmp_path / "w", target_is_directory=True)
    touch(tmp_path / "w/goggame-5.ico", blue)
    assert g.find(folder / "d", within=folder) is None
    assert g.find(c, within=folder) is not None


def huffman_identity():
    """A VGADICT whose codes are the bytes themselves (read from the lowest bit): packed data
    are the data as they are."""
    nodes = []

    def build(depth, prefix):
        if depth == 8:
            return prefix
        left, right = build(depth + 1, prefix), build(depth + 1, prefix | 1 << depth)
        nodes.append((left, right))
        return len(nodes) - 1 + 256
    assert build(0, 0) == 254 + 256
    return b"".join(struct.pack("<HH", *n) for n in nodes) + b"\0\0"


def vgagraph(sizes, pictures, start=3, fonts=(b"f1", b"f2")):
    """VGAHEAD and VGAGRAPH: chunk 0 the sizes, then the fonts, from start on the pictures."""
    table = b"".join(struct.pack("<hh", w, h) for w, h in sizes)
    chunks = [table, *fonts[:start - 1], *pictures]
    data, offsets = b"", []
    for c in chunks:
        offsets.append(len(data))
        data += struct.pack("<i", len(c)) + c
    offsets.append(len(data))
    return b"".join(o.to_bytes(3, "little") for o in offsets), data


def planar(width, height, rows):
    """Palette indices row by row -> the VGA's planes, as Wolfenstein stores a picture."""
    return bytes(rows[y][x] for p in range(4) for y in range(height)
                 for x in range(p, width, 4))


def wolf_palette():
    """The EGA colours, then index i at (i % 64, 63 - i % 64, 1) in 6 bits."""
    return m_ega() + b"".join(bytes((i % 64, 63 - i % 64, 1)) for i in range(16, 256))


def m_ega():
    return bytes((0, 0, 0, 0, 0, 42, 0, 42, 0, 0, 42, 42, 42, 0, 0, 42, 0, 42, 42, 21, 0, 42,
                  42, 42, 21, 21, 21, 21, 21, 63, 21, 63, 21, 21, 63, 63, 63, 21, 21, 63, 21,
                  63, 63, 63, 21, 63, 63, 63))


def wcolour(i):
    return (i % 64 * 255 // 63, (63 - i % 64) * 255 // 63, 255 // 63, 255)


def plain_exe(image):
    return b"MZ" + b"\0" * 6 + struct.pack("<H", 2) + b"\0" * 20 + image


class Lzexe:
    """Packs tokens as LZEXE 0.91 does: 16 bits at a time, each word in the stream where the
    unpacker reads it, the bytes of the tokens between."""

    def __init__(self):
        self.out, self.slot, self.word, self.count = bytearray(b"\0\0"), 0, 0, 0

    def bits(self, *bits):
        for b in bits:
            self.word |= b << self.count
            self.count += 1
            if self.count == 16:
                struct.pack_into("<H", self.out, self.slot, self.word)
                self.slot, self.word, self.count = len(self.out), 0, 0
                self.out += b"\0\0"

    def literal(self, data):
        for byte in data:
            self.bits(1)
            self.out.append(byte)

    def short(self, back, length):          # 2 to 5 bytes from up to 256 back
        self.bits(0, 0, (length - 2) >> 1, (length - 2) & 1)
        self.out.append(256 - back)

    def long(self, back, length, raw=None):  # up to 8 KiB back
        span = 0x10000 - back
        self.bits(0, 1)
        if raw is None and 3 <= length <= 9:
            self.out += bytes((span & 0xFF, (span >> 5) & 0xF8 | (length - 2)))
        else:
            self.out += bytes((span & 0xFF, (span >> 5) & 0xF8, length - 1 if raw is None else raw))

    def end(self):
        self.long(1, 0, raw=0)
        struct.pack_into("<H", self.out, self.slot, self.word)
        return bytes(self.out)


def lzexe_exe(packed, magic=b"LZ91"):
    """A program as LZEXE leaves it: header of 2 paragraphs, the packed data, then the
    unpacker's segment, whose header names the packed data's paragraphs."""
    paras = (len(packed) + 15) // 16
    header = bytearray(32)
    header[:2] = b"MZ"
    struct.pack_into("<H", header, 8, 2)
    struct.pack_into("<H", header, 0x16, paras)
    header[0x1C:0x20] = magic
    return bytes(header) + packed.ljust(paras * 16, b"\0") + struct.pack("<8H", 0, 0, 0, 0, paras,
                                                                         0, 0, 0)


def wolf_game(folder, sizes, pictures, exe=None, ext="WL6", start=3):
    head, graph = vgagraph(sizes, pictures, start=start)
    touch(folder / f"vgahead.{ext.lower()}", head)
    touch(folder / f"VGADICT.{ext}", huffman_identity())
    touch(folder / f"VGAGRAPH.{ext}", graph)
    program = "SPEAR.EXE" if ext in ("SOD", "SDM") else "WOLF3D.EXE"
    touch(folder / program, exe if exe is not None else plain_exe(b"code" + wolf_palette()))


def face_rows(base):
    return [[base + (x + y) % 3 for x in range(24)] for y in range(32)]


def test_gameicon_wolf3d_face(m, tmp_path):
    g = m.gameicon
    # A short row of faces (help screens) and the long one of the status bar
    sizes = [(8, 8), (24, 32), (16, 16), (24, 32), (24, 32), (24, 32), (320, 40)]
    rows = {i: face_rows(16 + 3 * i) for i in (1, 3, 4, 5)}
    pictures = [bytes(64), planar(24, 32, rows[1]), bytes(256), planar(24, 32, rows[3]),
                planar(24, 32, rows[4]), planar(24, 32, rows[5]), bytes(320 * 40)]
    packer = Lzexe()
    image = b"code " * 10 + wolf_palette()
    packer.literal(image[:300])
    packer.short(5, 5)              # "code code" repeats 5 back
    packer.long(300, 9)
    packer.long(300, 40)            # its length in a byte of its own
    packer.long(1, 1, raw=1)        # the next segment
    packer.literal(b"\0")
    exe = lzexe_exe(packer.end())
    unpacked = g.unlzexe(exe)
    assert unpacked[:300] == image[:300] and unpacked[300:305] == image[295:300]
    assert unpacked[305:314] == unpacked[5:14] and len(unpacked) == 300 + 5 + 9 + 40 + 1
    # The packed program has only part of the palette: an unpacked one beside it for the test
    wolf_game(tmp_path / "c/WOLF3D", sizes, pictures, exe=plain_exe(image))
    w, h, pixel = decoded(g.find(tmp_path / "c", "WOLF3D", within=tmp_path))
    assert (w, h) == (256, 256)     # 24 x 32 enlarged 8 times, in the middle
    assert pixel(0, 0)[3] == 0 and pixel(32, 0) == wcolour(25) and pixel(40, 0) == wcolour(26)
    assert pixel(32 + 23 * 8, 31 * 8) == wcolour(25 + (23 + 31) % 3)
    assert pixel(224, 0)[3] == 0
    # Spear of Destiny, an older LZEXE, a palette program packed as a whole
    packer = Lzexe()
    packer.literal(b"x" + wolf_palette())
    wolf_game(tmp_path / "sod", sizes, pictures, exe=lzexe_exe(packer.end(), b"LZ09"), ext="SOD")
    assert decoded(g.find(tmp_path / "sod"))[2](32, 0) == wcolour(25)


def test_gameicon_wolf3d_title_without_faces(m, tmp_path):
    g = m.gameicon
    rows = [[16 + (x >= 60) + (x >= 260) for x in range(320)] for _y in range(200)]
    # No fonts in front of the pictures: the start is found by the chunks' lengths
    wolf_game(tmp_path / "w", [(16, 4), (320, 200)], [bytes(64), planar(320, 200, rows)],
              ext="WL1", start=1)
    w, h, pixel = decoded(g.find(tmp_path / "w"))
    assert (w, h) == (200, 200) and pixel(0, 0) == pixel(199, 199) == wcolour(17)


def test_gameicon_wolf3d_broken(m, tmp_path, monkeypatch):
    g = m.gameicon
    sizes = [(24, 32)]
    good = [planar(24, 32, face_rows(16))]

    def icon(**kw):
        folder = tmp_path / f"w{len(list(tmp_path.iterdir()))}"
        wolf_game(folder, kw.pop("sizes", sizes), kw.pop("pictures", good), **kw)
        return folder
    assert g.find(icon()) is not None
    # A file missing, a dictionary cut off, a file too large
    for name in ("WOLF3D.EXE", "VGADICT.WL6"):
        folder = icon()
        (folder / name).unlink()
        assert g.find(folder) is None
    folder = icon()
    (folder / "VGADICT.WL6").write_bytes(huffman_identity()[:1019])
    assert g.find(folder) is None
    folder = icon(exe=b"MZ" + b"\0" * g.EXE_MAX)
    assert g.find(folder) is None
    # No palette, one with values beyond 6 bits
    assert g.find(icon(exe=plain_exe(b"nothing"))) is None
    assert g.find(icon(exe=plain_exe(m_ega() + b"\x40" * 720))) is None
    # Pictures that cannot be read: width not by 4, too large, wrong length, no start
    assert g.find(icon(sizes=[(22, 32)], pictures=[bytes(22 * 32)])) is None
    assert g.find(icon(sizes=[(2048, 1)], pictures=[bytes(2048)])) is None
    assert g.find(icon(pictures=[bytes(10)])) is None
    assert g.find(icon(sizes=[(24, 32), (8, 8)], pictures=[good[0], bytes(3)])) is None
    assert g.find(icon(sizes=[], pictures=[])) is None
    # The face broken (its chunk of the wrong length), the title fine
    rows = [[20] * 320 for _y in range(200)]
    folder = icon(sizes=[(8, 8), (24, 32), (320, 200)],
                  pictures=[bytes(64), bytes(10), planar(320, 200, rows)])
    assert decoded(g.find(folder))[2](0, 0) == wcolour(20)
    # A file beside VGAGRAPH that is a link, inside the folder or out of it
    folder = icon()
    (folder / "VGADICT.WL6").rename(tmp_path / "dict")
    (folder / "VGADICT.WL6").symlink_to(tmp_path / "dict")
    assert g.find(folder) is None
    (folder / "VGADICT.WL6").unlink()
    (tmp_path / "dict").rename(folder / "dict")
    (folder / "VGADICT.WL6").symlink_to(folder / "dict")
    assert g.find(folder) is None


def test_gameicon_vgagraph_chunks(m):
    g = m.gameicon
    head, graph = vgagraph([(8, 1)], [bytes(range(8))])
    pics = g.Vgagraph(head, huffman_identity(), graph)
    assert pics.start == 3 and pics.picture(0) == bytes((0, 2, 4, 6, 1, 3, 5, 7))
    assert pics.chunk(4) is None                         # beyond the last
    sparse = head[:3] + b"\xff\xff\xff" + head[6:]
    assert g.Vgagraph(sparse, huffman_identity(), graph).chunk(1) is None
    assert g.Vgagraph(head[:9] + b"\xff\xff\xff" * 3, huffman_identity(), graph).chunk(2) is None
    assert g.Vgagraph(head, huffman_identity(), graph[:-1]).chunk(3) is None   # end beyond
    broken = bytearray(graph)
    struct.pack_into("<i", broken, len(graph) - 12, 0)  # chunk 3 says 0 bytes
    assert g.Vgagraph(head, huffman_identity(), bytes(broken)).chunk(3) is None
    struct.pack_into("<i", broken, len(graph) - 12, 9)  # says more than it holds
    assert g.Vgagraph(head, huffman_identity(), bytes(broken)).chunk(3) is None
    # A node pointing beyond the dictionary
    bad = bytearray(huffman_identity())
    struct.pack_into("<H", bad, 4 * 254, 256 + 255)
    assert g.Vgagraph(head, bytes(bad), graph).chunk(3) is None
    assert g.Vgagraph(b"", huffman_identity(), b"").start is None


def test_gameicon_unlzexe_broken(m, monkeypatch):
    g = m.gameicon
    packer = Lzexe()
    packer.literal(b"ab")
    packer.short(3, 2)              # before the start
    with pytest.raises(ValueError):
        g.unlzexe(lzexe_exe(packer.end()))
    exe = bytearray(lzexe_exe(Lzexe().end()))
    struct.pack_into("<H", exe, len(exe) - 8, 40)       # more paragraphs than lie in front
    with pytest.raises(ValueError):
        g.unlzexe(bytes(exe))
    with pytest.raises((IndexError, ValueError)):
        g.unlzexe(lzexe_exe(b"\xff\xff"))               # no end mark
    packer = Lzexe()
    packer.literal(b"abcdef")
    packer.long(6, 9)
    monkeypatch.setattr(g, "EXE_MAX", 10)
    with pytest.raises(ValueError):
        g.unlzexe(lzexe_exe(packer.end()))
    packer = Lzexe()
    packer.literal(b"x" * 11)
    with pytest.raises(ValueError):
        g.unlzexe(lzexe_exe(packer.end()))


def test_write_launcher_with_the_games_own_icon(m, home, monkeypatch):
    dg = m.dosgames
    folder = home.games / "Doom"
    game = m.library.Game("Doom", "dosbox", folder, [], "DOOM", "DOOM.EXE")
    title = folder / "c/DOOM/DOOM.WAD"
    touch(title, wad([(b"PLAYPAL", palette()), (b"TITLEPIC", patch(1, 1, [[(0, [4])]]))]))
    legacy = touch(dg.ICONS / f"{dg._app_id(game)}.png")        # from 0.1-16
    path = dg.write_launcher(game)
    [icon] = dg.icon_files(game)
    assert not os.path.exists(legacy) and f"Icon={icon}\n" in path.read_text()
    assert decoded(icon.read_bytes())[2](0, 0) == rgb(4)
    # Written again only when it changed
    writes = []
    real_replace = os.replace
    monkeypatch.setattr(dg.os, "replace", lambda a, b: (writes.append(b), real_replace(a, b)))
    assert dg.write_launcher(game) == path and writes == []
    title.write_bytes(wad([(b"PLAYPAL", palette()), (b"TITLEPIC", patch(1, 1, [[(0, [6])]]))]))
    dg.write_launcher(game)
    [new] = dg.icon_files(game)
    assert new != icon and not icon.exists() and writes == [new, path]
    assert f"Icon={new}\n" in path.read_text()
    # An icons folder that cannot be listed: no icon files
    monkeypatch.setattr(dg, "ICONS", Path(touch(home.data / "not-a-folder")))
    assert dg.icon_files(game) == []


def test_update_icons(m, home):
    dg = m.dosgames
    doom = m.library.Game("Doom", "dosbox", home.games / "Doom", [], "", "DOOM.EXE")
    touch(doom.folder / "game/DOOM.WAD", wad([(b"PLAYPAL", palette()),
                                              (b"TITLEPIC", patch(1, 1, [[(0, [4])]]))]))
    keen = m.library.Game("Keen", "dosbox", home.games / "Keen", [], "", "KEEN.EXE")
    keen.folder.mkdir(parents=True)
    old = dg.APPS / f"{dg._app_id(doom)}.desktop"
    touch(old, b"[Desktop Entry]\nIcon=dosbox\n")
    touch(dg.APPS / f"{dg._app_id(keen)}.desktop", b"\xff\xfe")
    dg.write_launcher(keen)
    others = [m.library.Game("x", "scummvm", targets=["t"]), m.library.Game("y", "dosbox"),
              m.library.Game("z", "dosbox", home.games / "No launcher")]
    assert dg.update_icons([doom, keen, *others]) == 1
    assert f"{dg.ICON_KEY}={dg.ICON_VERSION}\n" in old.read_text() and dg.icon_files(doom)
    assert dg.update_icons([doom, keen, *others]) == 0
    assert not (dg.APPS / f"{dg._app_id(others[2])}.desktop").exists()


def test_play(m, home, monkeypatch):
    dg = m.dosgames
    folder = home.games / "Doom"
    (folder / "c").mkdir(parents=True)
    runs = []

    def run(cmd, env=None):
        runs.append((cmd, Path(cmd[-1]).read_text(), env))
        return types.SimpleNamespace(returncode=7)
    monkeypatch.setattr(dg.subprocess, "run", run)
    game = m.library.Game("Doom", "dosbox", folder, [], "ID\\DOOM", "DOOM.EXE", "cd/doom.cue",
                          {"cpu": {"cycles": "max"}, "sdl": {"output": "surface"}})
    assert dg.play(game) == 7
    cmd, conf, env = runs[0]
    assert cmd[:3] == ["dosbox", "-userconf", "-conf"] and env["SDL_APP_ID"] == "dosbox"
    assert "[cpu]\ncycles=max" in conf and "surface" not in conf
    assert autoexec(conf) == [f'mount c "{folder / "c"}"',
                              f'imgmount d "{folder / "cd/doom.cue"}" -t iso', "c:",
                              "cd \\ID\\DOOM", "DOOM.EXE", "exit"]
    # The configuration is gone afterwards
    assert not Path(cmd[-1]).exists()
    (home.games / "Keen").mkdir()
    game = m.library.Game("Keen", "dosbox", home.games / "Keen", [], "", "KEEN.EXE")
    dg.play(game)
    assert autoexec(runs[1][1]) == [f'mount c "{home.games / "Keen/game"}"', "c:", "KEEN.EXE",
                                    "exit"]
    assert "[cpu]" not in runs[1][1]


def test_play_in_the_sandbox(m, home, monkeypatch, sandboxes):
    dg = m.dosgames
    folder = home.games / "Doom"
    (folder / "c").mkdir(parents=True)
    seen = []
    monkeypatch.setattr(dg.subprocess, "run", lambda cmd, env=None: seen.append(
        (Path(cmd[-1]).exists(), Path(cmd[-1]).read_text())) or types.SimpleNamespace(returncode=0))
    game = m.library.Game("Doom", "dosbox", folder, [], "", "DOOM.EXE", mouse=[100, 50])
    assert dg.play(game) == 0
    s = sandboxes[-1]
    conf = s.argv[-1]
    assert s.argv[:3] == ["dosbox", "-userconf", "-conf"] and s.app_id == dg._app_id(game)
    # The game's folder writable; its record, the configuration, the mouse program and DOSBox's
    # own settings only readable
    assert s.rw == [(folder.resolve(), folder)]
    tools = s.ro[3]
    assert s.ro == [(folder.resolve() / "plinius-game.json", folder / "plinius-game.json"), conf,
                    Path(home.games.parent.parent / ".dosbox"), tools]
    tools = Path(tools)
    assert "mount y" in seen[0][1] and str(tools) in seen[0][1]
    assert not tools.exists() and not Path(conf).exists()


@pytest.mark.parametrize("where", ["outside", "hidden", "missing"])
def test_play_refuses_a_folder_the_sandbox_cannot_give(m, home, tmp_path, monkeypatch, sandboxes,
                                                       capsys, where):
    dg = m.dosgames
    folder = {"outside": Path("/etc"), "hidden": tmp_path / ".config/game",
              "missing": home.games / "Gone"}[where]
    if where == "hidden":
        folder.mkdir(parents=True)
    assert dg.play(m.library.Game("Keen", "dosbox", folder, [], "", "KEEN.EXE")) == 1
    assert sandboxes == []
    assert "must lie in the home folder or on a memory card" in capsys.readouterr().err


def test_play_without_a_sandbox_does_not_start(m, home, monkeypatch, capsys):
    dg = m.dosgames
    folder = home.games / "Keen"
    (folder / "game").mkdir(parents=True)

    def no_sandbox(*_a, **_kw):
        raise m.sandbox.SandboxError("the compositor has no security contexts for sandboxes")
    monkeypatch.setattr(m.sandbox, "run", no_sandbox)
    assert dg.play(m.library.Game("Keen", "dosbox", folder, [], "", "KEEN.EXE")) == 1
    assert "no sandbox for Keen: the compositor has no security contexts" in capsys.readouterr().err


class Controls:
    """subprocess.Popen for plinius-touch-controls: what it was started with, how it ended."""

    made = []

    def __init__(self, cmd, stubborn=False):
        self.cmd = cmd
        self.stubborn = stubborn
        self.events = []
        Controls.made.append(self)

    def terminate(self):
        self.events.append("terminate")

    def kill(self):
        self.events.append("kill")

    def wait(self, timeout=None):
        self.events.append(("wait", timeout))
        if self.stubborn and timeout is not None:
            raise subprocess.TimeoutExpired(self.cmd, timeout)
        return 0


def test_play_with_the_touch_controls(m, home, monkeypatch):
    dg = m.dosgames
    folder = home.games / "Duke"
    (folder / "c").mkdir(parents=True)
    order = []
    monkeypatch.setattr(dg.shutil, "which", lambda name: f"/usr/bin/{name}")
    Controls.made = []

    def popen(cmd):
        order.append("controls")
        return Controls(cmd)
    monkeypatch.setattr(dg.subprocess, "Popen", popen)

    def run(cmd, env=None):
        order.append("dosbox")
        # DOSBox runs while the controls are there
        assert Controls.made[-1].events == []
        return types.SimpleNamespace(returncode=0)
    monkeypatch.setattr(dg.subprocess, "run", run)
    game = m.library.Game("Duke", "dosbox", folder, [], "DUKE1", "DN1.EXE",
                          touch={"stick": "wasd", "buttons": ["ctrl", "alt"], "small": ["esc"]})
    assert dg.play(game) == 0
    assert order == ["controls", "dosbox"]
    c = Controls.made[-1]
    assert c.cmd == ["/usr/bin/plinius-touch-controls", "--app-id", "dosbox", "--stick", "wasd",
                     "--buttons", "ctrl,alt", "--small", "esc"]
    assert c.events == ["terminate", ("wait", 2)]
    # Without settings of its own the controls' defaults; one that does not end is killed
    monkeypatch.setattr(dg.subprocess, "Popen", lambda cmd: Controls(cmd, stubborn=True))
    dg.play(m.library.Game("Keen", "dosbox", folder, [], "", "KEEN.EXE"))
    c = Controls.made[-1]
    assert c.cmd == ["/usr/bin/plinius-touch-controls", "--app-id", "dosbox"]
    assert c.events == ["terminate", ("wait", 2), "kill", ("wait", None)]


def test_play_without_the_touch_controls(m, home, monkeypatch):
    dg = m.dosgames
    folder = home.games / "Keen"
    (folder / "game").mkdir(parents=True)
    monkeypatch.setattr(dg.subprocess, "run", lambda cmd, env=None: types.SimpleNamespace(
        returncode=0))
    started = []
    monkeypatch.setattr(dg.subprocess, "Popen", lambda cmd: started.append(cmd))
    # Not installed: DOSBox alone
    monkeypatch.setattr(dg.shutil, "which", lambda name: None)
    assert dg.play(m.library.Game("Keen", "dosbox", folder, [], "", "KEEN.EXE")) == 0
    assert started == []

    # Switched off for this game: DOSBox alone
    monkeypatch.setattr(dg.shutil, "which", lambda name: "/usr/bin/" + name)
    assert dg.play(m.library.Game("Keen", "dosbox", folder, [], "", "KEEN.EXE",
                                  controls=False)) == 0
    assert started == []

    # Installed but not startable: DOSBox alone too
    def broken(cmd):
        raise OSError("exec format error")
    monkeypatch.setattr(dg.shutil, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(dg.subprocess, "Popen", broken)
    assert dg.play(m.library.Game("Keen", "dosbox", folder, [], "", "KEEN.EXE")) == 0


def test_touch_settings_from_a_preset(m):
    p = m.presets
    assert p.touch_settings(None) == {} and p.touch_settings(["stick"]) == {}
    assert p.touch_settings({"stick": "joystick", "buttons": "ctrl", "small": None}) == {}
    assert p.touch_settings({"stick": "numpad", "buttons": ["Ctrl", "alt; rm", 7, "f10", "a",
                                                            "b", "c", "d"],
                             "small": ["esc", "keyboard", "x" * 11]}) == {
        "stick": "numpad", "buttons": ["ctrl", "f10", "a", "b", "c"],
        "small": ["esc", "keyboard"]}
    assert p.touch_args({"stick": "arrows", "buttons": [], "bad": 1}) == [
        "--stick", "arrows", "--buttons", ""]
    assert p.touch_args({}) == []


def test_games_get_their_controls_by_start_file(m, home, monkeypatch):
    p, dg = m.presets, m.dosgames
    weapons = ["1", "2", "3", "4", "5", "6", "7"]
    doom = {"buttons": ["ctrl", "space", "alt", "rshift"],
            "small": ["esc", "enter", "tab", "keyboard"], "keys": weapons + ["y"]}
    # By the start file, whatever case it is written in
    assert p.game_touch({}, "DOOM2.EXE") == doom
    assert p.game_touch({"stick": "wasd"}, "doom.exe") == {"stick": "wasd", **doom}
    assert p.touch_args({}, "DOOM.EXE") == [
        "--buttons", "ctrl,space,alt,rshift", "--small", "esc,enter,tab,keyboard",
        "--keys", "1,2,3,4,5,6,7,y"]
    # A game's own lists win one by one, also an empty one; other games get none
    assert p.game_touch({"keys": ["F1", "tab"]}, "DOOM2.EXE") == {**doom, "keys": ["f1", "tab"]}
    assert p.game_touch({"keys": [], "small": ["esc"]}, "DOOM2.EXE") == {
        "buttons": doom["buttons"], "small": ["esc"], "keys": []}
    assert p.game_touch({}, "KEEN1.EXE") == {} and p.game_touch({}, None) == {}
    # The table is not changed by what a game's settings do with its lists
    p.game_touch({}, "DOOM.EXE")["keys"].append("q")
    assert p.TOUCH_GAMES["DOOM.EXE"]["keys"] == weapons + ["y"]
    assert p.touch_settings({"keys": [str(n) for n in range(10)] + list("abcd")})["keys"] == [
        "0", "1", "2", "3", "4", "5", "6", "7", "8", "9", "a", "b"]
    # Played: the controls get them
    folder = home.games / "Doom II"
    (folder / "c").mkdir(parents=True)
    monkeypatch.setattr(dg.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(dg.subprocess, "run", lambda cmd, env=None: types.SimpleNamespace(
        returncode=0))
    Controls.made = []
    monkeypatch.setattr(dg.subprocess, "Popen", lambda cmd: Controls(cmd))
    assert dg.play(m.library.Game("Doom II", "dosbox", folder, [], "DOOM2", "DOOM2.EXE")) == 0
    assert Controls.made[-1].cmd == ["/usr/bin/plinius-touch-controls", "--app-id", "dosbox",
                                     *p.touch_args({}, "DOOM2.EXE")]


@pytest.mark.parametrize("program, big, small, keys", [
    ("HERETIC.EXE", ["ctrl", "space", "alt", "enter"], ["esc", "tab", "y", "keyboard"],
     ["1", "2", "3", "4", "5", "6", "7", "rshift", "lbracket", "rbracket"]),
    ("HEXEN.EXE", ["ctrl", "space", "alt", "slash"], ["esc", "enter", "tab", "keyboard"],
     ["1", "2", "3", "4", "lbracket", "rbracket", "rshift", "y"]),
    ("STRIFE1.EXE", ["ctrl", "space", "alt", "a"], ["esc", "enter", "tab", "keyboard"],
     ["1", "2", "3", "4", "5", "6", "7", "8", "lbracket", "rbracket", "rshift", "y"]),
    ("WOLF3D.EXE", ["ctrl", "space", "alt", "rshift"], ["esc", "enter", "y", "keyboard"],
     ["1", "2", "3", "4", "f8", "f9"]),
    ("SPEAR.EXE", ["ctrl", "space", "alt", "rshift"], ["esc", "enter", "y", "keyboard"],
     ["1", "2", "3", "4", "f8", "f9"]),
    ("MK.EXE", ["kp7", "kp5", "kp9", "kp1", "kp3"], ["esc", "enter", "f10", "keyboard"],
     ["f1", "f2"]),
    ("DN1.EXE", ["ctrl", "alt"], ["esc", "enter", "y", "keyboard"], None),
    ("DN3.EXE", ["ctrl", "alt"], ["esc", "enter", "y", "keyboard"], None),
])
def test_controls_of_the_known_games(m, program, big, small, keys):
    p = m.presets
    want = {"buttons": big, "small": small, **({"keys": keys} if keys else {})}
    assert p.game_touch({}, program) == want
    # Within what a preset may set, so that none of it is cut off
    assert p.touch_settings(want) == want


def test_after_install_takes_the_presets_touch_controls(m, tmp_path):
    p = m.presets
    root = tmp_path / "c"
    touch(root / "DUKE1/DN1.EXE")
    preset = {"id": "duke", "title": "Duke", "installed": ["DUKE1\\DN1.EXE"],
              "touch": {"stick": "arrows", "buttons": ["ctrl", "alt"], "small": ["esc", "f1"]}}
    result = p.after_install({"games": [preset]}, str(root))
    assert result.touch == {"stick": "arrows", "buttons": ["ctrl", "alt"], "small": ["esc", "f1"]}
    del preset["touch"]
    assert p.after_install({"games": [preset]}, str(root)).touch == {}
    assert p.after_install({"games": []}, str(root)).touch == {}


def test_save_and_load_the_touch_controls(m, home):
    lib = m.library
    folder = home.games / "Duke"
    folder.mkdir(parents=True)
    game = lib.Game("Duke", "dosbox", folder, [], "DUKE1", "DN1.EXE",
                    touch={"stick": "wasd", "buttons": ["space"]})
    lib.save(game)
    assert lib.load(folder).touch == {"stick": "wasd", "buttons": ["space"]}
    # On unless switched off; a record from before the switch has them on
    assert lib.load(folder).controls is True
    game.controls = False
    lib.save(game)
    assert lib.load(folder).controls is False
    record = folder / lib.RECORD
    data = json.loads(record.read_text())
    del data["controls"]
    record.write_text(json.dumps(data))
    assert lib.load(folder).controls is True


def test_mouse_speed_and_its_program(m):
    p = m.presets
    assert p.mouse_speed([100, 50]) == [100, 50] and p.mouse_speed((1, 100)) == [1, 100]
    for bad in (None, [], [50], [0, 50], [50, 101], [50, "50"], [True, 50], [50.0, 50],
                {"x": 50}, [50, 50, 50]):
        assert p.mouse_speed(bad) == []
    # The program tried on the phone in Doom: INT 33h function 1Ah, sideways 100, up/down 50
    assert p.mouse_program([100, 50]) == bytes.fromhex(
        "b81a00 bb6400 b93200 ba3200 cd33 c3")
    assert p.mouse_program(None) == bytes.fromhex("b81a00 bb3200 b93200 ba3200 cd33 c3")


def test_sensitivity_of_a_game(m):
    p = m.presets
    # DOSBox's own 100 when unset or not a number, within the range of the game's page
    for settings, percent in ((None, 100), ({}, 100), ({"sdl": {"sensitivity": "300"}}, 300),
                              ({"sdl": {"sensitivity": "five"}}, 100),
                              ({"sdl": {"sensitivity": "5"}}, 10),
                              ({"sdl": {"sensitivity": "4000"}}, 1000),
                              ({"cpu": {"cycles": "max"}}, 100)):
        assert p.sensitivity(settings) == percent
    # Set beside the other settings, which stay as they were; rounded and kept in the range
    before = {"cpu": {"cycles": "max"}, "sdl": {"sensitivity": "300"}}
    assert p.with_sensitivity(before, 450.4) == {"cpu": {"cycles": "max"},
                                                 "sdl": {"sensitivity": "450"}}
    assert before["sdl"] == {"sensitivity": "300"}
    assert p.with_sensitivity(None, 2) == {"sdl": {"sensitivity": "10"}}
    assert p.with_sensitivity({}, 9999) == {"sdl": {"sensitivity": "1000"}}
    # 100 is DOSBox's own: left out, an empty section with it
    assert p.with_sensitivity(before, 100) == {"cpu": {"cycles": "max"}}
    # What DOSBox gets
    assert p.dosbox_conf(p.with_sensitivity({}, 250)) == "[sdl]\nsensitivity=250\n"


def test_cpu_speed_sharp_pixels_and_stick_of_a_game(m):
    p = m.presets
    # A setting in or out, the others as they were; a section left empty goes with it
    before = {"cpu": {"cycles": "max"}, "dos": {"ems": "false"}}
    assert p.with_setting(before, "cpu", "cycles", None) == {"dos": {"ems": "false"}}
    assert p.with_setting(before, "sdl", "output", "openglnb") == {
        **before, "sdl": {"output": "openglnb"}}
    assert before == {"cpu": {"cycles": "max"}, "dos": {"ems": "false"}}
    assert p.with_setting(None, "cpu", "cycles", None) == {}
    # CPU speed: DOSBox's auto when unset, which leaves it out again
    assert p.cpu_speed(None) == "auto" and p.cpu_speed(before) == "max"
    assert p.with_cpu_speed({}, "8000") == {"cpu": {"cycles": "8000"}}
    assert p.with_cpu_speed(before, "auto") == {"dos": {"ems": "false"}}
    assert p.CPU_SPEEDS[0] == "auto" and p.CPU_SPEEDS[-1] == "max"
    # Sharp pixels: OpenGL without smoothing; no other output gets through
    assert p.sharp_pixels({"sdl": {"output": "openglnb"}}) is True
    assert p.sharp_pixels({"sdl": {"output": "opengl"}}) is False and p.sharp_pixels({}) is False
    assert p.with_sharp_pixels({}, True) == {"sdl": {"output": "openglnb"}}
    assert p.with_sharp_pixels({"sdl": {"output": "openglnb"}}, False) == {}
    assert p.dosbox_conf({"sdl": {"output": "openglnb"}}) == "[sdl]\noutput=openglnb\n"
    for other in ("surface", "overlay", "ddraw", "opengl nb"):
        assert p.dosbox_settings({"sdl": {"output": other}}) == {}
    # The stick: the arrow keys are the controls' own; unknown ones are not kept
    touch = {"buttons": ["space"], "stick": "wasd"}
    assert p.with_stick(touch, "numpad") == {"buttons": ["space"], "stick": "numpad"}
    assert p.with_stick(touch, "arrows") == {"buttons": ["space"]}
    assert p.with_stick(touch, "joystick") == {"buttons": ["space"]}
    assert p.with_stick(None, "wasd") == {"stick": "wasd"}


def test_setup_program_of_a_game(m, home):
    dg = m.dosgames
    lib = m.library
    folder = home.games / "Doom"
    game = lib.Game("Doom", "dosbox", folder, [], "DOOM", "DOOM.EXE")
    # None without a folder of its own or any setup
    assert dg.setup_program(lib.Game("Loom", "scummvm", None, ["loom"])) is None
    assert dg.setup_program(game) is None
    (folder / "c/doom").mkdir(parents=True)
    assert dg.setup_program(game) is None
    # In C:\ when the game's folder has none, whatever the case of the names
    (folder / "c/install.bat").write_bytes(b"")
    assert dg.setup_program(game) == ("", "INSTALL.BAT")
    (folder / "c/doom/Install.exe").write_bytes(b"")
    assert dg.setup_program(game) == ("DOOM", "INSTALL.EXE")
    # SETUP before the others, a folder named like it is no program
    (folder / "c/doom/setsound.com").write_bytes(b"")
    assert dg.setup_program(game) == ("DOOM", "SETSOUND.COM")
    (folder / "c/doom/SETUP.EXE").mkdir()
    assert dg.setup_program(game) == ("DOOM", "SETSOUND.COM")
    (folder / "c/doom/setup.exe").write_bytes(b"")
    assert dg.setup_program(game) == ("DOOM", "SETUP.EXE")
    # A game in C:\ itself looks there once
    keen = lib.Game("Keen", "dosbox", home.games / "Keen", [], "", "KEEN.EXE")
    (keen.folder / "game").mkdir(parents=True)
    (keen.folder / "game/SETUP.EXE").write_bytes(b"")
    assert dg.setup_program(keen) == ("", "SETUP.EXE")


def test_play_the_setup(m, home, monkeypatch):
    dg = m.dosgames
    folder = home.games / "Doom"
    (folder / "c/DOOM").mkdir(parents=True)
    monkeypatch.setattr(dg.shutil, "which", lambda name: None)
    seen = []
    monkeypatch.setattr(dg.subprocess, "run", lambda cmd, env=None: seen.append(
        autoexec(Path(cmd[-1]).read_text())) or types.SimpleNamespace(returncode=0))
    game = m.library.Game("Doom", "dosbox", folder, [], "DOOM", "DOOM.EXE")
    # Without a setup the game itself
    dg.play(game, setup=True)
    assert seen[-1][-3:] == ["cd \\DOOM", "DOOM.EXE", "exit"]
    (folder / "c/SETUP.EXE").write_bytes(b"")
    dg.play(game, setup=True)
    assert seen[-1] == [f'mount c "{folder / "c"}"', "c:", "SETUP.EXE", "exit"]
    dg.play(game)
    assert seen[-1][-3:] == ["cd \\DOOM", "DOOM.EXE", "exit"]


def test_play_sets_the_mouse_speed_first(m, home, monkeypatch):
    dg = m.dosgames
    folder = home.games / "Doom"
    (folder / "c").mkdir(parents=True)
    monkeypatch.setattr(dg.shutil, "which", lambda name: None)
    seen = []

    def run(cmd, env=None):
        conf = Path(cmd[-1]).read_text()
        tools = autoexec(conf)[1].split('"')[1]
        seen.append((autoexec(conf), tools, Path(tools, "MOUSE.COM").read_bytes()))
        return types.SimpleNamespace(returncode=0)
    monkeypatch.setattr(dg.subprocess, "run", run)
    game = m.library.Game("Doom", "dosbox", folder, [], "DOOM", "DOOM.EXE", mouse=[100, 50])
    dg.play(game)
    lines, tools, program = seen[0]
    # On a drive of its own before the game, which no longer sees it
    assert lines == [f'mount c "{folder / "c"}"', f'mount y "{tools}"', "y:\\mouse.com",
                     "mount -u y", "c:", "cd \\DOOM", "DOOM.EXE", "exit"]
    assert program == m.presets.mouse_program([100, 50])
    assert not Path(tools).exists()
    # Nothing of it without a speed, or with one that is not one
    monkeypatch.setattr(dg.subprocess, "run", lambda cmd, env=None: seen.append(
        autoexec(Path(cmd[-1]).read_text())) or types.SimpleNamespace(returncode=0))
    game.mouse = [500, 50]
    dg.play(game)
    assert not any("mouse.com" in line or line.startswith("mount y") for line in seen[-1])


def test_save_and_load_the_mouse_speed(m, home):
    lib = m.library
    folder = home.games / "Doom"
    folder.mkdir(parents=True)
    lib.save(lib.Game("Doom", "dosbox", folder, [], "DOOM", "DOOM.EXE", mouse=[100, 50]))
    assert lib.load(folder).mouse == [100, 50]
    record = folder / lib.RECORD
    record.write_text(record.read_text().replace("100", "1000"))
    assert lib.load(folder).mouse == []
    # Games installed before it was there
    lib.save(lib.Game("Doom", "dosbox", folder, [], "DOOM", "DOOM.EXE"))
    assert lib.load(folder).mouse == []


def test_after_install_takes_the_presets_mouse_speed(m, tmp_path):
    p = m.presets
    root = tmp_path / "c"
    touch(root / "DUKE1/DN1.EXE")
    preset = {"id": "duke", "title": "Duke", "installed": ["DUKE1\\DN1.EXE"], "mouse": [80, 30]}
    assert p.after_install({"games": [preset]}, str(root)).mouse == [80, 30]
    preset["mouse"] = [80, 300]
    assert p.after_install({"games": [preset]}, str(root)).mouse == []
    # A rule's speed stays when the preset has none of its own
    touch(root / "DOOM/DOOM.WAD")
    touch(root / "DOOM/DOOM.EXE")
    assert p.after_install({"games": [preset]}, str(root)).mouse == [100, 50]


# ----- install: the whole way -----

class Ui:
    """The installer's questions, answered from the test."""

    def __init__(self, go=True, program="first"):
        self.go = go
        self.program = program
        self.statuses, self.logs, self.asked, self.disks = [], [], [], []

    def status(self, text):
        self.statuses.append(text)

    def log(self, text):
        self.logs.append(text)

    def before_installer(self, program, floppies=False):
        self.asked.append(("installer", program, floppies))
        return self.go

    def floppies(self, disks):
        self.disks.append(disks)

    def choose_program(self, candidates, title):
        self.asked.append(("program", candidates, title))
        if self.program == "first":
            return (candidates[0], title + " Deluxe") if candidates else None
        return self.program


@pytest.fixture
def flow(m, home, monkeypatch):
    """ScummVM, DOSBox and the launcher writer as fakes for install.install."""
    state = types.SimpleNamespace(detect={}, finish=["target"], installs=[], drives=[],
                                  installs_files={"GAME/GAME.EXE": b"MZ"}, finished=[])
    monkeypatch.setattr(m.presets, "load", lambda log=print: {"schema": 1, "updated": 0,
                                                              "games": []})

    def detect(path):
        for marker, found in state.detect.items():
            if any(Path(path).rglob(marker)):
                return [m.scummvm.Detection(*f[:3], f"{path}/{f[3]}" if f[3] else path)
                        for f in found]
        return []

    def finish(root, log=print):
        state.finished.append(root)
        return state.finish

    def write_c(target):
        for name, data in state.installs_files.items():
            touch(Path(target) / name, data)

    def from_floppies(images, target, program, log=print, work=None, started=None, plan=None):
        state.installs.append((images, target, program, plan))
        started and started("disks")
        write_c(target)
        return 0, None

    def from_drive(target, program, cd=None, folder=None, log=print, plan=None):
        state.drives.append((target, program, cd, folder, plan))
        write_c(target)
        return 0

    monkeypatch.setattr(m.scummvm, "detect", detect)
    monkeypatch.setattr(m.install, "finish", finish)
    monkeypatch.setattr(m.dosbox, "install_from_floppies", from_floppies)
    monkeypatch.setattr(m.dosbox, "install_from_drive", from_drive)
    return state


def test_install_scummvm_game_from_a_zip(m, home, flow, tmp_path):
    src = make_zip(tmp_path / "dott.zip", {"DOTT/TENTACLE.000": b"0", "DOTT/MANIAC/MANIAC.EXE": b"m"})
    flow.detect = {"TENTACLE.000": [("scumm", "tentacle", "Day of the Tentacle (CD/DOS/English)", ""),
                                    ("scumm", "maniac", "Maniac Mansion (DOS)", "MANIAC")]}
    ui = Ui()
    game = m.install.install(m.sources.classify([src]), ui)
    folder = home.games / "Day of the Tentacle"
    assert game == m.library.Game("Day of the Tentacle", "scummvm", folder, ["target"])
    # The archive's one folder is the game
    assert (folder / "game/TENTACLE.000").read_bytes() == b"0"
    assert (folder / "game/MANIAC/MANIAC.EXE").exists()
    assert sorted(p.name for p in folder.iterdir()) == ["game", m.library.RECORD]
    assert flow.finished == [str(folder / "game")] and ui.asked == []
    assert m.library.load(folder) == game
    assert [p.name for p in home.games.iterdir()] == ["Day of the Tentacle"]


def test_install_dos_game_from_floppies(m, home, flow, tmp_path, monkeypatch):
    images = floppy_disks(tmp_path)
    ui = Ui()
    game = m.install.install(m.sources.classify([images[0]]), ui, title="My Game")
    assert flow.installs[0][0] == images and flow.installs[0][2] == "INSTALL.EXE"
    assert ui.asked[0] == ("installer", "INSTALL.EXE", True)
    assert ui.disks == ["disks", None]
    assert ui.asked[1] == ("program", [("GAME", "GAME.EXE")], "My Game")
    folder = home.games / "My Game Deluxe"
    assert game == m.library.Game("My Game Deluxe", "dosbox", folder, [], "GAME", "GAME.EXE")
    assert (folder / "c/GAME/GAME.EXE").exists() and not (folder / "tmp").exists()
    launcher = m.dosgames.APPS / f"{m.dosgames._app_id(game)}.desktop"
    assert "Name=My Game Deluxe\n" in launcher.read_text()
    assert "The installer is running" in ui.statuses


def test_install_cancelled_before_the_installer(m, home, flow, tmp_path):
    images = floppy_disks(tmp_path)
    with pytest.raises(m.install.Cancelled):
        m.install.install(m.sources.classify([images[0]]), Ui(go=False))
    assert list(home.games.iterdir()) == [] and flow.installs == []


def test_install_that_installed_nothing(m, home, flow, tmp_path):
    flow.installs_files = {}
    with pytest.raises(RuntimeError, match="did not install anything"):
        m.install.install(m.sources.classify([floppy_disks(tmp_path)[0]]), Ui())
    assert list(home.games.iterdir()) == []


@pytest.mark.parametrize("step", ["installer", "scummvm"])
def test_install_without_a_sandbox_installs_nothing(m, home, flow, tmp_path, monkeypatch, step):
    # Neither the installer nor ScummVM's look at the files runs outside a sandbox; the user
    # reads why, and nothing of the half-done installation stays
    def no_sandbox(*_a, **_kw):
        raise m.sandbox.SandboxError("the compositor has no security contexts for sandboxes")
    if step == "installer":
        monkeypatch.setattr(m.dosbox, "install_from_floppies", no_sandbox)
    else:
        monkeypatch.setattr(m.scummvm, "detect", no_sandbox)
    with pytest.raises(RuntimeError, match="^No sandbox for the installation: the compositor "
                                           "has no security contexts") as e:
        m.install.install(m.sources.classify([floppy_disks(tmp_path)[0]]), Ui())
    assert isinstance(e.value.__cause__, m.sandbox.SandboxError)
    assert list(home.games.iterdir()) == []


def test_install_scummvm_game_after_its_installer(m, home, flow, tmp_path):
    flow.installs_files = {"DOTT/TENTACLE.000": b"0"}
    flow.detect = {"TENTACLE.000": [("scumm", "tentacle", "Day of the Tentacle (Floppy/DOS)", "")]}
    game = m.install.install(m.sources.classify([floppy_disks(tmp_path)[0]]), Ui())
    folder = home.games / "Day of the Tentacle"
    assert game.kind == "scummvm" and game.folder == folder
    assert flow.finished == [str(folder / "c")]


def test_install_failing_after_the_move_leaves_nothing(m, home, flow, tmp_path):
    flow.installs_files = {"DOTT/TENTACLE.000": b"0"}
    flow.detect = {"TENTACLE.000": [("scumm", "tentacle", "Day of the Tentacle (Floppy/DOS)", "")]}
    flow.finish = []
    # A game that was there before stays as it was
    touch(home.games / "Other/plinius-game.json", b"{}")
    with pytest.raises(RuntimeError, match="ScummVM did not take the game"):
        m.install.install(m.sources.classify([floppy_disks(tmp_path)[0]]), Ui())
    assert [p.name for p in home.games.iterdir()] == ["Other"]
    assert (home.games / "Other/plinius-game.json").read_bytes() == b"{}"


def test_install_failing_while_copying_the_cd_leaves_nothing(m, home, flow, tmp_path,
                                                             monkeypatch):
    touch(tmp_path / "cd/game.bin", b"track")
    cue = tmp_path / "cd/game.cue"
    cue.write_text('FILE "game.bin" BINARY\n')

    def copy2(src, dest):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(m.install.shutil, "copy2", copy2)
    with pytest.raises(OSError, match="No space left"):
        m.install.install(m.sources.classify([str(cue)]), Ui())
    assert list(home.games.iterdir()) == []
    # No launcher for a game that is not there
    assert not (m.dosgames.APPS.exists() and any(m.dosgames.APPS.iterdir()))


def test_install_never_moves_onto_a_folder_that_is_there(m, home, tmp_path):
    staging = home.games / ".installing-1-1"
    touch(staging / "c/X")
    taken = home.games / "Taken"
    taken.mkdir(parents=True)
    moved = []
    with pytest.raises(FileExistsError):
        m.install._move(staging, taken, moved)
    # rename() would have put the staging folder in place of the empty one
    assert moved == [] and list(taken.iterdir()) == [] and (staging / "c/X").exists()
    assert m.install._move(staging, home.games / "Free", moved) == home.games / "Free"
    assert moved == [home.games / "Free"] and (home.games / "Free/c/X").exists()


def test_install_from_a_cue_cd(m, home, flow, tmp_path):
    touch(tmp_path / "cd/game.bin", b"track")
    cue = tmp_path / "cd/game.cue"
    cue.write_text('FILE "game.bin" BINARY\n')
    ui = Ui()
    game = m.install.install(m.sources.classify([str(cue)]), ui)
    # Without the files of a .cue only INSTALL can be guessed
    assert flow.drives[0][1:4] == ("INSTALL", str(cue), None)
    folder = home.games / "game Deluxe"
    assert game.cd == "cd/game.cue" and game.program == "GAME.EXE"
    assert (folder / "cd/game.cue").exists() and (folder / "cd/game.bin").read_bytes() == b"track"
    assert m.library.load(folder).cd == "cd/game.cue"


def test_install_from_an_iso(m, home, flow, tmp_path, monkeypatch):
    def unpack_cd(iso, work, log=print):
        touch(Path(work) / "SETUP.EXE")
        touch(Path(work) / "DATA/X")
        return work
    monkeypatch.setattr(m.sources, "unpack_cd", unpack_cd)
    iso = touch(tmp_path / "Game_CD.iso")
    game = m.install.install(m.sources.classify([iso]), Ui())
    assert flow.drives[0][1:4] == ("SETUP.EXE", iso, None)
    assert game.cd == "cd/Game_CD.iso" and game.title == "Game Deluxe"


def test_install_folder_without_an_installer(m, home, flow, tmp_path):
    src = tmp_path / "Keen"
    touch(src / "KEEN1.EXE", b"k")
    touch(src / "EDITOR.EXE", b"e")
    ui = Ui()
    game = m.install.install(m.sources.classify([str(src)]), ui)
    # Two programs, none an installer: a DOS game as it is
    assert flow.drives == [] and game.title == "Keen Deluxe" and game.program in ("KEEN1.EXE", "EDITOR.EXE")
    assert (home.games / "Keen Deluxe/game/KEEN1.EXE").read_bytes() == b"k"
    assert not (home.games / "Keen Deluxe/c").exists()
    with pytest.raises(m.install.Cancelled):
        m.install.install(m.sources.classify([str(src)]), Ui(program=None))
    assert [p.name for p in home.games.iterdir()] == ["Keen Deluxe"]


def test_install_folder_with_its_installer(m, home, flow, tmp_path):
    src = tmp_path / "Game"
    touch(src / "INSTALL.EXE")
    m.install.install(m.sources.classify([str(src)]), Ui())
    assert flow.drives[0][1:4] == ("INSTALL.EXE", None, str(src))


def test_install_automatic_plan(m, home, flow, tmp_path, monkeypatch):
    # Duke Nukem's disk: self-extracting archives, no installer, no questions
    img = fat_image(tmp_path / "duke.img", {"DUKEZIP1.EXE": sfx()})
    flow.installs_files = {"DUKE1/DN1.EXE": b"MZ"}
    monkeypatch.setattr(m.presets, "load", lambda log=print: {"schema": 1, "games": [
        {"id": "duke", "title": "Duke Nukem", "source": ["DUKEZIP1.EXE"], "program": "DUKE1\\DN1.EXE"}]})
    ui = Ui()
    game = m.install.install(m.sources.classify([img]), ui)
    plan = flow.installs[0][3]
    assert plan.automatic and plan.title == "Duke Nukem"
    assert ui.asked == [] and "Installing Duke Nukem" in ui.statuses
    assert game == m.library.Game("Duke Nukem", "dosbox", home.games / "Duke Nukem", [], "DUKE1",
                                  "DN1.EXE")


def test_install_errors_remove_the_staging_folder(m, home, flow, tmp_path, monkeypatch):
    src = make_zip(tmp_path / "evil.zip", {"../x": b"1"})
    with pytest.raises(m.sources.SourceError):
        m.install.install(m.sources.classify([src]))
    assert list(home.games.iterdir()) == []


def test_install_helpers(m, tmp_path, capsys):
    ins = m.install
    touch(tmp_path / "a/b/c/GAME.EXE")
    assert ins._unwrap(str(tmp_path / "a")) == str(tmp_path / "a/b/c")
    touch(tmp_path / "a/b/c/x/y/z/DEEP.DAT")
    touch(tmp_path / "a/b/c/x/Mid.dat", b"mid")
    files = ins._FolderFiles(str(tmp_path / "a/b/c"))
    assert sorted(files) == ["GAME.EXE", "X/MID.DAT"] and len(files) == 2
    assert files["X/MID.DAT"] == b"mid"
    (tmp_path / "a/b/c/SUB").mkdir()
    assert ins._listing(str(tmp_path / "a/b/c")) == {"GAME.EXE": 1}
    assert ins._short("Day of the Tentacle (CD/DOS/English)") == "Day of the Tentacle"
    assert ins._short("(DOS)") == "(DOS)"
    d = m.scummvm.Detection
    assert ins._main([d("e", "a", "A", "/g/x/y"), d("e", "b", "B", "/g/x")]).gameid == "b"
    ui = ins.Ui()
    assert ui.before_installer("INSTALL.EXE") is True and ui.floppies(None) is None
    assert ui.choose_program([("", "A.EXE")], "T") == (("", "A.EXE"), "T")
    assert ui.choose_program([], "T") is None
    ui.log("hello")
    assert capsys.readouterr().out.endswith(" hello\n")


# ----- the command line -----

def test_command_line(m, monkeypatch, capsys):
    main = m.main
    calls = []
    game = m.library.Game("Doom", "dosbox", Path("/g/Doom"), [])
    monkeypatch.setattr(main, "install", lambda source: calls.append(("install", source)) or game)
    monkeypatch.setattr(main, "classify", lambda paths: ("source", paths))
    codes = iter([0, 5])
    monkeypatch.setattr(main, "install_from_floppies",
                        lambda images, target, program, log: (calls.append(
                            ("floppies", images, target, program)) or next(codes), None))
    results = iter([["t"], ["t"], []])
    monkeypatch.setattr(main, "finish", lambda target, log: calls.append(("finish", target))
                        or next(results))
    for argv, code in ((["install", "a.img", "b.img"], 0),
                       (["floppies", "--target", "/t", "--program", "GO.BAT", "a.img"], 0),
                       (["floppies", "--target", "/t", "a.img"], 5),
                       (["finish", "--target", "/t"], 0), (["finish", "--target", "/t"], 1)):
        monkeypatch.setattr(sys, "argv", ["dosinstall", *argv])
        assert main.main() == code
    assert calls == [("install", ("source", ["a.img", "b.img"])),
                     ("floppies", ["a.img"], "/t", "GO.BAT"), ("finish", "/t"),
                     ("floppies", ["a.img"], "/t", None), ("finish", "/t"), ("finish", "/t")]
    assert "installed: Doom (dosbox) in /g/Doom, targets []" in capsys.readouterr().out
    monkeypatch.setattr(sys, "argv", ["dosinstall"])
    with pytest.raises(SystemExit):
        main.main()


def test_launcher_script_plays_a_game(m, home, monkeypatch):
    folder = home.games / "Doom"
    folder.mkdir(parents=True)
    game = m.library.Game("Doom", "dosbox", folder, [], "", "DOOM.EXE")
    m.library.save(game)
    played = []
    monkeypatch.setattr(m.dosgames, "play",
                        lambda g, setup=False: played.append((g, setup)) or 3)
    monkeypatch.setattr(sys, "path", list(sys.path))
    key = m.dosgames._app_id(game)[len(m.dosgames.PREFIX):]
    monkeypatch.setattr(sys, "argv", ["plinius-dos-installer", "--play", key])
    with pytest.raises(SystemExit) as e:
        load_script(DOS / "plinius-dos-installer", "plinius_dos_installer_play")
    assert e.value.code == 3 and played == [(game, False)]
    # The game's setup, from its page in the window
    monkeypatch.setattr(sys, "argv", ["plinius-dos-installer", "--setup", key])
    with pytest.raises(SystemExit) as e:
        load_script(DOS / "plinius-dos-installer", "plinius_dos_installer_play")
    assert played[-1] == (game, True)
    monkeypatch.setattr(sys, "argv", ["plinius-dos-installer", "--play", "nothing"])
    with pytest.raises(SystemExit) as e:
        load_script(DOS / "plinius-dos-installer", "plinius_dos_installer_play")
    assert e.value.code == "no such game: nothing"



def test_find_by_app_id_and_what_removal_deletes(m, home):
    dg = m.dosgames
    folder = home.games / "Doom"
    folder.mkdir(parents=True)
    doom = m.library.Game("Doom", "dosbox", folder)
    monkey = m.library.Game("Monkey Island", "scummvm", home.games / "Monkey", targets=["monkey", "monkey-cd"])
    other = m.library.Game("Sky", "scummvm", targets=["Sky"])
    games = [doom, monkey, other]
    app_id = dg._app_id(doom)
    assert dg.find_by_app_id(app_id, games) is doom
    assert dg.find_by_app_id(app_id + ".desktop", games) is doom
    # ScummVM's launchers by target, whatever case scummvm.ini gives it
    assert dg.find_by_app_id("org.plinius.ScummVM.monkey-cd.desktop", games) is monkey
    assert dg.find_by_app_id("org.plinius.ScummVM.sky", games) is other
    for none in ("org.plinius.ScummVM.", "org.plinius.ScummVM.nothing", "org.plinius.DOSGame.nothing",
                 "org.gnome.Maps.desktop", "org.plinius.DOSInstaller"):
        assert dg.find_by_app_id(none, games) is None
    assert [dg.removal(g) for g in games] == ["folder", "files", "list"]


def _cli(m, monkeypatch, *args):
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(sys, "argv", ["plinius-dos-installer", *args])
    with pytest.raises(SystemExit) as e:
        load_script(DOS / "plinius-dos-installer", "plinius_dos_installer_cli")
    return e.value.code


def test_launcher_script_tells_about_a_game_and_removes_it(m, home, monkeypatch, capsys, fake_bin):
    folder = home.games / "Doom"
    folder.mkdir(parents=True)
    game = m.library.Game("Doom “II”", "dosbox", folder, [], "", "DOOM.EXE")
    m.library.save(game)
    launcher = m.dosgames.write_launcher(game)
    app_id = launcher.name
    launchers = fake_bin.stub("plinius-scummvm-launchers")
    monkeypatch.setenv("PLINIUS_SCUMMVM_LAUNCHERS", str(launchers))
    assert _cli(m, monkeypatch, "--info", app_id) == 0
    assert json.loads(capsys.readouterr().out) == {"title": "Doom “II”", "removal": "folder"}
    assert _cli(m, monkeypatch, "--remove", app_id) == 0
    # Gone with its folder and launcher; ScummVM's launchers follow
    assert not folder.exists() and not launcher.exists()
    assert fake_bin.calls("plinius-scummvm-launchers") == [[]]
    assert _cli(m, monkeypatch, "--info", app_id) == f"no such game: {app_id}"
    assert _cli(m, monkeypatch, "--remove", "org.gnome.Maps.desktop") == "no such game: org.gnome.Maps.desktop"


def test_launcher_script_removal_errors(m, home, monkeypatch):
    folder = home.games / "Doom"
    folder.mkdir(parents=True)
    game = m.library.Game("Doom", "dosbox", folder)
    m.library.save(game)
    app_id = m.dosgames._app_id(game)

    def refuse(g, delete_files=True):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(m.library, "remove", refuse)
    assert _cli(m, monkeypatch, "--remove", app_id) == "could not remove Doom: Permission denied"
    assert folder.exists()


def test_launcher_script_without_the_launcher_updater(m, home, monkeypatch):
    (home.games / "Sky").mkdir(parents=True)
    m.library.save(m.library.Game("Sky", "scummvm", home.games / "Sky", targets=["sky"]))
    monkeypatch.setenv("PLINIUS_SCUMMVM_LAUNCHERS", "/nonexistent/plinius-scummvm-launchers")
    assert _cli(m, monkeypatch, "--remove", "org.plinius.ScummVM.sky.desktop") == 0
    assert not (home.games / "Sky").exists()


def test_scummvm_sandbox_finds_the_installed_games(m, home, tmp_path, monkeypatch, capsys):
    """The ScummVM sandbox finds the games by the records the installer writes, at the paths the
    installer gives ScummVM, and nothing more."""
    assert m.sandbox.RECORD == m.library.RECORD
    for var, d in (("XDG_CONFIG_HOME", home.config), ("XDG_DATA_HOME", home.data),
                   ("XDG_CACHE_HOME", home.cache)):
        monkeypatch.setenv(var, str(d))
    monkeypatch.delenv("PLINIUS_DOS_GAMES", raising=False)
    sky = m.library.new_folder("Beneath a Steel Sky")
    (sky / "game").mkdir(parents=True)
    m.library.save(m.library.Game("Beneath a Steel Sky", "scummvm", sky, targets=["sky"]))
    doom = m.library.new_folder("Doom")
    (doom / "game").mkdir(parents=True)
    m.library.save(m.library.Game("Doom", "dosbox", doom, program="DOOM.EXE"))
    m.scummvm.INI.parent.mkdir(parents=True)
    m.scummvm.INI.write_text(f"[sky]\ngameid=sky\npath={m.dosgames.drive(sky)}\n")
    rw, ro = m.sandbox.scummvm_paths("sky")
    assert ro == [(sky, sky)]
    assert [p for p, _ in rw] == [home.config / "scummvm", home.data / "scummvm",
                                  home.cache / "scummvm"]
    assert capsys.readouterr().err == ""


# ----- plinius-scummvm-launchers -----

@pytest.fixture
def launchers(tmp_path, monkeypatch):
    mod = load_script(DOS / "plinius-scummvm-launchers", "plinius_scummvm_launchers_under_test")
    data = tmp_path / "data"
    monkeypatch.setattr(mod, "INI", tmp_path / "config/scummvm/scummvm.ini")
    monkeypatch.setattr(mod, "SYSTEM_PACKS", tmp_path / "usr-share-scummvm")
    monkeypatch.setattr(mod, "APPS", data / "applications")
    monkeypatch.setattr(mod, "ICONS", data / "plinius-dos-installer/scummvm-icons")
    monkeypatch.setattr(mod, "FETCHED", data / "plinius-dos-installer/scummvm-icons-fetched")
    mod.INI.parent.mkdir(parents=True)
    return mod


def pack(path, members):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as z:
        for name, data in members.items():
            z.writestr(name, data)
    return path


def desktop(path):
    return dict(line.split("=", 1) for line in Path(path).read_text().splitlines()[1:])


def test_launchers_for_every_game(launchers, capsys):
    L = launchers
    L.INI.write_text(
        "[scummvm]\nversioninfo=2.8\n\n[tentacle]\ngameid=tentacle\nengineid=scumm\n"
        "description=Day of the Tentacle (CD/DOS/English)\n\n"
        "[monkey-de]\ngameid=monkey\nengineid=scumm\ndescription=Monkey Island (VGA/DOS/German)\n"
        "[monkey-en]\ngameid=monkey\nengineid=scumm\ndescription=Monkey Island (VGA/DOS/English)\n"
        "[bad name;rm]\ngameid=x\n[nogameid]\npath=/x\n[plain]\ngameid=plain\n")
    assert L.main() == 0
    apps = L.APPS
    assert sorted(p.name for p in apps.iterdir()) == [
        "org.plinius.ScummVM.monkey-de.desktop", "org.plinius.ScummVM.monkey-en.desktop",
        "org.plinius.ScummVM.plain.desktop", "org.plinius.ScummVM.tentacle.desktop"]
    t = desktop(apps / "org.plinius.ScummVM.tentacle.desktop")
    assert t["Name"] == "Day of the Tentacle"
    assert t["Exec"] == "plinius-game-sandbox scummvm tentacle"
    assert t["Icon"] == "org.scummvm.scummvm" and t[L.MARKER] == "tentacle"
    # The same game twice: the full descriptions tell them apart
    assert desktop(apps / "org.plinius.ScummVM.monkey-de.desktop")["Name"] == \
        "Monkey Island (VGA/DOS/German)"
    assert desktop(apps / "org.plinius.ScummVM.plain.desktop")["Name"] == "plain"
    out = capsys.readouterr()
    assert "skipping target with unusual name: 'bad name;rm'" in out.err
    assert out.out == "4 games, 4 files changed\n"
    # Nothing changed: nothing written
    mtime = (apps / "org.plinius.ScummVM.plain.desktop").stat().st_mtime_ns
    assert L.main() == 0 and capsys.readouterr().out == "4 games, 0 files changed\n"
    assert (apps / "org.plinius.ScummVM.plain.desktop").stat().st_mtime_ns == mtime
    # A game removed in ScummVM loses its launcher; launchers not written here stay
    (apps / "org.plinius.ScummVM.mine.desktop").write_text("[Desktop Entry]\nName=Mine\n")
    (apps / "org.plinius.ScummVM.tentacle.desktop").write_text("[Desktop Entry]\nName=Mine\n")
    (apps / "other.desktop").write_text("x")
    L.INI.write_text("[plain]\ngameid=plain\n[tentacle]\ngameid=tentacle\n")
    assert L.main() == 0
    assert sorted(p.name for p in apps.iterdir()) == [
        "org.plinius.ScummVM.mine.desktop", "org.plinius.ScummVM.plain.desktop",
        "org.plinius.ScummVM.tentacle.desktop", "other.desktop"]
    assert (apps / "org.plinius.ScummVM.tentacle.desktop").read_text() == \
        "[Desktop Entry]\nName=Mine\n"
    assert "leaving" in capsys.readouterr().err


def test_launchers_without_or_with_a_broken_ini(launchers, capsys):
    assert launchers.main() == 0 and not launchers.APPS.exists()
    launchers.INI.write_text("[tentacle\ngameid=x\n")
    assert launchers.main() == 1
    assert "cannot read" in capsys.readouterr().err


def test_launcher_icons(launchers, tmp_path, capsys):
    L = launchers
    pack(L.SYSTEM_PACKS / "gui-icons.dat", {"icons/scumm-tentacle.png": png(), "icons/scumm.png":
                                            png(2, 2), "icons/platforms/amiga.svg": b"<svg/>",
                                            "readme.txt": b"x"})
    pack(L.SYSTEM_PACKS / "gui-icons-more.dat", {"icons/big-big.png": png(512, 300)})
    (L.SYSTEM_PACKS / "gui-icons-broken.dat").write_bytes(b"no zip")
    L.INI.write_text("[scummvm]\niconspath=%s\n[tentacle]\ngameid=tentacle\nengineid=scumm\n"
                     "[maniac]\ngameid=maniac\nengineid=SCUMM\n"
                     "[agi]\ngameid=kq1\nengineid=agi\nplatform=Amiga\n"
                     "[big]\ngameid=big\nengineid=big\n" % (tmp_path / "icons-path"))
    # Packs where the sandboxed ScummVM may write (the icons path scummvm.ini names, ScummVM's
    # default one) are not opened here, outside the sandbox
    for d in (tmp_path / "icons-path", tmp_path / "cache/scummvm/icons"):
        pack(d / "gui-icons-full.dat", {"icons/scumm-tentacle.png": png(3, 3)})
        (d / "gui-icons-zz.dat").write_bytes(b"crafted")
    assert L.main() == 0
    err = capsys.readouterr().err
    assert "gui-icons-broken.dat" in err and "crafted" not in err and "gui-icons-zz" not in err

    def icon_of(target):
        return Path(desktop(L.APPS / f"org.plinius.ScummVM.{target}.desktop")["Icon"])
    # The game's icon, then the engine's icon; then the platform's
    assert icon_of("tentacle").read_bytes() == png()
    assert icon_of("maniac").read_bytes() == png(2, 2)
    assert icon_of("agi").read_bytes() == b"<svg/>" and icon_of("agi").suffix == ".svg"
    # A large icon is stored scaled down
    import gi
    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf
    pixbuf = GdkPixbuf.Pixbuf.new_from_file(str(icon_of("big")))
    assert (pixbuf.get_width(), pixbuf.get_height()) == (256, 150)
    # A fetched icon wins over the packs, and the old icon file goes
    old = icon_of("tentacle")
    L.FETCHED.mkdir(parents=True)
    (L.FETCHED / "scumm-tentacle.png").write_bytes(png(4, 4))
    (L.FETCHED / "notes.txt").write_text("x")
    assert L.main() == 0
    assert icon_of("tentacle").read_bytes() == png(4, 4) and not old.exists()
    assert icon_of("tentacle").name.startswith("org.plinius.ScummVM.tentacle-")


def test_launcher_helpers(launchers, capsys):
    L = launchers
    assert L.desktop_value("a\\b\nc\r\td") == "a\\\\b\\nc\\td"
    assert L.shrink_icon(b"<svg/>", ".svg") == b"<svg/>"
    assert L.shrink_icon(b"broken", ".png") == b"broken"
    assert "cannot scale an icon down" in capsys.readouterr().err
    small = png(10, 10)
    assert L.shrink_icon(small, ".png") == small
    assert L.icon_packs() == []
    assert L.short_name("t", {"description": "(DOS)"}) == "(DOS)"
    assert L.full_name("t", {}) == "t"
    assert L.is_ours(L.APPS / "missing.desktop") is False
    assert L.pick_icon({}, {"gameid": "x"}) == (None, None)


def test_launcher_icon_packs_folder_unreadable(launchers, monkeypatch):
    def broken(self, pattern):
        raise PermissionError("no access")
    monkeypatch.setattr(type(launchers.SYSTEM_PACKS), "glob", broken)
    assert launchers.icon_packs() == []


# ----- run as programs -----

def test_module_entry_points(m, home, monkeypatch, tmp_path, capsys):
    import runpy
    # python3 -m dosinstall finish: the exit status says whether ScummVM took anything
    monkeypatch.setattr(m.finish, "finish", lambda target, log: [])
    monkeypatch.setattr(sys, "argv", ["dosinstall", "finish", "--target", str(tmp_path)])
    # Run afresh as __main__, as python3 -m does (the imported modules stay as they are)
    monkeypatch.delitem(sys.modules, "dosinstall.__main__")
    monkeypatch.delitem(sys.modules, "dosinstall.presets")
    with pytest.raises(SystemExit) as e:
        runpy.run_module("dosinstall.__main__", run_name="__main__")
    assert e.value.code == 1
    # python3 -m dosinstall.presets --offline: which list would be used, without a network
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setattr(sys, "argv", ["presets", "--offline"])
    runpy.run_module("dosinstall.presets", run_name="__main__")
    out = capsys.readouterr().out.splitlines()
    assert json.loads(out[-1]) == {"updated": 1794996000, "games": ["duke-nukem-1"]}


def test_launchers_as_a_program_follow_xdg(tmp_path, monkeypatch, capsys):
    import runpy
    for var in ("XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME"):
        monkeypatch.setenv(var, str(tmp_path / var.lower()))
    ini = tmp_path / "xdg_config_home/scummvm/scummvm.ini"
    ini.parent.mkdir(parents=True)
    ini.write_text("[plinius-test]\ngameid=plinius-test\nengineid=plinius-test\n")
    with pytest.raises(SystemExit) as e:
        runpy.run_path(str(DOS / "plinius-scummvm-launchers"), run_name="__main__")
    assert e.value.code == 0
    launcher = tmp_path / "xdg_data_home/applications/org.plinius.ScummVM.plinius-test.desktop"
    assert "Exec=plinius-game-sandbox scummvm plinius-test\n" in launcher.read_text()

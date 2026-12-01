# waydroid-plinius-manage and waydroid-plinius-usage (waydroid-plinius): what Settings' Android
# page runs through pkexec. manage sets Android up (plinius-android-image install, waydroid init,
# the container service), resets the calling user's Android and removes Android from the phone;
# usage tells the sizes. Every program it runs is a stub (lxc-info answers from a state file that
# the gdbus stub's Stop sets to STOPPED), every path is in tmp, the user is PKEXEC_UID with a
# patched pwd.

import json
import os
import subprocess
import types
import xml.etree.ElementTree as ET

import pytest

from conftest import PKG, load_script

DIR = PKG / "waydroid-plinius"
MANAGE = DIR / "waydroid-plinius-manage"
USAGE = DIR / "waydroid-plinius-usage"
UID = 32011

LXC_INFO = r'''
[ -n "$FAKE_LXC_FAILS" ] && exit 1
cat "$FAKE_STATE_FILE" 2>/dev/null
'''
GDBUS = r'''
[ -z "$FAKE_STOP_STICKS" ] && echo STOPPED > "$FAKE_STATE_FILE"
exit 0
'''
WAYDROID = r'''
if [ "$1" = init ]; then
	[ -n "$FAKE_INIT_FAILS" ] && exit 1
	[ -z "$FAKE_INIT_WRITES_NOTHING" ] && { mkdir -p "$(dirname "$FAKE_CFG")"; printf '[waydroid]\n' > "$FAKE_CFG"; }
fi
exit 0
'''
SYSTEMCTL = r'''
[ "$1" = restart ] && [ -n "$FAKE_RESTART_FAILS" ] && exit 1
exit 0
'''
IMAGE = r'''
printf 'step download\nbytes 5 10\nbytes 10 10\nstep unpack\n'
exit "${FAKE_IMAGE_RC:-0}"
'''


class World:
    def __init__(self, tmp, fake_bin, monkeypatch):
        self.tmp, self.fake_bin, self.monkeypatch = tmp, fake_bin, monkeypatch
        self.mod = mod = load_script(MANAGE)
        self.work = tmp / "var" / "lib" / "waydroid"
        self.cfg = self.work / "waydroid.cfg"
        self.preinstalled = tmp / "etc" / "waydroid-extra" / "images"
        self.cache = tmp / "var" / "cache" / "plinius-android"
        self.mountinfo = tmp / "mountinfo"
        self.mountinfo.write_text("22 1 0:21 / / rw - ext4 /dev/root rw\n")
        self.state = tmp / "lxc-state"
        self.home = tmp / "home" / "plinius"
        self.home.mkdir(parents=True)
        for name, value in (("WAYDROID_CFG", self.cfg), ("WORK", self.work), ("PREINSTALLED", self.preinstalled),
                            ("IMAGE_CACHE", self.cache), ("MOUNTINFO", self.mountinfo)):
            monkeypatch.setattr(mod, name, str(value))
        fake_bin.stub("lxc-info", LXC_INFO)
        fake_bin.stub("gdbus", GDBUS)
        fake_bin.stub("waydroid", WAYDROID)
        fake_bin.stub("systemctl", SYSTEMCTL)
        monkeypatch.setattr(mod, "ANDROID_IMAGE", str(fake_bin.stub("plinius-android-image", IMAGE)))
        monkeypatch.setenv("PATH", fake_bin.env(isolated=True)["PATH"])
        monkeypatch.setenv("FAKE_STATE_FILE", str(self.state))
        monkeypatch.setenv("FAKE_CFG", str(self.cfg))
        monkeypatch.setenv("PKEXEC_UID", str(UID))
        homes = {UID: str(self.home)}

        def getpwuid(uid):
            if uid not in homes:
                raise KeyError(uid)
            return types.SimpleNamespace(pw_dir=homes[uid])
        monkeypatch.setattr(mod.pwd, "getpwuid", getpwuid)
        self.homes = homes

    def running(self, state="RUNNING"):
        self.state.write_text(state + "\n")

    def calls(self, name):
        return self.fake_bin.calls(name)

    def set_up(self, images_path=None):
        """An Android as Waydroid's init and a session leave it."""
        images = images_path or self.preinstalled
        images.mkdir(parents=True, exist_ok=True)
        (images / "system.img").write_bytes(b"system")
        (images / "vendor.img").write_bytes(b"vendor")
        self.work.mkdir(parents=True, exist_ok=True)
        self.cfg.write_text(f"[waydroid]\nimages_path = {images}\n")
        for d in ("overlay/vendor", "overlay_rw/system", "lxc/waydroid", "rootfs"):
            (self.work / d).mkdir(parents=True)
        (self.work / "waydroid.prop").write_text("x=1\n")
        self.cache.mkdir(parents=True)
        (self.cache / "android.json").write_text("{}")

    def user_android(self):
        """The user's Android: data, metadata, app entries, ~/Android."""
        share = self.home / ".local" / "share"
        (share / "waydroid" / "data" / "app" / "com.example").mkdir(parents=True)
        (share / "waydroid" / "data" / "app" / "com.example" / "base.apk").write_bytes(b"apk")
        (share / "waydroid" / "metadata").mkdir()
        apps = share / "applications"
        apps.mkdir()
        for name in ("waydroid.com.example.desktop", "waydroid.org.lineageos.jelly.desktop", "Waydroid.desktop",
                     "org.gnome.Maps.desktop", "waydroid.bad name.desktop"):
            (apps / name).write_text("[Desktop Entry]\n")
        (self.home / "Android" / "DCIM").mkdir(parents=True)
        (self.home / "Android" / "DCIM" / "photo.jpg").write_bytes(b"jpg")
        return share

    def run(self, *args):
        return self.mod.main(["waydroid-plinius-manage", *args])


@pytest.fixture
def world(tmp_path, fake_bin, monkeypatch):
    return World(tmp_path, fake_bin, monkeypatch)


def steps(out):
    return [line for line in out.splitlines() if line.startswith("step ")]


# --- setup -----------------------------------------------------------------------------------------

def test_setup_fetches_the_image_initialises_and_starts(world, capfd):
    assert world.run("setup") == 0
    out = capfd.readouterr().out
    # The image's own progress comes through, then the set-up's steps
    assert out.splitlines() == ["step download", "bytes 5 10", "bytes 10 10", "step unpack", "step setup", "step start"]
    assert world.calls("plinius-android-image") == [["install", "--progress"]]
    assert world.calls("waydroid") == [["init"]]
    assert world.calls("systemctl") == [["enable", "waydroid-container.service"],
                                        ["restart", "waydroid-container.service"]]


def test_setup_only_once(world, capfd):
    world.set_up()
    assert world.run("setup") == 6
    assert "set up already" in capfd.readouterr().err
    assert world.calls("plinius-android-image") == [] and world.calls("waydroid") == []


@pytest.mark.parametrize("image_rc, code", [(6, 6), (4, 4), (1, 1), (3, 1)])
def test_setup_stops_when_the_image_does_not_come(world, monkeypatch, image_rc, code):
    monkeypatch.setenv("FAKE_IMAGE_RC", str(image_rc))
    assert world.run("setup") == code
    assert world.calls("waydroid") == [] and world.calls("systemctl") == []


@pytest.mark.parametrize("fake", ["FAKE_INIT_FAILS", "FAKE_INIT_WRITES_NOTHING"])
def test_setup_fails_with_waydroid_init(world, monkeypatch, capfd, fake):
    monkeypatch.setenv(fake, "1")
    assert world.run("setup") == 1
    assert "waydroid init failed" in capfd.readouterr().err
    assert world.calls("systemctl") == []


def test_setup_fails_when_the_service_does_not_start(world, monkeypatch, capfd):
    monkeypatch.setenv("FAKE_RESTART_FAILS", "1")
    assert world.run("setup") == 1
    assert "did not start" in capfd.readouterr().err


# --- reset -----------------------------------------------------------------------------------------

def test_reset_stops_android_and_deletes_the_users_android(world, capfd):
    world.set_up()
    share = world.user_android()
    world.running()
    assert world.run("reset") == 0
    assert steps(capfd.readouterr().out) == ["step stop", "step delete"]
    assert world.calls("gdbus") == [["call", "--system", "--dest", "id.waydro.Container", "--object-path",
                                     "/ContainerManager", "--method", "id.waydro.ContainerManager.Stop", "true"]]
    assert not (share / "waydroid").exists()
    # Only the entries Waydroid writes for Android's apps go
    assert sorted(os.listdir(share / "applications")) == ["Waydroid.desktop", "org.gnome.Maps.desktop",
                                                          "waydroid.bad name.desktop"]
    # ~/Android stays without --files, and the phone's Android stays set up
    assert (world.home / "Android" / "DCIM" / "photo.jpg").exists()
    assert world.cfg.exists() and (world.preinstalled / "system.img").exists()
    assert ["stop", "waydroid-container.service"] not in world.calls("systemctl")


def test_reset_with_files_deletes_android_s_storage_too(world):
    world.user_android()
    world.running("FROZEN")
    assert world.run("reset", "--files") == 0
    assert not (world.home / "Android").exists()
    assert world.calls("gdbus") != []


def test_reset_of_a_stopped_android_does_not_call_waydroid(world):
    world.user_android()
    world.running("STOPPED")
    assert world.run("reset") == 0
    assert world.calls("gdbus") == []
    assert not (world.home / ".local" / "share" / "waydroid").exists()


def test_nothing_is_deleted_while_android_still_runs(world, monkeypatch, capfd):
    share = world.user_android()
    world.running()
    monkeypatch.setenv("FAKE_STOP_STICKS", "1")
    assert world.run("reset", "--files") == 1
    assert "does not stop" in capfd.readouterr().err
    assert (share / "waydroid" / "data").exists() and (world.home / "Android").exists()


def test_reset_without_any_android_of_the_user(world):
    assert world.run("reset", "--files") == 0


def test_links_in_the_home_lead_the_deletion_nowhere(world, tmp_path):
    """A home's .local, applications or Android that is a symbolic link: the deletion does not go
    through it (the link itself may go, never what it points at)."""
    outside = tmp_path / "outside"
    (outside / "share" / "waydroid" / "data").mkdir(parents=True)
    (outside / "share" / "applications").mkdir()
    (outside / "share" / "applications" / "waydroid.com.example.desktop").write_text("x")
    (outside / "Android").mkdir()
    (outside / "Android" / "keep").write_text("x")
    (world.home / ".local").symlink_to(outside)
    (world.home / "Android").symlink_to(outside / "Android")
    assert world.run("reset", "--files") == 0
    assert (outside / "share" / "waydroid" / "data").is_dir()
    assert (outside / "share" / "applications" / "waydroid.com.example.desktop").exists()
    assert (outside / "Android" / "keep").exists()
    assert not os.path.lexists(world.home / "Android")
    # A link as the applications directory or as the data directory: same
    os.unlink(world.home / ".local")
    (world.home / ".local" / "share").mkdir(parents=True)
    (world.home / ".local" / "share" / "applications").symlink_to(outside / "share" / "applications")
    (world.home / ".local" / "share" / "waydroid").symlink_to(outside / "share" / "waydroid")
    assert world.run("reset") == 0
    assert (outside / "share" / "applications" / "waydroid.com.example.desktop").exists()
    assert (outside / "share" / "waydroid" / "data").is_dir()
    assert not os.path.lexists(world.home / ".local" / "share" / "waydroid")


def test_a_file_where_a_directory_belongs(world):
    (world.home / ".local").write_text("not a directory")
    assert world.run("reset") == 0
    assert (world.home / ".local").read_text() == "not a directory"


def test_open_dir_passes_other_errors_on(world, tmp_path):
    locked = tmp_path / "locked"
    (locked / "inner").mkdir(parents=True)
    locked.chmod(0)
    try:
        if os.access(locked, os.X_OK):
            pytest.skip("running as root")
        with pytest.raises(PermissionError):
            world.mod.open_dir(None, str(locked / "inner"))
    finally:
        locked.chmod(0o755)


@pytest.mark.parametrize("uid, home", [(None, None), ("", None), ("0", None), ("x1", None), ("4242", None),
                                       (str(UID), "relative/home"), (str(UID), "missing"), (str(UID), "link")])
def test_only_for_the_user_who_called_pkexec(world, monkeypatch, capfd, tmp_path, uid, home):
    if uid is None:
        monkeypatch.delenv("PKEXEC_UID")
    else:
        monkeypatch.setenv("PKEXEC_UID", uid)
    if home == "missing":
        world.homes[UID] = str(tmp_path / "nohome")
    elif home == "link":
        (tmp_path / "linkhome").symlink_to(world.home)
        world.homes[UID] = str(tmp_path / "linkhome")
    elif home:
        world.homes[UID] = home
    share = world.user_android()
    assert world.run("reset", "--files") == 1
    assert "waydroid-plinius-manage:" in capfd.readouterr().err
    assert (share / "waydroid").exists() and world.calls("lxc-info") == []


# --- remove ----------------------------------------------------------------------------------------

def test_remove_takes_android_off_the_phone(world, capfd):
    world.set_up()
    share = world.user_android()
    world.running()
    assert world.run("remove") == 0
    assert steps(capfd.readouterr().out) == ["step stop", "step delete"]
    assert ["stop", "waydroid-container.service"] in world.calls("systemctl")
    # Waydroid's set-up is gone, its directory stays (the package's)
    assert world.work.is_dir() and os.listdir(world.work) == []
    assert os.listdir(world.preinstalled) == []
    assert not world.cache.exists()
    assert not (share / "waydroid").exists()
    assert (world.home / "Android" / "DCIM" / "photo.jpg").exists()


def test_remove_with_files(world):
    world.set_up()
    world.user_android()
    assert world.run("remove", "--files") == 0
    assert not (world.home / "Android").exists()


def test_remove_keeps_images_it_did_not_put_there(world, tmp_path):
    package_images = tmp_path / "usr" / "share" / "waydroid-extra" / "images"
    world.set_up(images_path=package_images)
    assert world.run("remove") == 0
    assert sorted(os.listdir(package_images)) == ["system.img", "vendor.img"]
    assert os.listdir(world.work) == []


def test_remove_with_only_part_of_it_there(world):
    world.work.mkdir(parents=True)
    world.cfg.write_text(f"[waydroid]\nimages_path = {world.preinstalled}\n")
    assert world.run("remove") == 0
    # Without a working directory at all
    os.rmdir(world.work)
    assert world.run("remove") == 0


def test_remove_stops_while_something_is_mounted_below_waydroid(world, capfd):
    world.set_up()
    world.user_android()
    rootfs = str(world.work / "rootfs").replace(" ", "\\040")
    world.mountinfo.write_text(f"22 1 0:21 / / rw - ext4 /dev/root rw\n90 22 7:0 / {rootfs} ro - erofs /dev/loop0 ro\n")
    assert world.run("remove") == 1
    assert "still mounted" in capfd.readouterr().err
    assert world.cfg.exists() and (world.preinstalled / "system.img").exists()
    assert (world.home / ".local" / "share" / "waydroid").exists()


def test_mounts_are_read_with_escaped_spaces(world, tmp_path):
    spaced = tmp_path / "with space"
    world.mountinfo.write_text(f"1 0 0:1 / {str(spaced).replace(' ', '\\040')}/x rw - tmpfs t rw\nshort line\n")
    assert world.mod.mounted_below(str(spaced)) == [f"{spaced}/x"]
    assert world.mod.mounted_below(str(tmp_path / "with")) == []
    world.mountinfo.unlink()
    assert world.mod.mounted_below(str(spaced)) == []


def test_remove_while_android_still_runs(world, monkeypatch):
    world.set_up()
    world.running()
    monkeypatch.setenv("FAKE_STOP_STICKS", "1")
    assert world.run("remove") == 1
    assert world.cfg.exists()
    assert ["stop", "waydroid-container.service"] not in world.calls("systemctl")


def test_without_a_readable_configuration_no_image_is_deleted(world):
    world.set_up()
    world.cfg.write_text("not ini at all")
    assert world.run("remove") == 0
    assert sorted(os.listdir(world.preinstalled)) == ["system.img", "vendor.img"]


# --- the rest --------------------------------------------------------------------------------------

def test_container_state_and_run_when_programs_fail(world, monkeypatch):
    monkeypatch.setenv("FAKE_LXC_FAILS", "1")
    assert world.mod.container_state() == ""
    monkeypatch.setenv("PATH", "/nonexistent")
    assert world.mod.container_state() == ""
    assert world.mod.run(["gdbus"]) == 127
    world.fake_bin.stub("slow", "exec sleep 5")
    monkeypatch.setenv("PATH", world.fake_bin.env(isolated=True)["PATH"])
    assert world.mod.run(["slow"], timeout=0.2) == 124


@pytest.mark.parametrize("argv", [[], ["setup", "--files"], ["reset", "--all"], ["remove", "--files", "x"], ["purge"]])
def test_usage(world, argv, capfd):
    assert world.run(*argv) == 2
    assert "usage: waydroid-plinius-manage" in capfd.readouterr().err


def test_runs_as_a_program(fake_bin):
    env = fake_bin.env(isolated=True)
    r = subprocess.run([str(MANAGE), "purge"], env=env, capture_output=True, text=True)
    assert r.returncode == 2
    r = subprocess.run([str(USAGE), "x"], env=env, capture_output=True, text=True)
    assert r.returncode == 1


def test_policy_and_package():
    actions = {a.get("id"): a for a in ET.parse(DIR / "org.plinius.waydroid.policy").getroot().findall("action")}
    assert set(actions) == {"org.plinius.waydroid.stop-app", "org.plinius.waydroid.manage", "org.plinius.waydroid.usage",
                            "org.plinius.waydroid.google", "org.plinius.waydroid.app"}

    def rule(action):
        d = actions[action].find("defaults")
        path = actions[action].find("annotate[@key='org.freedesktop.policykit.exec.path']").text
        return d.findtext("allow_any"), d.findtext("allow_inactive"), d.findtext("allow_active"), path
    # Setting up, resetting and removing: an administrator's PIN; the sizes: none
    assert rule("org.plinius.waydroid.manage") == ("no", "no", "auth_admin_keep",
                                                   "/usr/lib/waydroid-plinius/waydroid-plinius-manage")
    assert rule("org.plinius.waydroid.usage") == ("no", "no", "yes", "/usr/lib/waydroid-plinius/waydroid-plinius-usage")
    # An Android app's permissions and its removal in the caller's own Android: no PIN, as in Android
    assert rule("org.plinius.waydroid.app") == ("no", "no", "yes", "/usr/lib/waydroid-plinius/waydroid-plinius-app")
    # Google's services change Android's system for everybody: an administrator's PIN
    assert rule("org.plinius.waydroid.google") == ("no", "no", "auth_admin_keep",
                                                   "/usr/lib/waydroid-plinius/waydroid-plinius-google")
    pkgbuild = (DIR / "PKGBUILD").read_text()
    assert "\twaydroid-plinius-manage\n\twaydroid-plinius-usage\n" in pkgbuild
    # The panel and the helpers name the same paths
    panel = (PKG / "gnome-control-center-plinius" / "cc-android-panel.c").read_text()
    for path in ("/usr/lib/waydroid-plinius/waydroid-plinius-manage", "/usr/lib/waydroid-plinius/waydroid-plinius-usage",
                 "/usr/lib/waydroid-plinius/plinius-android-image", "/usr/share/polkit-1/actions/org.plinius.waydroid.policy"):
        assert f'"{path}"' in panel


# --- usage -----------------------------------------------------------------------------------------

@pytest.fixture
def usage(tmp_path, monkeypatch):
    mod = load_script(USAGE)
    work = tmp_path / "var" / "lib" / "waydroid"
    work.mkdir(parents=True)
    monkeypatch.setattr(mod, "WORK", str(work))
    monkeypatch.setattr(mod, "WAYDROID_CFG", str(work / "waydroid.cfg"))
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(mod.pwd, "getpwuid",
                        lambda uid: types.SimpleNamespace(pw_dir=str(home)) if uid == UID else (_ for _ in ()).throw(KeyError(uid)))
    monkeypatch.setenv("PKEXEC_UID", str(UID))
    mod.work, mod.home = work, home
    return mod


def blocks(path):
    return os.lstat(path).st_blocks * 512


def test_tree_size_counts_every_file_once_and_follows_no_link(usage, tmp_path):
    top = tmp_path / "tree"
    (top / "a" / "b").mkdir(parents=True)
    (top / "a" / "b" / "f").write_bytes(b"x" * 100000)
    os.link(top / "a" / "b" / "f", top / "a" / "hard")
    big = tmp_path / "big"
    big.mkdir()
    (big / "g").write_bytes(b"y" * 500000)
    (top / "link").symlink_to(big)
    expected = sum(blocks(p) for p in (top, top / "a", top / "a" / "b", top / "a" / "b" / "f", top / "link"))
    assert usage.tree_size(str(top)) == expected
    assert usage.tree_size(str(top / "link")) == 0
    assert usage.tree_size(str(top / "a" / "b" / "f")) == 0
    assert usage.tree_size(str(tmp_path / "missing")) == 0


def test_tree_size_skips_what_it_cannot_read(usage, tmp_path):
    top = tmp_path / "tree"
    (top / "closed").mkdir(parents=True)
    (top / "closed" / "f").write_bytes(b"x" * 100000)
    (top / "closed").chmod(0)
    try:
        if os.access(top / "closed", os.R_OK):
            pytest.skip("running as root")
        assert usage.tree_size(str(top)) == blocks(top) + blocks(top / "closed")
    finally:
        (top / "closed").chmod(0o755)


def test_tree_size_of_an_entry_that_goes_away(usage, tmp_path, monkeypatch):
    top = tmp_path / "tree"
    top.mkdir()
    (top / "gone").write_text("x")

    class Gone:
        path = str(top / "gone")

        def stat(self, follow_symlinks=True):
            raise FileNotFoundError(self.path)
    monkeypatch.setattr(usage.os, "scandir", lambda path: [Gone()])
    assert usage.tree_size(str(top)) == blocks(top)


def test_tree_size_stays_on_its_file_system(usage, tmp_path, monkeypatch):
    top = tmp_path / "tree"
    top.mkdir()
    (top / "mounted").mkdir()
    real = os.lstat(top / "mounted")

    class Mounted:
        path = str(top / "mounted")

        def stat(self, follow_symlinks=True):
            return os.stat_result((real.st_mode, 1, real.st_dev + 1, 1, 0, 0, 0, 0, 0, 0))
    monkeypatch.setattr(usage.os, "scandir", lambda path: [Mounted()])
    assert usage.tree_size(str(top)) == blocks(top)


def test_usage_reports_system_apps_and_files(usage, capsys, tmp_path):
    images = tmp_path / "etc" / "waydroid-extra" / "images"
    images.mkdir(parents=True)
    (images / "system.img").write_bytes(b"s" * 300000)
    (images / "vendor.img").mkdir()  # not an image
    (usage.work / "waydroid.cfg").write_text(f"[waydroid]\nimages_path = {images}\n")
    data = usage.home / ".local" / "share" / "waydroid"
    data.mkdir(parents=True)
    (data / "app").write_bytes(b"a" * 200000)
    (usage.home / "Android").mkdir()
    assert usage.main(["waydroid-plinius-usage"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result == {"system": blocks(images / "system.img") + usage.tree_size(str(usage.work)),
                      "apps": blocks(data) + blocks(data / "app"),
                      "files": blocks(usage.home / "Android"), "gsf_id": None}
    # Images below Waydroid's own directory count with it, not twice
    (usage.work / "waydroid.cfg").write_text(f"[waydroid]\nimages_path = {usage.work}/images\n")
    assert usage.images_size() == 0
    (usage.work / "waydroid.cfg").write_text(f"[waydroid]\nimages_path = {tmp_path}/nothing\n")
    assert usage.images_size() == 0
    (usage.work / "waydroid.cfg").unlink()
    assert usage.images_size() == 0


def test_usage_links_on_the_way_count_nothing(usage, capsys, tmp_path):
    outside = tmp_path / "outside" / "share" / "waydroid"
    outside.mkdir(parents=True)
    (outside / "x").write_bytes(b"x" * 100000)
    (usage.home / ".local").symlink_to(tmp_path / "outside")
    assert usage.main(["waydroid-plinius-usage"]) == 0
    assert json.loads(capsys.readouterr().out)["apps"] == 0


def foreign_tree(tmp_path):
    """Someone else's tree, in the real system out of the user's reach: what a link points to."""
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    (foreign / "secret").write_bytes(b"s" * 800000)
    return foreign


def swap_at_first_scandir(usage, monkeypatch, swap):
    """swap() runs once, right after the first directory was listed: as the user's race between
    the checks and the walk would."""
    real = os.scandir
    done = []

    def scandir(arg):
        entries = list(real(arg))
        if not done:
            done.append(True)
            swap()
        return entries
    monkeypatch.setattr(usage.os, "scandir", scandir)


def test_usage_top_swapped_for_a_link_counts_what_was_checked(usage, monkeypatch, tmp_path):
    # The user swaps ~/.local/share/waydroid for a link to someone else's tree once the walk has
    # begun: the walk stays in the directory it opened, wherever its name is by now
    top = usage.home / ".local" / "share" / "waydroid"
    (top / "app").mkdir(parents=True)
    (top / "app" / "f").write_bytes(b"a" * 100000)
    foreign = foreign_tree(tmp_path)
    expected = sum(blocks(p) for p in (top, top / "app", top / "app" / "f"))

    def swap():
        top.rename(top.parent / "waydroid.away")
        top.symlink_to(foreign)
    swap_at_first_scandir(usage, monkeypatch, swap)
    assert usage.tree_size(str(top)) == expected


def test_usage_folder_swapped_for_a_link_is_not_entered(usage, monkeypatch, tmp_path):
    # The top is counted, then, before the walk lists DCIM, the user swaps DCIM for a link to
    # someone else's tree: the walk lists the DCIM it counted, not what the link points to
    top = usage.home / "Android"
    (top / "DCIM").mkdir(parents=True)
    (top / "DCIM" / "a.jpg").write_bytes(b"j" * 100000)
    foreign = foreign_tree(tmp_path)
    expected = sum(blocks(p) for p in (top, top / "DCIM", top / "DCIM" / "a.jpg"))
    real, listed = os.scandir, []

    def scandir(arg):
        listed.append(arg)
        if len(listed) == 2:
            (top / "DCIM").rename(usage.home / "DCIM.away")
            (top / "DCIM").symlink_to(foreign)
        return real(arg)
    monkeypatch.setattr(usage.os, "scandir", scandir)
    assert usage.tree_size(str(top)) == expected
    assert (top / "DCIM").is_symlink()


def test_usage_folder_swapped_after_it_was_counted_is_not_entered(usage, monkeypatch, tmp_path):
    # Between counting a folder and going into it, another directory takes its name: only the
    # directory counted is entered
    top = usage.home / "Android"
    (top / "Download").mkdir(parents=True)
    (top / "Download" / "mine").write_bytes(b"m" * 100000)
    other = usage.home / "elsewhere"
    other.mkdir()
    (other / "secret").write_bytes(b"s" * 800000)
    expected = blocks(top) + blocks(top / "Download")
    real_open_dir = usage.open_dir

    def open_dir(parent_fd, name):
        if name == "Download" and not (usage.home / "Download.away").exists():
            (top / "Download").rename(usage.home / "Download.away")
            other.rename(top / "Download")
        return real_open_dir(parent_fd, name)
    monkeypatch.setattr(usage, "open_dir", open_dir)
    before = set(os.listdir("/proc/self/fd"))
    assert usage.tree_size(str(top)) == expected
    assert set(os.listdir("/proc/self/fd")) == before


def test_usage_closes_every_descriptor(usage, tmp_path, monkeypatch):
    top = tmp_path / "tree"
    for i in range(30):
        (top / ("d%d" % i) / "e" / "f").mkdir(parents=True)
    (top / "d3" / "e" / "f" / "x").write_bytes(b"x" * 1000)
    before = set(os.listdir("/proc/self/fd"))
    assert usage.tree_size(str(top)) > 0
    assert set(os.listdir("/proc/self/fd")) == before
    # Also when the walk breaks off
    real_fstat = os.fstat
    calls = []

    def fstat(fd):
        calls.append(fd)
        if len(calls) > 3:
            raise OSError(5, "Input/output error")
        return real_fstat(fd)
    monkeypatch.setattr(usage.os, "fstat", fstat)
    with pytest.raises(OSError):
        usage.tree_size(str(top))
    monkeypatch.undo()
    assert set(os.listdir("/proc/self/fd")) == before


def test_usage_open_path_only_absolute_and_real(usage, tmp_path):
    (tmp_path / "dir").mkdir()
    (tmp_path / "file").write_text("x")
    (tmp_path / "link").symlink_to(tmp_path / "dir")
    assert usage.open_path("relative/dir") is None
    assert usage.open_path(str(tmp_path / "missing" / "dir")) is None
    assert usage.open_path(str(tmp_path / "file" / "dir")) is None
    assert usage.open_path(str(tmp_path / "link")) is None
    assert usage.open_path(str(tmp_path / "file")) is None
    fd = usage.open_path(str(tmp_path / "dir") + "/")
    try:
        assert os.fstat(fd).st_ino == (tmp_path / "dir").stat().st_ino
    finally:
        os.close(fd)


@pytest.mark.parametrize("uid, argv", [(None, []), ("x", []), (str(UID), ["--all"]), ("4242", [])])
def test_usage_only_through_pkexec(usage, monkeypatch, capsys, uid, argv):
    if uid is None:
        monkeypatch.delenv("PKEXEC_UID")
    else:
        monkeypatch.setenv("PKEXEC_UID", uid)
    assert usage.main(["waydroid-plinius-usage", *argv]) == 1
    assert capsys.readouterr().out == ""


# --- the Android ID of Google's services ------------------------------------------------------------

def gservices(usage, rows=(("android_id", "4242424242424242424"),), table=True, package="com.google.android.gms"):
    import sqlite3
    db = usage.home / f".local/share/waydroid/data/data/{package}/databases/gservices.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db)
    if table:
        con.execute("CREATE TABLE main (name TEXT PRIMARY KEY, value TEXT)")
        con.executemany("INSERT INTO main VALUES (?, ?)", rows)
    con.commit()
    con.close()
    return db


def test_the_android_id_of_googles_services(usage, capsys):
    gservices(usage)
    assert usage.main(["waydroid-plinius-usage"]) == 0
    assert json.loads(capsys.readouterr().out)["gsf_id"] == "4242424242424242424"


def test_the_android_id_where_gsf_kept_it(usage):
    # Before GmsCore took the database over
    gservices(usage, package="com.google.android.gsf")
    assert usage.gsf_id(str(usage.home)) == "4242424242424242424"
    # GmsCore's comes first
    gservices(usage, rows=(("android_id", "1111"),))
    assert usage.gsf_id(str(usage.home)) == "1111"


@pytest.mark.parametrize("rows, table", [((), True), ((("android_id", "0"),), True),
                                         ((("android_id", "abc"),), True), ((), False)])
def test_no_android_id_yet(usage, rows, table):
    gservices(usage, rows, table)
    assert usage.gsf_id(str(usage.home)) is None


def test_the_android_id_is_read_without_writing(usage):
    db = gservices(usage)
    before = sorted(os.listdir(db.parent))
    usage.gsf_id(str(usage.home))
    # No journal, no lock file left in Android's data
    assert sorted(os.listdir(db.parent)) == before


def test_the_android_id_behind_a_link_is_not_read(usage, tmp_path):
    db = gservices(usage)
    elsewhere = tmp_path / "elsewhere.db"
    db.rename(elsewhere)
    db.symlink_to(elsewhere)
    assert usage.gsf_id(str(usage.home)) is None


def test_the_android_id_of_a_database_swapped_for_a_link_meanwhile(usage, tmp_path, monkeypatch):
    # The user swaps the database for a link to someone else's after it was checked: sqlite reads
    # the file checked, through its descriptor
    import sqlite3
    db = gservices(usage)
    theirs = tmp_path / "theirs.db"
    con = sqlite3.connect(theirs)
    con.execute("CREATE TABLE main (name TEXT PRIMARY KEY, value TEXT)")
    con.execute("INSERT INTO main VALUES ('android_id', '777')")
    con.commit()
    con.close()
    real_connect = sqlite3.connect

    def connect(database, **kwargs):
        db.rename(db.parent / "moved.db")
        db.symlink_to(theirs)
        return real_connect(database, **kwargs)
    monkeypatch.setattr(usage.sqlite3, "connect", connect)
    assert usage.android_id(str(db)) == "4242424242424242424"


def test_the_android_id_of_what_is_no_file(usage):
    db = usage.home / ".local/share/waydroid/data/data/com.google.android.gms/databases/gservices.db"
    db.parent.mkdir(parents=True)
    os.mkfifo(db)
    before = set(os.listdir("/proc/self/fd"))
    # A pipe is neither opened for real (it would hang) nor read
    assert usage.gsf_id(str(usage.home)) is None
    assert set(os.listdir("/proc/self/fd")) == before
    db.unlink()
    db.mkdir()
    assert usage.gsf_id(str(usage.home)) is None


def test_a_database_that_is_none(usage):
    db = usage.home / ".local/share/waydroid/data/data/com.google.android.gms/databases/gservices.db"
    db.parent.mkdir(parents=True)
    db.write_text("no database")
    assert usage.gsf_id(str(usage.home)) is None

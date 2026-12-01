# plinius-android-image (waydroid-plinius): Android's image for Waydroid from the update channel.
# check compares what the channel describes (android.json, vouched for by plinius-repo-stamp
# android) with Waydroid's images; available says what the channel has, also before a set-up;
# upgrade downloads, checks each file and image against the description and puts them in place;
# install does the same for the first image, where waydroid init takes it from. plinius-repo-stamp is a stub that writes FAKE_ANDROID to
# --out and prints FAKE_VERDICT; the server is a patched urlopen; zstd is the real one; every path
# is in tmp; "root" is a patched geteuid.

import hashlib
import io
import json
import os
import shutil
import subprocess
import urllib.error

import pytest

from conftest import PKG, load_script

SCRIPT = PKG / "waydroid-plinius" / "plinius-android-image"
SERVER = "https://plinius.example/repo/beta/aarch64"

STAMP = r'''
out=
while (($#)); do [[ $1 == --out ]] && out=$2; shift; done
if [[ -n ${FAKE_VERDICTS-} ]]; then
	n=$(cat "$FAKE_COUNT" 2>/dev/null || echo 0); echo $((n + 1)) > "$FAKE_COUNT"
	IFS='|' read -ra verdicts <<< "$FAKE_VERDICTS"
	FAKE_VERDICT=${verdicts[$n]}
fi
[[ -n ${FAKE_ANDROID-} ]] && printf '%s' "$FAKE_ANDROID" > "$out"
printf '%s\n' "$FAKE_VERDICT"
'''


def sha(data):
    return hashlib.sha256(data).hexdigest()


def zst(data):
    return subprocess.run(["zstd", "-q", "-c", "--long=27"], input=data, capture_output=True, check=True).stdout


class World:
    def __init__(self, mod, tmp, fake_bin, monkeypatch):
        self.mod, self.tmp, self.monkeypatch = mod, tmp, monkeypatch
        self.images = tmp / "images"
        self.images.mkdir()
        (self.images / "system.img").write_bytes(b"old system")
        (self.images / "vendor.img").write_bytes(b"old vendor")
        cfg = tmp / "waydroid.cfg"
        cfg.write_text(f"[waydroid]\nimages_path = {self.images}\n")
        monkeypatch.setattr(mod, "WAYDROID_CFG", str(cfg))
        monkeypatch.setattr(mod, "STATE", str(tmp / "var" / "plinius-android.json"))
        monkeypatch.setattr(mod, "CACHE", str(tmp / "cache"))
        self.preinstalled = tmp / "etc" / "waydroid-extra" / "images"
        monkeypatch.setattr(mod, "PREINSTALLED", str(self.preinstalled))
        monkeypatch.setattr(mod, "SPARE", 0)
        monkeypatch.setattr(mod.time, "sleep", lambda s: self.slept.append(s))
        self.slept = []
        fake_bin.stub("plinius-repo-stamp", STAMP)
        monkeypatch.setattr(mod, "STAMP", str(fake_bin.path / "plinius-repo-stamp"))
        monkeypatch.setenv("PATH", fake_bin.env(isolated=True)["PATH"])
        monkeypatch.setenv("FAKE_COUNT", str(tmp / "count"))
        monkeypatch.setenv("HOME", str(tmp / "home"))
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp / "run"))
        monkeypatch.delenv("XDG_CACHE_HOME", raising=False)
        monkeypatch.delenv("XDG_STATE_HOME", raising=False)
        self.root(False)
        self.files = {}
        self.calls = []

        def urlopen(req, timeout=None):
            assert req.get_header("User-agent") == "Plinius Arch Linux"
            self.calls.append(req.full_url)
            answer = self.files.get(req.full_url)
            if isinstance(answer, BaseException):
                raise answer
            if answer is None:
                raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, None)
            return io.BytesIO(answer)
        monkeypatch.setattr(mod.urllib.request, "urlopen", urlopen)

    def root(self, yes):
        self.monkeypatch.setattr(self.mod.os, "geteuid", lambda: 0 if yes else 1000)

    def publish(self, system=b"new system", vendor=b"new vendor", verdict="ok", version="23.2-20261206.1000",
                broken=None):
        manifest = {"format": 1, "version": version, "lineage": "23.2", "android": "16",
                    "security_patch": "2026-12-01", "built": 1796500000, "images": {}}
        for name, data in (("system", system), ("vendor", vendor)):
            packed = zst(data)
            f = f"android/{name}-{version}.img.zst"
            manifest["images"][name] = {"file": f, "size": len(packed), "sha256": sha(packed),
                                        "image_size": len(data), "image_sha256": sha(data)}
            self.files[f"{SERVER}/{f}"] = packed
        if broken:
            broken(manifest)
        self.manifest = manifest
        self.monkeypatch.setenv("FAKE_ANDROID", json.dumps(manifest))
        self.monkeypatch.setenv("FAKE_VERDICT", json.dumps({"result": verdict, "server": SERVER,
                                                            "message": f"verdict {verdict}"}))
        return manifest

    def verdict(self, result, **extra):
        self.monkeypatch.delenv("FAKE_ANDROID", raising=False)
        self.monkeypatch.setenv("FAKE_VERDICT", json.dumps(dict({"result": result, "message": f"verdict {result}"}, **extra)))

    def run(self, *args, capsys=None):
        rc = self.mod.main(["plinius-android-image", *args])
        return rc

    def state(self):
        return json.loads(open(self.mod.STATE).read())


@pytest.fixture
def world(tmp_path, fake_bin, monkeypatch):
    return World(load_script(SCRIPT), tmp_path, fake_bin, monkeypatch)


def check(world, capsys):
    rc = world.run("check", "--json")
    return rc, json.loads(capsys.readouterr().out)


# --- check -----------------------------------------------------------------------------------------

def test_check_offers_another_image(world, capsys):
    m = world.publish()
    rc, result = check(world, capsys)
    assert rc == 0 and result["update"] is True and result["result"] == "ok"
    assert result["available"] == {"version": "23.2-20261206.1000", "lineage": "23.2", "android": "16",
                                   "security_patch": "2026-12-01", "built": 1796500000,
                                   "download": m["images"]["system"]["size"] + m["images"]["vendor"]["size"]}
    assert result["installed"] is None
    # As the user: the description in the runtime directory, the stamp state of plinius-software
    assert (world.tmp / "run" / "plinius-software" / "android.json").exists()
    # The hashes worked out are kept in the user's cache, not in the system's state
    cache = json.loads((world.tmp / "home" / ".cache" / "plinius-software" / "android-installed.json").read_text())
    assert cache["images"]["system"]["sha256"] == sha(b"old system")
    assert not os.path.exists(world.mod.STATE)


def test_check_same_image_is_up_to_date_and_uses_the_kept_hashes(world, capsys, monkeypatch):
    world.publish(system=b"old system", vendor=b"old vendor")
    rc, result = check(world, capsys)
    assert rc == 6 and result["update"] is False
    assert result["installed"]["version"] == "23.2-20261206.1000"
    # A second check reads the cache instead of hashing the images again
    monkeypatch.setattr(world.mod, "sha256", lambda path: pytest.fail("hashed again"))
    assert check(world, capsys)[0] == 6
    # A changed image (other size) is hashed anew
    (world.images / "vendor.img").write_bytes(b"a changed vendor")
    monkeypatch.undo()


def test_check_text_and_root(world, capsys):
    world.publish()
    world.root(True)
    assert world.run("check") == 0
    assert capsys.readouterr().out == "Android image: ok, update: yes\n"
    # As root the hashes go to the system's state, the description to the cache
    assert world.state()["images"]["vendor"]["sha256"] == sha(b"old vendor")
    assert (world.tmp / "cache" / "android.json").exists()


def test_check_names_the_installed_version_from_the_state(world, capsys):
    world.root(True)
    world.publish(system=b"old system", vendor=b"old vendor", version="23.2-20261122.1000")
    assert world.run("upgrade") == 6
    world.mod.write_json(world.mod.STATE, dict(world.state(), installed={"version": "23.2-20261122.1000"}))
    world.publish()
    rc, result = check(world, capsys)
    assert rc == 0 and result["installed"] == {"version": "23.2-20261122.1000"}


def test_check_without_android(world, capsys):
    shutil.rmtree(world.images)
    world.publish()
    rc, result = check(world, capsys)
    assert rc == 6 and result == {"update": False, "installed": None, "available": None, "result": "noandroid"}


@pytest.mark.parametrize("verdict, code", [("noandroid", 6), ("skip", 6), ("android_unreachable", 4),
                                           ("unsigned", 1), ("android_mismatch", 1)])
def test_check_verdicts(world, capsys, verdict, code):
    world.verdict(verdict)
    rc, result = check(world, capsys)
    assert rc == code and result["update"] is False and result["result"] == verdict


def test_check_mismatch_fetched_once_more(world, capsys, monkeypatch):
    world.publish()
    monkeypatch.setenv("FAKE_VERDICTS", json.dumps({"result": "android_mismatch"}) + "|" +
                       json.dumps({"result": "ok", "server": SERVER}))
    rc, result = check(world, capsys)
    assert rc == 0 and result["update"] is True and world.slept == [5]


def test_check_malformed_description_or_no_verdict(world, capsys, monkeypatch):
    world.publish(broken=lambda m: m["images"]["system"].update(file="../../etc/passwd"))
    rc, result = check(world, capsys)
    assert rc == 1 and result["result"] == "malformed"
    monkeypatch.setenv("FAKE_VERDICT", "not json")
    rc, result = check(world, capsys)
    assert rc == 1 and result["result"] == "failed"
    monkeypatch.setattr(world.mod, "STAMP", str(world.tmp / "missing"))
    assert check(world, capsys)[1]["result"] == "failed"


@pytest.mark.parametrize("change", [
    lambda m: m.update(format=2),
    lambda m: m.update(built="1796500000"),
    lambda m: m.update(version="23.2 20261206"),
    lambda m: m["images"]["vendor"].update(sha256="xyz"),
    lambda m: m["images"]["vendor"].update(image_sha256=None),
    lambda m: m["images"]["system"].update(size=0),
    lambda m: m["images"]["system"].update(image_size=9 * 1024 ** 3),
    lambda m: m["images"]["system"].update(file="android/a..b"),
    lambda m: m["images"].pop("vendor"),
    lambda m: m.update(images=[]),
])
def test_only_a_description_as_published_counts(world, change):
    m = world.publish()
    change(m)
    assert world.mod.valid(m) is None
    assert world.mod.valid(world.publish()) is not None


# --- upgrade ---------------------------------------------------------------------------------------

def test_upgrade_puts_the_checked_images_in_place(world, capsys):
    world.root(True)
    m = world.publish()
    old = os.stat(world.images / "system.img").st_ino
    assert world.run("upgrade") == 0
    assert (world.images / "system.img").read_bytes() == b"new system"
    assert (world.images / "vendor.img").read_bytes() == b"new vendor"
    # By a rename: a running Android keeps the file it has open
    assert os.stat(world.images / "system.img").st_ino != old
    assert oct(os.stat(world.images / "system.img").st_mode & 0o777) == "0o644"
    state = world.state()
    assert state["installed"]["version"] == "23.2-20261206.1000"
    assert state["images"]["system"]["sha256"] == m["images"]["system"]["image_sha256"]
    assert sorted(os.listdir(world.tmp / "cache")) == ["android.json"]
    assert sorted(os.listdir(world.images)) == ["system.img", "vendor.img"]
    err = capsys.readouterr().err
    assert "downloading the system image" in err and "used from Android's next start" in err
    # Then it is up to date
    assert world.run("upgrade") == 6


def test_upgrade_fetches_only_what_changed(world):
    world.root(True)
    world.publish(vendor=b"old vendor")
    assert world.run("upgrade") == 0
    assert [u.rsplit("/", 1)[-1] for u in world.calls] == ["system-23.2-20261206.1000.img.zst"]
    assert (world.images / "vendor.img").read_bytes() == b"old vendor"


@pytest.mark.parametrize("damage", ["download", "image", "size"])
def test_upgrade_takes_nothing_that_is_not_described(world, capsys, damage):
    world.root(True)
    m = world.publish()
    url = f"{SERVER}/{m['images']['vendor']['file']}"
    if damage == "download":
        world.files[url] = zst(b"evil vendor")
    elif damage == "image":
        m["images"]["vendor"]["image_sha256"] = sha(b"something else")
        world.monkeypatch.setenv("FAKE_ANDROID", json.dumps(m))
    else:
        world.files[url] = world.files[url] + b"more"
    assert world.run("upgrade") == 1
    assert (world.images / "system.img").read_bytes() == b"old system"
    assert (world.images / "vendor.img").read_bytes() == b"old vendor"
    assert sorted(os.listdir(world.images)) == ["system.img", "vendor.img"]
    assert sorted(os.listdir(world.tmp / "cache")) == ["android.json"]
    assert "was not put in place" in capsys.readouterr().err


def test_upgrade_without_the_server(world, capsys):
    world.root(True)
    m = world.publish()
    world.files[f"{SERVER}/{m['images']['system']['file']}"] = urllib.error.URLError("no route")
    assert world.run("upgrade") == 4
    assert (world.images / "system.img").read_bytes() == b"old system"


def test_upgrade_needs_root_android_and_space(world, capsys, monkeypatch):
    world.publish()
    assert world.run("upgrade") == 1 and "needs root" in capsys.readouterr().err
    world.root(True)
    monkeypatch.setattr(world.mod.shutil, "disk_usage", lambda p: shutil._ntuple_diskusage(10, 10, 10))
    assert world.run("upgrade") == 1 and "not enough space" in capsys.readouterr().err
    monkeypatch.undo()
    world.root(True)
    shutil.rmtree(world.images)
    assert world.run("upgrade") == 6 and "not set up" in capsys.readouterr().err


@pytest.mark.parametrize("verdict, code", [("noandroid", 6), ("none", 6), ("unreachable", 4),
                                           ("android_unreachable", 4), ("replay", 1)])
def test_upgrade_verdicts(world, capsys, verdict, code):
    world.root(True)
    world.verdict(verdict)
    assert world.run("upgrade") == code
    assert (world.images / "system.img").read_bytes() == b"old system"


def test_upgrade_malformed_description_or_no_https(world, capsys, monkeypatch):
    world.root(True)
    world.publish(broken=lambda m: m.update(format=0))
    assert world.run("upgrade") == 1 and "malformed" in capsys.readouterr().err
    world.publish()
    monkeypatch.setenv("FAKE_VERDICT", json.dumps({"result": "ok", "server": "http://plinius.example/r"}))
    assert world.run("upgrade") == 1 and "no https server" in capsys.readouterr().err


# --- a stale stamp: genuine, but too old to vouch for the newest image ------------------------------

def stale(world, days=40, **published):
    """The channel as a server frozen on an old state would hand it out: a description that
    matches a genuine stamp, which plinius-repo-stamp finds too old."""
    world.publish(**published)
    world.monkeypatch.setenv("FAKE_VERDICT", json.dumps({"result": "stale", "days": days, "server": SERVER,
                                                         "message": f"the stamp is {days} days old"}))


def test_upgrade_installs_nothing_from_a_stale_stamp(world, capsys):
    world.root(True)
    stale(world)
    assert world.run("upgrade") == 1
    assert (world.images / "system.img").read_bytes() == b"old system"
    assert (world.images / "vendor.img").read_bytes() == b"old vendor"
    assert world.calls == [] and not os.path.exists(world.mod.STATE)
    assert "the signed stamp of the update channel is 40 days old: no Android image is installed" \
        in capsys.readouterr().err


def test_install_takes_no_first_image_from_a_stale_stamp(world, capsys):
    unset(world)
    world.root(True)
    stale(world, days=31)
    assert world.run("install", "--progress") == 1
    assert not world.preinstalled.exists() and world.calls == []
    out, err = capsys.readouterr()
    assert progress_lines(out) == [] and "is 31 days old" in err


def test_check_offers_nothing_from_a_stale_stamp(world, capsys, monkeypatch):
    # Settings' Android page says "cannot be checked" for it, never "up to date"; the image of
    # the stale description is not offered, and the images are not even hashed for it
    stale(world)
    monkeypatch.setattr(world.mod, "sha256", lambda path: pytest.fail("hashed for a stale stamp"))
    rc, result = check(world, capsys)
    assert rc == 1
    assert result == {"update": False, "installed": None, "available": None, "result": "stale_stamp", "days": 40}
    assert world.run("check") == 1
    assert capsys.readouterr().out == "Android image: stale_stamp, update: no\n"


def test_available_names_no_image_from_a_stale_stamp(world, capsys):
    shutil.rmtree(world.images)
    stale(world, days=45)
    rc, result = available(world, capsys)
    assert rc == 1 and result == {"result": "stale_stamp", "available": None, "days": 45}


@pytest.mark.parametrize("days", [None, "40", -1, True])
def test_a_stale_stamp_without_a_usable_age(world, capsys, days):
    world.root(True)
    stale(world, days=days)
    assert check(world, capsys)[1]["days"] is None
    assert world.run("upgrade") == 1
    assert "is too old: no Android image is installed" in capsys.readouterr().err
    assert (world.images / "system.img").read_bytes() == b"old system"


def test_kept_hashes_that_cannot_be_written(world, capsys, monkeypatch):
    world.publish()
    monkeypatch.setenv("HOME", "/nonexistent/home")
    rc, result = check(world, capsys)
    assert rc == 0 and result["update"] is True


def test_usage(world, capsys):
    assert world.run() == 1 and world.run("check", "--yaml") == 1 and world.run("upgrade", "now") == 1
    assert world.run("install", "--json") == 1 and world.run("available", "--progress") == 1
    assert "usage: plinius-android-image" in capsys.readouterr().err


# --- progress --------------------------------------------------------------------------------------

def progress_lines(out):
    return [line for line in out.splitlines() if line.startswith(("step ", "bytes "))]


def test_upgrade_with_progress(world, capsys, monkeypatch):
    world.root(True)
    m = world.publish()
    total = m["images"]["system"]["size"] + m["images"]["vendor"]["size"]
    assert world.run("upgrade", "--progress") == 0
    lines = progress_lines(capsys.readouterr().out)
    # All downloads first, then the unpacking; the last byte count is the whole download
    assert lines[0] == "step download" and lines[-1] == "step unpack"
    assert lines[-2] == f"bytes {total} {total}"
    assert all(line.startswith("bytes ") for line in lines[1:-1])
    # Without --progress nothing on stdout
    world.publish(version="23.2-20261213.1000", system=b"newer system")
    assert world.run("upgrade") == 0
    assert capsys.readouterr().out == ""


def test_progress_lines_come_at_most_four_times_a_second(world, capsys, monkeypatch):
    clock = iter([0.0, 0.1, 0.2, 0.3, 0.6, 0.7])
    monkeypatch.setattr(world.mod.time, "monotonic", lambda: next(clock))
    p = world.mod.Progress(True)
    for done in (1, 2, 3, 4, 5):
        p.bytes(done, 9)
    p.bytes(9, 9, final=True)
    assert capsys.readouterr().out == "bytes 1 9\nbytes 4 9\nbytes 5 9\nbytes 9 9\n"
    quiet = world.mod.Progress(False)
    quiet.step("download")
    quiet.bytes(1, 9, final=True)
    assert capsys.readouterr().out == ""


# --- available -------------------------------------------------------------------------------------

def available(world, capsys):
    rc = world.run("available", "--json")
    return rc, json.loads(capsys.readouterr().out)


def test_available_also_before_the_set_up(world, capsys):
    shutil.rmtree(world.images)
    m = world.publish()
    rc, result = available(world, capsys)
    assert rc == 0 and result["result"] == "ok"
    assert result["available"] == {
        "version": "23.2-20261206.1000", "lineage": "23.2", "android": "16", "security_patch": "2026-12-01",
        "built": 1796500000, "download": m["images"]["system"]["size"] + m["images"]["vendor"]["size"],
        "size": len(b"new system") + len(b"new vendor")}
    # As the user: in the runtime directory, nothing of the system's
    assert (world.tmp / "run" / "plinius-software" / "android.json").exists()
    assert not os.path.exists(world.mod.STATE)
    assert world.run("available") == 0
    assert capsys.readouterr().out == "Android image: ok, 23.2-20261206.1000\n"
    world.root(True)
    assert world.run("available") == 0 and (world.tmp / "cache" / "android.json").exists()


@pytest.mark.parametrize("verdict, code", [("noandroid", 6), ("none", 6), ("android_unreachable", 4),
                                           ("unreachable", 4), ("unsigned", 1)])
def test_available_verdicts(world, capsys, verdict, code):
    world.verdict(verdict)
    rc, result = available(world, capsys)
    assert rc == code and result == {"result": verdict, "available": None}
    assert world.run("available") == code
    assert capsys.readouterr().out == f"Android image: {verdict}\n"


def test_available_malformed(world, capsys):
    world.publish(broken=lambda m: m.update(format=3))
    rc, result = available(world, capsys)
    assert rc == 1 and result == {"result": "malformed", "available": None}


# --- install ---------------------------------------------------------------------------------------

def unset(world):
    """Android not set up: no images where waydroid.cfg points."""
    shutil.rmtree(world.images)


def test_install_puts_the_first_image_where_waydroid_init_takes_it(world, capsys):
    unset(world)
    world.root(True)
    m = world.publish()
    assert world.run("install", "--progress") == 0
    assert (world.preinstalled / "system.img").read_bytes() == b"new system"
    assert (world.preinstalled / "vendor.img").read_bytes() == b"new vendor"
    assert oct(os.stat(world.preinstalled / "vendor.img").st_mode & 0o777) == "0o644"
    assert sorted(os.listdir(world.preinstalled)) == ["system.img", "vendor.img"]
    assert sorted(os.listdir(world.tmp / "cache")) == ["android.json"]
    state = world.state()
    assert state["installed"]["version"] == "23.2-20261206.1000"
    assert state["images"]["vendor"]["sha256"] == m["images"]["vendor"]["image_sha256"]
    out, err = capsys.readouterr()
    lines = progress_lines(out)
    assert lines[0] == "step download" and lines[-1] == "step unpack"
    assert "is in place as 23.2-20261206.1000" in err


def test_install_keeps_an_image_that_is_the_described_one(world, capsys):
    unset(world)
    world.root(True)
    world.preinstalled.mkdir(parents=True)
    (world.preinstalled / "system.img").write_bytes(b"new system")
    (world.preinstalled / "vendor.img").write_bytes(b"half a vendor")
    world.publish()
    assert world.run("install") == 0
    assert [u.rsplit("/", 1)[-1] for u in world.calls] == ["vendor-23.2-20261206.1000.img.zst"]
    assert (world.preinstalled / "vendor.img").read_bytes() == b"new vendor"
    # Both there: nothing to download, the state is written all the same
    world.calls.clear()
    os.unlink(world.mod.STATE)
    assert world.run("install") == 0 and world.calls == []
    assert world.state()["installed"]["version"] == "23.2-20261206.1000"
    assert "already in place" in capsys.readouterr().err


def test_install_only_as_root_and_before_the_set_up(world, capsys):
    world.publish()
    assert world.run("install") == 1 and "needs root" in capsys.readouterr().err
    world.root(True)
    assert world.run("install") == 6 and "set up already" in capsys.readouterr().err
    assert world.calls == [] and not world.preinstalled.exists()


@pytest.mark.parametrize("verdict, code", [("noandroid", 6), ("android_unreachable", 4), ("replay", 1)])
def test_install_verdicts(world, capsys, verdict, code):
    unset(world)
    world.root(True)
    world.verdict(verdict)
    assert world.run("install") == code
    assert not world.preinstalled.exists()


def test_install_takes_nothing_that_is_not_described(world, capsys):
    unset(world)
    world.root(True)
    m = world.publish()
    world.files[f"{SERVER}/{m['images']['system']['file']}"] = zst(b"evil system")
    assert world.run("install", "--progress") == 1
    assert os.listdir(world.preinstalled) == []
    assert not os.path.exists(world.mod.STATE)
    out = capsys.readouterr().out
    # The step stays at the download, it never reached the unpacking
    assert "step unpack" not in out


def test_install_needs_the_space(world, capsys, monkeypatch):
    unset(world)
    world.root(True)
    world.publish()
    monkeypatch.setattr(world.mod.shutil, "disk_usage", lambda p: shutil._ntuple_diskusage(10, 10, 10))
    assert world.run("install") == 1 and "not enough space" in capsys.readouterr().err
    assert world.calls == []

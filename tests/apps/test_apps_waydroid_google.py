# waydroid-plinius-google (waydroid-plinius): Google's services in Android (none, microG, Google)
# through Waydroid's overlay. The net is a stand-in for urlopen that answers HEAD and ranges (the
# "Google" zip is a small one of the test's), lxc-info and gdbus are stubs (gdbus' Stop sets the
# container's state file to STOPPED), the users' homes and every path are in tmp.

import hashlib
import io
import json
import os
import subprocess
import sys
import types
import urllib.error
import zipfile

import pytest

from conftest import PKG, load_script

DIR = PKG / "waydroid-plinius"
SCRIPT = DIR / "waydroid-plinius-google"
LIST = DIR / "google.json"

LXC_INFO = r'''
cat "$FAKE_STATE_FILE" 2>/dev/null
'''
GDBUS = r'''
[ -z "$FAKE_STOP_STICKS" ] && echo STOPPED > "$FAKE_STATE_FILE"
exit 0
'''
ZIP_URL = "https://example.org/gapps.zip"
ZIP_FINAL = "https://cdn.example.org/gapps.zip"


def apk_with_libs():
    """An APK (a zip) with arm64 and arm libraries, as microG's GmsCore has them."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("AndroidManifest.xml", "m")
        z.writestr("lib/arm64-v8a/libone.so", "one")
        z.writestr("lib/arm64-v8a/libtwo.so", "two")
        z.writestr("lib/arm64-v8a/sub/libnested.so", "nested")
        z.writestr("lib/armeabi-v7a/libone.so", "arm")
    return buf.getvalue()


def entry(data, **extra):
    return dict(sha256=hashlib.sha256(data).hexdigest(), size=len(data), **extra)


class Response(io.BytesIO):
    def __init__(self, data, final, status=200, headers=None):
        super().__init__(data)
        self.final, self.status, self.headers = final, status, headers or {}

    def geturl(self):
        return self.final

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


class World:
    def __init__(self, tmp, fake_bin, monkeypatch):
        self.tmp = tmp
        self.mod = mod = load_script(SCRIPT)
        self.data = tmp / "share"
        self.data.mkdir()
        (self.data / "perm.xml").write_text("<permissions/>\n")
        self.overlay = tmp / "lib" / "overlay"
        (self.overlay / "system" / "etc").mkdir(parents=True)
        # What the overlay holds besides Google's services stays
        (self.overlay / "system" / "etc" / "hosthals.xml").write_text("<hosthals/>\n")
        self.state = tmp / "lib" / "plinius-google.json"
        self.cache = tmp / "cache" / "google"
        for name, value in (("LIST", tmp / "google.json"), ("DATA", self.data), ("OVERLAY", self.overlay),
                            ("STATE", self.state), ("LOCK", tmp / "lib" / "plinius-google.lock"),
                            ("CACHE", self.cache)):
            monkeypatch.setattr(mod, name, str(value))
        monkeypatch.setattr(mod.os, "geteuid", lambda: 0)
        # The net
        self.served = {}
        self.redirect = {}
        self.no_ranges = False
        self.requests = []
        self.gms = apk_with_libs()
        self.store = b"STORE"
        self.served["https://example.org/gms.apk"] = self.gms
        self.served["https://example.org/store.apk"] = self.store
        z = io.BytesIO()
        self.members = {"system/product/priv-app/GmsCore/GmsCore.apk": b"GOOGLE-GMS",
                        "system/product/etc/permissions/privapp-permissions-google.xml": b"<permissions/>",
                        "system/product/overlay/GmsOverlay.apk": b"RRO"}
        with zipfile.ZipFile(z, "w") as zf:
            for name, data in self.members.items():
                zf.writestr(name, data)
            zf.writestr("system/product/priv-app/Velvet/Velvet.apk", b"not wanted")
        self.served[ZIP_FINAL] = z.getvalue()
        self.redirect[ZIP_URL] = ZIP_FINAL
        self.write_list()
        monkeypatch.setattr(mod.urllib.request, "urlopen", self.urlopen)
        # Android
        self.lxc = tmp / "lxc-state"
        self.lxc.write_text("STOPPED\n")
        fake_bin.stub("lxc-info", LXC_INFO)
        fake_bin.stub("gdbus", GDBUS)
        monkeypatch.setenv("PATH", fake_bin.env(isolated=True)["PATH"])
        monkeypatch.setenv("FAKE_STATE_FILE", str(self.lxc))
        self.fake_bin = fake_bin
        # The phone's users
        self.homes = {}
        users = []
        for name, uid in (("plinius", 32011), ("guest", 32012)):
            home = tmp / "home" / name
            home.mkdir(parents=True)
            self.homes[name] = home
            users.append(types.SimpleNamespace(pw_uid=uid, pw_dir=str(home)))
        users.append(types.SimpleNamespace(pw_uid=0, pw_dir=str(tmp)))
        users.append(types.SimpleNamespace(pw_uid=1000, pw_dir="/nonexistent-home"))
        monkeypatch.setattr(mod.pwd, "getpwall", lambda: users)

    def write_list(self, mutate=None):
        variants = [
            {"id": "microg", "name": "microG", "version": "1", "packages": ["com.google.android.gms"],
             "files": [entry(self.gms, url="https://example.org/gms.apk",
                             target="system/priv-app/GmsCore/GmsCore.apk", libs="arm64-v8a"),
                       entry(self.store, url="https://example.org/store.apk",
                             target="system/priv-app/FakeStore/FakeStore.apk"),
                       {"local": "perm.xml", "target": "system/etc/permissions/privapp-permissions-microg.xml"}]},
            {"id": "google", "name": "Google", "version": "2", "packages": ["com.google.android.gms"],
             "zip": ZIP_URL,
             "files": [entry(data, member=name, target=name) for name, data in self.members.items()]},
        ]
        if mutate:
            mutate(variants)
        (self.tmp / "google.json").write_text(json.dumps({"variants": variants}))

    def urlopen(self, request, timeout=None):
        url = request if isinstance(request, str) else request.full_url
        method = "GET" if isinstance(request, str) else request.get_method()
        rng = None if isinstance(request, str) else request.get_header("Range")
        self.requests.append((method, url, rng))
        final = self.redirect.get(url, url)
        if final not in self.served:
            raise urllib.error.URLError("unreachable")
        data = self.served[final]
        if method == "HEAD":
            return Response(b"", final, headers={"Content-Length": str(len(data))})
        if rng and not self.no_ranges:
            start, end = (int(x) for x in rng[len("bytes="):].split("-"))
            return Response(data[start:end + 1], final, status=206)
        return Response(data, final)

    def user_android(self, name="plinius"):
        data = self.homes[name] / ".local" / "share" / "waydroid" / "data"
        for where in ("data", "user_de/0"):
            for pkg in ("com.google.android.gms", "com.android.vending", "org.example.keep"):
                (data / where / pkg / "files").mkdir(parents=True)
                (data / where / pkg / "files" / "x").write_text("x")
        return data

    def overlay_files(self):
        root = self.overlay / "system"
        return sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file())

    def overlay_dirs(self):
        root = self.overlay / "system"
        return sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_dir())

    def run(self, *args):
        return self.mod.main(["waydroid-plinius-google", *args])


@pytest.fixture
def world(tmp_path, fake_bin, monkeypatch):
    return World(tmp_path, fake_bin, monkeypatch)


def steps(out):
    return [line for line in out.splitlines() if line.startswith("step ")]


# --- the package's list ----------------------------------------------------------------------------

def test_the_packaged_list_is_well_formed():
    data = json.loads(LIST.read_text())
    variants = {v["id"]: v for v in data["variants"]}
    assert sorted(variants) == ["google", "microg"]
    for v in variants.values():
        for f in v["files"]:
            assert f["target"].startswith("system/") and ".." not in f["target"].split("/")
            if "local" in f:
                assert (DIR / f["local"]).is_file()
            else:
                assert len(f["sha256"]) == 64 and f["size"] > 0
                assert ("url" in f and f["url"].startswith("https://")) or ("member" in f and "zip" in v)
    assert variants["google"]["zip"].startswith("https://github.com/MindTheGapps/")
    # Google's own setup wizard and big apps stay out: only the services and the Play Store
    targets = " ".join(f["target"] for f in variants["google"]["files"])
    assert "GmsCore" in targets and "Phonesky" in targets and "GoogleServicesFramework" in targets
    assert "SetupWizard" not in targets and "Velvet" not in targets
    # microG's permission files: the privileged ones Android 16 asks for, measured
    perms = (DIR / "privapp-permissions-microg.xml").read_text()
    assert perms.count("<permission ") == 18 and 'package="com.android.vending"' in perms


# --- status ----------------------------------------------------------------------------------------

def test_status_without_a_choice(world, capsys):
    assert world.run("status", "--json") == 0
    answer = json.loads(capsys.readouterr().out)
    assert answer["variant"] == "none" and answer["last"] is None
    assert answer["variants"] == [
        {"id": "microg", "name": "microG", "version": "1", "download": len(world.gms) + len(world.store)},
        {"id": "google", "name": "Google", "version": "2", "download": sum(map(len, world.members.values()))}]


@pytest.mark.parametrize("state, variant", [
    ({"variant": "google", "files": ["x"], "last": "google"}, "google"),
    ({"variant": "other", "files": []}, "none"),
    ({"variant": "microg", "files": "x"}, "none"),
    ([1], "none"),
    ("not json", "none"),
])
def test_status_from_the_state(world, capsys, state, variant):
    world.state.write_text(state if isinstance(state, str) else json.dumps(state))
    world.run("status", "--json")
    answer = json.loads(capsys.readouterr().out)
    assert answer["variant"] == variant
    assert answer["last"] == (state.get("last") if isinstance(state, dict) else None)


# --- switching -------------------------------------------------------------------------------------

def test_microg_goes_into_the_overlay(world, capsys, monkeypatch):
    order = []
    real_put = world.mod.put
    monkeypatch.setattr(world.mod, "put", lambda source, rel: (order.append(rel), real_put(source, rel)))
    world.lxc.write_text("RUNNING\n")
    assert world.run("set", "microg") == 0
    out = capsys.readouterr().out
    assert steps(out) == ["step download", "step stop", "step install"]
    assert f"bytes {len(world.gms) + len(world.store)} {len(world.gms) + len(world.store)}" in out
    # Android was stopped first
    assert world.fake_bin.calls("gdbus")
    assert world.overlay_files() == [
        "etc/hosthals.xml", "etc/permissions/privapp-permissions-microg.xml",
        "priv-app/FakeStore/FakeStore.apk", "priv-app/GmsCore/GmsCore.apk",
        "priv-app/GmsCore/lib/arm64/libone.so", "priv-app/GmsCore/lib/arm64/libtwo.so"]
    assert (world.overlay / "system/priv-app/GmsCore/lib/arm64/libone.so").read_text() == "one"
    # What allows the apps comes before them
    assert order[0] == "system/etc/permissions/privapp-permissions-microg.xml"
    for rel in world.overlay_files():
        assert oct(os.stat(world.overlay / "system" / rel).st_mode & 0o777) == "0o644"
    state = json.loads(world.state.read_text())
    assert state["variant"] == "microg" and state["last"] == "microg" and len(state["files"]) == 5
    assert oct(os.stat(world.state).st_mode & 0o777) == "0o644"
    # The downloads go once they are in Android's system
    assert not world.cache.exists()


def test_google_comes_from_the_zip_by_ranges_and_takes_microgs_place(world, capsys):
    world.user_android("plinius")
    world.user_android("guest")
    world.run("set", "microg")
    capsys.readouterr()
    assert world.run("set", "google") == 0
    out = capsys.readouterr()
    assert steps(out.out) == ["step download", "step stop", "step install", "step data"]
    assert world.overlay_files() == ["etc/hosthals.xml", "product/etc/permissions/privapp-permissions-google.xml",
                                     "product/overlay/GmsOverlay.apk", "product/priv-app/GmsCore/GmsCore.apk"]
    # microG's directories went with its files; the overlay's own stay
    assert "priv-app" not in world.overlay_dirs() and "etc" in world.overlay_dirs()
    # Only ranges of the zip, never all of it (nor the member that is not wanted)
    gets = [r for r in world.requests if r[0] == "GET" and r[1] == ZIP_FINAL]
    assert gets and all(r[2] for r in gets)
    # microG's data went in every user's Android, other apps' stayed
    for name in ("plinius", "guest"):
        data = world.homes[name] / ".local/share/waydroid/data"
        for where in ("data", "user_de/0"):
            assert not (data / where / "com.google.android.gms").exists()
            assert not (data / where / "com.android.vending").exists()
            assert (data / where / "org.example.keep" / "files" / "x").exists()
    assert "the data of com.google.android.gms deleted" in out.err


def test_none_takes_the_variant_out_and_microg_after_google_clears_the_data(world, capsys):
    world.run("set", "google")
    assert world.run("set", "none") == 0
    assert steps(capsys.readouterr().out)[-2:] == ["step stop", "step install"]
    assert world.overlay_files() == ["etc/hosthals.xml"]
    assert world.overlay_dirs() == ["etc"]
    assert json.loads(world.state.read_text()) == {"variant": "none", "files": [], "last": "google"}
    # Google's data may still be in Android (no start since): microG does not get it
    data = world.user_android()
    assert world.run("set", "microg") == 0
    assert "step data" in steps(capsys.readouterr().out)
    assert not (data / "data" / "com.google.android.gms").exists()


def test_the_same_variant_again_keeps_the_data(world, capsys):
    world.run("set", "microg")
    world.run("set", "none")
    data = world.user_android()
    capsys.readouterr()
    assert world.run("set", "microg") == 0
    assert "step data" not in steps(capsys.readouterr().out)
    assert (data / "data" / "com.google.android.gms").exists()


@pytest.mark.parametrize("first", [None, "microg"])
def test_nothing_to_do(world, capsys, first):
    if first:
        world.run("set", first)
    capsys.readouterr()
    assert world.run("set", first or "none") == 6
    assert steps(capsys.readouterr().out) == []


def test_a_checked_download_in_the_cache_is_used_again(world, capsys):
    world.cache.mkdir(parents=True)
    (world.cache / hashlib.sha256(world.gms).hexdigest()).write_bytes(world.gms)
    assert world.run("set", "microg") == 0
    assert ("GET", "https://example.org/gms.apk", None) not in world.requests


def test_a_wrong_file_in_the_cache_is_downloaded_anew(world, capsys):
    world.cache.mkdir(parents=True)
    (world.cache / hashlib.sha256(world.gms).hexdigest()).write_bytes(b"wrong")
    assert world.run("set", "microg") == 0
    assert ("GET", "https://example.org/gms.apk", None) in world.requests


@pytest.mark.parametrize("change, why", [
    (lambda w: w.served.__setitem__("https://example.org/gms.apk", b"other"), "is not the file of the list"),
    (lambda w: w.served.__setitem__("https://example.org/gms.apk", w.gms + b"more"), "is larger than"),
    (lambda w: w.redirect.__setitem__("https://example.org/gms.apk", "http://example.org/gms.apk")
     or w.served.__setitem__("http://example.org/gms.apk", w.gms), "leads to http://"),
])
def test_a_download_that_does_not_match_changes_nothing(world, capsys, change, why):
    change(world)
    world.lxc.write_text("RUNNING\n")
    assert world.run("set", "microg") == 1
    assert why in capsys.readouterr().err
    assert world.overlay_files() == ["etc/hosthals.xml"] and not world.state.exists()
    # Android was not even stopped
    assert not world.fake_bin.calls("gdbus")
    assert not list(world.cache.glob("*.part"))


def test_a_url_that_is_no_https_is_refused(world, capsys):
    world.write_list(lambda v: v[0]["files"][0].__setitem__("url", "http://example.org/gms.apk"))
    assert world.run("set", "microg") == 1
    assert "is no https address" in capsys.readouterr().err


def test_a_server_without_ranges(world, capsys):
    world.no_ranges = True
    assert world.run("set", "google") == 1
    assert "does not answer ranges" in capsys.readouterr().err


def test_a_zip_that_leads_to_plain_http(world, capsys):
    world.redirect[ZIP_URL] = "http://cdn.example.org/gapps.zip"
    world.served["http://cdn.example.org/gapps.zip"] = world.served[ZIP_FINAL]
    assert world.run("set", "google") == 1


@pytest.mark.parametrize("variant", ["microg", "google"])
def test_nothing_to_download(world, capsys, variant):
    world.served = {}
    assert world.run("set", variant) == 4
    assert "cannot download" in capsys.readouterr().err
    assert world.overlay_files() == ["etc/hosthals.xml"]


def test_a_member_missing_in_the_zip(world, capsys):
    world.write_list(lambda v: v[1]["files"].append(dict(v[1]["files"][0], member="system/nope.apk",
                                                         target="system/nope.apk")))
    assert world.run("set", "google") == 4


def test_android_that_does_not_stop(world, capsys, monkeypatch):
    world.run("set", "microg")
    world.lxc.write_text("FROZEN\n")
    monkeypatch.setenv("FAKE_STOP_STICKS", "1")
    capsys.readouterr()
    assert world.run("set", "none") == 1
    assert "Android does not stop" in capsys.readouterr().err
    # microG stays as it was
    assert "priv-app/GmsCore/GmsCore.apk" in world.overlay_files()
    assert json.loads(world.state.read_text())["variant"] == "microg"


def test_a_stop_that_cannot_run(world, capsys, monkeypatch):
    world.lxc.write_text("RUNNING\n")

    def refuse(cmd, **kw):
        if cmd[0] == "gdbus":
            raise OSError("no gdbus")
        return subprocess.CompletedProcess(cmd, 0, "RUNNING\n", "")
    monkeypatch.setattr(world.mod.subprocess, "run", refuse)
    assert world.run("set", "microg") == 1


def test_lxc_info_missing_counts_as_stopped(world, monkeypatch):
    def missing(cmd, **kw):
        raise OSError("no lxc-info")
    monkeypatch.setattr(world.mod.subprocess, "run", missing)
    assert world.mod.container_state() == ""


def test_a_variant_that_cannot_be_put_in_leaves_nothing(world, capsys):
    (world.data / "perm.xml").unlink()
    world.write_list(lambda v: v[0]["files"].append({"local": "perm.xml", "target": "system/priv-app/Z/Z.apk"}))
    assert world.run("set", "microg") == 1
    assert "cannot put microG into Android" in capsys.readouterr().err
    assert world.overlay_files() == ["etc/hosthals.xml"]
    assert json.loads(world.state.read_text())["variant"] == "none"


def test_unsafe_paths(world, capsys):
    world.write_list(lambda v: v[0]["files"].append({"local": "perm.xml", "target": "system/../etc/passwd"}))
    assert world.run("set", "microg") == 1
    assert "a file outside Android's system" in capsys.readouterr().err
    assert not world.mod.safe_target("vendor/x") and not world.mod.safe_target("system")
    # A state that names one is not followed either
    world.mod.remove_files(["system/../../escape", "/etc/passwd"])


def test_data_behind_a_link_is_not_followed(world, tmp_path):
    outside = tmp_path / "outside"
    (outside / "com.google.android.gms").mkdir(parents=True)
    share = world.homes["plinius"] / ".local" / "share" / "waydroid"
    share.mkdir(parents=True)
    (share / "data").symlink_to(outside)
    world.mod.clear_data()
    assert (outside / "com.google.android.gms").exists()


def test_a_data_file_instead_of_a_directory(world):
    data = world.homes["plinius"] / ".local/share/waydroid/data/data"
    data.mkdir(parents=True)
    (data / "com.google.android.gms").write_text("x")
    world.mod.clear_data()
    assert not (data / "com.google.android.gms").exists()


def test_a_home_that_cannot_be_opened(world):
    assert world.mod.delete_below(str(world.tmp / "missing"), ("a",), "b") is False


# --- arguments and the program ---------------------------------------------------------------------

@pytest.mark.parametrize("args", [[], ["status"], ["set"], ["set", "other"], ["set", "microg", "x"]])
def test_bad_arguments(world, capsys, args):
    assert world.run(*args) == 2
    assert "usage:" in capsys.readouterr().err


def test_set_only_as_root(world, capsys, monkeypatch):
    monkeypatch.setattr(world.mod.os, "geteuid", lambda: 1000)
    assert world.run("set", "microg") == 1
    assert "run through pkexec" in capsys.readouterr().err


@pytest.mark.parametrize("content", ["not json", json.dumps({"x": 1}), json.dumps({"variants": [1]})])
def test_a_list_that_cannot_be_read(world, capsys, content):
    (world.tmp / "google.json").write_text(content)
    assert world.run("status", "--json") == 1
    assert "cannot read" in capsys.readouterr().err


def test_runs_as_a_program(tmp_path):
    r = subprocess.run([sys.executable, str(SCRIPT), "status", "--json"], capture_output=True, text=True,
                       env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)})
    # The package's list is not installed here: it says so
    assert r.returncode == 1 and "cannot read" in r.stderr


# --- Android's own updates of the old variant's apps -----------------------------------------------

def user_apps(world, name="plinius"):
    app = world.homes[name] / ".local/share/waydroid/data/app"
    (app / "~~aaa==" / "com.android.vending-xyz==").mkdir(parents=True)
    (app / "~~aaa==" / "com.android.vending-xyz==" / "base.apk").write_bytes(b"apk")
    (app / "~~bbb==" / "org.example.keep-abc==").mkdir(parents=True)
    (app / "~~ccc==" / "com.google.android.gms-1==").mkdir(parents=True)
    (app / "~~ccc==" / "org.example.other-2==").mkdir(parents=True)
    (app / "vmdl123.tmp").mkdir()
    (app / "vmdl123.tmp" / "com.google.android.gms.apk").write_bytes(b"apk")
    (app / "vmdl456.tmp").mkdir()
    (app / "vmdl456.tmp" / "org.example.keep.apk").write_bytes(b"apk")
    (app / "~~ddd==").write_text("not a directory")
    (app / "vmdl789.tmp").write_text("not a directory")
    return app


def test_the_old_variants_updates_go_with_it(world, capsys):
    world.run("set", "google")
    app = user_apps(world)
    guest = user_apps(world, "guest")
    capsys.readouterr()
    assert world.run("set", "none") == 0
    err = capsys.readouterr().err
    for a in (app, guest):
        names = sorted(str(p.relative_to(a)) for p in a.iterdir())
        assert names == ["vmdl456.tmp", "vmdl789.tmp", "~~bbb==", "~~ccc==", "~~ddd=="]
        assert sorted(p.name for p in (a / "~~ccc==").iterdir()) == ["org.example.other-2=="]
    assert "com.android.vending-xyz== deleted" in err and "vmdl123.tmp deleted" in err


def test_without_an_old_variant_no_update_is_touched(world, capsys):
    app = user_apps(world)
    assert world.run("set", "microg") == 0
    assert (app / "~~aaa==" / "com.android.vending-xyz==").exists()


def test_updates_behind_links_are_not_followed(world, tmp_path):
    outside = tmp_path / "outside"
    (outside / "com.android.vending-x==").mkdir(parents=True)
    (outside / "com.android.vending.apk").write_bytes(b"apk")
    app = world.homes["plinius"] / ".local/share/waydroid/data/app"
    app.mkdir(parents=True)
    (app / "~~link==").symlink_to(outside)
    (app / "vmdl1.tmp").symlink_to(outside)
    world.mod.remove_updates(world.mod.PACKAGES)
    assert (outside / "com.android.vending-x==").exists() and (outside / "com.android.vending.apk").exists()
    # Android's app directory itself behind a link: not followed either
    data = world.homes["guest"] / ".local/share/waydroid"
    data.mkdir(parents=True)
    (data / "data").symlink_to(tmp_path / "outside-data")
    world.mod.remove_updates(world.mod.PACKAGES)


def test_an_update_that_cannot_be_deleted_is_told(world, capsys, monkeypatch):
    user_apps(world)

    def refuse(*a, **k):
        raise PermissionError("busy")
    monkeypatch.setattr(world.mod.shutil, "rmtree", refuse)
    world.mod.remove_updates(world.mod.PACKAGES)
    assert "busy" in capsys.readouterr().err


def test_an_emptied_directory_that_cannot_go_stays(world, monkeypatch):
    app = user_apps(world)
    real_rmdir = world.mod.os.rmdir

    def refuse(path, dir_fd=None):
        if path.startswith("~~"):
            raise OSError("in use")
        return real_rmdir(path, dir_fd=dir_fd)
    monkeypatch.setattr(world.mod.os, "rmdir", refuse)
    world.mod.remove_updates(world.mod.PACKAGES)
    assert (app / "~~aaa==").is_dir() and not (app / "~~aaa==" / "com.android.vending-xyz==").exists()

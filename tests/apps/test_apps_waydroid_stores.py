# waydroid-plinius-stores (waydroid-plinius): the app stores in the user's Android, for Settings'
# Android page. waydroid is a stub that keeps Android's packages in a file (status, session
# start, app list/install/remove/intent); an APK of the tests is "APK-<package>", so the stub knows
# what it installs. Downloads come from a stand-in for urlopen, every path is in tmp.

import hashlib
import io
import json
import subprocess
import sys
import time
import urllib.error

import pytest

from conftest import PKG, load_script

DIR = PKG / "waydroid-plinius"
STORES = DIR / "waydroid-plinius-stores"
LIST = DIR / "stores.json"

WAYDROID = r'''
pkgs="$FAKE_DIR/packages"
session="$FAKE_DIR/session"
case "$1 $2" in
"status "*)
	[ -n "$FAKE_STATUS_SILENT" ] && exit 0
	printf 'Session:\t%s\nContainer:\tRUNNING\n' "$(cat "$session" 2>/dev/null || echo STOPPED)"
	;;
"session start")
	[ -z "$FAKE_NO_START" ] && echo RUNNING > "$session"
	;;
"app list")
	[ "$(cat "$session" 2>/dev/null)" = RUNNING ] || exit 0
	[ -n "$FAKE_BOOTING" ] && exit 0
	while read -r p; do [ -n "$p" ] && printf 'Name: %s\npackageName: %s\ncategories:\n' "$p" "$p"; done < "$pkgs"
	;;
"app install")
	[ -n "$FAKE_INSTALL_IGNORED" ] && exit 0
	sed 's/^APK-//' "$3" >> "$pkgs"; echo >> "$pkgs"
	;;
"app remove")
	[ -n "$FAKE_REMOVE_IGNORED" ] && exit 0
	grep -vx -- "$3" "$pkgs" > "$pkgs.new"; mv "$pkgs.new" "$pkgs"
	;;
"app intent")
	exit "${FAKE_INTENT_RC:-0}"
	;;
esac
exit 0
'''


def apk(package):
    return f"APK-{package}".encode()


def store(id, package, default=False, urls=None, content=None):
    data = content if content is not None else apk(package)
    return {"id": id, "name": id.capitalize(), "package": package, "default": default,
            "size": len(apk(package)), "sha256": hashlib.sha256(apk(package)).hexdigest(),
            "urls": urls or [f"https://example.org/{id}.apk"]}, data


class Response(io.BytesIO):
    def __init__(self, data, final):
        super().__init__(data)
        self.final = final

    def geturl(self):
        return self.final

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


class World:
    def __init__(self, tmp, fake_bin, monkeypatch):
        self.tmp, self.fake_bin = tmp, fake_bin
        self.mod = mod = load_script(STORES)
        self.dir = tmp / "android"
        self.dir.mkdir()
        (self.dir / "packages").write_text("org.lineageos.jelly\ncom.android.settings\n")
        self.list = tmp / "stores.json"
        self.served = {}
        self.redirect = {}
        self.fetched = []
        entries = []
        for spec in (("fdroid", "org.fdroid.fdroid", True), ("aurora", "com.aurora.store", True),
                     ("droidify", "com.looker.droidify", False)):
            entry, data = store(*spec)
            entries.append(entry)
            self.served[entry["urls"][0]] = data
        self.write_list(entries, [{"id": "izzy", "name": "IzzyOnDroid", "store": "fdroid",
                                   "uri": "fdroidrepos://apt.example.org/repo?fingerprint=AB"}])
        monkeypatch.setattr(mod, "STORES", str(self.list))
        monkeypatch.setattr(mod, "START_TIMEOUT", 1.5)
        monkeypatch.setattr(mod, "SETTLE_TIMEOUT", 0.3)
        monkeypatch.setattr(mod, "POLL", 0.05)
        real_sleep = time.sleep
        monkeypatch.setattr(mod.time, "sleep", lambda s: real_sleep(min(s, 0.05)))
        monkeypatch.setattr(mod.urllib.request, "urlopen", self.urlopen)
        fake_bin.stub("waydroid", WAYDROID)
        monkeypatch.setenv("PATH", fake_bin.env(isolated=True)["PATH"])
        monkeypatch.setenv("FAKE_DIR", str(self.dir))
        monkeypatch.setenv("HOME", str(tmp / "home"))
        monkeypatch.delenv("XDG_DATA_HOME", raising=False)
        monkeypatch.delenv("XDG_CACHE_HOME", raising=False)
        self.state = tmp / "home" / ".local" / "share" / "waydroid" / "plinius-stores.json"
        self.cache = tmp / "home" / ".cache" / "waydroid-plinius" / "stores"

    def write_list(self, stores, repos=()):
        self.list.write_text(json.dumps({"stores": stores, "repos": list(repos)}))

    def urlopen(self, url, timeout=None):
        self.fetched.append(url)
        if url not in self.served:
            raise urllib.error.URLError("unreachable")
        return Response(self.served[url], self.redirect.get(url, url))

    def running(self, state="RUNNING"):
        (self.dir / "session").write_text(state + "\n")

    def packages(self):
        return [p for p in (self.dir / "packages").read_text().splitlines() if p]

    def calls(self):
        return self.fake_bin.calls("waydroid")

    def run(self, *args):
        return self.mod.main(["waydroid-plinius-stores", *args])


@pytest.fixture
def world(tmp_path, fake_bin, monkeypatch):
    return World(tmp_path, fake_bin, monkeypatch)


def lines(out):
    return [line for line in out.splitlines() if not line.startswith("bytes ")]


def listed(world, capfd, err=None):
    capfd.readouterr()
    assert world.run("list", "--json") == 0
    out = capfd.readouterr()
    if err is not None:
        err.append(out.err)
    return json.loads(out.out)


# --- the package's list ----------------------------------------------------------------------------

def test_the_packaged_list_is_well_formed():
    mod = load_script(STORES)
    stores, repos = mod.load_list(str(LIST))
    data = json.loads(LIST.read_text())
    # Nothing in the package's list is dropped as malformed
    assert len(stores) == len(data["stores"]) and len(repos) == len(data["repos"])
    assert [s["id"] for s in stores if s["default"]] == ["fdroid", "aurora"]
    assert {r["store"] for r in repos} <= {s["id"] for s in stores}
    for s in stores:
        assert all(u.startswith("https://") for u in s["urls"])


def test_malformed_entries_are_skipped(world, capfd):
    good, _ = store("fdroid", "org.fdroid.fdroid")
    bad = [dict(good, id="Bad Id"), dict(good, package="nodot"), dict(good, sha256="xyz"), dict(good, size=0),
           dict(good, urls=["http://example.org/x.apk"]), dict(good, urls=[]), "text"]
    world.write_list([good, *bad], [{"id": "r", "store": "fdroid", "uri": "https://not-a-repo"}, "x"])
    stores, repos = world.mod.load_list()
    assert [s["id"] for s in stores] == ["fdroid"] and repos == []
    assert capfd.readouterr().err.count("skipping a malformed store") == len(bad)


# --- list ------------------------------------------------------------------------------------------

def test_list_asks_android_while_it_runs_and_keeps_the_answer(world, capfd):
    world.running()
    (world.dir / "packages").write_text("com.aurora.store\ncom.android.settings\n")
    answer = listed(world, capfd)
    assert answer["running"] is True
    assert [(s["id"], s["installed"], s["default"]) for s in answer["stores"]] == [
        ("fdroid", False, True), ("aurora", True, True), ("droidify", False, False)]
    assert answer["stores"][1] == {"id": "aurora", "name": "Aurora", "package": "com.aurora.store",
                                   "default": True, "installed": True}
    assert json.loads(world.state.read_text()) == {"packages": ["com.android.settings", "com.aurora.store"]}
    # Android is never started for a list
    assert ["session", "start"] not in world.calls()


def test_list_while_android_is_stopped_tells_what_was_seen_last(world, capfd):
    world.state.parent.mkdir(parents=True)
    world.state.write_text(json.dumps({"packages": ["org.fdroid.fdroid"]}))
    answer = listed(world, capfd)
    assert answer["running"] is False
    assert [s["installed"] for s in answer["stores"]] == [True, False, False]


@pytest.mark.parametrize("state", [None, "not json", json.dumps({"packages": "x"}), json.dumps([1])])
def test_list_without_anything_known(world, capfd, state):
    if state is not None:
        world.state.parent.mkdir(parents=True)
        world.state.write_text(state)
    answer = listed(world, capfd)
    assert [s["installed"] for s in answer["stores"]] == [None, None, None]


def test_list_while_android_boots(world, capfd, monkeypatch):
    world.running()
    monkeypatch.setenv("FAKE_BOOTING", "1")
    answer = listed(world, capfd)
    assert answer["running"] is False and not world.state.exists()


def test_a_status_without_a_session_line_is_not_running(world, capfd, monkeypatch):
    world.running()
    monkeypatch.setenv("FAKE_STATUS_SILENT", "1")
    assert listed(world, capfd)["running"] is False


def test_a_state_that_cannot_be_kept(world, capfd):
    world.running()
    world.state.parent.parent.mkdir(parents=True)
    # Where Android's data would be is a file
    world.state.parent.write_text("")
    err = []
    assert listed(world, capfd, err)["running"] is True
    assert "cannot keep what Android has" in err[0]


# --- install ---------------------------------------------------------------------------------------

def test_install_starts_android_downloads_checks_and_installs(world, capfd):
    assert world.run("install", "fdroid") == 0
    out = capfd.readouterr().out
    assert lines(out) == ["step start", "step download", "step install"]
    assert "bytes 0 21" in out and "bytes 21 21" in out
    assert ["session", "start"] in world.calls()
    assert "org.fdroid.fdroid" in world.packages()
    assert "org.fdroid.fdroid" in json.loads(world.state.read_text())["packages"]
    # Android has its copy: none stays in the cache
    assert list(world.cache.iterdir()) == []
    install = [c for c in world.calls() if c[:2] == ["app", "install"]]
    assert install == [["app", "install", str(world.cache / "fdroid.apk")]]


def test_install_while_android_runs_does_not_start_it(world, capfd):
    world.running()
    assert world.run("install", "droidify") == 0
    assert lines(capfd.readouterr().out) == ["step download", "step install"]
    assert ["session", "start"] not in world.calls()


def test_install_of_a_store_android_has(world, capfd):
    world.running()
    (world.dir / "packages").write_text("org.fdroid.fdroid\n")
    assert world.run("install", "fdroid") == 6
    assert world.fetched == []


def test_install_takes_the_next_address_when_one_fails(world, capfd):
    entry, data = store("fdroid", "org.fdroid.fdroid", urls=["https://down.example.org/a.apk",
                                                              "https://example.org/b.apk"])
    world.write_list([entry])
    world.served = {"https://example.org/b.apk": data}
    world.running()
    assert world.run("install", "fdroid") == 0
    assert world.fetched == ["https://down.example.org/a.apk", "https://example.org/b.apk"]
    assert "down.example.org/a.apk: <urlopen error unreachable>" in capfd.readouterr().err


def test_install_when_nothing_can_be_downloaded(world, capfd):
    world.served = {}
    world.running()
    assert world.run("install", "fdroid") == 4
    assert "org.fdroid.fdroid" not in world.packages()
    assert not (world.cache / "fdroid.apk.part").exists()


@pytest.mark.parametrize("data, why", [
    (b"APK-org.fdroid.fdroiX", "is not the APK of"),
    (b"APK-org.fdroid.fdroid-and-more", "is larger than"),
    (b"APK-org", "is not the APK of"),
])
def test_install_refuses_a_download_that_does_not_match(world, capfd, data, why):
    world.served["https://example.org/fdroid.apk"] = data
    world.running()
    assert world.run("install", "fdroid") == 1
    assert why in capfd.readouterr().err
    assert "org.fdroid.fdroid" not in world.packages()
    assert not (world.cache / "fdroid.apk.part").exists() and not (world.cache / "fdroid.apk").exists()


def test_a_redirect_to_plain_http_is_refused(world, capfd):
    world.redirect["https://example.org/fdroid.apk"] = "http://example.org/fdroid.apk"
    world.running()
    assert world.run("install", "fdroid") == 1
    assert "leads to http://" in capfd.readouterr().err


def test_a_checked_apk_in_the_cache_is_used_again(world, capfd):
    world.cache.mkdir(parents=True)
    (world.cache / "fdroid.apk").write_bytes(apk("org.fdroid.fdroid"))
    world.running()
    assert world.run("install", "fdroid") == 0
    assert world.fetched == []


def test_a_wrong_apk_in_the_cache_is_downloaded_anew(world, capfd):
    world.cache.mkdir(parents=True)
    (world.cache / "fdroid.apk").write_bytes(b"APK-org.fdroid.fdroiX")
    world.running()
    assert world.run("install", "fdroid") == 0
    assert world.fetched == ["https://example.org/fdroid.apk"]


def test_install_when_android_does_not_start(world, capfd, monkeypatch):
    monkeypatch.setenv("FAKE_NO_START", "1")
    assert world.run("install", "fdroid") == 5
    assert "Android did not start" in capfd.readouterr().err
    assert world.fetched == []


def test_install_when_the_session_cannot_be_started(world, capfd, monkeypatch):
    def refuse(*a, **k):
        raise OSError("no waydroid")
    monkeypatch.setattr(world.mod.subprocess, "Popen", refuse)
    assert world.run("install", "fdroid") == 5
    assert "cannot start Android: no waydroid" in capfd.readouterr().err


def test_install_that_android_does_not_take(world, capfd, monkeypatch):
    world.running()
    monkeypatch.setenv("FAKE_INSTALL_IGNORED", "1")
    assert world.run("install", "fdroid") == 1
    assert "Android did not take Fdroid" in capfd.readouterr().err


# --- remove ----------------------------------------------------------------------------------------

def test_remove_takes_the_store_out(world, capfd):
    (world.dir / "packages").write_text("org.fdroid.fdroid\ncom.android.settings\n")
    assert world.run("remove", "fdroid") == 0
    assert lines(capfd.readouterr().out) == ["step start", "step remove"]
    assert world.packages() == ["com.android.settings"]
    assert ["app", "remove", "org.fdroid.fdroid"] in world.calls()
    assert json.loads(world.state.read_text()) == {"packages": ["com.android.settings"]}


def test_remove_of_a_store_android_does_not_have(world, capfd):
    world.running()
    assert world.run("remove", "fdroid") == 6
    assert not any(c[:2] == ["app", "remove"] for c in world.calls())


def test_remove_that_android_does_not_do(world, capfd, monkeypatch):
    world.running()
    (world.dir / "packages").write_text("org.fdroid.fdroid\n")
    monkeypatch.setenv("FAKE_REMOVE_IGNORED", "1")
    assert world.run("remove", "fdroid") == 1
    assert "Android did not remove Fdroid" in capfd.readouterr().err


def test_remove_when_android_does_not_start(world, capfd, monkeypatch):
    monkeypatch.setenv("FAKE_NO_START", "1")
    assert world.run("remove", "fdroid") == 5


# --- defaults --------------------------------------------------------------------------------------

def test_defaults_install_the_default_stores(world, capfd):
    assert world.run("defaults") == 0
    out = capfd.readouterr().out
    # One step for Settings; the downloads' bytes come through
    assert lines(out) == ["step stores"]
    assert "bytes 20 20" in out
    assert {"org.fdroid.fdroid", "com.aurora.store"} <= set(world.packages())
    assert "com.looker.droidify" not in world.packages()


def test_defaults_leave_what_is_there(world, capfd):
    world.running()
    (world.dir / "packages").write_text("org.fdroid.fdroid\ncom.aurora.store\n")
    assert world.run("defaults") == 6
    assert world.fetched == []


def test_defaults_go_on_after_a_store_that_fails(world, capfd):
    del world.served["https://example.org/fdroid.apk"]
    assert world.run("defaults") == 4
    assert "com.aurora.store" in world.packages()


def test_defaults_tell_the_first_failure(world, capfd, monkeypatch):
    world.served["https://example.org/fdroid.apk"] = b"APK-wrong"
    del world.served["https://example.org/aurora.apk"]
    assert world.run("defaults") == 1


def test_defaults_when_android_does_not_start(world, capfd, monkeypatch):
    monkeypatch.setenv("FAKE_NO_START", "1")
    assert world.run("defaults") == 5


# --- a catalog for a store -------------------------------------------------------------------------

def test_repo_asks_the_store_to_add_the_catalog(world, capfd):
    world.running()
    (world.dir / "packages").write_text("org.fdroid.fdroid\n")
    assert world.run("repo", "izzy") == 0
    assert ["app", "intent", "android.intent.action.VIEW",
            "fdroidrepos://apt.example.org/repo?fingerprint=AB"] in world.calls()


def test_repo_without_its_store(world, capfd):
    world.running()
    assert world.run("repo", "izzy") == 1
    assert "Fdroid is not in Android" in capfd.readouterr().err


def test_repo_whose_store_does_not_answer(world, capfd, monkeypatch):
    world.running()
    (world.dir / "packages").write_text("org.fdroid.fdroid\n")
    monkeypatch.setenv("FAKE_INTENT_RC", "1")
    assert world.run("repo", "izzy") == 1


def test_repo_when_android_does_not_start(world, capfd, monkeypatch):
    monkeypatch.setenv("FAKE_NO_START", "1")
    assert world.run("repo", "izzy") == 5


def test_repo_of_a_store_not_in_the_list(world, capfd):
    entry, _ = store("aurora", "com.aurora.store")
    world.write_list([entry], [{"id": "izzy", "store": "fdroid", "uri": "fdroidrepos://x"}])
    assert world.run("repo", "izzy") == 1
    assert "no store fdroid for izzy" in capfd.readouterr().err


# --- arguments and the program ---------------------------------------------------------------------

@pytest.mark.parametrize("args", [[], ["list"], ["install"], ["install", "nope"], ["remove", "fdroid", "x"],
                                  ["repo", "nope"], ["defaults", "x"]])
def test_bad_arguments(world, capfd, args):
    assert world.run(*args) == 2
    assert "usage:" in capfd.readouterr().err


def test_a_list_that_cannot_be_read(world, capfd):
    world.list.write_text("not json")
    assert world.run("list", "--json") == 1
    assert "cannot read" in capfd.readouterr().err


def test_waydroid_missing_or_hanging(world, monkeypatch):
    def missing(*a, **k):
        raise OSError("no such file")
    monkeypatch.setattr(world.mod.subprocess, "run", missing)
    assert world.mod.waydroid("status") == (127, "")

    def hangs(*a, **k):
        raise subprocess.TimeoutExpired("waydroid", 1)
    monkeypatch.setattr(world.mod.subprocess, "run", hangs)
    assert world.mod.waydroid("status") == (124, "")


def test_the_data_and_cache_homes_follow_xdg(world, monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    assert world.mod.state_file() == str(tmp_path / "data" / "waydroid" / "plinius-stores.json")
    assert world.mod.cache_dir() == str(tmp_path / "cache" / "waydroid-plinius" / "stores")


def test_runs_as_a_program(tmp_path):
    r = subprocess.run([sys.executable, str(STORES), "nonsense"], capture_output=True, text=True,
                       env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)})
    # The package's list is not installed here: it says so
    assert r.returncode in (1, 2)
    assert "waydroid-plinius-stores" in r.stderr or "usage:" in r.stderr


# --- start -----------------------------------------------------------------------------------------

def test_start_brings_android_up(world, capfd):
    assert world.run("start") == 0
    assert ["session", "start"] in world.calls()


def test_start_when_android_does_not_come(world, capfd, monkeypatch):
    monkeypatch.setenv("FAKE_NO_START", "1")
    assert world.run("start") == 5

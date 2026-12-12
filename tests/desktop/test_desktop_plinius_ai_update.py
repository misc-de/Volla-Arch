# plinius-ai: system updates by voice. "Gibt es Updates?" asks plinius-software (--updates-json), "Welche?" names
# them, "Bitte installieren" runs plinius-pkg upgrade through pkexec, and the restart the update needs (apps, Phosh,
# the phone) is offered once it is done. plinius-software, pacman, pkexec, logind and the speech are faked.

import json
import os
import stat
import threading
import time
import types

import pytest
from gi.repository import Gio, GLib

from conftest import PKG
from desktop_fakes import FakeGLib, Proxy, Stub, load_gui

DIR = PKG / "plinius-ai"
SCRIPT = DIR / "plinius-ai-assistant.py"
EVOLUTION = ("EDataServer", "EBook", "EBookContacts", "ECal", "ICalGLib")
FOUND = {"code": 0, "packages": [["gnome-control-center-plinius", "51.2.1-45", "51.2.1-46"],
                                 ["muga", "0.5.22-3", "0.5.24-1"], ["plinius-software", "0.12-37", "0.12-38"],
                                 ["glibc", "2.44-1", "2.44-2"]],
         "flatpaks": [], "last_check": "today at 08:24", "repo_warning": None, "held": None}
NAMES = {"org.gnome.Settings.desktop": "Einstellungen", "io.github.muga.desktop": "Muga",
         "org.plinius.Software.desktop": "Software", "org.example.Notes.desktop": "Notes"}


@pytest.fixture
def ai(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    mod = load_gui(SCRIPT, "plinius_ai_assistant", fakes=EVOLUTION, Gio=Proxy(Gio, bus_get_sync=lambda *a: Stub()))
    mod.first_weekday = lambda: 0  # weeks from Monday, whatever this computer's formats
    mod.forget()
    mod.UPDATE.update(running=False, level=None, apps=[])
    monkeypatch.setattr(mod, "log", lambda e: None)
    monkeypatch.setattr(mod, "locked", lambda: False)
    return mod


class Rnd:
    def __init__(self, locked=False):
        self.raw2, self.locked = None, locked
        self.silent, self.listen = False, 0


@pytest.fixture
def check(ai, monkeypatch):
    """plinius-software's answer, and the names of the packages' apps."""
    state = {"found": json.loads(json.dumps(FOUND)), "asked": 0}

    def update_check():
        state["asked"] += 1
        return state["found"]
    monkeypatch.setattr(ai, "update_check", update_check)
    monkeypatch.setattr(ai, "update_names", lambda found: ["Einstellungen", "Muga", "Software", "glibc"]
                        [:len(found["packages"]) + len(found["flatpaks"])])
    return state


@pytest.fixture
def installs(ai, monkeypatch):
    started = []
    monkeypatch.setattr(ai, "run_upgrade", lambda f, lang: started.append((f, lang)))
    return started


# --- the rule ---------------------------------------------------------------------------------------------
@pytest.mark.parametrize("text, model", [
    ("Gibt es Systemupdates?", "question"),
    ("Gibt es Updates?", "other"),
    ("Gibt's neue Updates?", "question"),
    ("Gibt es System-Updates?", "setting"),
    ("Sind Aktualisierungen da?", "question"),
    ("Installier die Updates", "setting"),
    ("Bitte die Updates installieren", "other"),
    ("Aktualisiere das System", "setting"),
    ("Are there any updates?", "question"),
    ("Update the phone", "setting"),
    ("Y a-t-il des mises à jour ?", "question"),
    ("¿Hay actualizaciones?", "question"),
    ("Starte das Telefon neu", "setting"),
    ("Neustart", "other"),
    ("Starte neu", "other"),
    ("Starte Phosh neu", "app"),
    ("Restart the phone", "setting"),
    ("Redémarre le téléphone", "other"),
    ("Reinicia el móvil", "setting"),
    ("Muss ich das Handy neu starten?", "question"),
])
def test_updates_and_restarts_by_rule(ai, text, model):
    assert ai.rules(text, model) == "update"


@pytest.mark.parametrize("text, model, intent", [
    ("Starte das Lied neu", "music", "music"),
    ("Starte den Timer neu mit fünf Minuten", "timer", "timer"),
    ("Schreib Anna, dass die Updates da sind", "message", "message"),
    ("Gibt's was Neues?", "question", "news"),
    ("Gibt es neue Folgen bei meinen Podcasts?", "music", "music"),
    ("Aktualisiere das Wetter für Berlin", "question", "weather"),
    ("Trag morgen Updates einspielen ein", "calendar", "calendar"),
    ("Wie spät ist es?", "time", "time"),
])
def test_other_requests_stay_what_they_are(ai, text, model, intent):
    assert ai.rules(text, model) == intent


def test_updates_are_nobodys_data_and_logged(ai):
    assert "update" in ai.LOCKED_OK and "update" in ai.LOGGED_TEXT and "update" not in ai.PERSONAL


# --- asking ------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("f, n, said", [
    (False, 4, "Ja, 4 Stück."),
    (True, 4, "Ja, es gibt 4 Updates."),
    (False, 1, "Ja, eins."),
    (True, 1, "Ja, es gibt ein Update."),
])
def test_how_many(ai, check, f, n, said):
    check["found"]["packages"] = check["found"]["packages"][:n]
    rnd = Rnd()
    assert ai.do_update("Gibt es Systemupdates?", f, "de", rnd) == said
    assert ai.context().kind == "updates" and len(ai.context().items) == n
    assert rnd.listen == ai.FOLLOW_LISTEN


@pytest.mark.parametrize("lang, said", [
    ("en", "Yes, 4 updates."), ("fr", "Oui, 4 mises à jour."), ("es", "Sí, 4 actualizaciones."),
])
def test_how_many_in_other_languages(ai, check, lang, said):
    assert ai.do_update("updates", False, lang, Rnd()) == said


def test_one_in_other_languages(ai, check):
    check["found"]["packages"] = check["found"]["packages"][:1]
    assert [ai.do_update("updates", False, lang, Rnd()) for lang in ("en", "fr", "es")] == [
        "Yes, one update.", "Oui, une mise à jour.", "Sí, una actualización."]


def test_flatpak_apps_count_too(ai, check):
    check["found"]["packages"] = check["found"]["packages"][:1]
    check["found"]["flatpaks"] = [["org.example.Notes", "2.0", "flathub"]]
    assert ai.do_update("Gibt es Updates?", False, "de", Rnd()) == "Ja, 2 Stück."


def test_which_at_once(ai, check):
    assert ai.do_update("Welche Updates gibt es?", False, "de", Rnd()) == "Einstellungen, Muga, Software und glibc."


@pytest.mark.parametrize("f, lang, said", [
    (False, "de", "Nein, alles aktuell."),
    (True, "de", "Nein, das System ist auf dem neuesten Stand."),
    (False, "en", "No, everything is up to date."),
    (False, "fr", "Non, tout est à jour."),
    (False, "es", "No, todo al día."),
])
def test_none(ai, check, f, lang, said):
    check["found"].update(code=2, packages=[])
    assert ai.do_update("Gibt es Updates?", f, lang, Rnd()) == said
    assert ai.context() is None


def test_none_while_a_system_update_is_tested(ai, check):
    check["found"].update(code=2, packages=[], held={"days": 1})
    assert ai.do_update("Gibt es Updates?", False, "de", Rnd()) == \
        "Nein, alles aktuell. Ein Systemupdate wird noch getestet, das kommt von selbst."
    assert ai.do_update("Any updates?", False, "en", Rnd()).endswith("will come by itself.")


@pytest.mark.parametrize("f, lang, said", [
    (False, "de", "Ich konnte nicht nachschauen. Bist du online?"),
    (True, "de", "Ich konnte nicht nach Updates schauen. Ist das Telefon online?"),
    (False, "en", "I couldn't check for updates. Is the phone online?"),
    (False, "fr", "Je n'ai pas pu chercher de mises à jour. Le téléphone est-il en ligne ?"),
    (True, "es", "No he podido buscar actualizaciones. ¿Está el teléfono conectado?"),
])
def test_no_check(ai, check, f, lang, said):
    check["found"] = None
    assert ai.do_update("Gibt es Updates?", f, lang, Rnd()) == said


def test_while_installing_nothing_is_checked(ai, check):
    ai.UPDATE["running"] = True
    assert ai.do_update("Gibt es Updates?", False, "de", Rnd()) == "Die Updates laufen noch."
    assert ai.do_update("Are there updates?", True, "en", Rnd()) == "The updates are being installed."
    assert check["asked"] == 0


def test_asked_whether_installed_is_no_install(ai, check, installs):
    assert ai.do_update("Wurden die Updates installiert?", False, "de", Rnd()) == "Ja, 4 Stück."
    assert ai.do_update("Are the updates installed?", False, "en", Rnd()) == "Yes, 4 updates."
    assert installs == []


# --- installing --------------------------------------------------------------------------------------------
@pytest.mark.parametrize("text, lang, said", [
    ("Installier die Updates", "de", "Die Updates werden installiert."),
    ("Bitte die Updates installieren", "de", "Die Updates werden installiert."),
    ("Install the updates", "en", "Installing the updates."),
    ("Installe les mises à jour", "fr", "J'installe les mises à jour."),
    ("Instala las actualizaciones", "es", "Instalo las actualizaciones."),
])
def test_install_at_once(ai, check, installs, text, lang, said):
    reply = ai.do_update(text, False, lang, Rnd())
    assert isinstance(reply, ai.SpeakThen) and reply == said
    assert installs == []  # only once it is said: the PIN dialog comes after the words
    reply.then()
    assert installs == [(False, lang)]


def test_install_with_nothing_to_install(ai, check, installs):
    check["found"].update(code=2, packages=[])
    assert ai.do_update("Installier die Updates", False, "de", Rnd()) == "Nein, alles aktuell."
    assert installs == []


def test_install_waits_for_unlocking(ai, check, installs):
    assert ai.do_update("Installier die Updates", False, "de", Rnd(locked=True)) == "Entsperr erst mal das Handy."
    assert check["asked"] == 0 and installs == []


def test_the_lock_is_asked_without_a_round(ai, check, monkeypatch):
    monkeypatch.setattr(ai, "locked", lambda: True)
    rnd = types.SimpleNamespace(silent=False, listen=0)
    assert ai.do_update("Install the updates", False, "en", rnd) == "Please unlock the phone first."


# --- follow-ups --------------------------------------------------------------------------------------------
def asked(ai, check, n=4, lang="de"):
    check["found"]["packages"] = (check["found"]["packages"] * 3)[:n]
    ai.do_update("Gibt es Updates?", False, lang, Rnd())
    return ai.context()


@pytest.mark.parametrize("text", ["Welche?", "Welche sind das?", "Zähl sie auf", "Was für welche?"])
def test_which(ai, check, text):
    ctx = asked(ai, check)
    rnd = Rnd()
    assert ai.follow_up(ctx, text, False, "de", rnd) == "Einstellungen, Muga, Software und glibc."
    assert rnd.listen == ai.FOLLOW_LISTEN and ai.context() is ctx


def test_which_in_english(ai, check):
    ctx = asked(ai, check, lang="en")
    assert ai.follow_up(ctx, "Which ones?", False, "en", Rnd()) == "Einstellungen, Muga, Software and glibc."


def test_many_are_counted(ai, check, monkeypatch):
    ctx = asked(ai, check)
    ctx.items = [f"Paket {i}" for i in range(1, 41)]
    assert ai.follow_up(ctx, "Welche?", False, "de", Rnd()) == \
        "Paket 1, Paket 2, Paket 3, Paket 4, Paket 5 und 35 weitere."
    assert ai.follow_up(ctx, "Which?", False, "en", Rnd()).endswith("Paket 5 and 35 more.")
    assert ai.follow_up(ctx, "Lesquelles ?", False, "fr", Rnd()).endswith(" et 35 autres.")
    assert ai.follow_up(ctx, "¿Cuáles?", False, "es", Rnd()).endswith(" y 35 más.")
    assert ai.say_updates(ctx.items, "nl").endswith(" and 35 more.")
    assert ai.say_updates(ctx.items[:6], "de") == "Paket 1, Paket 2, Paket 3, Paket 4, Paket 5 und Paket 6."


@pytest.mark.parametrize("text", ["Bitte installieren", "Installier sie", "Ja, installieren", "Mach sie drauf",
                                  "Spiel sie ein", "Install them", "Go ahead"])
def test_install_after_asking(ai, check, installs, text):
    ctx = asked(ai, check)
    reply = ai.follow_up(ctx, text, False, "de", Rnd())
    assert reply == "Die Updates werden installiert."
    reply.then()
    assert installs == [(False, "de")] and ai.context() is None
    assert check["asked"] == 1  # what was found is installed, not looked for again


def test_install_after_asking_on_the_locked_phone(ai, check, installs):
    ctx = asked(ai, check)
    assert ai.follow_up(ctx, "Bitte installieren", True, "de", Rnd(locked=True)) == \
        "Bitte entsperren Sie zuerst das Telefon."
    assert installs == []


def test_install_after_asking_while_one_runs(ai, check, installs):
    ctx = asked(ai, check)
    ai.UPDATE["running"] = True
    assert ai.follow_up(ctx, "Bitte installieren", False, "de", Rnd()) == "Die Updates laufen noch."


@pytest.mark.parametrize("text", ["Mach das Licht an", "Spiel was von Nena", "Starte das Telefon neu",
                                  "Wie wird das Wetter morgen in Berlin und übermorgen in Hamburg und danach",
                                  "Hotspot an", "Danke dir"])
def test_anything_else_is_a_new_request(ai, check, text):
    ctx = asked(ai, check)
    assert ai.follow_up(ctx, text, False, "de", Rnd()) is None


def test_the_locked_phone_keeps_what_was_found(ai, check, monkeypatch):
    asked(ai, check)
    monkeypatch.setattr(ai, "locked", lambda: True)
    r = ai.Round.__new__(ai.Round)
    r.prefs, r.raw2, r.silent, r.listen = dict(ai.PREFS), None, False, 0
    _f, _lang, reply = r.follow("Welche?", True)
    assert reply == "Einstellungen, Muga, Software und glibc."
    ai.remember(None, "events", [], "de")
    assert r.follow("Welche?", True) is None and ai.context() is None  # anything else is personal


# --- the names said ----------------------------------------------------------------------------------------
def test_names_from_the_apps_packages_bring(ai, monkeypatch):
    ran = []

    def run(args, **kw):
        ran.append(args)
        return types.SimpleNamespace(stdout="gnome-control-center-plinius /usr/share/applications/\n"
                                            "gnome-control-center-plinius /usr/share/applications/gnome-wifi-panel.desktop\n"
                                            "gnome-control-center-plinius /usr/share/applications/org.gnome.Settings.desktop\n"
                                            "muga /usr/share/applications/io.github.muga.desktop\n"
                                            "muga /usr/bin/muga\n"
                                            "plinius-software /usr/share/applications/org.plinius.Software.desktop\n")
    monkeypatch.setattr(ai.subprocess, "run", run)
    monkeypatch.setattr(ai, "app_name", lambda ids: next((NAMES[i] for i in ids if i in NAMES), None))
    found = {"packages": [["glibc", "1", "2"], ["phosh-plinius", "1", "2"], ["gnome-control-center-plinius", "1", "2"],
                          ["muga", "1", "2"], ["plinius-software", "1", "2"], ["muga-data", "1", "2"],
                          ["Android 16 (LineageOS 23.2)", "23.2-1", "23.2-2"]],
             "flatpaks": [["org.example.Notes", "2", "flathub"], ["org.example.Muga", "1", "flathub"],
                          ["org.example.Unknown", "1", "flathub"]]}
    assert ai.update_names(found) == ["Einstellungen", "Muga", "Software", "Notes", "Unknown", "glibc", "phosh",
                                      "muga data", "Android 16 (LineageOS 23.2)"]
    assert ran[0][:3] == ["pacman", "-Ql", "--"] and "Android 16 (LineageOS 23.2)" not in ran[0]


def test_names_without_pacman(ai, monkeypatch):
    def run(args, **kw):
        raise OSError("no pacman")
    monkeypatch.setattr(ai.subprocess, "run", run)
    monkeypatch.setattr(ai, "app_name", lambda ids: None)
    assert ai.update_names({"packages": [["gnome-calls-plinius", "1", "2"]], "flatpaks": None}) == ["gnome calls"]
    assert ai.update_names({"packages": [["Android 16", "1", "2"]]}) == ["Android 16"]


def test_app_name_from_the_launcher(ai, monkeypatch):
    class Info:
        def __init__(self, name, show):
            self.name, self.show = name, show

        def should_show(self):
            return self.show

        def get_name(self):
            return self.name
    apps = {"hidden.desktop": Info("Hidden", False), "shown.desktop": Info("Shown", True)}

    def new(desktop_id):
        if desktop_id == "broken.desktop":
            raise TypeError("not a launcher")
        return apps.get(desktop_id)
    monkeypatch.setattr(ai, "Gio", Proxy(Gio, DesktopAppInfo=types.SimpleNamespace(new=new)))
    assert ai.app_name(["broken.desktop", "missing.desktop", "hidden.desktop", "shown.desktop"]) == "Shown"
    assert ai.app_name(["hidden.desktop"]) is None


@pytest.mark.parametrize("pkg, said", [
    ("gnome-control-center-plinius", "gnome control center"), ("plinius-ai", "plinius ai"),
    ("python_foo", "python foo"), ("Android 16 (LineageOS 23.2)", "Android 16 (LineageOS 23.2)"),
])
def test_spoken_package(ai, pkg, said):
    assert ai.spoken_package(pkg) == said


# --- the check ---------------------------------------------------------------------------------------------
def fake_software(tmp_path, body):
    path = tmp_path / "plinius-software"
    path.write_text("#!/bin/sh\n" + body + "\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return str(path)


def test_the_check_asks_plinius_software(ai, tmp_path, monkeypatch):
    monkeypatch.setattr(ai, "SOFTWARE", fake_software(tmp_path, f"[ \"$1\" = --updates-json ] || exit 9\n"
                                                                f"echo '{json.dumps(FOUND)}'"))
    assert ai.update_check() == FOUND and ai.WORK == []


@pytest.mark.parametrize("body", ["echo '{\"code\": 1, \"packages\": []}'", "echo 'not json'", "echo '[1]'",
                                  "exit 3"])
def test_a_failed_check(ai, tmp_path, monkeypatch, body):
    monkeypatch.setattr(ai, "SOFTWARE", fake_software(tmp_path, body))
    assert ai.update_check() is None


def test_no_plinius_software(ai, tmp_path, monkeypatch):
    monkeypatch.setattr(ai, "SOFTWARE", str(tmp_path / "missing"))
    assert ai.update_check() is None and ai.WORK == []


def test_a_check_that_hangs(ai, tmp_path, monkeypatch):
    monkeypatch.setattr(ai, "SOFTWARE", fake_software(tmp_path, "exec sleep 30"))
    start = time.monotonic()
    assert ai.update_check(timeout=0.3) is None
    assert time.monotonic() - start < 10


def test_the_button_during_the_check(ai, tmp_path, monkeypatch):
    monkeypatch.setattr(ai, "SOFTWARE", fake_software(tmp_path, "exec sleep 30"))

    def press():
        if not ai.WORK:
            return True
        ai.cancel_work()
        return False
    GLib.timeout_add(50, press)
    start = time.monotonic()
    with pytest.raises(ai.Cancelled):
        ai.update_check()
    assert time.monotonic() - start < 10 and ai.WORK == []


def test_in_thread(ai):
    assert ai.in_thread(lambda: 42) == 42
    with pytest.raises(KeyError):
        ai.in_thread(lambda: {}["x"])
    assert ai.WORK == []


def test_the_button_before_the_work_can_be_stopped(ai):
    gate = threading.Event()
    GLib.timeout_add(20, lambda: ai.cancel_work() or False)
    with pytest.raises(ai.Cancelled):
        ai.in_thread(gate.wait)  # nothing to stop: the work goes on by itself, unheard
    gate.set()


# --- the installation --------------------------------------------------------------------------------------
@pytest.fixture
def spoken(ai, monkeypatch):
    """What is announced; the main loop is the hand-driven one."""
    said = []
    glib = FakeGLib()
    monkeypatch.setattr(ai, "GLib", glib)
    monkeypatch.setattr(ai, "record", lambda kind, text="": None)
    monkeypatch.setattr(ai, "speak", lambda text, lang, then=None: said.append((text, then)))
    monkeypatch.setattr(ai, "CURRENT", None)
    monkeypatch.setattr(ai, "SPEAKING", None)
    return types.SimpleNamespace(said=said, glib=glib)


class FakeProcess:
    made = []

    def __init__(self, argv, flags, code=0, exited=True, error=False):
        self.argv, self.flags, self.code, self.exited, self.error = argv, flags, code, exited, error
        FakeProcess.made.append(self)

    def wait_async(self, cancellable, done):
        self.done = done

    def wait_finish(self, res):
        if self.error:
            raise GLib.Error("gone")
        return True

    def get_if_exited(self):
        return self.exited

    def get_exit_status(self):
        return self.code


@pytest.fixture
def pkexec(ai, monkeypatch):
    FakeProcess.made = []
    result = {}

    def new(argv, flags):
        if result.get("refuse"):
            raise GLib.Error("no pkexec")
        return FakeProcess(argv, flags, **result.get("kw", {}))
    monkeypatch.setattr(ai, "Gio", Proxy(Gio, Subprocess=types.SimpleNamespace(new=new), bus_get_sync=lambda *a: Stub()))
    done = []
    monkeypatch.setattr(ai, "upgrade_done", lambda code, f, lang: done.append((code, f, lang)))
    return types.SimpleNamespace(result=result, done=done)


def test_the_upgrade_runs_through_pkexec(ai, pkexec):
    ai.run_upgrade(False, "de")
    p, = FakeProcess.made
    assert p.argv == ["pkexec", "/usr/lib/plinius-software/plinius-pkg", "upgrade"]
    assert p.flags == Gio.SubprocessFlags.STDOUT_SILENCE | Gio.SubprocessFlags.STDERR_SILENCE
    assert ai.UPDATE["running"] and pkexec.done == []
    p.code = 7
    p.done(p, None)
    assert pkexec.done == [(7, False, "de")]


@pytest.mark.parametrize("kw", [{"exited": False}, {"error": True}])
def test_an_upgrade_killed(ai, pkexec, kw):
    pkexec.result["kw"] = kw
    ai.run_upgrade(True, "en")
    p, = FakeProcess.made
    p.done(p, None)
    assert pkexec.done == [(1, True, "en")]


def test_no_pkexec(ai, pkexec):
    pkexec.result["refuse"] = True
    ai.run_upgrade(False, "de")
    assert pkexec.done == [(1, False, "de")]


@pytest.mark.parametrize("code, lang, said", [
    (126, "de", "Abgebrochen, es wurde nichts installiert."),
    (127, "en", "Cancelled, nothing was installed."),
    (6, "de", "Da war nichts zu installieren."),
    (6, "fr", "Il n'y avait rien à installer."),
    (9, "de", "Da läuft schon eine Installation."),
    (9, "es", "Ya hay otra instalación en marcha."),
    (10, "de", "Der Akku ist zu schwach, häng das Handy ans Ladegerät."),
    (10, "en", "The battery is too low. Please connect the charger."),
    (12, "de", "Die Updates ließen sich nicht überprüfen, es wurde nichts installiert."),
    (1, "de", "Die Installation hat nicht geklappt. Versuch es in den Einstellungen unter Updates."),
    (4, "fr", "L'installation a échoué. Essayez dans Paramètres, Mises à jour."),
])
def test_an_upgrade_that_did_not_install(ai, spoken, code, lang, said):
    ai.UPDATE["running"] = True
    ai.upgrade_done(code, False, lang)
    assert spoken.said == [(said, None)] and not ai.UPDATE["running"]


@pytest.fixture
def result(ai, tmp_path, monkeypatch):
    path = tmp_path / "restart.json"
    monkeypatch.setattr(ai, "RESTART_RESULT", str(path))
    monkeypatch.setattr(ai, "app_name", lambda ids: next((NAMES[i] for i in ids if i in NAMES), None))

    def write(data):
        path.write_text(data if isinstance(data, str) else json.dumps(data))
    return write


def app(app_id, uid=None):
    return {"id": app_id, "unit": f"app-{app_id}.scope", "uid": os.getuid() if uid is None else uid, "desktop": ""}


@pytest.mark.parametrize("code", [0, 7, 13])
def test_installed_and_nothing_to_restart(ai, spoken, result, code):
    result({"level": "none", "apps": [], "units": [], "reboot": []})
    ai.UPDATE["running"] = True
    ai.upgrade_done(code, False, "de")
    assert spoken.said == [("Die Updates sind drauf.", None)] and ai.UPDATE["level"] is None


def test_installed_and_only_other_users_apps(ai, spoken, result):
    result({"level": "apps", "apps": [app("org.gnome.Settings", uid=os.getuid() + 1)]})
    ai.upgrade_done(0, True, "en")
    assert spoken.said == [("The updates are installed.", None)]


@pytest.mark.parametrize("level, apps, f, lang, said", [
    ("apps", ["io.github.muga", "org.gnome.Settings", "io.github.muga"], False, "de",
     "Die Updates sind drauf. Dafür müssen Muga und Einstellungen neu starten. Jetzt?"),
    ("apps", ["io.github.muga"], True, "de", "Die Updates sind installiert. Dafür muss Muga neu starten. Jetzt neu starten?"),
    ("apps", ["org.example.Gone"], False, "en", "The updates are installed. org.example.Gone must restart for them. Restart now?"),
    ("apps", ["io.github.muga"], False, "fr",
     "Les mises à jour sont installées. Muga doit redémarrer pour cela. Redémarrer maintenant ?"),
    ("apps", ["io.github.muga", "org.gnome.Settings"], False, "fr",
     "Les mises à jour sont installées. Muga et Einstellungen doivent redémarrer pour cela. Redémarrer maintenant ?"),
    ("apps", ["io.github.muga"], False, "es", "Las actualizaciones están instaladas. Muga tiene que reiniciarse. ¿Ahora?"),
    ("apps", ["io.github.muga", "org.gnome.Settings"], True, "es",
     "Las actualizaciones están instaladas. Muga y Einstellungen tienen que reiniciarse. ¿Reinicio ahora?"),
    ("ui", [], False, "de", "Die Updates sind drauf. Phosh muss dafür neu starten, das Handy sperrt sich dabei. Jetzt?"),
    ("ui", [], True, "en", "The updates are installed. Phosh must restart for them; the phone locks. Restart now?"),
    ("ui", [], False, "fr", "Les mises à jour sont installées. Phosh doit redémarrer pour cela, le téléphone se "
                            "verrouille. Redémarrer maintenant ?"),
    ("ui", [], True, "es", "Las actualizaciones están instaladas. Phosh tiene que reiniciarse y el teléfono se "
                           "bloqueará. ¿Reinicio ahora?"),
    ("reboot", [], False, "de", "Die Updates sind drauf. Das Handy muss dafür neu starten. Jetzt?"),
    ("reboot", [], True, "de", "Die Updates sind installiert. Dafür muss das Telefon neu starten. Jetzt neu starten?"),
    ("reboot", [], False, "fr", "Les mises à jour sont installées. Le téléphone doit redémarrer pour cela. "
                                "Redémarrer maintenant ?"),
    ("reboot", [], False, "es", "Las actualizaciones están instaladas. El móvil tiene que reiniciarse. ¿Ahora?"),
])
def test_installed_asks_for_the_restart(ai, spoken, result, monkeypatch, level, apps, f, lang, said):
    result({"level": level, "apps": [app(a) for a in apps]})
    rounds = []
    monkeypatch.setattr(ai, "Round", lambda *a: rounds.append(a) or "round")
    monkeypatch.setattr(ai, "feedback", lambda e: None)
    ai.upgrade_done(0, f, lang)
    (text, then), = spoken.said
    assert text == said and ai.UPDATE["level"] == level
    then()
    kind, confirm, rlang, style = rounds[0]
    assert (kind, rlang, style) == ("confirm", lang, "formal" if f else "casual") and confirm.question == said
    assert ai.CURRENT == "round"
    restarted = []
    monkeypatch.setattr(ai, "restart_now", restarted.append)
    assert confirm.action() is None and restarted == [level]


@pytest.mark.parametrize("data", ["not json", "[]", {"level": "strange"}])
def test_installed_without_a_clear_answer(ai, spoken, result, data):
    result(data)
    ai.upgrade_done(0, False, "de")
    said = spoken.said[0][0]
    if data == {"level": "strange"}:
        assert said == "Die Updates sind drauf."
    else:  # as Settings: a reboot
        assert said == "Die Updates sind drauf. Das Handy muss dafür neu starten. Jetzt?"


def test_installed_without_a_result_file(ai, spoken, result):
    ai.upgrade_done(0, False, "en")
    assert spoken.said[0][0] == "The updates are installed. The phone must restart for them. Restart now?"


def test_installed_on_the_locked_phone_only_says_it(ai, spoken, result, monkeypatch):
    result({"level": "ui"})
    monkeypatch.setattr(ai, "locked", lambda: True)
    ai.upgrade_done(0, False, "de")
    assert spoken.said == [("Die Updates sind drauf. Phosh muss dafür neu starten, das Handy sperrt sich dabei.",
                            None)]
    assert ai.UPDATE["level"] == "ui"  # "Starte Phosh neu" later


def test_announce_waits_for_a_request_under_way(ai, spoken, monkeypatch):
    monkeypatch.setattr(ai, "CURRENT", "round")
    assert ai.announce("Fertig.", False, "de") is False
    sid, = spoken.glib.of_kind("seconds")
    assert spoken.said == []
    spoken.glib.fire(sid)  # still busy: waits again
    assert spoken.said == [] and len(spoken.glib.of_kind("seconds")) == 1
    monkeypatch.setattr(ai, "CURRENT", None)
    ai.MEMO_STATE["on"] = True
    try:
        spoken.glib.fire(spoken.glib.of_kind("seconds")[0])
        assert spoken.said == []
    finally:
        ai.MEMO_STATE["on"] = False
    spoken.glib.fire(spoken.glib.of_kind("seconds")[0])
    assert spoken.said == [("Fertig.", None)] and spoken.glib.of_kind("seconds") == []


def test_announce_while_speaking(ai, spoken, monkeypatch):
    monkeypatch.setattr(ai, "SPEAKING", {"id": 1})
    ai.announce("Fertig.", False, "de")
    assert spoken.said == [] and spoken.glib.of_kind("seconds")


def test_announce_without_a_voice(ai, spoken, monkeypatch):
    def speak(text, lang, then=None):
        raise GLib.Error("no speech")
    monkeypatch.setattr(ai, "speak", speak)
    assert ai.announce("Fertig.", False, "de") is False


def test_announce_without_dictation(ai, spoken, monkeypatch):
    ended, logged = [], []
    monkeypatch.setattr(ai, "feedback", lambda e: None)
    monkeypatch.setattr(ai, "end_round", lambda: ended.append(1))
    monkeypatch.setattr(ai, "log", logged.append)

    def no_round(*a):
        raise GLib.Error("no dictation")
    monkeypatch.setattr(ai, "Round", no_round)
    ai.announce("Jetzt?", False, "de", ai.Confirm("Jetzt?", lambda: None))
    spoken.said[0][1]()
    assert ended == [1] and logged[-1]["result"] == "dictate failed"


# --- restarting --------------------------------------------------------------------------------------------
@pytest.mark.parametrize("text, f, lang, said", [
    ("Starte das Telefon neu", False, "de", "Handy neu starten?"),
    ("Starten Sie das Telefon neu", True, "de", "Soll ich das Telefon neu starten?"),
    ("Neustart", False, "de", "Handy neu starten?"),
    ("Restart the phone", False, "en", "Restart the phone?"),
    ("Redémarre le téléphone", False, "fr", "Je redémarre le téléphone ?"),
    ("Reinicia el móvil", False, "es", "¿Reinicio el móvil?"),
])
def test_restart_the_phone(ai, monkeypatch, text, f, lang, said):
    reply = ai.do_update(text, f, lang, Rnd())
    assert isinstance(reply, ai.Confirm) and reply.question == said
    restarted = []
    monkeypatch.setattr(ai, "restart_now", restarted.append)
    reply.action()
    assert restarted == ["reboot"]


@pytest.mark.parametrize("pending, apps, text, f, lang, wants, said", [
    ("ui", [], "Starte neu", False, "de", "ui", "Phosh neu starten? Das Handy sperrt sich dabei."),
    ("ui", [], "Starte Phosh neu", True, "de", "ui", "Soll ich Phosh neu starten? Das Telefon wird dabei gesperrt."),
    ("ui", [], "Restart Phosh", False, "en", "ui", "Restart Phosh? The phone locks."),
    ("ui", [], "Redémarre Phosh", False, "fr", "ui", "Redémarrer Phosh ? Le téléphone se verrouille."),
    ("ui", [], "Reinicia Phosh", True, "es", "ui", "¿Reinicio Phosh? El teléfono se bloqueará."),
    ("apps", ["Muga", "Einstellungen"], "Starte die Apps neu", True, "de", "apps",
     "Soll ich Muga und Einstellungen neu starten?"),
    ("apps", ["Muga"], "Neustart", False, "de", "apps", "Muga neu starten?"),
    ("apps", ["Muga"], "Restart the apps", False, "en", "apps", "Restart Muga?"),
    ("apps", ["Muga"], "Redémarre les applications", False, "fr", "apps", "Redémarrer Muga ?"),
    ("apps", ["Muga"], "Reinicia las aplicaciones", False, "es", "apps", "¿Reinicio Muga?"),
    ("ui", [], "Starte die Apps neu", False, "de", "ui", "Phosh neu starten? Das Handy sperrt sich dabei."),
    ("ui", [], "Starte das Telefon neu", False, "de", "reboot", "Handy neu starten?"),
    ("reboot", [], "Neustart", False, "de", "reboot", "Handy neu starten?"),
])
def test_restart_what_the_update_needs(ai, monkeypatch, pending, apps, text, f, lang, wants, said):
    ai.UPDATE.update(level=pending, apps=apps)
    reply = ai.do_update(text, f, lang, Rnd())
    assert reply.question == said
    restarted = []
    monkeypatch.setattr(ai, "restart_now", restarted.append)
    reply.action()
    assert restarted == [wants]


@pytest.mark.parametrize("pending, text, said", [
    (None, "Starte Phosh neu", "Ist gerade nicht nötig."),
    (None, "Starte die Apps neu", "Ist gerade nicht nötig."),
    ("reboot", "Starte Phosh neu", "Das Handy muss dafür neu starten."),
])
def test_restart_of_phosh_only_when_needed(ai, pending, text, said):
    ai.UPDATE["level"] = pending
    assert ai.do_update(text, False, "de", Rnd()) == said


def test_restart_not_needed_in_other_languages(ai):
    assert [ai.do_update(t, False, lang, Rnd()) for t, lang in [
        ("Restart Phosh", "en"), ("Redémarre Phosh", "fr"), ("Reinicia Phosh", "es")]] == [
        "That isn't needed now.", "Ce n'est pas nécessaire pour l'instant.", "Ahora no hace falta."]


@pytest.mark.parametrize("pending, apps, text, f, lang, said", [
    (None, [], "Muss ich das Handy neu starten?", False, "de", "Nein, nicht nötig."),
    (None, [], "Muss das Telefon neu starten?", True, "de", "Nein, ein Neustart ist nicht nötig."),
    (None, [], "Do I need to restart the phone?", False, "en", "No, no restart is needed."),
    (None, [], "Faut-il redémarrer le téléphone ?", False, "fr", "Non, pas besoin de redémarrer."),
    (None, [], "¿Hay que reiniciar el móvil?", False, "es", "No, no hace falta."),
    ("reboot", [], "Muss ich das Handy neu starten?", False, "de", "Das Handy muss dafür neu starten."),
    ("apps", ["Muga"], "Muss ich neu starten?", True, "de", "Dafür muss Muga neu starten."),
])
def test_whether_a_restart_is_needed(ai, pending, apps, text, f, lang, said):
    ai.UPDATE.update(level=pending, apps=apps)
    assert ai.do_update(text, f, lang, Rnd(locked=True)) == said


def test_restart_while_installing(ai):
    ai.UPDATE["running"] = True
    assert [ai.do_update("Starte das Telefon neu", f, lang, Rnd()) for f, lang in [
        (False, "de"), (True, "de"), (False, "en"), (False, "fr"), (False, "es")]] == [
        "Erst wenn die Updates drauf sind.", "Erst wenn die Updates installiert sind.", "Once the updates are installed.",
        "Une fois les mises à jour installées.", "Cuando las actualizaciones estén instaladas."]


def test_restart_waits_for_unlocking(ai):
    assert ai.do_update("Starte das Telefon neu", False, "de", Rnd(locked=True)) == "Entsperr erst mal das Handy."


def test_restart_now_reboots_through_logind(ai, monkeypatch):
    calls = []
    monkeypatch.setattr(ai, "call", lambda *a, **k: calls.append((a, k)))
    ai.UPDATE.update(level="reboot", apps=[])
    assert ai.restart_now("reboot") is None
    (args, kw), = calls
    assert args[1:5] == ("org.freedesktop.login1", "/org/freedesktop/login1", "org.freedesktop.login1.Manager", "Reboot")
    assert args[5].unpack() == (True,) and kw == {"timeout": 30000}
    assert ai.UPDATE["level"] is None


@pytest.mark.parametrize("level", ["apps", "ui"])
def test_restart_now_through_plinius_restart(ai, monkeypatch, level):
    made = []
    monkeypatch.setattr(ai, "Gio", Proxy(Gio, Subprocess=types.SimpleNamespace(new=lambda argv, flags: made.append(argv))))
    ai.UPDATE.update(level=level, apps=["Muga"])
    ai.restart_now(level)
    assert made == [["systemd-run", "--user", "--scope", "--collect", "--quiet", "--",
                     "/usr/lib/plinius-software/plinius-restart", "apply", level, "/run/plinius-pkg/restart.json"]]
    assert ai.UPDATE == {"running": False, "level": None, "apps": []}


# --- a whole round -----------------------------------------------------------------------------------------
@pytest.fixture
def round_(ai, check, monkeypatch):
    said, logged = [], []
    monkeypatch.setattr(ai, "GLib", Proxy(GLib, idle_add=lambda *a: 0))
    monkeypatch.setattr(ai, "log", logged.append)
    monkeypatch.setattr(ai, "record", lambda kind, text="": None)
    monkeypatch.setattr(ai, "set_phase", lambda phase: None)
    monkeypatch.setattr(ai, "end_round", lambda: None)
    monkeypatch.setattr(ai, "speak", lambda text, lang, then=None: said.append(text))
    monkeypatch.setattr(ai, "prefs", lambda: dict(ai.PREFS, **{"follow-up-listening": False}))
    monkeypatch.setattr(ai, "llm", lambda *a, **k: "question - casual de")

    def ask(text):
        r = ai.Round.__new__(ai.Round)
        r.t, r.kind, r.raw2, r.silent, r.listen, r.prefs = {"press": time.monotonic()}, "command", None, False, 0, {}
        r.handle(text)
    return types.SimpleNamespace(ask=ask, said=said, logged=logged)


def test_a_round_on_the_locked_phone(ai, round_, monkeypatch):
    monkeypatch.setattr(ai, "locked", lambda: True)
    round_.ask("Gibt es Systemupdates?")
    round_.ask("Welche?")
    round_.ask("Bitte installieren")
    assert round_.said == ["Ja, 4 Stück.", "Einstellungen, Muga, Software und glibc.", "Entsperr erst mal das Handy."]
    assert round_.logged[0]["intent"] == "update" and "text" not in round_.logged[0]  # the locked phone logs no text


def test_a_round_logs_what_was_said(ai, round_):
    round_.ask("Gibt es Systemupdates?")
    entry, = round_.logged
    assert entry["intent"] == "update" and entry["text"] == "Gibt es Systemupdates?" and entry["reply"] == "Ja, 4 Stück."

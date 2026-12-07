# plinius-ai: the voice assistant (prototype 2) and its units. The Evolution namespaces and the
# session bus are faked; nothing talks to a bus, a device or the language model.

import configparser
import datetime
import io
import json
import os
import re
import sqlite3
import struct
import subprocess
import types

import pytest
from gi.repository import Gio, GLib

from conftest import PKG
from desktop_fakes import FakeGLib, Proxy, Stub, load_gui

DIR = PKG / "plinius-ai"
SCRIPT = DIR / "plinius-ai-assistant.py"
EVOLUTION = ("EDataServer", "EBook", "EBookContacts", "ECal", "ICalGLib")


def load(monkeypatch, tmp_path, state=True):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))  # the history never in the real home
    if state:
        monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    else:
        monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    return load_gui(SCRIPT, "plinius_ai_assistant", fakes=EVOLUTION,
                    Gio=Proxy(Gio, bus_get_sync=lambda *a: Stub()))


@pytest.fixture
def ai(monkeypatch, tmp_path):
    return load(monkeypatch, tmp_path)


# --- log --------------------------------------------------------------------------------------------------
def test_log_goes_to_the_state_directory(ai, tmp_path, capsys):
    ai.log({"intent": "time", "text": "Wie viel Uhr haben wir?"})
    lines = (tmp_path / "state" / "plinius-ai" / "assistant.log").read_text().splitlines()
    assert len(lines) == 1
    entry = json.loads(lines[0])
    assert entry["intent"] == "time" and re.fullmatch(r"\d\d:\d\d:\d\d", entry["at"])
    assert json.loads(capsys.readouterr().out) == entry


def test_log_without_xdg_state_home(monkeypatch, tmp_path):
    ai = load(monkeypatch, tmp_path, state=False)
    assert ai.LOG == str(tmp_path / "home" / ".local" / "state" / "plinius-ai" / "assistant.log")
    ai.log({"started": True})
    assert json.loads(open(ai.LOG).read())["started"] is True


# --- the assistant button: plinius-assist's press set for it (org.plinius.assistant-button) ------------------
BUTTON_SCHEMA = PKG / "plinius-assist" / "org.plinius.assistant-button.gschema.xml"
AI_SCHEMA = DIR / "org.plinius.ai.gschema.xml"


@pytest.fixture
def settings(ai, monkeypatch, tmp_path):
    """Both schemas compiled (or the ones given), in memory; claim_button() sees only these."""
    def make(*xmls):
        d = tmp_path / f"schemas{len(list(tmp_path.glob('schemas*')))}"
        d.mkdir()
        for name, xml in xmls or ((BUTTON_SCHEMA.name, BUTTON_SCHEMA.read_text()),
                                  (AI_SCHEMA.name, AI_SCHEMA.read_text())):
            (d / name).write_text(xml)
        subprocess.run(["glib-compile-schemas", "--strict", str(d)], check=True)
        source = Gio.SettingsSchemaSource.new_from_directory(str(d), None, True)
        backend = Gio.memory_settings_backend_new()
        made = {}

        def new(schema_id):
            if schema_id not in made:
                made[schema_id] = Gio.Settings.new_full(source.lookup(schema_id, True), backend, None)
            return made[schema_id]
        monkeypatch.setattr(ai, "Gio", Proxy(Gio, Settings=Proxy(Gio.Settings, new=new), SettingsSchemaSource=Proxy(
            Gio.SettingsSchemaSource, get_default=lambda: source)))
        return new
    return make


def presses(new):
    button = new("org.plinius.assistant-button")
    return [button.get_string(p) for p in ("short-press", "double-press", "long-press")]


def test_the_first_start_puts_the_assistant_on_a_short_press(ai, settings, monkeypatch):
    logged = []
    monkeypatch.setattr(ai, "log", logged.append)
    new = settings()
    new("org.plinius.assistant-button").set_string("short-press", "torch")
    ai.claim_button()
    assert presses(new) == ["assistant", "none", "none"] and new("org.plinius.ai").get_boolean("button-claimed")
    assert logged == [{"button": "short press"}]
    # Taken off it in Settings: the next start leaves it so
    new("org.plinius.assistant-button").set_string("short-press", "camera")
    ai.claim_button()
    assert presses(new) == ["camera", "none", "none"] and len(logged) == 1


def test_a_press_that_has_the_assistant_already_stays(ai, settings):
    new = settings()
    new("org.plinius.assistant-button").set_string("long-press", "assistant")
    new("org.plinius.assistant-button").set_string("short-press", "torch")
    ai.claim_button()
    assert presses(new) == ["torch", "none", "assistant"] and new("org.plinius.ai").get_boolean("button-claimed")


def test_an_old_plinius_assist_is_left_alone_until_it_knows_the_assistant(ai, settings):
    old = BUTTON_SCHEMA.read_text().replace('<value nick="assistant" value="7"/>', "")
    new = settings((BUTTON_SCHEMA.name, old), (AI_SCHEMA.name, AI_SCHEMA.read_text()))
    ai.claim_button()
    assert presses(new) == ["none", "none", "none"] and not new("org.plinius.ai").get_boolean("button-claimed")


@pytest.mark.parametrize("schemas", ["button", "ai"])
def test_without_a_schema_nothing_is_claimed(ai, settings, schemas):
    xml = BUTTON_SCHEMA if schemas == "button" else AI_SCHEMA
    settings((xml.name, xml.read_text()))
    ai.claim_button()  # no error, nothing to set


def test_without_any_schema_source_nothing_is_claimed(ai, monkeypatch):
    monkeypatch.setattr(ai, "Gio", Proxy(Gio, SettingsSchemaSource=Proxy(Gio.SettingsSchemaSource,
                                                                         get_default=lambda: None)))
    ai.claim_button()


# --- apps in a scope of their own ----------------------------------------------------------------------------
@pytest.fixture
def dirs(ai, tmp_path, monkeypatch):
    user, sys1, sys2 = (tmp_path / n for n in ("user", "sys1", "sys2"))
    monkeypatch.setattr(ai, "GLib", Proxy(GLib, get_user_data_dir=lambda: str(user),
                                          get_system_data_dirs=lambda: [str(sys1), str(sys2)]))
    runs = []
    monkeypatch.setattr(ai.subprocess, "run", lambda argv, **kw: runs.append((argv, kw)))
    return user, sys2, runs


def desktop_file(base, name="de.cais.Emilia.desktop"):
    (base / "applications").mkdir(parents=True, exist_ok=True)
    path = base / "applications" / name
    path.write_text("[Desktop Entry]\nType=Application\nName=Media Player\nExec=emilia\n")
    return path


def test_launch_app_starts_it_in_its_own_scope(ai, dirs):
    _user, system, runs = dirs
    path = desktop_file(system)
    ai.launch_app("de.cais.Emilia.desktop")
    (argv, kw), = runs
    # not a child of plinius-ai-assistant.service: a restart there must not end the app
    assert argv == ["systemd-run", "--user", "--scope", "--slice=app.slice", "--collect", "--quiet",
                    "--", "gio", "launch", str(path)]
    assert kw["check"] is True and kw["timeout"] > 0


def test_launch_app_prefers_the_users_desktop_file(ai, dirs):
    user, system, runs = dirs
    desktop_file(system)
    mine = desktop_file(user)
    ai.launch_app("de.cais.Emilia.desktop")
    assert runs[0][0][-1] == str(mine)


def test_launch_app_not_installed(ai, dirs):
    *_, runs = dirs
    with pytest.raises(RuntimeError, match="not installed"):
        ai.launch_app("de.cais.Emilia.desktop")
    assert runs == []


# --- Emilia's MCP ------------------------------------------------------------------------------------------
def emilia_db(home, mode="local", port="8770"):
    d = home / ".local" / "share" / "emilia"
    d.mkdir(parents=True)
    con = sqlite3.connect(d / "library.db")
    con.execute("create table setting (key text primary key, value text)")
    con.executemany("insert into setting values (?, ?)", [("mcp_mode", mode), ("mcp_port", port)])
    con.commit()
    con.close()


class Resp(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture
def mcp(ai, tmp_path, monkeypatch):
    state = {"up": False, "requests": [], "launched": [], "secrets": []}

    def urlopen(req, timeout=None):
        if isinstance(req, str):  # the health check
            if not state["up"]:
                raise OSError("connection refused")
            return Resp(b"ok")
        state["requests"].append(req)
        return Resp(json.dumps({"result": {"content": []}}).encode())

    def launch(desktop_id):
        state["launched"].append(desktop_id)
        state["up"] = state.get("comes_up", True)

    def run(argv, **kw):
        state["secrets"].append(argv)
        return Stub() if argv[0] != "secret-tool" else type("R", (), {"stdout": "token-123\n"})()

    monkeypatch.setattr(ai.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(ai, "launch_app", launch)
    monkeypatch.setattr(ai.subprocess, "run", run)
    monkeypatch.setattr(ai.time, "sleep", lambda s: None)
    return state


def test_mcp_off_starts_nothing(ai, tmp_path, mcp):
    emilia_db(tmp_path / "home", mode="off")
    assert ai.emilia_mcp("search", {"query": "Queen"}) is None
    assert mcp["launched"] == [] and mcp["requests"] == []


def test_mcp_closed_emilia_is_started_then_asked(ai, tmp_path, mcp):
    emilia_db(tmp_path / "home")
    assert ai.emilia_mcp("play_station", {"name": "1LIVE"}) == {"result": {"content": []}}
    assert mcp["launched"] == ["de.cais.Emilia.desktop"]
    req, = mcp["requests"]
    assert req.full_url == "http://127.0.0.1:8770/mcp"
    assert req.get_header("Authorization") == "Bearer token-123"
    body = json.loads(req.data)
    assert body["method"] == "tools/call" and body["params"] == {"name": "play_station",
                                                                 "arguments": {"name": "1LIVE"}}


def test_mcp_running_emilia_is_not_started_again(ai, tmp_path, mcp):
    emilia_db(tmp_path / "home")
    mcp["up"] = True
    ai.emilia_mcp("search", {"query": "Queen"})
    assert mcp["launched"] == [] and len(mcp["requests"]) == 1


def test_mcp_emilia_that_never_answers(ai, tmp_path, mcp):
    emilia_db(tmp_path / "home")
    mcp["comes_up"] = False
    with pytest.raises(RuntimeError, match="did not start"):
        ai.emilia_mcp("search", {"query": "Queen"})
    assert mcp["requests"] == []


# --- rules, tone, spoken times (cases from the voice tests) --------------------------------------------------
@pytest.mark.parametrize("text, model, intent", [
    ("Mach den Hotspot aus.", "other", "setting"),          # a quick settings tile, whatever stage 1 said
    ("Ist der Hotspot an?", "setting", "question"),          # a question never switches
    ("Weck mich um halb sieben", "timer", "setting"),        # alarm clock, not a countdown
    ("Stell einen Timer auf zehn Minuten.", "timer", "timer"),
    ("Timer abbrechen", "other", "timer"),
    ("Was läuft gerade?", "question", "music"),
    ("Schlaf-Timer 20 Minuten", "timer", "music"),
    ("Visitenkarte teilen.", "contact", "setting"),
    ("Wie viel Uhr haben wir?", "time", "time"),
])
def test_rules(ai, text, model, intent):
    assert ai.rules(text, model) == intent


def test_tone_follows_the_last_clear_marker(ai):
    assert ai.style_of("Würden Sie bitte das WLAN ausschalten?") == "formal"
    assert ai.style_of("Wie spät ist es?") == "formal"  # no marker: stays
    assert ai.style_of("Mach bitte das Licht an.") == "casual"  # du-form with bitte
    assert ai.style_of("Wie spät ist es?") == "casual"
    assert ai.P("de", True, de=("Gern.", "Klar."), en="Sure.") == "Gern."
    assert ai.P("fr", False, de=("Gern.", "Klar.")) == "Klar."  # German when a language is missing


@pytest.mark.parametrize("hm, said", [((1, 8), "Gleich zehn nach 1."), ((1, 40), "Zwanzig vor 2."),
                                      ((14, 0), "2 Uhr."), ((14, 2), "Kurz nach 2 Uhr."),
                                      ((23, 58), "Gleich 12 Uhr.")])
def test_casual_time(ai, hm, said):
    assert ai.de_casual_time(datetime.datetime(2026, 12, 6, *hm)) == said


@pytest.mark.parametrize("text, hm", [("morgens um halb sieben", (6, 30)), ("um halb sieben", (18, 30)),
                                      ("um 14:30", (14, 30)), ("viertel vor acht", (7, 45)),
                                      ("um neun Uhr abends", (21, 0)), ("nächste Woche", None)])
def test_parse_clock(ai, text, hm):
    assert ai.parse_clock(text) == hm


@pytest.mark.parametrize("text, first, days", [
    ("am Montag", datetime.date(2026, 12, 7), 1), ("übermorgen", datetime.date(2026, 12, 7), 1),
    ("nächste Woche", datetime.date(2026, 12, 7), 7), ("am 3.1.", datetime.date(2027, 1, 3), 1),
    ("am Wochenende", datetime.date(2026, 12, 5), 2), ("nächsten Samstag", datetime.date(2026, 12, 12), 1),
])
def test_parse_day(ai, text, first, days):
    assert ai.parse_day(text, datetime.date(2026, 12, 5)) == (first, days)  # a Saturday


def test_parse_day_without_day_words(ai):
    assert ai.parse_day("um acht", datetime.date(2026, 12, 5)) is None


# --- package and units -------------------------------------------------------------------------------------
def unit(name):
    cp = configparser.ConfigParser(strict=False, interpolation=None)
    cp.optionxform = str
    cp.read_string((DIR / name).read_text().replace("\\\n", " "))
    return cp


def test_units_match_the_package(ai):
    pkgbuild = (DIR / "PKGBUILD").read_text()
    assistant = unit("plinius-ai-assistant.service")
    assert assistant["Service"]["ExecStart"] == "/usr/lib/plinius-ai/plinius-ai-assistant"
    assert '"$pkgdir/usr/lib/plinius-ai/plinius-ai-assistant"' in pkgbuild
    assert "usr/lib/systemd/user" in pkgbuild
    assert "usr/lib/systemd/system/user@.service.d" in pkgbuild
    # enabled by the user only: no install script that enables it, the image does not name it
    assert "install=" not in pkgbuild
    assert "plinius-ai" not in (PKG.parent / "image" / "mkimage.sh").read_text()
    assert "plinius-ai-llm.service" in assistant["Unit"]["Wants"]


def test_language_model_unit(ai):
    llm = unit("plinius-ai-llm.service")
    model = "%h/.local/share/plinius-ai/models/assistant.gguf"
    assert llm["Unit"]["ConditionPathExists"] == model
    exec_start = llm["Service"]["ExecStart"].split()
    assert exec_start[0] == "/usr/bin/llama-server"
    opt = dict(zip(exec_start, exec_start[1:]))
    assert opt["-m"] == model
    # the script asks the address the server listens on, and only on the loopback address
    assert ai.LLM == f"http://{opt['--host']}:{opt['--port']}/v1/chat/completions"
    assert opt["--host"] == "127.0.0.1"
    assert opt["--load-mode"] == "mmap+mlock"  # llama.cpp b13023 has no --mlock any more
    service = llm["Service"]
    assert service["ProtectHome"] == "read-only" and service["ProtectSystem"] == "strict"
    assert service["CPUAffinity"] == "4-7"


def test_memlock_dropin_fits_the_model():
    cp = configparser.ConfigParser(interpolation=None)
    cp.read_string((DIR / "50-plinius-ai-memlock.conf").read_text())
    value = cp["Service"]["LimitMEMLOCK"]
    assert value.endswith("G") and int(value[:-1]) >= 5  # Gemma 4 E2B with its context: about 4.3 GB


# --- follow-up questions -----------------------------------------------------------------------------------
TODAY = datetime.date.today()


def at(h, m=0, day=0):
    d = TODAY + datetime.timedelta(day)
    return datetime.datetime(d.year, d.month, d.day, h, m).astimezone()


class Rnd:
    """The parts of a round the actions write to."""

    def __init__(self):
        self.raw2 = None
        self.silent, self.listen = False, 0


@pytest.fixture
def cal(ai, monkeypatch):
    """Two events today, one tomorrow; events() answers by the asked span."""
    ev = ai.Event
    days = {0: [ev(at(10), False, "Zahnarzt", at(11), "Praxis Dr. Beispiel, Hauptstraße 1", "Krone nachsehen lassen"),
                ev(at(15), False, "Elternabend", at(16, 30), None, None)],
            1: [ev(at(0, day=1), True, "Urlaub", at(0, day=2), None, None)]}
    asked = []

    def events(start, end):
        asked.append((start.date(), (end - start).days))
        first = (start.date() - TODAY).days
        return [e for d in range(first, first + (end - start).days) for e in days.get(d, [])]

    monkeypatch.setattr(ai, "events", events)
    ai.forget()
    return days, asked


def ask(ai, text, f=False, lang="de"):
    rnd = Rnd()
    ctx = ai.context()
    reply = ai.follow_up(ctx, text, f, lang, rnd) if ctx else None
    return reply, rnd


def test_list_remembers_and_keeps_the_microphone_open(ai, cal):
    rnd = Rnd()
    reply = ai.calendar_list((TODAY, 1), False, "de", rnd)
    assert reply == "Heute: um 10 Uhr Zahnarzt und um 15 Uhr Elternabend."
    assert rnd.listen == ai.FOLLOW_LISTEN
    ctx = ai.context()
    assert ctx.kind == "events" and ctx.said == 2 and ctx.focus is None and ctx.day == (TODAY, 1)


def test_where_is_the_second_then_until_when_is_it(ai, cal):
    ai.calendar_list((TODAY, 1), False, "de", Rnd())
    reply, rnd = ask(ai, "Wo ist der zweite?")
    assert reply == "Bei Elternabend steht kein Ort."
    assert rnd.listen == ai.FOLLOW_LISTEN
    reply, _ = ask(ai, "Und wann endet der?")  # "der" is the second one now
    assert reply == "Elternabend: heute, 15 Uhr bis 16:30 Uhr."
    reply, rnd = ask(ai, "Wo ist der erste?")
    assert reply == "Zahnarzt: Praxis Dr. Beispiel, Hauptstraße 1."
    reply, _ = ask(ai, "Worum geht es da?")
    assert reply == "Zahnarzt: Krone nachsehen lassen"


@pytest.mark.parametrize("text, reply", [
    ("Worum geht's beim Zahnarzt?", "Zahnarzt: Krone nachsehen lassen"),        # by a word of the title
    ("Was ist mit dem um drei?", "Heute um 15 Uhr Elternabend."),               # by its start time
    ("Und der letzte?", "Heute um 15 Uhr Elternabend."),
    ("Details zum zweiten", "Zu Elternabend steht nichts."),
    ("Und der dritte?", "Waren nur 2."),
    ("Lösch den zweiten", "Verschieben und Löschen kommen im nächsten Test."),
])
def test_pointing_at_one_event(ai, cal, text, reply):
    ai.calendar_list((TODAY, 1), False, "de", Rnd())
    assert ask(ai, text)[0] == reply


@pytest.mark.parametrize("text", ["Spiel was von Queen", "Ruf den zweiten an", "Wie spät ist es?",
                                  "Mach das Licht aus", "Ist es kalt draußen?",
                                  "Erzähl mir bitte ganz genau und ausführlich, was du über das erste Album weißt"])
def test_new_requests_are_not_follow_ups(ai, cal, text):
    ai.calendar_list((TODAY, 1), False, "de", Rnd())
    assert ask(ai, text)[0] is None


def test_which_one_when_it_is_unclear(ai, cal):
    ai.calendar_list((TODAY, 1), True, "de", Rnd())
    reply, rnd = ask(ai, "Wo ist das?", f=True)
    assert reply == "Welchen Termin meinen Sie: Zahnarzt oder Elternabend?" and rnd.listen == ai.FOLLOW_ASK


def test_one_event_needs_no_count(ai, cal):
    ai.calendar_list((TODAY + datetime.timedelta(1), 1), False, "en", Rnd())
    reply, _ = ask(ai, "When does it end?", lang="en")
    assert reply == "Urlaub is all day."
    reply, rnd = ask(ai, "What about it?", lang="en")
    assert reply == "No notes for Urlaub."


def test_and_tomorrow_asks_the_same_for_another_day(ai, cal):
    _days, asked = cal
    ai.calendar_list((TODAY, 1), False, "de", Rnd())
    reply, rnd = ask(ai, "Und morgen?")
    assert reply == "Morgen: ganztägig Urlaub."
    assert asked[-1] == (TODAY + datetime.timedelta(1), 1) and ai.context().day[0] == TODAY + datetime.timedelta(1)
    assert rnd.listen == ai.FOLLOW_LISTEN


def test_an_empty_day_still_takes_and_tomorrow(ai, cal):
    rnd = Rnd()
    assert ai.calendar_list((TODAY + datetime.timedelta(5), 1), False, "de", rnd).endswith("hast du nichts vor.")
    assert rnd.listen == 0  # nothing to ask about: the microphone closes
    assert ask(ai, "Wo ist der erste?")[0] is None
    assert ask(ai, "Und morgen?")[0] == "Morgen: ganztägig Urlaub."


def test_more_reads_the_rest_then_says_that_was_all(ai, monkeypatch):
    evs = [ai.Event(at(8 + k), False, f"Punkt {k + 1}") for k in range(6)]
    monkeypatch.setattr(ai, "events", lambda s, e: evs)
    assert ai.calendar_list((TODAY, 1), False, "de", Rnd()).endswith("und 2 weitere.")
    reply, _ = ask(ai, "Welche noch?")
    assert reply == "Um 12 Uhr Punkt 5 und um 13 Uhr Punkt 6."
    assert ask(ai, "Und weiter?")[0] == "Das war's."


def test_more_over_several_days_names_the_day(ai, monkeypatch):
    evs = [ai.Event(at(9, day=d), False, f"Punkt {d}") for d in range(1, 4)]
    monkeypatch.setattr(ai, "events", lambda s, e: evs)
    reply = ai.calendar_list((TODAY, 7), False, "en", Rnd())
    assert reply.startswith("3 events, the first")
    reply, rnd = ask(ai, "and the others?", lang="en")
    # the first one was read out already
    second, third = (ai.say_day(TODAY + datetime.timedelta(d), "en", TODAY) for d in (2, 3))
    assert reply == f"{second[0].upper()}{second[1:]} at 9 am Punkt 2, {third} at 9 am Punkt 3."
    assert rnd.listen == ai.FOLLOW_LISTEN and ai.context().focus is None


def test_more_with_one_left_puts_the_focus_on_it(ai, monkeypatch):
    evs = [ai.Event(at(8 + k), False, f"Punkt {k + 1}") for k in range(5)]
    monkeypatch.setattr(ai, "events", lambda s, e: evs)
    ai.calendar_list((TODAY, 1), False, "de", Rnd())
    assert ask(ai, "Was noch?")[0] == "Um 12 Uhr Punkt 5."
    assert ask(ai, "Wann endet der?")[0] == "Bei Punkt 5 ist kein Ende eingetragen."


def test_next_appointment_then_after_that(ai, monkeypatch):
    now = datetime.datetime.now().astimezone()
    evs = [ai.Event(now + datetime.timedelta(hours=1), False, "Training"),
           ai.Event(now + datetime.timedelta(days=2), False, "Konzert", None, "Stadthalle")]
    monkeypatch.setattr(ai, "events", lambda s, e: evs)
    monkeypatch.setattr(ai, "llm", lambda *a, **k: "next | - | -")
    rnd = Rnd()
    assert ai.do_calendar("Wann ist mein nächster Termin?", False, "de", rnd).endswith("Training.")
    assert rnd.listen == ai.FOLLOW_LISTEN and ai.context().focus == 0
    reply, _ = ask(ai, "Und danach?")
    day = ai.say_day(evs[1].start.date(), "de", TODAY)
    assert reply == f"{day.capitalize()} {ai.say_events(evs[1:], 'de', TODAY)}, Stadthalle."
    assert ask(ai, "Und dann?")[0] == "Danach nichts mehr."


def test_event_over_midnight_names_the_end_day(ai, cal):
    e = ai.Event(at(22), False, "Nachtschicht", at(6, day=1))
    rnd = Rnd()
    assert ai.event_detail(e, "bis wann?", True, "de", rnd) == "Nachtschicht: heute, 22 Uhr bis morgen 6 Uhr."
    long = ai.Event(at(9), False, "Lesen", None, None, "wort " * 60)
    assert ai.event_detail(long, "worum geht es?", False, "fr", rnd).endswith(" …")
    assert ai.event_detail(long, "où ?", False, "fr", rnd) == "Pas de lieu pour Lesen."


def test_context_ends_after_two_minutes_and_on_lock(ai, cal, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(ai.time, "monotonic", lambda: clock[0])
    ai.calendar_list((TODAY, 1), False, "de", Rnd())
    clock[0] += ai.FOLLOW_CONTEXT - 1
    assert ask(ai, "Wo ist der erste?")[0]  # asking keeps it alive
    clock[0] += ai.FOLLOW_CONTEXT - 1
    assert ai.context() is not None
    clock[0] += ai.FOLLOW_CONTEXT + 1
    assert ai.context() is None
    ai.calendar_list((TODAY, 1), False, "de", Rnd())
    r = ai.Round.__new__(ai.Round)
    r.raw2, r.silent, r.listen, r.kind = None, False, 0, "command"
    assert r.follow("Wo ist der erste?", is_locked=True) is None and ai.context() is None


def test_a_broken_follow_up_says_so(ai, cal, monkeypatch):
    ai.calendar_list((TODAY, 1), False, "de", Rnd())
    monkeypatch.setattr(ai, "follow_up", lambda *a: 1 / 0)
    r = ai.Round.__new__(ai.Round)
    r.raw2, r.silent, r.listen, r.kind, r.prefs = None, False, 0, "command", dict(ai.PREFS)
    assert r.follow("Wo ist der erste?", False) == (False, "de", "Das hat nicht geklappt.")
    assert r.error.startswith("ZeroDivisionError")


# --- follow-ups: which contact --------------------------------------------------------------------------------
TWO = [("Daniel Müller", [("FN", "", "Daniel Müller"), ("TEL", "CELL", "+49 30 1234567")]),
       ("Daniel Schmidt", [("FN", "", "Daniel Schmidt"), ("TEL", "WORK", "+49 30 7654321")])]


@pytest.fixture
def two(ai, monkeypatch):
    monkeypatch.setattr(ai, "find_contacts", lambda name: (name, list(TWO)))
    ai.forget()


def test_several_contacts_ask_who_and_the_answer_calls(ai, two):
    rnd = Rnd()
    reply = ai.pick_contact("Daniel", False, "de", rnd, lambda c, r: ai.call_confirm(c, "any", False, "de", r))
    assert reply == "Hab 2 gefunden: Daniel Müller und Daniel Schmidt. Wen meinst du?"
    assert rnd.listen == ai.FOLLOW_ASK
    q, rnd = ask(ai, "Den zweiten")
    assert isinstance(q, ai.Confirm) and q.question == "Daniel Schmidt anrufen?"
    assert ai.context() is None


@pytest.mark.parametrize("text, who", [("Schmidt", "Daniel Schmidt"), ("Müller bitte", "Daniel Müller"),
                                       ("den letzten", "Daniel Schmidt"), ("the first one", "Daniel Müller")])
def test_who_by_name_or_count(ai, two, text, who):
    got = []
    ai.pick_contact("Daniel", True, "de", Rnd(), lambda c, r: got.append(c[0]) or "ok")
    assert ask(ai, text, f=True)[0] == "ok" and got == [who]


def test_who_unclear_asks_again_or_gives_up(ai, two):
    ai.pick_contact("Daniel", True, "en", Rnd(), lambda c, r: "called")
    reply, rnd = ask(ai, "Daniel", f=True, lang="en")
    assert reply == "Who do you mean: Daniel Müller or Daniel Schmidt?" and rnd.listen == ai.FOLLOW_ASK
    reply, rnd = ask(ai, "the third", lang="en")
    assert reply == "There were only 2." and rnd.listen == ai.FOLLOW_ASK
    assert ask(ai, "Wie ist eigentlich das Wetter heute in Berlin?")[0] is None  # a new request
    assert ask(ai, "keinen von beiden")[0] == "Abgebrochen." and ai.context() is None


def test_contact_lookup_resumes_with_the_chosen_one(ai, two, monkeypatch):
    monkeypatch.setattr(ai, "llm", lambda *a, **k: "phone Daniel")
    rnd = Rnd()
    assert ai.do_contact("Wie ist die Nummer von Daniel?", False, "fr", rnd).endswith("Qui voulez-vous dire ?")
    reply, rnd = ask(ai, "le deuxième", lang="fr")
    assert reply == "Daniel Schmidt, Travail: plus 4 9 3 0 7 6 5 4 3 2 1."


def test_drafts_do_not_ask_who(ai, two, monkeypatch):
    monkeypatch.setattr(ai, "llm", lambda *a, **k: "Daniel | Bin unterwegs.")
    rnd = Rnd()
    assert ai.do_draft("message", "Schreib Daniel: bin unterwegs", False, "de", rnd).startswith("Entwurf an Daniel:")
    assert ai.context() is None


def test_calling_digits_needs_no_contact(ai, monkeypatch):
    monkeypatch.setattr(ai, "llm", lambda *a, **k: "any 0 1 2 3 4")
    rnd = Rnd()
    q = ai.do_call("Wähl null eins zwei drei vier", False, "de", rnd)
    assert q.question == "0 1 2 3 4 anrufen?"


# --- follow-ups: the open microphone and the button -----------------------------------------------------------
@pytest.fixture
def dialog(ai, cal, monkeypatch):
    glib = FakeGLib()
    said, rounds, logged = [], [], []
    monkeypatch.setattr(ai, "GLib", glib)
    monkeypatch.setattr(ai, "locked", lambda: False)
    monkeypatch.setattr(ai, "feedback", lambda e: None)
    monkeypatch.setattr(ai, "log", logged.append)
    monkeypatch.setattr(ai, "speak", lambda text, lang, then=None: said.append((text, then)))
    monkeypatch.setattr(ai, "llm", lambda *a, **k: pytest.fail("a follow-up never asks the model"))
    monkeypatch.setattr(ai, "prefs", lambda: dict(ai.PREFS))
    monkeypatch.setattr(ai, "duck", lambda: None)
    monkeypatch.setattr(ai, "default_source", lambda: "hal_input")  # no headset

    real = ai.Round

    def new_round(kind="command", *args, **kw):
        r = real.__new__(real)
        r.t = {"press": 0.0}
        r.kind, r.kw, r.listening, r.stopped = kind, kw, True, False
        r.raw2, r.silent, r.listen = None, False, 0
        r.stop = lambda: setattr(r, "stopped", True)
        rounds.append(r)
        return r

    monkeypatch.setattr(ai, "Round", new_round)
    ai.CURRENT = None
    return said, rounds, logged


def test_answer_with_a_list_opens_the_microphone_once_spoken(ai, dialog):
    said, rounds, logged = dialog
    ai.calendar_list((TODAY, 1), False, "de", Rnd())
    r = ai.Round()
    ai.CURRENT = r
    r.handle("Wo ist der erste?")
    (text, then), = said
    assert text == "Zahnarzt: Praxis Dr. Beispiel, Hauptstraße 1."
    assert ai.CURRENT is r  # the button waits while the reply is spoken
    entry = logged[-1]
    assert entry["intent"] == "followup" and entry["listen"] == ai.FOLLOW_LISTEN and "text" not in entry
    then()
    follow = ai.CURRENT
    assert follow.kind == "follow" and follow.kw == {"seconds": ai.FOLLOW_LISTEN}


def test_open_microphone_takes_the_next_request(ai, dialog, monkeypatch):
    said, rounds, logged = dialog
    monkeypatch.setattr(ai, "llm", lambda *a, **k: "time - casual de")
    ai.calendar_list((TODAY, 1), False, "de", Rnd())
    r = ai.Round("follow")
    ai.CURRENT = r
    r.handle("Wie spät ist es")  # no follow-up question, a request of its own: carried out like after the button
    (_text, then), = said
    assert logged[-1]["intent"] == "time" and logged[-1]["listen"] == ai.FOLLOW_LISTEN and then is not None


def test_every_spoken_answer_opens_the_microphone(ai, dialog, monkeypatch):
    said, rounds, logged = dialog
    ai.calendar_list((TODAY, 1), False, "de", Rnd())
    monkeypatch.setattr(ai, "follow_up", lambda ctx, text, f, lang, rnd: "Gut.")
    r = ai.Round()
    ai.CURRENT = r
    r.handle("Und der zweite?")  # an answer that names nothing either waits for the next request
    (text, then), = said
    assert text == "Gut." and ai.CURRENT is r and logged[-1]["listen"] == ai.FOLLOW_LISTEN
    then()
    assert ai.CURRENT.kind == "follow" and ai.CURRENT.kw == {"seconds": ai.FOLLOW_LISTEN}


def test_button_during_the_open_microphone_ends_it(ai, dialog):
    said, rounds, logged = dialog
    follow = ai.Round("follow")
    ai.CURRENT = follow
    ai.press()
    assert follow.stopped and follow.cancelled and ai.CURRENT is None and rounds == [follow] and said == []
    assert logged[-1]["result"] == "stopped" and logged[-1]["kind"] == "follow"


def test_button_while_answering_interrupts(ai, dialog, monkeypatch):
    _said, rounds, logged = dialog
    ducked = []
    monkeypatch.setattr(ai, "duck", lambda: ducked.append(1))
    busy = ai.Round()
    busy.listening = False  # heard, now answering or waiting for its words to end
    ai.CURRENT = busy
    ai.press()
    assert busy.cancelled and not busy.stopped and ducked == [1]
    assert logged[-1]["result"] == "interrupted" and logged[-1]["kind"] == "command"
    assert ai.CURRENT is rounds[-1] and ai.CURRENT is not busy


def test_button_again_while_listening_ends_the_request(ai, dialog, monkeypatch):
    _said, rounds, logged = dialog
    monkeypatch.setattr(ai, "duck", lambda: pytest.fail("nothing to turn down"))
    phases = []
    monkeypatch.setattr(ai, "set_phase", phases.append)
    ai.press()  # pressed: it listens
    first = ai.CURRENT
    ai.press()  # pressed again before a word: done, no new round
    assert first.stopped and first.cancelled and ai.CURRENT is None and rounds == [first]
    assert phases == ["idle"] and logged[-1]["result"] == "stopped"
    ai.press()  # the next press starts a request again
    assert ai.CURRENT is rounds[-1] is not first


def test_button_on_a_question_counts_as_no(ai, dialog):
    _said, rounds, logged = dialog
    done = []
    asking = ai.CURRENT = ai.Round("confirm", ai.Confirm("Anrufen?", lambda: done.append(1)))
    ai.press()
    assert asking.stopped and done == [] and logged[-1]["kind"] == "confirm"
    assert ai.CURRENT is None and _said == []  # no "Abgebrochen.": the button said it


def test_button_when_idle_turns_nothing_down(ai, dialog, monkeypatch):
    _said, rounds, logged = dialog
    monkeypatch.setattr(ai, "duck", lambda: pytest.fail("nothing to interrupt"))
    ai.press()
    assert ai.CURRENT is rounds[-1] and logged == []


def test_button_while_the_model_thinks_restarts_after_unwinding(ai, dialog, monkeypatch):
    _said, rounds, logged = dialog
    cancelled = []
    monkeypatch.setattr(ai, "cancel_work", lambda: cancelled.append(1))
    working = ai.CURRENT = ai.Round()
    working.listening = False
    monkeypatch.setattr(ai, "WORK", [{}])
    ai.press()
    assert cancelled == [1] and working.cancelled and working.restart
    assert ai.CURRENT is working and len(rounds) == 1  # its llm() raises Cancelled, Round.run starts anew


@pytest.mark.parametrize("restart", [True, False])
def test_a_cancelled_step_unwinds_quietly(ai, dialog, monkeypatch, restart):
    said, rounds, logged = dialog
    monkeypatch.setattr(ai, "set_phase", lambda phase: logged.append({"phase": phase}))
    r = ai.CURRENT = ai.Round()
    r.restart = restart

    def step(text):  # the button came while this step waited for the model
        raise ai.Cancelled()
    assert r.run(step, "Wie spät ist es") is False
    assert said == [] and not any("error" in e for e in logged)
    if restart:
        assert ai.CURRENT is rounds[-1] is not r
    else:
        assert ai.CURRENT is None and logged[-1] == {"phase": "idle"}


def test_a_dropped_round_does_not_work(ai, dialog):
    _said, _rounds, _logged = dialog
    r = ai.Round()
    r.cancelled = True
    assert r.run(lambda text: pytest.fail("dropped"), "Wie spät ist es") is False


def test_stop_while_speaking_only_stops(ai, dialog, monkeypatch):
    """A long press left at "Nothing" (plinius-assist calls Stop): nothing new starts."""
    _said, rounds, logged = dialog
    speaking = ai.CURRENT = ai.Round()
    speaking.listening = False
    ai.stop()
    assert speaking.cancelled and rounds == [speaking] and ai.CURRENT is None
    assert logged[-1]["result"] == "interrupted"


def test_stop_while_listening_ends_the_request(ai, dialog):
    _said, rounds, logged = dialog
    listening = ai.CURRENT = ai.Round()
    ai.stop()
    assert listening.stopped and ai.CURRENT is None and logged[-1]["result"] == "stopped" and rounds == [listening]


def test_stop_while_the_model_thinks_unwinds_without_a_new_request(ai, dialog, monkeypatch):
    _said, rounds, _logged = dialog
    cancelled = []
    monkeypatch.setattr(ai, "cancel_work", lambda: cancelled.append(1))
    working = ai.CURRENT = ai.Round()
    working.listening = False
    monkeypatch.setattr(ai, "WORK", [{}])
    ai.stop()
    assert cancelled == [1] and working.cancelled and not getattr(working, "restart", False)


def test_stop_when_idle_does_nothing(ai, dialog, monkeypatch):
    _said, rounds, logged = dialog
    monkeypatch.setattr(ai, "duck", lambda: pytest.fail("nothing to interrupt"))
    ai.stop()
    assert ai.CURRENT is None and rounds == [] and logged == []


def test_end_of_a_round_turns_the_music_up_again(ai, monkeypatch):
    up = []
    monkeypatch.setattr(ai, "unduck", lambda: up.append(1))
    ai.CURRENT = object()
    ai.end_round()
    assert ai.CURRENT is None and up == [1]


def test_listen_again_when_the_microphone_fails(ai, dialog, monkeypatch):
    _said, _rounds, logged = dialog

    def broken(*a, **k):
        raise GLib.Error("no dictation")
    monkeypatch.setattr(ai, "Round", broken)
    ai.listen_again(5)
    assert ai.CURRENT is None and logged[-1]["result"] == "dictate failed"


def test_round_waits_shorter_after_an_answer(ai, monkeypatch):
    glib = FakeGLib()
    monkeypatch.setattr(ai, "GLib", glib)
    logged = []
    monkeypatch.setattr(ai, "log", logged.append)
    r = ai.Round("follow", seconds=5)
    (sid,) = glib.of_kind("seconds")
    assert glib.sources[sid][1] == 5 and r.listening
    glib.fire(sid)
    assert not r.listening and logged[-1]["result"] == "no follow-up" and ai.CURRENT is None
    ai.Round()
    assert sorted(glib.sources[s][1] for s in glib.of_kind("seconds")) == [ai.QUIET, 12]


def activity(r, a):
    r.on_signal(None, None, "/org/plinius/Dictate1", "org.plinius.Dictate1", "Activity", GLib.Variant("(s)", (a,)), None)


def test_three_quiet_seconds_end_the_request(ai, monkeypatch):
    glib = FakeGLib()
    monkeypatch.setattr(ai, "GLib", glib)
    logged = []
    monkeypatch.setattr(ai, "log", logged.append)
    monkeypatch.setattr(ai, "call", lambda *a, **k: None)
    r = ai.CURRENT = ai.Round()
    activity(r, "listening")  # the microphone is open, nobody speaks
    (quiet,) = [s for s in glib.of_kind("seconds") if glib.sources[s][1] == ai.QUIET == 3]
    glib.fire(quiet)
    assert not r.listening and ai.CURRENT is None and logged[-1]["result"] == "nothing heard"
    assert glib.of_kind("seconds") == [] and r.quiet == 0 and r.timeout == 0


def test_words_keep_the_request_and_a_wordless_sound_waits_three_seconds_more(ai, monkeypatch):
    glib = FakeGLib()
    monkeypatch.setattr(ai, "GLib", glib)
    monkeypatch.setattr(ai, "log", lambda e: None)
    monkeypatch.setattr(ai, "call", lambda *a, **k: None)
    r = ai.CURRENT = ai.Round()
    first = r.quiet
    activity(r, "speech")
    assert r.quiet == 0 and first in glib.removed and r.listening
    assert [glib.sources[s][1] for s in glib.of_kind("seconds")] == [12]
    activity(r, "recognizing")
    activity(r, "speech")  # more words while the first ones are recognized
    assert glib.of_kind("seconds") == [r.timeout]
    activity(r, "listening")  # the utterance held no text (a cough): QUIET more seconds
    assert r.quiet and glib.sources[r.quiet][1] == ai.QUIET
    again = r.quiet
    activity(r, "listening")
    assert r.quiet == again  # armed once
    glib.fire(r.timeout)  # the long window may still end first: the quiet one goes with it
    assert r.quiet == 0 and again in glib.removed and ai.CURRENT is None


@pytest.mark.parametrize("kind,window", [
    # Words began within the open microphone's seconds: they may take as long as after the button
    ("follow", 12),
    ("confirm", 5),
])
def test_answers_keep_their_own_window(ai, monkeypatch, kind, window):
    glib = FakeGLib()
    monkeypatch.setattr(ai, "GLib", glib)
    monkeypatch.setattr(ai, "call", lambda *a, **k: None)
    r = ai.Round(kind, ai.Confirm("Anrufen?", lambda: None) if kind == "confirm" else None, seconds=5)
    activity(r, "speech")
    activity(r, "listening")
    assert r.quiet == 0 and [glib.sources[s][1] for s in glib.of_kind("seconds")] == [window]


# --- events with place, end and note ------------------------------------------------------------------------
class ITime:
    def __init__(self, dt=None, date=False, zone=None, utc=False, null=False):
        self.dt, self.date, self.zone, self.utc, self.null = dt, date, zone, utc, null

    def is_date(self):
        return self.date

    def is_null_time(self):
        return self.null

    def get_timezone(self):
        return self.zone

    def is_utc(self):
        return self.utc

    def as_timet_with_zone(self, zone):
        return int(self.dt.timestamp())

    def get_year(self):
        return self.dt.year

    def get_month(self):
        return self.dt.month

    def get_day(self):
        return self.dt.day

    def get_hour(self):
        return self.dt.hour

    def get_minute(self):
        return self.dt.minute


class IComp:
    def __init__(self, summary, location=None, note=None):
        self.s, self.l, self.n = summary, location, note

    def get_summary(self):
        return self.s

    def get_location(self):
        return self.l

    def get_description(self):
        return self.n


def test_events_bring_place_end_and_note(ai, monkeypatch):
    utc_at = datetime.datetime(2026, 12, 7, 9, 0, tzinfo=datetime.timezone.utc)
    items = [(IComp("Zahnarzt", " Hauptstraße 1 ", "Krone"), ITime(utc_at, utc=True),
              ITime(utc_at + datetime.timedelta(hours=1), utc=True)),
             (IComp("Urlaub", "", None), ITime(datetime.datetime(2026, 12, 8), date=True),
              ITime(datetime.datetime(2026, 12, 9), date=True)),
             (IComp(None), ITime(datetime.datetime(2026, 12, 7, 18, 30)), ITime(null=True)),
             (IComp("Zahnarzt", "doppelt"), ITime(utc_at, utc=True), None)]

    class Client:
        def generate_instances_sync(self, start, end, cancel, cb, data):
            for comp, s, e in items:
                cb(comp, s, e)

    class Broken:
        def generate_instances_sync(self, *a):
            raise GLib.Error("offline")

    monkeypatch.setattr(ai, "calendars", lambda: iter([("a", Client()), ("b", Broken())]))
    monkeypatch.setattr(ai, "ICalGLib", Proxy(Stub(), Timezone=Stub()))
    now = datetime.datetime.now().astimezone()
    evs = ai.events(now, now)
    assert [e.summary for e in evs] == ["Zahnarzt", "?", "Urlaub"]  # by start, the duplicate dropped
    dentist, floating, holiday = evs
    assert dentist.start == utc_at and dentist.end == utc_at + datetime.timedelta(hours=1)
    assert (dentist.location, dentist.note) == ("Hauptstraße 1", "Krone")
    assert floating.start.hour == 18 and floating.end is None and floating.location is None
    assert holiday.allday and holiday.end.day == 9 and holiday.location is None and holiday.note is None


def test_calling_a_name_with_two_hits_ends_in_a_question_before_dialling(ai, dialog, two, monkeypatch):
    said, rounds, logged = dialog
    monkeypatch.setattr(ai, "llm", lambda *a, **k: "work Daniel")
    rnd = Rnd()
    assert ai.do_call("Ruf Daniel im Büro an", False, "de", rnd).endswith("Wen meinst du?")
    r = ai.Round()
    ai.CURRENT = r
    monkeypatch.setattr(ai, "llm", lambda *a, **k: pytest.fail("a follow-up never asks the model"))
    r.handle("Den ersten")  # Daniel Müller has no work number
    assert said[-1][0] == "Für Daniel Müller gibt es diese Nummer nicht."
    ai.pick_contact("Daniel", False, "de", Rnd(), lambda c, r: ai.call_confirm(c, "work", False, "de", r))
    r = ai.Round()
    ai.CURRENT = r
    r.handle("Schmidt")
    text, then = said[-1]
    assert text == "Daniel Schmidt bei der Arbeit anrufen?" and logged[-1]["asks"] is True
    then()
    assert ai.CURRENT.kind == "confirm"


def test_button_when_the_microphone_cannot_start(ai, dialog, monkeypatch):
    _said, _rounds, logged = dialog

    def broken(*a, **k):
        raise GLib.Error("no dictation")
    monkeypatch.setattr(ai, "Round", broken)
    ai.press()
    assert ai.CURRENT is None and logged[-1]["result"] == "dictate failed"



# --- GNOME Settings > AI (org.plinius.ai) ------------------------------------------------------------------
class FakeSettings:
    values = {}

    def __init__(self, schema):
        assert schema == "org.plinius.ai"

    @classmethod
    def new(cls, schema):
        return cls(schema)

    def get_boolean(self, key):
        return self.values[key]

    def get_string(self, key):
        return self.values[key]

    def get_uint(self, key):
        return self.values[key]


class FakeSource:
    def __init__(self, has):
        self.has = has

    def lookup(self, schema, recursive):
        return object() if self.has and schema == "org.plinius.ai" else None


@pytest.mark.parametrize("source", [None, FakeSource(False)])
def test_prefs_without_the_schema_are_the_defaults(ai, monkeypatch, source):
    monkeypatch.setattr(ai, "Gio", Proxy(Gio, SettingsSchemaSource=Proxy(Gio.SettingsSchemaSource,
                                                                         get_default=lambda: source)))
    assert ai.prefs() == {"follow-up-listening": True, "address": "auto", "language": "auto", "lock-screen": True,
                          "history-days": 30}


def test_prefs_from_settings(ai, monkeypatch):
    FakeSettings.values = {"follow-up-listening": False, "address": "formal", "language": "fr", "lock-screen": False,
                           "history-days": 7}
    monkeypatch.setattr(ai, "Gio", Proxy(Gio, Settings=FakeSettings, SettingsSchemaSource=Proxy(
        Gio.SettingsSchemaSource, get_default=lambda: FakeSource(True))))
    assert ai.prefs() == FakeSettings.values


@pytest.mark.parametrize("address, language, heard, result", [
    ("auto", "auto", (False, "en"), (False, "en")),
    ("formal", "auto", (False, "en"), (True, "en")),
    ("informal", "de", (True, "en"), (False, "de")),
])
def test_settings_win_over_what_was_heard(ai, address, language, heard, result):
    p = dict(ai.PREFS, address=address, language=language)
    assert ai.apply_prefs(p, *heard) == result


def test_locked_phone_without_the_lock_screen_setting(ai, dialog, monkeypatch):
    said, _rounds, logged = dialog
    ai.calendar_list((TODAY, 1), False, "de", Rnd())
    monkeypatch.setattr(ai, "locked", lambda: True)
    monkeypatch.setattr(ai, "prefs", lambda: dict(ai.PREFS, **{"lock-screen": False, "address": "formal"}))
    monkeypatch.setattr(ai, "SYSLANG", "de")
    r = ai.Round()
    ai.CURRENT = r
    r.handle("Wie spät ist es?")  # not even the time: no model asked
    assert [text for text, _then in said] == ["Bitte entsperren Sie zuerst das Telefon."]
    assert logged[-1]["intent"] == "locked" and ai.context() is None and ai.CURRENT is r


def test_follow_up_in_the_language_set(ai, dialog, monkeypatch):
    said, _rounds, logged = dialog
    ai.calendar_list((TODAY, 1), False, "de", Rnd())
    monkeypatch.setattr(ai, "prefs", lambda: dict(ai.PREFS, language="en"))
    r = ai.Round()
    ai.CURRENT = r
    r.handle("Wo ist der zweite?")
    assert said[-1][0] == "No place saved for Elternabend."


def test_no_follow_up_listening_after_a_list_but_after_a_question(ai, dialog, two, monkeypatch):
    said, _rounds, logged = dialog
    monkeypatch.setattr(ai, "prefs", lambda: dict(ai.PREFS, **{"follow-up-listening": False}))
    ai.calendar_list((TODAY, 1), False, "de", Rnd())
    r = ai.Round()
    ai.CURRENT = r
    r.handle("Wo ist der erste?")
    assert said[-1][1] is None and ai.CURRENT is None and "listen" not in logged[-1]
    # "Wen meinst du?" is a question: its answer is still awaited
    ai.pick_contact("Daniel", False, "de", Rnd(), lambda c, r: "ok")
    r = ai.Round()
    ai.CURRENT = r
    r.handle("Daniel")
    assert said[-1][0].startswith("Wen meinst du") and said[-1][1] is not None


def test_stage_one_answer_takes_the_settings(ai, dialog, monkeypatch):
    said, _rounds, logged = dialog
    ai.forget()
    monkeypatch.setattr(ai, "prefs", lambda: dict(ai.PREFS, address="formal", language="de"))
    monkeypatch.setattr(ai, "llm", lambda *a, **k: "battery - casual en")
    monkeypatch.setattr(ai, "battery", lambda: (80, False))
    r = ai.Round()
    ai.CURRENT = r
    r.handle("how much battery is left")
    assert said[-1][0] == "Der Akku ist zu 80 Prozent geladen."
    assert logged[-1]["style"] == "formal" and logged[-1]["lang"] == "de"


def test_schema_matches_the_assistant():
    import xml.etree.ElementTree as ET
    root = ET.parse(DIR / "org.plinius.ai.gschema.xml").getroot()
    keys = {k.get("name"): k.findtext("default") for k in root.iter("key")}
    assert keys == {"follow-up-listening": "true", "address": "'auto'", "language": "'auto'", "lock-screen": "true",
                    "history-days": "30", "button-claimed": "false"}
    days = next(k for k in root.iter("key") if k.get("name") == "history-days")
    assert days.get("type") == "u" and days.find("range").attrib == {"min": "0", "max": "365"}
    assert 'install -Dm644 org.plinius.ai.gschema.xml -t "$pkgdir/usr/share/glib-2.0/schemas"' in (DIR / "PKGBUILD").read_text()


# --- the state on the bus: Phosh lights the notch from it (phosh-plinius 0142) -------------------------------
class Session:
    """The session bus as the assistant uses it: what it exports, owns, emits and subscribes."""

    def __init__(self):
        self.registered, self.emitted, self.subs, self.unsubs = [], [], [], []

    def register_object(self, path, iface, method, get_property, set_property):
        self.registered.append((path, iface, method, get_property, set_property))
        return 1

    def emit_signal(self, dest, path, iface, name, params):
        self.emitted.append((dest, path, iface, name, params))

    def signal_subscribe(self, *args):
        self.subs.append(args)
        return len(self.subs)

    def signal_unsubscribe(self, sub):
        self.unsubs.append(sub)

    def states(self):
        return [p.unpack()[1]["State"] for *_, name, p in self.emitted if name == "PropertiesChanged"]


@pytest.fixture
def bus(ai, monkeypatch):
    session, owned, calls, said, logged = Session(), [], [], [], []
    monkeypatch.setattr(ai, "SESSION", session)
    monkeypatch.setattr(ai, "Gio", Proxy(Gio, bus_own_name_on_connection=lambda *a: owned.append(a)))
    monkeypatch.setattr(ai, "GLib", FakeGLib())
    monkeypatch.setattr(ai, "call", lambda bus, name, path, iface, method, *a, **k: calls.append(method))
    monkeypatch.setattr(ai, "locked", lambda: False)
    monkeypatch.setattr(ai, "feedback", lambda e: None)
    monkeypatch.setattr(ai, "log", logged.append)
    monkeypatch.setattr(ai, "speak", lambda text, lang, then=None: said.append(text))
    monkeypatch.setattr(ai, "prefs", lambda: dict(ai.PREFS))
    monkeypatch.setattr(ai, "default_source", lambda: "hal_input")  # no headset
    ai.export_phase()
    ai.CURRENT = None
    return session, owned, calls, said, logged


def heard(r, text):
    r.on_signal(None, None, "/org/plinius/Dictate1", "org.plinius.Dictate1", "Text", GLib.Variant("(s)", (text,)), None)


def run_idle(ai):
    glib = ai.GLib
    (sid,) = glib.of_kind("idle")
    glib.fire(sid)


def test_state_is_exported_and_owned(ai, bus):
    session, owned, *_ = bus
    (path, iface, method, get_property, set_property), = session.registered
    assert path == "/org/plinius/Assistant1" and iface.name == "org.plinius.Assistant1"
    assert [(p.name, p.signature) for p in iface.properties] == [("State", "s")]
    assert [(m.name, list(m.in_args), list(m.out_args)) for m in iface.methods] == [("Press", [], []), ("Stop", [], [])]
    assert method is ai.on_method_call and set_property is None
    (conn, name, flags, *_), = owned
    assert conn is session and name == "org.plinius.Assistant1"
    assert get_property(None, ":1.9", path, iface.name, "State").unpack() == "idle"
    assert get_property(None, ":1.9", path, iface.name, "Other") is None


@pytest.mark.parametrize("method, called", [("Press", "press"), ("Stop", "stop")])
def test_the_button_comes_as_a_method_call(ai, bus, monkeypatch, method, called):
    """plinius-assist calls Press for the press set for the assistant, Stop for a long press at "Nothing"."""
    got, returned = [], []
    monkeypatch.setattr(ai, "press", lambda: got.append("press"))
    monkeypatch.setattr(ai, "stop", lambda: got.append("stop"))
    invocation = types.SimpleNamespace(return_value=returned.append)
    ai.on_method_call(None, ":1.20", "/org/plinius/Assistant1", "org.plinius.Assistant1", method, None, invocation)
    assert got == [called] and returned == [None]


def test_state_changes_are_signalled_once(ai, bus):
    session, *_ = bus
    ai.set_phase("listening")
    ai.set_phase("listening")
    (dest, path, iface, name, params), = session.emitted
    assert (dest, path, iface, name) == (None, "/org/plinius/Assistant1", "org.freedesktop.DBus.Properties",
                                        "PropertiesChanged")
    assert params.get_type_string() == "(sa{sv}as)"
    assert params.unpack() == ("org.plinius.Assistant1", {"State": "listening"}, [])


def test_nothing_signalled_before_the_export(ai, monkeypatch):
    session = Session()
    monkeypatch.setattr(ai, "SESSION", session)
    ai.set_phase("working")
    assert ai.PHASE == "working" and session.emitted == []


def test_a_round_listens_works_and_ends(ai, bus, monkeypatch):
    session, _owned, calls, said, _logged = bus
    monkeypatch.setattr(ai, "llm", lambda *a, **k: "time - casual de")
    r = ai.CURRENT = ai.Round()
    assert ai.PHASE == "listening" and calls == ["Start"]
    heard(r, "Wie spät ist es")
    assert ai.PHASE == "working" and calls == ["Start", "Stop"]  # signalled before the model is asked
    run_idle(ai)
    assert session.states() == ["listening", "working", "idle"]
    # the time, spoken once the light is out; the round waits for it, then the microphone opens again
    assert len(said) == 1 and ai.CURRENT is r


@pytest.mark.parametrize("language,started", [
    ("de", ("StartWith", ({"language": "de"},))),
    ("fr", ("StartWith", ({"language": "fr"},))),
    # As heard: Parakeet picks the language
    ("auto", ("Start", None)),
])
def test_dictation_starts_in_the_language_set(ai, bus, monkeypatch, language, started):
    got = []
    monkeypatch.setattr(ai, "call", lambda bus, name, path, iface, method, args=None, *a, **k:
                        got.append((method, args.unpack() if args is not None else None)))
    monkeypatch.setattr(ai, "prefs", lambda: dict(ai.PREFS, language=language))
    ai.CURRENT = ai.Round()
    assert got == [started]


def test_dictation_depends_on_the_second_try():
    pkgbuild = (PKG / "plinius-ai" / "PKGBUILD").read_text()
    assert "'plinius-dictate>=0.4'" in pkgbuild and " plinius-dictate-canary " in pkgbuild


def test_nothing_heard_ends_the_light(ai, bus):
    session, *_ = bus
    ai.CURRENT = ai.Round("follow", seconds=5)
    (sid,) = ai.GLib.of_kind("seconds")
    ai.GLib.fire(sid)
    assert session.states() == ["listening", "idle"] and ai.CURRENT is None


def test_a_confirmation_works_then_ends(ai, bus):
    session, _owned, _calls, said, _logged = bus
    done = []
    r = ai.CURRENT = ai.Round("confirm", ai.Confirm("Anrufen?", lambda: done.append(1) or None), "de", "casual")
    heard(r, "ja")
    run_idle(ai)
    assert done == [1] and said == [] and session.states() == ["listening", "working", "idle"]


def test_a_request_on_the_open_microphone_is_carried_out(ai, bus, monkeypatch):
    session, _owned, _calls, said, _logged = bus
    monkeypatch.setattr(ai, "llm", lambda *a, **k: "time - casual de")
    ai.forget()
    r = ai.CURRENT = ai.Round("follow", seconds=5)
    heard(r, "Wie spät ist es")
    run_idle(ai)
    assert session.states() == ["listening", "working", "idle"] and len(said) == 1


def test_a_question_back_listens_again(ai, bus, monkeypatch):
    session, _owned, _calls, _said, _logged = bus
    asked = []
    monkeypatch.setattr(ai, "speak", lambda text, lang, then=None: asked.append(then))
    monkeypatch.setattr(ai, "llm", lambda *a, **k: "call - casual de")
    monkeypatch.setattr(ai, "do_call", lambda *a: ai.Confirm("Daniel anrufen?", lambda: None))
    r = ai.CURRENT = ai.Round()
    heard(r, "Ruf Daniel an")
    run_idle(ai)
    asked[0]()  # the question is spoken: the microphone opens for yes or no
    assert session.states() == ["listening", "working", "idle", "listening"]
    assert ai.CURRENT.kind == "confirm"


def test_the_microphone_that_cannot_start_leaves_no_light(ai, bus, monkeypatch):
    session, *_ = bus

    def start(bus_, name, path, iface, method, *a, **k):
        raise GLib.Error("no dictation")
    monkeypatch.setattr(ai, "call", start)
    with pytest.raises(GLib.Error):
        ai.Round()
    assert session.states() == ["listening", "idle"] and session.unsubs == [1, 2, 3]


@pytest.mark.parametrize("voice", [True, False])
def test_a_failing_step_frees_the_button_and_the_notch(ai, bus, monkeypatch, voice):
    session, _owned, _calls, said, logged = bus

    def gone(*a, **k):
        raise ConnectionRefusedError("llama-server")
    monkeypatch.setattr(ai, "llm", gone)
    if not voice:
        def mute(text, lang, then=None):
            raise GLib.Error("no speech")
        monkeypatch.setattr(ai, "speak", mute)
    r = ai.CURRENT = ai.Round()
    heard(r, "Was ist die Hauptstadt von Frankreich")
    run_idle(ai)
    assert ai.CURRENT is None and session.states()[-1] == "idle"
    assert logged[-1]["error"] == "ConnectionRefusedError" and "text" not in logged[-1]
    assert said == (["Das hat nicht geklappt."] if voice else [])


def test_the_microphone_level_goes_on_to_phosh(ai, bus):
    session, *_ = bus
    r = ai.CURRENT = ai.Round()
    assert [s[2] for s in session.subs] == ["Text", "Activity", "Level"]
    r.on_signal(None, None, "/org/plinius/Dictate1", "org.plinius.Dictate1", "Level", GLib.Variant("(d)", (0.62,)), None)
    dest, path, iface, name, params = session.emitted[-1]
    assert (dest, path, iface, name) == (None, "/org/plinius/Assistant1", "org.plinius.Assistant1", "Level")
    assert params.unpack() == (0.62,) and ai.PHASE == "listening"
    assert "<signal name='Level'><arg name='level' type='d'/></signal>" in ai.ASSISTANT_XML


def test_no_level_before_the_export(ai, monkeypatch):
    session = Session()
    monkeypatch.setattr(ai, "SESSION", session)
    ai.send_level(0.5)
    assert session.emitted == []


@pytest.mark.parametrize("text, model", [("Welches Datum haben wir?", "time"), ("Was für ein Tag haben wir?", "question"),
                                         ("Was für ein Wochentag haben wir.", "question"), ("What day is it?", "other"),
                                         ("On est quel jour ?", "question")])
def test_date_questions_get_the_date(ai, text, model):
    assert ai.rules(text, model) == "date"


def test_a_date_in_a_calendar_request_stays_there(ai):
    assert ai.rules("Trag am Datum 5. Januar einen Termin ein", "calendar") == "calendar"


@pytest.mark.parametrize("number, said", [("+49 151 2345678", "plus 4 9 1 5 1 2 3 4 5 6 7 8"),
                                          ("(030) 765-4321", "0 3 0 7 6 5 4 3 2 1")])
def test_numbers_are_read_digit_by_digit(ai, number, said):
    assert ai.digits(number, "de") == said


@pytest.mark.parametrize("mail, lang, said", [("max.muster@example.org", "de", "max Punkt muster ät example Punkt org"),
                                              ("jo@example.org", "fr", "jo arobase example point org"),
                                              ("jo@example.org", "en", "jo at example dot org"),
                                              ("jo@example.org", "nl", "jo ät example Punkt org")])
def test_mail_addresses_are_read_out(ai, mail, lang, said):
    assert ai.address(mail, lang) == said


def test_drafts_are_read_out(ai, two, monkeypatch):
    monkeypatch.setattr(ai, "llm", lambda *a, **k: "Daniel | Bin unterwegs.")
    rnd = Rnd()
    ai.do_draft("message", "Schreib Daniel: bin unterwegs", False, "de", rnd)
    assert rnd.silent is False


def test_no_notifications_at_all():
    # it only reads Phosh's list ("Gibt's was Neues?", org.plinius.Notifications1), it never sends one
    text = SCRIPT.read_text()
    assert '"Notify"' not in text and "/org/freedesktop/Notifications" not in text
    assert "org.gtk.Notifications" not in text and "send_notification" not in text
    assert text.count('"org.freedesktop.Notifications"') == 1 and '"org.plinius.Notifications1", "List"' in text


def test_all_details_of_a_contact_are_read_out(ai):
    c = ("Eva Beispiel", [("FN", "", "Eva Beispiel"), ("TEL", "CELL", "+49 151 2345678"),
                          ("EMAIL", "", "eva@example.org"), ("ADR", "", ";;Hauptstraße 1;Berlin;;10115;")])
    assert ai.contact_reply(c, "all", False, "de", Rnd()) == (
        "Eva Beispiel, Mobil: plus 4 9 1 5 1 2 3 4 5 6 7 8. E-Mail: eva ät example Punkt org. Hauptstraße 1 Berlin 10115.")
    assert ai.contact_reply(c, "email", False, "en", Rnd()) == "Eva Beispiel, E-Mail: eva at example dot org."


# --- which voice speaks -------------------------------------------------------------------------------------------
def voice_dirs(tmp_path, monkeypatch, ai, chosen=None):
    system, user = tmp_path / "system", tmp_path / "user"
    monkeypatch.setattr(ai, "SPEECH_VOICES", (str(system), str(user)))
    monkeypatch.setattr(ai, "chosen_voices", lambda: dict(chosen or {}))

    def put(root, folder, data):
        (root / folder).mkdir(parents=True)
        (root / folder / "voice.json").write_text(data if isinstance(data, str) else json.dumps(data))
    return system, user, put


def test_voices_of_piper_and_pocket_tts(ai, tmp_path, monkeypatch):
    system, user, put = voice_dirs(tmp_path, monkeypatch, ai)
    # As plinius-speech installs them: Piper one voice per folder, Pocket TTS a list per language
    put(system, "de_DE-thorsten-medium", {"id": "de_DE-thorsten-medium", "language": "de", "default": True})
    put(system, "en_US-joe-medium", {"id": "en_US-joe-medium", "language": "en", "default": True})
    put(system, "pocket-fr", {"engine": "pocket", "language": "fr", "voices": [
        {"id": "pocket-fr-a", "file": "voices/a.safetensors"},
        {"id": "pocket-fr-b", "file": "voices/b.safetensors", "default": True}]})
    assert ai.voices() == {"de": "de_DE-thorsten-medium", "en": "en_US-joe-medium", "fr": "pocket-fr-b"}


def test_voices_the_one_chosen_in_settings(ai, tmp_path, monkeypatch):
    system, user, put = voice_dirs(tmp_path, monkeypatch, ai,
                                   chosen={"de": "pocket-de-juergen", "en": "gone", "fr": "phonon-fr-x"})
    put(system, "de_DE-thorsten-medium", {"id": "de_DE-thorsten-medium", "language": "de", "default": True})
    put(system, "pocket-de", {"language": "de", "voices": [{"id": "pocket-de-juergen", "default": True}]})
    put(system, "en_US-joe-medium", {"id": "en_US-joe-medium", "language": "en"})
    # Phonon voices downloaded into the user's folder count too
    put(user, "phonon-fr", {"engine": "phonon", "language": "fr", "voices": [{"id": "phonon-fr-x", "voice": "x"}]})
    # A chosen voice that is no longer installed is not asked for: plinius-speech would refuse it
    assert ai.voices() == {"de": "pocket-de-juergen", "en": "en_US-joe-medium", "fr": "phonon-fr-x"}


def test_voices_without_a_default_the_first(ai, tmp_path, monkeypatch):
    system, user, put = voice_dirs(tmp_path, monkeypatch, ai)
    put(system, "a", {"id": "de-a", "language": "de"})
    put(system, "b", {"id": "de-b", "language": "de"})
    put(system, "c", {"language": "de", "voices": [{"id": "de-c", "default": True}, {"id": "de-d", "default": True}]})
    # The first default wins over the first voice; a second default does not replace it
    assert ai.voices() == {"de": "de-c"}


@pytest.mark.parametrize("data", [
    "{ broken", "[]", {"id": "x"}, {"language": "de"}, {"language": "de", "id": 3},
    {"language": "de", "voices": ["x", {"name": "no id"}]},
])
def test_voices_broken_files_are_skipped(ai, tmp_path, monkeypatch, data):
    system, user, put = voice_dirs(tmp_path, monkeypatch, ai)
    put(system, "broken", data)
    put(system, "ok", {"id": "en-ok", "language": "en"})
    assert ai.voices() == {"en": "en-ok"}


def test_voices_without_any(ai, tmp_path, monkeypatch):
    voice_dirs(tmp_path, monkeypatch, ai)
    assert ai.voices() == {}


def test_chosen_voices_from_the_settings(ai, monkeypatch):
    class Source:
        def __init__(self, has):
            self.has = has

        def lookup(self, schema, recursive):
            return object() if self.has and schema == "org.plinius.speech" else None

    class Settings:
        @staticmethod
        def new(schema):
            return types.SimpleNamespace(get_value=lambda key: GLib.Variant("a{ss}", {"de": "pocket-de-juergen"}))

    for source, chosen in ((None, {}), (Source(False), {}), (Source(True), {"de": "pocket-de-juergen"})):
        gio = Proxy(Gio, SettingsSchemaSource=types.SimpleNamespace(get_default=lambda: source), Settings=Settings)
        monkeypatch.setattr(ai, "Gio", gio)
        assert ai.chosen_voices() == chosen


# --- what it says, stopped by the button ------------------------------------------------------------------------
@pytest.fixture
def voice(ai, monkeypatch):
    session, calls = Session(), []

    def call(bus, name, path, iface, method, args=None, rtype=None, timeout=5000):
        calls.append((method, args.unpack() if args is not None else None))
        if method == "Speak":
            return (7,)
    monkeypatch.setattr(ai, "SESSION", session)
    monkeypatch.setattr(ai, "GLib", FakeGLib())
    monkeypatch.setattr(ai, "call", call)
    monkeypatch.setattr(ai, "voices", lambda: {"de": "de_thorsten"})
    monkeypatch.setattr(ai, "SPEAKING", None)
    return session, calls


def finished(session, sub, uid):
    *_, fire, data = session.subs[sub - 1]
    return fire(None, ":1.5", "/org/plinius/Speech1", "org.plinius.Speech1", "Finished",
                GLib.Variant("(ub)", (uid, True)), data)


def test_spoken_then_what_follows(ai, voice):
    session, calls = voice
    after = []
    assert ai.speak("Zwei Termine.", "de", then=lambda: after.append(1)) is True
    assert calls == [("Speak", ("Zwei Termine.", {"voice": "de_thorsten"}))] and ai.SPEAKING["id"] == 7
    finished(session, 1, 3)  # an earlier utterance, stopped: not this one
    assert session.unsubs == []
    finished(session, 1, 7)
    finished(session, 1, 7)
    assert session.unsubs == [1] and after == []
    (wait,) = [sid for sid, src in ai.GLib.sources.items() if src[1] == 250]
    ai.GLib.fire(wait)
    assert after == [1] and ai.SPEAKING is None


def test_speech_ends_by_the_fallback_without_a_voice(ai, voice):
    session, _calls = voice
    assert ai.speak("Hello.", "en") is False
    fallback = max(ai.GLib.of_kind("timeout"))
    ai.GLib.fire(fallback)
    ai.GLib.fire(max(ai.GLib.of_kind("timeout")))
    assert ai.SPEAKING is None and session.unsubs == [1]


def test_the_button_stops_speech_and_what_follows(ai, voice):
    session, calls = voice
    after = []
    ai.speak("Daniel anrufen?", "de", then=lambda: after.append(1))
    assert ai.stop_speaking() is True
    assert calls[-1] == ("Stop", (7,)) and session.unsubs == [1] and ai.SPEAKING is None
    for sid in list(ai.GLib.sources):
        ai.GLib.fire(sid)
    assert after == [] and ai.stop_speaking() is False


def test_stopped_between_the_end_and_what_follows(ai, voice):
    session, calls = voice
    after = []
    ai.speak("Wen meinst du?", "de", then=lambda: after.append(1))
    finished(session, 1, 7)
    assert ai.stop_speaking() is True and calls[-1][0] == "Speak"  # nothing left to stop in the voice
    for sid in list(ai.GLib.sources):
        ai.GLib.fire(sid)
    assert after == []


def test_stop_when_the_voice_has_gone(ai, voice, monkeypatch):
    ai.speak("Hallo.", "de")

    def gone(*a, **k):
        raise GLib.Error("no speech")
    monkeypatch.setattr(ai, "call", gone)
    assert ai.stop_speaking() is True and ai.SPEAKING is None


def test_speech_that_cannot_start(ai, voice, monkeypatch):
    session, _calls = voice

    def gone(*a, **k):
        raise GLib.Error("no speech")
    monkeypatch.setattr(ai, "call", gone)
    with pytest.raises(GLib.Error):
        ai.speak("Hallo.", "de", then=lambda: pytest.fail("never spoken"))
    assert session.unsubs == [1] and ai.SPEAKING is None


def test_interrupting_speech_alone(ai, voice, monkeypatch):
    _session, calls = voice
    turned = []
    monkeypatch.setattr(ai, "duck", lambda: turned.append(1))
    monkeypatch.setattr(ai, "CURRENT", None)
    ai.speak("Es ist zehn Uhr.", "de")
    assert ai.interrupt() is True and turned == [1] and calls[-1] == ("Stop", (7,))
    assert ai.interrupt() is False


# --- the model, asked while the button keeps working --------------------------------------------------------
@pytest.fixture
def model(ai, monkeypatch):
    import http.server
    import threading
    gate, seen = threading.Event(), []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            if seen[-1]["max_tokens"] == 1:
                gate.wait(5)  # thinks until the test lets it go
            status = 500 if seen[-1]["max_tokens"] == 2 else 200
            body = json.dumps({"choices": [{"message": {"content": " time - casual de "}}]}).encode()
            try:
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except OSError:
                pass

        def log_message(self, *a):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(ai, "LLM", f"http://127.0.0.1:{server.server_port}/v1/chat/completions")
    yield seen, gate
    gate.set()
    server.shutdown()
    server.server_close()


def test_the_model_answers(ai, model):
    seen, _gate = model
    assert ai.llm("system", "Wie spät ist es", 'root ::= "x"', 16) == "time - casual de"
    assert seen[0]["grammar"] == 'root ::= "x"' and seen[0]["messages"][1]["content"] == "Wie spät ist es"
    assert ai.WORK == []


def test_the_model_failing(ai, model):
    with pytest.raises(OSError, match="HTTP 500"):
        ai.llm("system", "Hallo", None, 2)
    assert ai.WORK == []


def test_the_button_while_the_model_thinks(ai, model):
    seen, gate = model

    def press():
        if not seen:
            return True  # not asked yet
        ai.cancel_work()
        return False
    GLib.timeout_add(10, press)
    with pytest.raises(ai.Cancelled):
        ai.llm("system", "Wie spät ist es", None, 1)
    assert ai.WORK == [] and not isinstance(ai.Cancelled(), Exception)


def test_cancel_before_or_after_the_connection(ai):
    class Sock:
        def shutdown(self, how):
            raise OSError("not connected")

    class Conn:
        def __init__(self, sock):
            self.sock = sock
    jobs = [{"conn": Conn(None), "cancelled": False}, {"conn": Conn(Sock()), "cancelled": False}]
    ai.WORK[:] = jobs
    try:
        ai.cancel_work()
    finally:
        ai.WORK.clear()
    assert all(j["cancelled"] for j in jobs)


# --- music turned down while the button interrupts ----------------------------------------------------------
@pytest.fixture
def mpris(ai, monkeypatch):
    player = {"PlaybackStatus": "Playing", "Volume": 0.8}
    sets = []

    def get(bus, name, path, iface, prop):
        if isinstance(player.get(prop), GLib.Error):
            raise player[prop]
        return player[prop]

    def put(bus, name, path, iface, prop, variant):
        if isinstance(player.get("set"), GLib.Error):
            raise player["set"]
        sets.append((prop, variant.unpack()))
    monkeypatch.setattr(ai, "prop_get", get)
    monkeypatch.setattr(ai, "prop_set", put)
    return player, sets


def test_music_goes_down_and_up_again(ai, mpris):
    _player, sets = mpris
    ai.duck()
    ai.duck()  # already down: never lower it twice
    assert sets == [("Volume", pytest.approx(0.24))]
    assert float(open(ai.DUCKED).read()) == 0.8
    ai.unduck()
    ai.unduck()
    assert sets[-1] == ("Volume", 0.8) and len(sets) == 2 and not os.path.exists(ai.DUCKED)


@pytest.mark.parametrize("player_state", [{"PlaybackStatus": "Paused"}, {"Volume": GLib.Error("gone")}])
def test_no_music_nothing_turned_down(ai, mpris, player_state):
    player, sets = mpris
    player.update(player_state)
    ai.duck()
    assert sets == [] and not os.path.exists(ai.DUCKED)


def test_a_player_that_keeps_its_volume(ai, mpris):
    player, sets = mpris
    player["set"] = GLib.Error("read-only")
    ai.duck()
    assert not os.path.exists(ai.DUCKED)


def test_nothing_turned_down_in_a_dry_run(ai, mpris, monkeypatch):
    _player, sets = mpris
    monkeypatch.setattr(ai, "DRY", True)
    ai.duck()
    assert sets == []


@pytest.mark.parametrize("note, error", [("broken", None), ("0.5", GLib.Error("gone"))])
def test_turning_up_after_a_crash_or_without_the_player(ai, mpris, note, error):
    player, sets = mpris
    player["set"] = error
    os.makedirs(ai.STATE, exist_ok=True)
    with open(ai.DUCKED, "w") as fh:
        fh.write(note)
    ai.unduck()
    assert sets == [] and not os.path.exists(ai.DUCKED)


# --- a Bluetooth headset: its microphone, its long press, the conversation in hands-free -----------------------
class FakeSub:
    """Gio.Subprocess as the assistant starts players and the headset's hold: nothing runs."""
    started = []
    fail = False

    def __init__(self, argv, flags):
        self.argv, self.flags, self.signals, self.fed = argv, flags, [], None

    @classmethod
    def new(cls, argv, flags):
        if cls.fail:
            raise GLib.Error("no pw-record")
        p = cls(argv, flags)
        cls.started.append(p)
        return p

    def send_signal(self, sig):
        self.signals.append(sig)

    def communicate_async(self, data, cancellable, callback, user_data):
        self.fed = data.get_data()


@pytest.fixture
def subs(ai, monkeypatch):
    monkeypatch.setattr(FakeSub, "started", [])
    monkeypatch.setattr(FakeSub, "fail", False)
    monkeypatch.setattr(ai, "Gio", Proxy(ai.Gio, Subprocess=FakeSub))
    return FakeSub.started


class Ran:
    def __init__(self, stdout):
        self.stdout = stdout


@pytest.mark.parametrize("out,name", [
    ('id 57, type PipeWire:Interface:Node\n  * node.description = "Liberty"\n'
     '  * node.name = "hal_headset_input"\n', "hal_headset_input"),
    ('id 41, type PipeWire:Interface:Node\n  * node.name = "hal_input"\n', "hal_input"),
    ("", ""),
])
def test_default_source_is_read_from_wireplumber(ai, monkeypatch, out, name):
    got = []
    monkeypatch.setattr(ai.subprocess, "run", lambda argv, **kw: got.append(argv) or Ran(out))
    assert ai.default_source() == name
    assert got == [["wpctl", "inspect", "@DEFAULT_AUDIO_SOURCE@"]]


def test_default_source_without_wpctl(ai, monkeypatch):
    def gone(argv, **kw):
        raise FileNotFoundError(argv[0])
    monkeypatch.setattr(ai.subprocess, "run", gone)
    assert ai.default_source() == ""


@pytest.mark.parametrize("language,started", [
    ("auto", ("StartWith", ({"microphone": "headset"},))),
    ("de", ("StartWith", ({"language": "de", "microphone": "headset"},))),
])
def test_dictation_through_the_headset(ai, monkeypatch, language, started):
    got = []
    monkeypatch.setattr(ai, "call", lambda bus, name, path, iface, method, args=None, *a, **k:
                        got.append((method, args.unpack() if args is not None else None)))
    ai.start_dictation(language, headset=True)
    assert got == [started]


@pytest.fixture
def linking(ai, monkeypatch):
    glib = FakeGLib()
    monkeypatch.setattr(ai, "GLib", glib)
    monkeypatch.setattr(ai, "call", lambda *a, **k: None)
    logged, tones = [], []
    monkeypatch.setattr(ai, "log", logged.append)
    monkeypatch.setattr(ai, "ready_tone", lambda: tones.append(1))
    monkeypatch.setitem(ai.HEADSET, "on", True)
    return glib, logged, tones


def test_headset_round_listens_once_the_link_stands(ai, linking):
    glib, logged, tones = linking
    r = ai.CURRENT = ai.Round()
    # Only the wait for the link: no word can come before it
    (wait,) = glib.of_kind("seconds")
    assert glib.sources[wait][1] == ai.HEADSET_WAIT and r.connecting and r.quiet == 0
    activity(r, "connecting")
    assert tones == [] and glib.of_kind("seconds") == [wait]
    activity(r, "loading")  # the link stands, the model still loads: the headset says "speak now"
    assert tones == [1] and not r.connecting and wait in glib.removed and "linked" in r.t
    assert sorted(glib.sources[s][1] for s in glib.of_kind("seconds")) == [ai.QUIET, 12]
    activity(r, "listening")
    activity(r, "speech")
    assert tones == [1]


def test_headset_answer_rounds_keep_their_window(ai, linking):
    glib, logged, tones = linking
    r = ai.Round("follow", seconds=5)
    activity(r, "listening")  # the link held from the question: at once
    assert tones == [1] and [glib.sources[s][1] for s in glib.of_kind("seconds")] == [5] and r.quiet == 0


def test_headset_without_a_link_ends_the_request(ai, linking):
    glib, logged, tones = linking
    r = ai.CURRENT = ai.Round()
    (wait,) = glib.of_kind("seconds")
    glib.fire(wait)
    assert not r.listening and ai.CURRENT is None and logged[-1]["result"] == "no voice link" and tones == []


def test_headset_conversation_holds_hands_free(ai, dialog, subs, monkeypatch):
    _said, rounds, _logged = dialog
    monkeypatch.setattr(ai, "default_source", lambda: ai.HEADSET_SOURCE)
    ai.press()
    (hold,) = subs
    assert ai.HEADSET["on"] and ai.HEADSET["hold"] is hold and ai.CURRENT is rounds[-1]
    # A recording from the headset's source to nowhere: the bridge keeps the voice link for it
    assert hold.argv[0] == "pw-record" and hold.argv[-1] == "/dev/null"
    assert hold.argv[hold.argv.index("--target") + 1] == "hal_headset_input"
    # The next turn while it holds: through the headset, whatever the input is, without a second hold
    monkeypatch.setattr(ai, "default_source", lambda: "hal_input")
    ai.CURRENT = None
    ai.start_round()
    assert ai.HEADSET["on"] and subs == [hold]


def test_phone_microphone_without_a_headset(ai, dialog, subs):
    ai.press()
    assert subs == [] and not ai.HEADSET["on"]


def test_hold_that_cannot_start(ai, dialog, subs):
    _said, _rounds, logged = dialog
    FakeSub.fail = True
    ai.HEADSET["on"] = True
    ai.hold_headset()
    assert ai.HEADSET["hold"] is None and logged[-1]["headset"] == "hold failed"


def test_headset_goes_back_to_music_once_the_answer_is_spoken(ai, dialog, subs, monkeypatch):
    _said, _rounds, _logged = dialog
    glib = ai.GLib
    monkeypatch.setattr(ai, "player", lambda: "Stopped")
    ai.HEADSET["on"] = True
    ai.hold_headset()
    (hold,) = subs
    monkeypatch.setattr(ai, "SPEAKING", {"id": 1})  # the answer is still being spoken
    ai.end_round()
    (release,) = glib.of_kind("timeout")
    assert glib.sources[release][1] == ai.HOLD_AFTER * 1000
    ai.end_round()  # armed once
    assert glib.of_kind("timeout") == [release]
    assert glib.fire(release) is True and hold.signals == []
    monkeypatch.setattr(ai, "SPEAKING", None)
    assert glib.fire(release) is False
    assert hold.signals == [ai.signal.SIGTERM] and ai.HEADSET == {"on": False, "hold": None, "release": 0}
    ai.end_round()  # nothing held: nothing to release
    assert glib.of_kind("timeout") == []


def test_a_new_turn_keeps_the_hold(ai, dialog, subs):
    glib = ai.GLib
    ai.HEADSET["on"] = True
    ai.hold_headset()
    ai.end_round()
    (release,) = glib.of_kind("timeout")
    ai.hold_headset()  # the next turn came first
    assert release in glib.removed and ai.HEADSET["release"] == 0 and len(subs) == 1
    ai.end_round()
    ai.CURRENT = object()  # a turn running when the release looks
    assert glib.fire(glib.of_kind("timeout")[0]) is True and ai.HEADSET["hold"] is not None


def test_dry_runs_hold_nothing(ai, subs, monkeypatch):
    monkeypatch.setattr(ai, "DRY", True)
    ai.hold_headset()
    ai.ready_tone()
    assert subs == [] and ai.HEADSET["hold"] is None


def test_ready_tone_plays_two_notes(ai, subs):
    ai.ready_tone()
    (p,) = subs
    assert p.argv[0] == "pw-play" and p.argv[-1] == "-" and "--raw" in p.argv
    assert p.argv[p.argv.index("--rate") + 1] == "16000" and p.argv[p.argv.index("--format") + 1] == "s16"
    samples = struct.unpack("<%dh" % (len(p.fed) // 2), p.fed)
    assert len(samples) == 16000 * 160 // 1000  # 70 ms and 90 ms
    # Soft edges, no clicks; loud enough, never clipping
    assert samples[0] == 0 and abs(samples[-1]) < 100 and 7000 < max(samples) <= 8000


def test_ready_tone_without_a_player(ai, subs, monkeypatch):
    logged = []
    monkeypatch.setattr(ai, "log", logged.append)
    FakeSub.fail = True
    ai.ready_tone()
    assert logged == [{"headset": "tone failed", "error": "no pw-record"}]


def voice_recognition(ai, active):
    ai.on_voice_recognition(None, ":1.7", "/org/plinius/HandsFree1", "org.plinius.HandsFree1", "VoiceRecognition",
                            GLib.Variant("(sb)", ("00:11:22:33:44:55", active)), None)


def test_headset_long_press_starts_a_request_through_it(ai, dialog, subs, monkeypatch):
    _said, rounds, logged = dialog
    felt = []
    monkeypatch.setattr(ai, "feedback", felt.append)
    voice_recognition(ai, True)
    assert ai.CURRENT is rounds[-1] and ai.HEADSET["on"] and len(subs) == 1
    assert felt == []  # nothing vibrates in the pocket
    assert logged[0] == {"headset": "voice recognition on"}  # no address in the log
    voice_recognition(ai, True)  # again while it listens: nothing new
    assert len(rounds) == 1


def test_headset_long_press_again_ends_listening(ai, dialog, subs):
    _said, rounds, logged = dialog
    voice_recognition(ai, True)
    first = ai.CURRENT
    voice_recognition(ai, False)
    assert first.stopped and first.cancelled and ai.CURRENT is None and logged[-1]["result"] == "stopped"


def test_headset_long_press_again_stops_an_answer(ai, dialog, monkeypatch):
    _said, rounds, logged = dialog
    up = []
    monkeypatch.setattr(ai, "unduck", lambda: up.append(1))
    busy = ai.CURRENT = ai.Round()
    busy.listening = False
    voice_recognition(ai, False)
    assert busy.cancelled and ai.CURRENT is None and up == [1] and len(rounds) == 1


def test_headset_long_press_again_while_the_model_thinks(ai, dialog, monkeypatch):
    _said, rounds, _logged = dialog
    cancelled = []
    monkeypatch.setattr(ai, "cancel_work", lambda: cancelled.append(1))
    working = ai.CURRENT = ai.Round()
    working.listening = False
    monkeypatch.setattr(ai, "WORK", [{}])
    voice_recognition(ai, False)
    assert cancelled == [1] and working.cancelled and not working.restart and len(rounds) == 1


def test_headset_long_press_while_the_model_thinks_restarts_through_it(ai, dialog, subs, monkeypatch):
    _said, rounds, _logged = dialog
    cancelled = []
    monkeypatch.setattr(ai, "cancel_work", lambda: cancelled.append(1))
    working = ai.CURRENT = ai.Round()
    working.listening = False
    monkeypatch.setattr(ai, "WORK", [{}])
    voice_recognition(ai, True)
    assert cancelled == [1] and working.restart and ai.HEADSET["on"] and len(subs) == 1 and len(rounds) == 1


def test_headset_long_press_off_when_idle(ai, dialog):
    _said, rounds, _logged = dialog
    voice_recognition(ai, False)
    assert rounds == [] and ai.CURRENT is None


# --- the conversation history: the Assistant app (plinius-ai-conversations) shows it -------------------------
def history(ai):
    with sqlite3.connect(ai.HISTORY) as db:
        return db.execute("SELECT conversation, kind, text FROM turns ORDER BY id").fetchall()


@pytest.fixture
def clock(ai, monkeypatch):
    now = [1_800_000_000.0]
    monkeypatch.setattr(ai, "time", types.SimpleNamespace(time=lambda: now[0], monotonic=lambda: now[0]))
    monkeypatch.setattr(ai, "prefs", lambda: dict(ai.PREFS))
    return now


def test_history_lives_in_the_data_directory(ai, tmp_path):
    assert ai.HISTORY == str(tmp_path / "data" / "plinius-ai" / "conversations.sqlite")


def test_history_without_xdg_data_home(monkeypatch, tmp_path):
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    ai = load_gui(SCRIPT, "plinius_ai_assistant", fakes=EVOLUTION, Gio=Proxy(Gio, bus_get_sync=lambda *a: Stub()))
    assert ai.HISTORY == str(tmp_path / "home" / ".local" / "share" / "plinius-ai" / "conversations.sqlite")


def test_turns_close_together_are_one_conversation(ai, clock):
    ai.record("u", "Ey, Timer acht Minuten.")
    clock[0] += 5
    ai.record("d", "Okay, 8 Minuten.")
    clock[0] += ai.GAP - 1
    ai.record("u", "Wie lang noch?")
    first = int(1_800_000_000.0 * 1000)
    assert history(ai) == [(first, "u", "Ey, Timer acht Minuten."), (first, "d", "Okay, 8 Minuten."),
                           (first, "u", "Wie lang noch?")]
    clock[0] += ai.GAP
    ai.record("u", "Wie spät ist es?")
    assert history(ai)[-1] == (int(clock[0] * 1000), "u", "Wie spät ist es?")


def test_a_new_conversation_drops_those_older_than_history_days(ai, clock, monkeypatch):
    monkeypatch.setattr(ai, "prefs", lambda: dict(ai.PREFS, **{"history-days": 2}))
    ai.record("u", "alt")
    clock[0] += 86400
    ai.record("u", "gestern")
    clock[0] += 86400 + 1
    ai.record("u", "heute")
    assert [t for _c, _k, t in history(ai)] == ["gestern", "heute"]


def test_a_deleted_conversation_starts_anew(ai, clock):
    ai.record("u", "eins")
    with sqlite3.connect(ai.HISTORY) as db:  # as the app deletes it
        db.execute("DELETE FROM turns")
    clock[0] += 3
    ai.record("a", "zwei")
    assert history(ai) == [(int(clock[0] * 1000), "a", "zwei")]


def test_history_days_zero_keeps_nothing(ai, clock, monkeypatch):
    monkeypatch.setattr(ai, "prefs", lambda: dict(ai.PREFS, **{"history-days": 0}))
    ai.record("u", "Wie spät ist es?")
    assert not os.path.exists(ai.HISTORY)


def test_dry_runs_keep_nothing(ai, clock, monkeypatch):
    monkeypatch.setattr(ai, "DRY", True)
    ai.record("u", "Wie spät ist es?")
    assert not os.path.exists(ai.HISTORY)


def test_a_broken_history_costs_only_a_log_line(ai, clock, monkeypatch, tmp_path):
    logged = []
    monkeypatch.setattr(ai, "log", logged.append)
    monkeypatch.setattr(ai, "HISTORY", str(tmp_path))  # a directory: sqlite cannot open it
    ai.record("u", "Wie spät ist es?")
    assert logged == [{"history": "OperationalError"}]


def test_each_turn_goes_out_on_the_bus(ai, bus, clock):
    session, *_ = bus
    ai.record("a", "Noch fünf Minuten.")
    dest, path, iface, name, params = session.emitted[-1]
    assert (dest, path, iface, name) == (None, "/org/plinius/Assistant1", "org.plinius.Assistant1", "Turn")
    assert params.get_type_string() == "(xssd)"
    assert params.unpack() == (int(clock[0] * 1000), "a", "Noch fünf Minuten.", clock[0])
    (_p, iface_info, *_), = session.registered
    assert [s.name for s in iface_info.signals] == ["Level", "Turn"]


@pytest.fixture
def turns(ai, monkeypatch):
    got = []
    monkeypatch.setattr(ai, "record", lambda kind, text="": got.append((kind, text)))
    return got


def test_an_answer_is_heard_and_said(ai, dialog, turns):
    ai.calendar_list((TODAY, 1), False, "de", Rnd())
    r = ai.CURRENT = ai.Round()
    r.handle("Wo ist der erste?")
    assert turns == [("u", "Wo ist der erste?"), ("a", "Zahnarzt: Praxis Dr. Beispiel, Hauptstraße 1.")]


def test_what_the_open_microphone_hears_is_kept(ai, dialog, turns, monkeypatch):
    monkeypatch.setattr(ai, "llm", lambda *a, **k: "time - casual de")
    ai.calendar_list((TODAY, 1), False, "de", Rnd())
    r = ai.CURRENT = ai.Round("follow")
    r.handle("Wie spät ist es")
    assert turns[0] == ("u", "Wie spät ist es") and turns[1][0] == "a" and len(turns) == 2


def test_locked_out_is_kept_too(ai, dialog, turns, monkeypatch):
    monkeypatch.setattr(ai, "locked", lambda: True)
    monkeypatch.setattr(ai, "prefs", lambda: dict(ai.PREFS, **{"lock-screen": False}))
    monkeypatch.setattr(ai, "SYSLANG", "de")
    r = ai.CURRENT = ai.Round()
    r.handle("Wie spät ist es?")
    assert turns == [("u", "Wie spät ist es?"), ("a", "Entsperr erst mal das Handy.")]


def test_a_silent_command_is_a_mark_a_question_is_said(ai, dialog, turns):
    r = ai.CURRENT = ai.Round()
    r.silent = True
    r.reply("Timer acht Minuten", "timer", "timer", False, "de", "Okay, 8 Minuten.")
    r = ai.CURRENT = ai.Round()
    r.reply("WLAN aus", "setting", "setting", False, "de", ai.Confirm("WLAN echt aus?", lambda: None))
    assert turns == [("d", "Okay, 8 Minuten."), ("a", "WLAN echt aus?")]


@pytest.mark.parametrize("text, result, kept", [
    ("Ja.", None, [("u", "Ja."), ("d", "")]),
    ("Ja.", "Das hat nicht geklappt.", [("u", "Ja."), ("a", "Das hat nicht geklappt.")]),
    ("Nee, lass mal.", None, [("u", "Nee, lass mal."), ("c", "")]),
    ("", None, [("a", "Abgebrochen.")]),
])
def test_the_answer_to_a_question(ai, dialog, turns, text, result, kept):
    r = ai.Round("confirm")
    r.confirm = ai.Confirm("WLAN echt aus?", lambda: result)  # the fixture's rounds keep no arguments
    r.lang, r.style = "de", "casual"
    r.finish_confirm(text)
    assert turns == kept


def test_a_failing_step_is_said_and_kept(ai, dialog, turns):
    r = ai.CURRENT = ai.Round()
    r.lang, r.style = "de", "casual"
    assert r.run(lambda text: 1 / 0, "Wie spät ist es") is False
    assert turns == [("a", "Das hat nicht geklappt.")]


def test_a_timer_going_off_is_kept(ai, dialog, turns):
    ai.timer_done([0, 0.0, 8, "de"])
    assert turns == [("a", "Die 8 Minuten sind um.")]


# --- music the switch back from hands-free paused plays on ----------------------------------------------------
@pytest.fixture
def music(ai, dialog, subs, monkeypatch):
    """A held headset, Emilia's state as the test sets it, and the MPRIS calls made."""
    state, calls = ["Playing"], []
    monkeypatch.setattr(ai, "player", lambda: state[0])
    monkeypatch.setattr(ai, "call", lambda bus, *a: calls.append(a[-1]))
    monkeypatch.setattr(ai, "SPEAKING", None)
    ai.HEADSET["on"] = True
    ai.hold_headset()
    ai.end_round()
    (release,) = ai.GLib.of_kind("timeout")
    return state, calls, release


def test_music_paused_by_the_switch_back_plays_on(ai, dialog, music):
    _said, _rounds, logged = dialog
    state, calls, release = music
    glib = ai.GLib
    assert glib.fire(release) is False
    (watch,) = glib.of_kind("timeout")
    assert glib.sources[watch][1] == 250 and ai.RESUME["source"] == watch
    assert glib.fire(watch) is True and calls == []  # still playing: the switch has not come yet
    state[0] = "Paused"  # Phosh saw its headphones go
    assert glib.fire(watch) is False
    assert calls == ["Play"] and logged[-1] == {"headset": "music resumed"} and ai.RESUME["source"] == 0


def test_music_not_playing_at_the_release_stays_as_it_is(ai, dialog, music):
    state, calls, release = music
    state[0] = "Paused"  # the user paused it in the conversation
    assert ai.GLib.fire(release) is False
    assert ai.GLib.of_kind("timeout") == [] and calls == []


def test_the_watch_ends_after_a_while(ai, dialog, music, monkeypatch):
    state, calls, release = music
    clock = [100.0]
    monkeypatch.setattr(ai.time, "monotonic", lambda: clock[0])
    ai.GLib.fire(release)
    (watch,) = ai.GLib.of_kind("timeout")
    clock[0] += ai.RESUME_FOR
    state[0] = "Paused"  # paused much later: the user's own doing
    assert ai.GLib.fire(watch) is False and calls == [] and ai.RESUME["source"] == 0


def test_the_watch_survives_a_failing_player(ai, dialog, music, monkeypatch):
    state, calls, release = music
    ai.GLib.fire(release)
    (watch,) = ai.GLib.of_kind("timeout")

    def gone(*a):
        raise ai.GLib.Error("gone")

    state[0] = "Paused"
    monkeypatch.setattr(ai, "call", gone)
    assert ai.GLib.fire(watch) is True  # tries again on the next look


def test_a_new_conversation_ends_the_watch(ai, dialog, music):
    state, calls, release = music
    ai.GLib.fire(release)
    (watch,) = ai.GLib.of_kind("timeout")
    ai.hold_headset()  # the button again: the new conversation decides about the music
    assert watch in ai.GLib.removed and ai.RESUME["source"] == 0


# --- thanks and goodbye end the conversation ------------------------------------------------------------------
@pytest.fixture
def closing(ai, dialog, monkeypatch):
    said, rounds, logged = dialog
    monkeypatch.setattr(ai, "player", lambda: "Stopped")
    ended = []
    real_end = ai.end_round
    monkeypatch.setattr(ai, "end_round", lambda: ended.append(1) or real_end())

    def hear(text, kind="follow"):
        r = ai.Round(kind)
        r.style = None
        ai.CURRENT = r
        return r.handle(text)
    return hear, said, logged, ended


@pytest.mark.parametrize("text", ["Danke.", "Danke schön!", "Okay, danke.", "Vielen Dank", "Yeah, danke.",
                                  "Thank you", "Merci beaucoup"])
def test_thanks_end_the_conversation_with_a_short_answer(ai, closing, text):
    hear, said, logged, ended = closing
    assert hear(text) is False
    (reply, then), = said
    assert reply in ("Gern.", "You're welcome.", "Avec plaisir.") and then is None  # the microphone stays closed
    assert logged[-1]["result"] == "closed" and logged[-1]["thanks"] and ended == [1] and ai.CURRENT is None


@pytest.mark.parametrize("text", ["Das war's.", "Tschüss", "Nichts mehr", "Stopp.", "Ende", "Nein, nichts",
                                  "That's all", "C'est tout", "Passt schon", "S", "Hm"])
def test_goodbye_or_a_stray_sound_ends_it_quietly(ai, closing, text):
    hear, said, logged, ended = closing
    assert hear(text) is False
    assert said == [] and logged[-1]["result"] == "closed" and not logged[-1]["thanks"] and ended == [1]


def test_a_stray_letter_after_the_button_is_no_goodbye(ai, closing, monkeypatch):
    hear, said, logged, ended = closing
    monkeypatch.setattr(ai, "llm", lambda *a, **k: "other - casual de")
    hear("S", kind="command")
    assert logged[-1]["intent"] == "other"


@pytest.mark.parametrize("text", ["Danke, spiel noch Hip Hop", "Spiel Danke Schoen", "Ende der Woche Termine"])
def test_a_request_with_such_a_word_is_carried_out(ai, closing, monkeypatch, text):
    hear, said, logged, ended = closing
    asked = []
    monkeypatch.setattr(ai, "llm", lambda *a, **k: asked.append(a[1]) or "other - casual de")
    hear(text)
    assert asked == [text] and logged[-1]["intent"] == "other"


def test_stop_while_music_plays_means_the_music(ai, closing, monkeypatch):
    hear, said, logged, ended = closing
    monkeypatch.setattr(ai, "player", lambda: "Playing")
    monkeypatch.setattr(ai, "llm", lambda *a, **k: "other - casual de")
    monkeypatch.setattr(ai, "do_music", lambda text, f, lang, rnd: "Pause.")
    hear("Stopp")
    assert logged[-1]["intent"] == "music"


def test_okay_may_answer_an_open_question(ai, closing, monkeypatch):
    hear, said, logged, ended = closing
    ai.calendar_list((TODAY, 1), False, "de", Rnd())  # an answer that can be asked about
    monkeypatch.setattr(ai, "follow_up", lambda ctx, text, f, lang, rnd: "Weiter.")
    hear("Okay")
    assert logged[-1]["intent"] == "followup"


def test_okay_after_a_plain_answer_ends_it(ai, closing, monkeypatch):
    hear, said, logged, ended = closing
    monkeypatch.setattr(ai, "context", lambda: None)
    hear("Okay")
    assert said == [] and logged[-1]["result"] == "closed"


def test_dry_runs_say_no_thanks(ai, closing, monkeypatch):
    hear, said, logged, ended = closing
    monkeypatch.setattr(ai, "DRY", True)
    hear("Danke")
    assert said == [] and logged[-1]["thanks"]


# --- contacts found by sound, not only by spelling ------------------------------------------------------------
class Card:
    def __init__(self, fn, nick=""):
        self.vcard = f"BEGIN:VCARD\nFN:{fn}\n" + (f"NICKNAME:{nick}\n" if nick else "") + \
            "TEL;TYPE=CELL:+49 170 0000000\nEND:VCARD"

    def to_string(self):
        return self.vcard


@pytest.fixture
def book(ai, monkeypatch):
    """Two address books (one broken) and the queries sent to them."""
    cards = [Card("Katrin Maier"), Card("Katarina Schmitt", "Kati"), Card("Daniel Müller"), Card(""),
             Card("Hans Meyer-Lüdenscheid")]
    queries = []

    class Client:
        def get_contacts_sync(self, sexp, cancellable):
            queries.append(sexp)
            q = re.search(r'contains "full_name" "([^"]*)"', sexp)
            if q:
                return True, [c for c in cards if q.group(1).lower() in c.vcard.lower()]
            assert sexp == '(contains "x-evolution-any-field" "")'
            return True, cards

    class Broken:
        def get_contacts_sync(self, *a):
            raise GLib.Error("gone")

    sources = [Stub(), Stub()]
    monkeypatch.setattr(ai, "REG", types.SimpleNamespace(list_enabled=lambda ext: sources))
    monkeypatch.setattr(ai, "client_for", lambda src, kind: Client() if src is sources[0] else Broken())
    return queries


@pytest.mark.parametrize("a, b", [("Schmidt", "Schmitt"), ("Meier", "Mayer"), ("Müller", "Mueller"),
                                  ("Katrin", "Catrin"), ("Phillip", "Filip"), ("Axel", "Achsel"),
                                  ("Dietz", "Dits"), ("Carl", "Karl"), ("Kaiser", "Keyser")])
def test_names_that_sound_alike_share_their_code(ai, a, b):
    assert ai.cologne(a) == ai.cologne(b) != ""


@pytest.mark.parametrize("word, code", [("Wikipedia", "3412"), ("Müller-Lüdenscheidt", "65752682"),
                                        ("Breschnew", "17863"), ("Xaver", "4837"), ("Scholz", "858"),
                                        ("Cindy", "862")])
def test_cologne_phonetics_as_published(ai, word, code):
    assert ai.cologne(word) == code


def test_word_likeness(ai):
    assert ai.word_likeness("Maier", "maier") == 1.0
    assert ai.word_likeness("Mayer", "Maier") == 0.9
    assert ai.word_likeness("Al", "El") < 0.8  # too short to be judged by sound
    assert ai.word_likeness("Maier", "Schmitt") < 0.5


def test_a_name_heard_differently_finds_the_contact(ai, book):
    name, found = ai.find_contacts("Catrin Mayer")
    assert name == "Catrin Mayer" and [fn for fn, _ in found] == ["Katrin Maier"]
    assert book[-1] == '(contains "x-evolution-any-field" "")'


def test_spelled_alike_comes_first(ai, book):
    name, found = ai.find_contacts("Katrin")
    assert [fn for fn, _ in found] == ["Katrin Maier"] and "x-evolution-any-field" not in " ".join(book)


def test_a_nickname_heard_differently(ai, book):
    assert [fn for fn, _ in ai.near_contacts("Kathi Schmidt")] == ["Katarina Schmitt"]


def test_every_spoken_word_must_match(ai, book):
    assert ai.near_contacts("Katrin Schulze") == []
    assert ai.near_contacts("?!") == []


def test_only_the_likest_are_offered(ai, book):
    assert sorted(fn for fn, _ in ai.near_contacts("Catrin")) == ["Katarina Schmitt", "Katrin Maier"]
    assert [fn for fn, _ in ai.near_contacts("Katarina")] == ["Katarina Schmitt"]


def test_a_title_alone_names_nobody(ai, book):
    assert ai.find_contacts("Herr ?") == ("", []) and book == []

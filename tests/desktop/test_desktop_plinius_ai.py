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


# The unique names of the services whose signals the assistant takes (from_owner): what the tests send comes
# from them; their own tests below send from others
DICTATE, SPEECH = ":1.9", ":1.5"


@pytest.fixture
def ai(monkeypatch, tmp_path):
    mod = load(monkeypatch, tmp_path)
    mod.OWNERS.update({"org.plinius.Dictate1": DICTATE, "org.plinius.Speech1": SPEECH})
    # WirePlumber's long press of a headset comes from :1.7 (from_unit has its own tests)
    monkeypatch.setattr(mod, "from_unit", lambda sender, units: sender == ":1.7" and units == mod.HANDSFREE_UNITS)
    # No tone, player or hold ever runs on the host: subs below shows what was started
    monkeypatch.setattr(FakeSub, "started", [])
    monkeypatch.setattr(FakeSub, "fail", False)
    monkeypatch.setattr(mod, "Gio", Proxy(mod.Gio, Subprocess=FakeSub))
    monkeypatch.setattr(mod, "first_weekday", lambda: 0)  # weeks from Monday, whatever this computer's formats
    return mod


# --- log --------------------------------------------------------------------------------------------------
def test_log_goes_to_the_state_directory(ai, tmp_path, capsys):
    ai.log({"intent": "time", "text": "Wie viel Uhr haben wir?"})
    lines = (tmp_path / "state" / "plinius-ai" / "assistant.log").read_text().splitlines()
    assert len(lines) == 1
    entry = json.loads(lines[0])
    assert entry["intent"] == "time" and re.fullmatch(r"\d\d:\d\d:\d\d", entry["at"])
    # Not to stdout: that is the journal
    assert capsys.readouterr().out == ""


def test_a_dry_run_shows_the_log_on_the_terminal(ai, monkeypatch, capsys):
    monkeypatch.setattr(ai, "DRY", True)
    ai.log({"intent": "time"})
    assert json.loads(capsys.readouterr().out)["intent"] == "time"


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
    # Emilia's server, this account's, listens on her port (8770 = 0x2242); tcp6 is not there
    net = tmp_path / "net"
    net.mkdir()
    tcp_table(net / "tcp", [("0100007F:2242", os.getuid())])
    monkeypatch.setattr(ai, "NET_TCP", (str(net / "tcp"), str(net / "tcp6")))
    state["net"] = net
    return state


def tcp_table(path, sockets, state="0A"):
    """/proc/net/tcp with the sockets (local address, uid) in state (0A: LISTEN)."""
    rows = ["  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode"]
    rows += [f"   {i}: {addr} 00000000:0000 {state} 00000000:00000000 00:00000000 00000000  {uid}        0 {1000 + i} 1 0"
             for i, (addr, uid) in enumerate(sockets)]
    path.write_text("\n".join(rows) + "\n")


@pytest.mark.parametrize("v4, v6, mine", [
    ([("0100007F:2242", "me")], None, True),
    ([("00000000:2242", "me"), ("0100007F:1F90", 0)], None, True),       # any address; another port is not hers
    ([("0100007F:2242", 0)], None, False),                                # another user took the port
    ([("0100007F:2242", "me")], [("00000000000000000000000000000000:2242", 0)], False),  # and on IPv6 too
    ([], [("00000000000000000000000001000000:2242", "me")], True),        # ::1 alone
    ([("0100007F:2242", "me")], [], True),
    ([], [], False),                                                      # nobody listens
])
def test_mcp_token_only_to_this_accounts_server(ai, tmp_path, mcp, v4, v6, mine):
    me = os.getuid()
    tcp_table(mcp["net"] / "tcp", [(a, me if u == "me" else u) for a, u in v4])
    if v6 is not None:
        tcp_table(mcp["net"] / "tcp6", [(a, me if u == "me" else u) for a, u in v6])
    assert ai.port_is_mine(8770) is mine


def test_mcp_port_of_another_user_gets_no_token(ai, tmp_path, mcp):
    emilia_db(tmp_path / "home")
    mcp["up"] = True
    tcp_table(mcp["net"] / "tcp", [("0100007F:2242", os.getuid() + 1)])
    with pytest.raises(RuntimeError, match="held by another user"):
        ai.emilia_mcp("search", {"query": "Queen"})
    # The secret is not even read, nothing is sent
    assert mcp["secrets"] == [] and mcp["requests"] == []


def test_mcp_a_socket_not_listening_does_not_count(ai, tmp_path, mcp):
    tcp_table(mcp["net"] / "tcp", [("0100007F:2242", 0)], state="01")  # a connection to her port, not a server
    assert ai.port_is_mine(8770) is False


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
    ("Weck mich um halb sieben", "timer", "alarm"),          # alarm clock, not a countdown
    ("Wecker aus", "setting", "alarm"),
    ("Schlummern", "other", "alarm"),
    ("Welche Wecker sind gestellt?", "question", "alarm"),
    ("Keep the screen awake", "setting", "setting"),          # not "wake"
    ("Regnet es morgen?", "question", "weather"),             # the forecast, never the model's guess
    ("Schreib Paul, dass es regnet", "message", "message"),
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
    assert ai.P("it", False, de="Klar.", en="Sure.", fr="Bien sûr.") == "Sure."  # English before German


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
    # Python isolated: PYTHONPATH (systemctl --user set-environment) and the user's site-packages would bring
    # code of another program into the one Chatty and Calls act for
    assert SCRIPT.read_text().splitlines()[0] == "#!/usr/bin/python3 -I"
    assert "Environment=PYTHON" not in (DIR / "plinius-ai-assistant.service").read_text()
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
    # the server listens on a Unix socket in its runtime directory, which the script asks; no port at all
    assert opt["--host"] == "%t/plinius-ai-llm/llm.sock" and "--port" not in opt
    assert ai.LLM_SOCKET == os.path.join(ai.RUNTIME, "plinius-ai-llm", "llm.sock")
    assert llm["Service"]["RuntimeDirectory"] == "plinius-ai-llm"
    assert llm["Service"]["RuntimeDirectoryMode"] == "0700"
    assert llm["Service"]["RestrictAddressFamilies"] == "AF_UNIX"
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
    assert rnd.listen == ai.FOLLOW_LISTEN  # an event can still be added to it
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
    evs = [ai.Event(at(9, day=d), False, f"Punkt {d}") for d in range(1, 6)]
    monkeypatch.setattr(ai, "events", lambda s, e: evs)
    reply = ai.calendar_list((TODAY + datetime.timedelta(1), 7), False, "en", Rnd())
    first = ai.say_day(TODAY + datetime.timedelta(1), "en", TODAY)
    assert reply.startswith(f"From {first[3:] if first.startswith('on ') else first} to ")
    assert f"you have 5 events: {first} at 9 am Punkt 1, " in reply and reply.endswith("Punkt 3, and 2 more.")
    reply, rnd = ask(ai, "and the others?", lang="en")
    # the first three were read out already
    fourth, fifth = (ai.say_day(TODAY + datetime.timedelta(d), "en", TODAY) for d in (4, 5))
    assert reply == f"{fourth[0].upper()}{fourth[1:]} at 9 am Punkt 4, {fifth} at 9 am Punkt 5."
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
    monkeypatch.setattr(ai, "lookup_contacts", lambda name: (name, list(TWO), "exact"))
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


def test_a_message_to_one_of_several_asks_who_then_reads_it_out(ai, two, monkeypatch):
    monkeypatch.setattr(ai, "llm", lambda *a, **k: "Daniel | Bin unterwegs.")
    rnd = Rnd()
    assert ai.do_send("message", "Schreib Daniel: bin unterwegs", False, "de", rnd).endswith("Wen meinst du?")
    q, rnd = ask(ai, "Schmidt")
    assert isinstance(q, ai.Confirm) and q.question == "SMS an Daniel Schmidt: „Bin unterwegs.“ Senden?"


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


@pytest.mark.parametrize("text, unclear", [("T S F", True), ("t. s. f.", True), ("A", True), ("Ü ß", True),
                                           ("Ja", False), ("5", False), ("Y 5", False), ("Und morgen?", False),
                                           ("", False), ("…", False)])
def test_letters_alone_are_unclear(ai, text, unclear):
    assert ai.unclear(text) is unclear


def test_letters_heard_are_asked_again_and_the_context_stays(ai, dialog, monkeypatch):
    said, _rounds, logged = dialog
    # Even with follow-up listening off: "Wie bitte?" is a question, its answer is awaited
    monkeypatch.setattr(ai, "prefs", lambda: dict(ai.PREFS, **{"follow-up-listening": False}))
    ai.calendar_list((TODAY, 1), False, "de", Rnd())
    monkeypatch.setattr(ai.LAST, "at", ai.LAST.at - ai.FOLLOW_CONTEXT + 1)
    r = ai.Round("follow")
    ai.CURRENT = r
    r.handle("T S F")  # what the phone heard for "Und morgen?"; the model is not asked (dialog fails then)
    (text, then), = said
    assert text == "Wie bitte?" and then is not None
    entry = logged[-1]
    # What was heard may be part of a name: not logged
    assert entry["intent"] == "unclear" and entry["listen"] == ai.FOLLOW_ASK and "text" not in entry
    then()
    assert ai.CURRENT.kind == "follow" and ai.CURRENT.kw == {"seconds": ai.FOLLOW_ASK}
    # Asking again keeps the context alive: the repeated question still refers to today's list
    assert ai.context() is not None and ai.context().day == (TODAY, 1)
    r = ai.Round("follow")
    ai.CURRENT = r
    r.handle("Und morgen?")
    assert said[-1][0] == "Morgen: ganztägig Urlaub."


def test_letters_heard_without_context_in_the_phones_language(ai, dialog, monkeypatch):
    said, _rounds, logged = dialog
    ai.forget()
    monkeypatch.setattr(ai, "home_lang", lambda: "fr")
    r = ai.Round()
    ai.CURRENT = r
    r.handle("Q")
    assert said[-1][0] == "Pardon ?" and logged[-1]["intent"] == "unclear"


def test_letters_heard_while_locked_drop_the_context(ai, dialog, monkeypatch):
    said, _rounds, _logged = dialog
    ai.calendar_list((TODAY, 1), False, "en", Rnd())
    monkeypatch.setattr(ai, "locked", lambda: True)
    monkeypatch.setattr(ai, "home_lang", lambda: "es")
    r = ai.Round()
    ai.CURRENT = r
    r.handle("T S F")
    # The context's language is not taken once the phone is locked; the next request forgets the context
    assert said[-1][0] == "¿Cómo?"
    r = ai.Round()
    ai.CURRENT = r
    monkeypatch.setattr(ai, "llm", lambda *a, **k: "other - casual de")
    r.handle("Und morgen?")
    assert ai.context() is None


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
    assert sorted(glib.sources[s][1] for s in listening(ai, glib)) == [ai.QUIET, 12]


def listening(ai, glib):
    """The timers of the listening windows: not the names read anew after a request."""
    return [s for s in glib.of_kind("seconds") if glib.sources[s][2] is not ai.refresh_vocab]


def activity(r, a):
    r.on_signal(None, DICTATE, "/org/plinius/Dictate1", "org.plinius.Dictate1", "Activity", GLib.Variant("(s)", (a,)), None)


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
    assert listening(ai, glib) == [] and r.quiet == 0 and r.timeout == 0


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

    def clone(self):
        return self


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
    assert dentist.comp is items[0][0] and isinstance(dentist.client, Client)  # what a change needs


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



# --- GNOME Settings > Assistant (org.plinius.ai) ------------------------------------------------------------------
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

    def get_strv(self, key):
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
                          "history-days": 30, "data-access": ["contacts", "calls", "messages", "email", "calendar",
                                                              "notifications", "media", "files"], "online-sources": []}


def test_prefs_from_settings(ai, monkeypatch):
    FakeSettings.values = {"follow-up-listening": False, "address": "formal", "language": "fr", "lock-screen": False,
                           "history-days": 7, "data-access": ["calendar", "contacts"], "online-sources": ["weather"]}
    monkeypatch.setattr(ai, "Gio", Proxy(Gio, Settings=FakeSettings, SettingsSchemaSource=Proxy(
        Gio.SettingsSchemaSource, get_default=lambda: FakeSource(True))))
    assert ai.prefs() == FakeSettings.values
    # An area the assistant does not know (a newer GNOME Settings) is left out
    FakeSettings.values = dict(FakeSettings.values, **{"data-access": ["calls", "weather"],
                                                       "online-sources": ["rates", "weather"]})
    assert ai.prefs()["data-access"] == ["calls"] and ai.prefs()["online-sources"] == ["weather"]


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
    # Nothing of the request in the log; on the locked phone the microphone does not stay open after the answer
    assert logged[-1]["intent"] == "locked" and "text" not in logged[-1] and "listen" not in logged[-1]
    assert said[0][1] is None and ai.context() is None and ai.CURRENT is None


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


@pytest.mark.parametrize("syslang, home", [("de", "de"), ("en", "en"), ("fr", "fr"), ("es", "es"), ("it", "en"),
                                           ("C", "en")])
def test_home_language_is_the_systems_when_spoken(ai, monkeypatch, syslang, home):
    monkeypatch.setattr(ai, "SYSLANG", syslang)
    assert ai.home_lang() == home


def test_a_language_set_that_the_assistant_lacks_is_passed_over(ai):
    assert ai.apply_prefs(dict(ai.PREFS, language="it"), False, "fr") == (False, "fr")
    assert ai.apply_prefs(dict(ai.PREFS, language="es"), False, "fr") == (False, "es")


@pytest.mark.parametrize("stage1, text", [("battery - casual it", "Quanta batteria mi resta?"),
                                          ("battery - casual it", "Batteria"),  # short: the system's language
                                          ("battery - casual de", "Batteria")])
def test_another_system_language_is_answered_in_english(ai, dialog, monkeypatch, stage1, text):
    said, _rounds, logged = dialog
    spoken = []
    monkeypatch.setattr(ai, "speak", lambda t, lang, then=None: (said.append((t, then)), spoken.append(lang)))
    ai.forget()
    monkeypatch.setattr(ai, "SYSLANG", "it")
    monkeypatch.setattr(ai, "llm", lambda *a, **k: stage1)
    monkeypatch.setattr(ai, "battery", lambda: (80, False))
    r = ai.Round()
    ai.CURRENT = r
    r.handle(text)
    assert said[-1][0] == "80 percent." and spoken[-1] == logged[-1]["lang"] == "en"


def test_thanks_and_emergencies_in_english_on_another_system_language(ai, dialog, calls, monkeypatch):
    said, _rounds, logged = dialog
    spoken = []
    monkeypatch.setattr(ai, "speak", lambda t, lang, then=None: (said.append((t, then)), spoken.append(lang)))
    monkeypatch.setattr(ai, "SYSLANG", "it")
    assert ai.emergency_request("911") == ("911", "en")  # no word of a language the assistant speaks
    r = ai.Round()
    r.kind, r.style = "follow", "casual"
    assert r.closing("Thanks, bye") is True
    assert said[-1][0] == "You're welcome." and spoken[-1] == "en"


def test_schema_matches_the_assistant(ai):
    import xml.etree.ElementTree as ET
    root = ET.parse(DIR / "org.plinius.ai.gschema.xml").getroot()
    keys = {k.get("name"): k.findtext("default") for k in root.iter("key")}
    assert keys == {"follow-up-listening": "true", "address": "'auto'", "language": "'auto'", "lock-screen": "true",
                    "history-days": "30", "button-claimed": "false", "read-messages": "'headset'",
                    "data-access": "['contacts', 'calls', 'messages', 'email', 'calendar', 'notifications', 'media', 'files']",
                    "online-sources": "[]"}  # nothing leaves the phone unless switched on
    # Every area the assistant knows is on by default, in its order (GNOME Settings shows the same rows)
    assert keys["data-access"] == str(list(ai.AREAS))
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
    monkeypatch.setattr(ai, "hotwords", lambda language, access: [])  # their own tests below
    monkeypatch.setattr(ai, "from_owner", lambda name, sender: True)  # their own tests below
    monkeypatch.setattr(ai, "name_owner", lambda name: ":1.80" if name == ai.CONVERSATIONS else None)
    monkeypatch.setattr(ai, "duck", lambda: calls.append("duck"))
    ai.export_phase()
    ai.CURRENT = None
    return session, owned, calls, said, logged


def heard(r, text):
    r.on_signal(None, DICTATE, "/org/plinius/Dictate1", "org.plinius.Dictate1", "Text", GLib.Variant("(s)", (text,)), None)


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
    monkeypatch.setattr(ai, "from_button", lambda sender: sender == ":1.20")
    invocation = types.SimpleNamespace(return_value=returned.append,
                                       return_dbus_error=lambda name, text: returned.append((name, text)))
    ai.on_method_call(None, ":1.20", "/org/plinius/Assistant1", "org.plinius.Assistant1", method, None, invocation)
    assert got == [called] and returned == [None]
    # Anyone else (an app) is refused: it would hear what is said without the microphone's permission
    ai.on_method_call(None, ":1.66", "/org/plinius/Assistant1", "org.plinius.Assistant1", method, None, invocation)
    assert got == [called] and returned[-1] == ("org.plinius.Assistant1.Error.NotAllowed",
                                                "Only the assistant button may do this")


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
    # Music down before the microphone opens
    assert ai.PHASE == "listening" and calls == ["duck", "Start"]
    heard(r, "Wie spät ist es")
    assert ai.PHASE == "working" and calls == ["duck", "Start", "Stop"]  # signalled before the model is asked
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
    assert "'plinius-dictate>=0.5'" in pkgbuild and " plinius-dictate-canary " in pkgbuild
    # The tokenizer for the hotwords comes with the model
    assert "'plinius-dictate-models>=1-3'" in pkgbuild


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
    r.on_signal(None, DICTATE, "/org/plinius/Dictate1", "org.plinius.Dictate1", "Level", GLib.Variant("(d)", (0.62,)), None)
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
                                              ("jo@example.org", "nl", "jo at example dot org")])
def test_mail_addresses_are_read_out(ai, mail, lang, said):
    assert ai.address(mail, lang) == said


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


def test_voices_of_piper_and_phonon(ai, tmp_path, monkeypatch):
    system, user, put = voice_dirs(tmp_path, monkeypatch, ai)
    # As plinius-speech finds them: Piper one voice per folder, Phonon a list per language
    put(system, "de_DE-thorsten-medium", {"id": "de_DE-thorsten-medium", "language": "de", "default": True})
    put(system, "en_US-joe-medium", {"id": "en_US-joe-medium", "language": "en", "default": True})
    put(user, "phonon-fr", {"engine": "phonon", "language": "fr", "voices": [
        {"id": "phonon-fr-a", "voice": "a"}, {"id": "phonon-fr-b", "voice": "b", "default": True}]})
    # Pocket TTS is gone from the service: a folder of it left behind names no voice
    put(system, "pocket-es", {"engine": "pocket", "language": "es", "voices": [
        {"id": "pocket-es-a", "file": "voices/a.safetensors", "default": True}]})
    assert ai.voices() == {"de": "de_DE-thorsten-medium", "en": "en_US-joe-medium", "fr": "phonon-fr-b"}


def test_voices_the_one_chosen_in_settings(ai, tmp_path, monkeypatch):
    system, user, put = voice_dirs(tmp_path, monkeypatch, ai,
                                   chosen={"de": "phonon-de-henrik", "en": "gone", "fr": "phonon-fr-x"})
    put(system, "de_DE-thorsten-medium", {"id": "de_DE-thorsten-medium", "language": "de", "default": True})
    put(user, "phonon-de", {"engine": "phonon", "language": "de", "voices": [{"id": "phonon-de-henrik"}]})
    put(system, "en_US-joe-medium", {"id": "en_US-joe-medium", "language": "en"})
    # Phonon voices downloaded into the user's folder count too
    put(user, "phonon-fr", {"engine": "phonon", "language": "fr", "voices": [{"id": "phonon-fr-x", "voice": "x"}]})
    # A chosen voice that is no longer installed is not asked for: plinius-speech would refuse it
    assert ai.voices() == {"de": "phonon-de-henrik", "en": "en_US-joe-medium", "fr": "phonon-fr-x"}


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
            return types.SimpleNamespace(get_value=lambda key: GLib.Variant("a{ss}", {"de": "phonon-de-henrik"}))

    for source, chosen in ((None, {}), (Source(False), {}), (Source(True), {"de": "phonon-de-henrik"})):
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
def model(ai, monkeypatch, tmp_path):
    import http.server
    import socketserver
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

    class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
        daemon_threads = True

    path = tmp_path / "llm.sock"
    server = Server(str(path), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(ai, "LLM_SOCKET", str(path))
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


def test_default_sink_is_read_from_wireplumber(ai, monkeypatch):
    got = []
    out = '  * node.name = "bluez_output.00_11_22_33_44_55.1"\n'
    monkeypatch.setattr(ai.subprocess, "run", lambda argv, **kw: got.append(argv) or Ran(out))
    assert ai.default_sink() == "bluez_output.00_11_22_33_44_55.1"
    assert got == [["wpctl", "inspect", "@DEFAULT_AUDIO_SINK@"]]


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


# --- nothing heard: felt and heard; through the headset from the phone's button, once more on the phone ---------
@pytest.fixture
def unheard(ai, subs, monkeypatch):
    glib = FakeGLib()
    monkeypatch.setattr(ai, "GLib", glib)
    started, logged, felt = [], [], []
    monkeypatch.setattr(ai, "call", lambda bus, name, path, iface, method, args=None, *a, **k:
                        started.append(args.unpack()[0] if method == "StartWith" else {}) if "Start" in method else None)
    monkeypatch.setattr(ai, "log", logged.append)
    monkeypatch.setattr(ai, "feedback", felt.append)
    monkeypatch.setattr(ai, "prefs", lambda: dict(ai.PREFS, language="auto"))
    monkeypatch.setattr(ai, "hotwords", lambda *a: ())
    monkeypatch.setattr(ai, "duck", lambda: None)
    monkeypatch.setattr(ai, "hush_ringing", lambda: None)
    monkeypatch.setattr(ai, "player", lambda: "Stopped")
    monkeypatch.setattr(ai, "CURRENT", None)
    monkeypatch.setitem(ai.SPEAKER, "on", False)
    return glib, started, logged, felt


def quiet_window(ai, glib):
    (quiet,) = [s for s in listening(ai, glib) if glib.sources[s][1] == ai.QUIET]
    return quiet


def tones(subs):
    return [p for p in subs if p.argv[0] == "pw-play"]


def test_nothing_heard_is_felt_and_heard(ai, unheard, subs, monkeypatch):
    glib, _started, logged, felt = unheard
    monkeypatch.setattr(ai, "default_source", lambda: "hal_input")
    ai.press()
    assert felt == ["button-pressed"]
    r = ai.CURRENT
    glib.fire(quiet_window(ai, glib))
    assert logged[-1]["result"] == "nothing heard" and "then" not in logged[-1] and ai.CURRENT is None
    # Two short pulses: the second a moment after the first
    assert felt == ["button-pressed", "button-pressed"]
    (pulse,) = [s for s in glib.of_kind("timeout") if glib.sources[s][1] == 180]
    assert glib.fire(pulse) is False and felt == ["button-pressed"] * 3
    # The ready tone falling, through the default output
    (p,) = tones(subs)
    assert p.fed == ai.tone(ai.FALLING) and "--target" not in p.argv and not r.listening


def test_the_falling_tone_is_the_ready_tone_turned_round(ai):
    assert ai.FALLING == ((1320, 70), (880, 110)) and ai.RISING == ((880, 70), (1320, 90))
    assert len(ai.tone(ai.FALLING)) == 2 * 16000 * 180 // 1000 and ai.tone() == ai.tone(ai.RISING)


def test_no_voice_link_is_felt_too(ai, unheard, subs):
    glib, _started, logged, felt = unheard
    ai.HEADSET["on"] = True
    ai.CURRENT = ai.Round(touch=True)
    (wait,) = glib.of_kind("seconds")
    glib.fire(wait)
    assert logged[-1]["result"] == "no voice link" and felt == ["button-pressed"] and len(tones(subs)) == 1


def test_the_microphone_open_after_an_answer_just_closes(ai, unheard, subs):
    glib, _started, logged, felt = unheard
    ai.CURRENT = ai.Round("follow", seconds=5)
    (window,) = glib.of_kind("seconds")
    glib.fire(window)
    assert logged[-1]["result"] == "no follow-up" and felt == [] and tones(subs) == []


def test_a_headset_that_hears_nothing_asks_again_on_the_phone(ai, unheard, subs, monkeypatch):
    glib, started, logged, felt = unheard
    monkeypatch.setattr(ai, "default_source", lambda: ai.HEADSET_SOURCE)  # the earbud in its case, connected
    ai.press()
    (hold,) = subs
    first = ai.CURRENT
    assert started == [{"microphone": "headset"}] and first.headset and first.touch
    activity(first, "listening")  # the link stands: the ready tone in the headset
    assert len(tones(subs)) == 1
    glib.fire(quiet_window(ai, glib))
    # Logged as nothing heard, then the headset lets go at once and the phone listens: felt as a new press
    assert logged[-1] == {"result": "nothing heard", "t": first.rel(), "then": "phone"}
    assert hold.signals == [ai.signal.SIGTERM] and ai.HEADSET == {"on": False, "hold": None, "release": 0}
    second = ai.CURRENT
    assert second is not first and not second.headset and second.touch and ai.SPEAKER["on"]
    assert started[-1] == {} and felt == ["button-pressed", "button-pressed"]
    assert not first.listening and len(tones(subs)) == 1  # nothing ended yet: no falling tone
    # Nothing on the phone either: now it ends, felt, and the tone from the loudspeaker
    glib.fire(quiet_window(ai, glib))
    assert logged[-1]["result"] == "nothing heard" and "then" not in logged[-1] and ai.CURRENT is None
    p = tones(subs)[-1]
    assert p.fed == ai.tone(ai.FALLING) and p.argv[p.argv.index("--target") + 1] == "hal_output"
    assert not ai.SPEAKER["on"]  # the conversation is over


def test_a_sound_without_words_through_the_headset_asks_again(ai, unheard, subs, monkeypatch):
    glib, started, logged, felt = unheard
    monkeypatch.setattr(ai, "default_source", lambda: ai.HEADSET_SOURCE)
    ai.press()
    r = ai.CURRENT
    activity(r, "listening")
    activity(r, "speech")
    activity(r, "listening")  # a sound without words: three seconds more for them, then over
    glib.fire(quiet_window(ai, glib))
    assert logged[-1]["then"] == "phone"  # still no word: asked again on the phone
    ai.CURRENT.stop()


def test_the_headset_s_own_press_does_not_ask_on_the_phone(ai, unheard, subs):
    glib, _started, logged, felt = unheard
    ai.start_round(headset=True, touch=False)  # its long press: the headset is worn
    r = ai.CURRENT
    activity(r, "listening")
    glib.fire(quiet_window(ai, glib))
    assert logged[-1] == {"result": "nothing heard", "t": r.rel()} and ai.CURRENT is None
    assert felt == ["button-pressed"] and not ai.SPEAKER["on"]


def test_the_answer_comes_from_the_loudspeaker(ai, voice, monkeypatch):
    _session, calls = voice
    monkeypatch.setitem(ai.SPEAKER, "on", True)
    ai.speak("Heute hast du nichts vor.", "de")
    assert calls == [("Speak", ("Heute hast du nichts vor.", {"voice": "de_thorsten", "target": "hal_output"}))]


def test_a_new_request_through_the_headset_answers_there_again(ai, unheard, subs, monkeypatch):
    monkeypatch.setitem(ai.SPEAKER, "on", True)
    ai.start_round(headset=True)
    assert not ai.SPEAKER["on"]
    ai.CURRENT.stop()


def test_dropping_the_headset_keeps_the_music_playing(ai, unheard, subs, monkeypatch):
    glib = unheard[0]
    resumed = []
    monkeypatch.setattr(ai, "player", lambda: "Playing")
    monkeypatch.setattr(ai, "keep_playing", lambda: resumed.append(1))
    ai.HEADSET["on"] = True
    ai.hold_headset()
    ai.release_headset()  # a release still waiting goes too
    (release,) = glib.of_kind("timeout")
    ai.drop_headset()
    assert release in glib.removed and ai.HEADSET == {"on": False, "hold": None, "release": 0} and resumed == [1]
    ai.drop_headset()  # nothing held any more
    assert resumed == [1]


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
    # To the Assistant app alone, not to everyone on the bus
    assert (dest, path, iface, name) == (":1.80", "/org/plinius/Assistant1", "org.plinius.Assistant1", "Turn")
    assert params.get_type_string() == "(xssd)"
    assert params.unpack() == (int(clock[0] * 1000), "a", "Noch fünf Minuten.", clock[0])
    (_p, iface_info, *_), = session.registered
    assert [s.name for s in iface_info.signals] == ["Level", "Turn"]


def test_no_turn_without_the_assistant_app(ai, bus, clock, monkeypatch):
    session, *_ = bus
    monkeypatch.setattr(ai, "name_owner", lambda name: None)  # the app is not open: nobody is told
    ai.record("a", "Noch fünf Minuten.")
    assert [e for e in session.emitted if e[3] == "Turn"] == []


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
    state, calls, sink = ["Playing"], [], ["bluez_output.00_11_22_33_44_55.1"]
    monkeypatch.setattr(ai, "player", lambda: state[0])
    monkeypatch.setattr(ai, "default_sink", lambda: sink[0])
    ai.SINK = sink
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
    ai.SINK[0] = "hal_output"  # the loudspeaker for a moment
    assert glib.fire(watch) is True and calls == []
    ai.SINK[0] = "bluez_output.00_11_22_33_44_55.1"  # the headset back
    for _ in range(ai.RESUME_STEADY - 1):
        assert glib.fire(watch) is True and calls == []  # not yet steady
    assert glib.fire(watch) is False
    assert calls == ["Play"] and logged[-1] == {"headset": "music resumed"} and ai.RESUME["source"] == 0


def test_a_headset_that_went_away_leaves_the_music_paused(ai, dialog, music, monkeypatch):
    state, calls, release = music
    clock = [100.0]
    monkeypatch.setattr(ai.time, "monotonic", lambda: clock[0])
    ai.GLib.fire(release)
    (watch,) = ai.GLib.of_kind("timeout")
    state[0], ai.SINK[0] = "Paused", "hal_output"
    for _ in range(10):
        assert ai.GLib.fire(watch) is True
    clock[0] += ai.RESUME_FOR
    assert ai.GLib.fire(watch) is False and calls == []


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
    for _ in range(ai.RESUME_STEADY + 1):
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
    monkeypatch.setattr(ai, "llm", lambda *a, **k: pytest.fail("a letter alone is asked about, not the model"))
    hear("S", kind="command")
    assert logged[-1]["intent"] == "unclear" and said[-1][0] == "Wie bitte?" and ended == []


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


# --- a contact with several numbers: which one -------------------------------------------------------------
EVA = ("Eva Beispiel", [("FN", "", "Eva Beispiel"), ("TEL", "CELL,HOME", "+49 170 1111111"),
                        ("TEL", "CELL,WORK", "+49 171 2222222"), ("TEL", "HOME,VOICE", "030 3333333"),
                        ("TEL", "WORK", "tel:030 4444444"), ("TEL", "CELL,HOME", "+491701111111"),
                        ("TEL", "", "0800 5555555"), ("TEL", "", "-")])


def test_numbers_of_a_contact(ai):
    assert ai.numbers_of(EVA[1]) == [(("mobile", "home"), "+49 170 1111111"), (("mobile", "work"), "+49 171 2222222"),
                                     ("home", "030 3333333"), ("work", "030 4444444"), ("other", "0800 5555555")]
    assert ai.numbers_of([("TEL", "CELL", "0170 1")]) == [("mobile", "0170 1")]


def test_several_numbers_ask_which(ai):
    rnd = Rnd()
    q = ai.call_confirm(EVA, "any", False, "de", rnd)
    assert q == ("Eva Beispiel hat 5 Nummern. Welche: Handy privat, Handy geschäftlich, privat, geschäftlich "
                 "oder andere Nummer?") and rnd.listen == ai.FOLLOW_ASK
    q, rnd = ask(ai, "Das geschäftliche Handy")
    assert isinstance(q, ai.Confirm) and q.question == "Eva Beispiel auf dem Geschäftshandy anrufen?"
    assert ai.context() is None


@pytest.mark.parametrize("answer, question", [
    ("Handy", "Welche: Handy privat oder Handy geschäftlich?"),
    ("Hm", "Welche: Handy privat, Handy geschäftlich, privat, geschäftlich oder andere Nummer?"),
])
def test_an_answer_that_fits_several_asks_again(ai, answer, question):
    ai.call_confirm(EVA, "any", False, "de", Rnd())
    q, rnd = ask(ai, answer)
    assert q == question and rnd.listen == ai.FOLLOW_ASK and ai.context().kind == "numbers"


@pytest.mark.parametrize("answer, number", [("die dritte", "030 3333333"), ("Festnetz zu Hause", "030 3333333"),
                                            ("privat", "030 3333333"),  # the one that is only private
                                            ("Handy privat", "+49 170 1111111"), ("the last one", "0800 5555555")])
def test_the_chosen_number_is_dialled_after_yes(ai, monkeypatch, answer, number):
    dialled = []
    monkeypatch.setattr(ai, "call", lambda bus, *a, **k: dialled.append((a, k)))
    ai.call_confirm(EVA, "any", False, "de", Rnd())
    q, _rnd = ask(ai, answer)
    assert q.action() is None
    # Calls dials at once for the assistant only; a tel: URI would only fill in its dial pad
    (args, kw), = dialled
    assert args[:4] == ("org.gnome.Calls", "/org/gnome/Calls", "org.plinius.Calls1", "Dial")
    assert args[4].unpack() == (number,) and kw == {"timeout": 15000}


@pytest.mark.parametrize("error", ["org.plinius.Calls1.Error.NotAllowed", "org.freedesktop.DBus.Error.InvalidArgs",
                                   "org.freedesktop.DBus.Error.ServiceUnknown", None])
def test_a_call_calls_does_not_place_is_said(ai, monkeypatch, error):
    logged = []
    monkeypatch.setattr(ai, "log", logged.append)

    def refuse(bus, *a, **k):
        raise ai.Gio.DBusError.new_for_dbus_error(error, "no") if error else GLib.Error("timeout")
    monkeypatch.setattr(ai, "call", refuse)
    assert ai.confirm_number("0170 1", "Tom", "any", False, "de").action() == "Der Anruf ging nicht raus."
    assert ai.confirm_number("0170 1", "Tom", "any", True, "en").action() == "The call didn't go through."
    assert ai.confirm_number("0170 1", "Tom", "any", False, "fr").action() == "L'appel n'est pas parti."
    assert ai.confirm_number("0170 1", "Tom", "any", False, "es").action() == "La llamada no ha salido."
    # The log names the error, never the number
    assert logged[0] == {"error": "dial: " + (error or "failed")}


def test_dry_runs_dial_no_call(ai, monkeypatch):
    monkeypatch.setattr(ai, "DRY", True)
    monkeypatch.setattr(ai, "call", lambda *a, **k: pytest.fail("dialled in a dry run"))
    assert ai.confirm_number("0170 1", "Tom", "any", False, "de").action() is None


def test_numbers_answers_out_of_range_or_none(ai):
    two = ("Tom", [("TEL", "CELL", "0170 1"), ("TEL", "HOME", "030 1")])
    ai.call_confirm(two, "any", False, "en", Rnd())
    q, rnd = ask(ai, "the third", lang="en")
    assert q == "There were only 2." and rnd.listen == ai.FOLLOW_ASK
    assert ask(ai, "keine davon")[0] == "Abgebrochen." and ai.context() is None


def test_numbers_a_new_request_instead(ai):
    ai.call_confirm(EVA, "any", True, "fr", Rnd())
    assert ask(ai, "Wie wird das Wetter morgen in Berlin?")[0] is None


def test_the_kind_asked_for_picks_or_narrows(ai):
    assert ai.call_confirm(EVA, "home", False, "en", Rnd()).question == "Call Eva Beispiel at home?"
    rnd = Rnd()
    q = ai.call_confirm(EVA, "mobile", True, "fr", rnd)  # two mobiles: which
    assert q == "Eva Beispiel a 2 numéros. Lequel : portable perso ou portable pro ?"
    one = ("Tom", [("TEL", "CELL", "0170 1"), ("TEL", "HOME", "030 1")])
    assert ai.call_confirm(one, "mobile", False, "de", Rnd()).question == "Tom auf dem Handy anrufen?"
    assert ai.call_confirm(("Tom", [("TEL", "HOME", "030 1")]), "any", False, "de", Rnd()).question == "Tom anrufen?"


def test_a_contact_without_numbers(ai):
    assert ai.call_confirm(("Tom", [("FN", "", "Tom")]), "any", False, "de", Rnd()) == \
        "Bei Tom ist keine Nummer eingetragen."


# --- mail and SMS: read out, confirmed, sent ------------------------------------------------------------------
ANNA = ("Anna Weber", [("FN", "", "Anna Weber"), ("TEL", "HOME", "+49 30 111"), ("TEL", "CELL", "+49 170 222"),
                       ("EMAIL", "HOME", "anna@example.org"), ("EMAIL", "WORK,PREF", "a.weber@example.com")])


@pytest.fixture
def anna(ai, monkeypatch):
    monkeypatch.setattr(ai, "lookup_contacts", lambda name: (name, [ANNA], "exact"))
    ai.forget()


class Bus:
    """call() as the services answer: GNOME Online Accounts, the bus itself and Chatty."""

    def __init__(self, ai, accounts=None, chatty=True, fail=()):
        self.ai, self.accounts, self.chatty, self.fail, self.calls = ai, accounts or {}, chatty, fail, []

    def __call__(self, bus, name, path, iface, method, args=None, rtype=None, timeout=5000):
        self.calls.append((name, path, method, args.unpack() if args is not None else None))
        if method in self.fail:
            raise GLib.Error(method)
        if method == "GetManagedObjects":
            return (self.accounts,)
        if method == "NameHasOwner":
            return (self.chatty,)
        if method == "GetPassword":
            return ("secret-" + args.unpack()[0],)
        if method == "GetAccessToken":
            return ("token", 3600)
        if method == "EnsureCredentials":
            return (3600,)
        return None


def account(**mail):
    acc = {"ProviderType": "imap_smtp", "MailDisabled": False}
    props = {"EmailAddress": "me@example.net", "Name": "Me", "SmtpSupported": True, "SmtpHost": "smtp.example.net",
             "SmtpUseSsl": False, "SmtpUseTls": True, "SmtpUseAuth": True, "SmtpUserName": "me",
             "SmtpAcceptSslErrors": False, "ImapSupported": True, "ImapHost": "imap.example.net", "ImapUseSsl": True,
             "ImapUseTls": False, "ImapUserName": "me", "ImapAcceptSslErrors": False}
    props.update(mail)
    acc.update({k: props.pop(k) for k in list(props) if k in ("ProviderType", "MailDisabled")})
    return {"org.gnome.OnlineAccounts.Account": acc, "org.gnome.OnlineAccounts.Mail": props,
            "org.gnome.OnlineAccounts.PasswordBased": {}}


class FakeSMTP:
    sent, error = [], None

    def __init__(self, host, port, timeout=None, context=None):
        self.log = [("open", host, port, type(self).__name__)]
        FakeSMTP.last = self

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.log.append(("quit",))

    def starttls(self, context=None):
        self.log.append(("starttls",))

    def login(self, user, password):
        self.log.append(("login", user, password))

    def auth(self, mechanism, obj):
        self.log.append(("auth", mechanism, obj()))

    def send_message(self, msg):
        if FakeSMTP.error:
            raise FakeSMTP.error
        FakeSMTP.sent.append(msg)


class FakeSMTPSSL(FakeSMTP):
    pass


class FakeIMAP:
    folders = [b'(\\HasNoChildren) "/" "INBOX"', b'(\\HasNoChildren \\Sent) "/" "Gesendete Objekte"']
    found = b""
    inbox, no_inbox = {}, False

    def __init__(self, host, port, ssl_context=None, timeout=None):
        self.log = [("open", host, port, type(self).__name__)]
        FakeIMAP.last = self

    def starttls(self, ssl_context=None):
        self.log.append(("starttls",))

    def login(self, user, password):
        self.log.append(("login", user, password))

    def authenticate(self, mechanism, obj):
        self.log.append(("authenticate", mechanism, obj(b"")))

    def list(self):
        return "OK", list(FakeIMAP.folders)

    def select(self, mailbox, readonly=False):
        self.log.append(("select", mailbox) + (("readonly",) if readonly else ()))
        return ("NO" if FakeIMAP.no_inbox else "OK"), [b"3"]

    def uid(self, command, *args):
        self.log.append(("uid", command) + args)
        if command == "SEARCH":
            return "OK", [b" ".join(sorted(FakeIMAP.inbox, key=int))]
        uid, what = args
        raw = FakeIMAP.inbox[uid]
        if what == "(RFC822.SIZE)":
            return "OK", [b"1 (UID " + uid + b" RFC822.SIZE " + str(len(raw)).encode() + b")"]
        if "HEADER.FIELDS" in what:
            return "OK", [(b"1 (UID " + uid + b" BODY[HEADER.FIELDS (FROM SUBJECT)] {9}", raw.split(b"\r\n\r\n")[0]), b")"]
        return "OK", [(b"1 (UID " + uid + b" BODY[] {9}", raw), b")"]

    def search(self, charset, *criteria):
        self.log.append(("search",) + criteria)
        return "OK", [FakeIMAP.found]

    def append(self, mailbox, flags, date, message):
        self.log.append(("append", mailbox, flags, message))
        return "OK", [b""]

    def logout(self):
        self.log.append(("logout",))

    def shutdown(self):
        self.log.append(("shutdown",))


@pytest.fixture
def mail(ai, monkeypatch):
    bus = Bus(ai, {"/org/gnome/OnlineAccounts/Accounts/account_1": account()})
    monkeypatch.setattr(ai, "call", bus)
    monkeypatch.setattr(ai.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(ai.smtplib, "SMTP_SSL", FakeSMTPSSL)
    monkeypatch.setattr(ai.imaplib, "IMAP4", FakeIMAP)
    monkeypatch.setattr(ai.imaplib, "IMAP4_SSL", type("FakeIMAPSSL", (FakeIMAP,), {}))
    monkeypatch.setattr(FakeSMTP, "sent", [])
    monkeypatch.setattr(FakeSMTP, "error", None)
    monkeypatch.setattr(FakeIMAP, "found", b"")
    monkeypatch.setattr(FakeIMAP, "folders", list(FakeIMAP.folders))
    logged = []
    monkeypatch.setattr(ai, "log", logged.append)
    return bus, logged


def test_mail_is_read_out_with_its_subject_to_the_preferred_address(ai, anna, mail, monkeypatch):
    monkeypatch.setattr(ai, "llm", lambda *a, **k: "Anna | Treffen | Hallo Anna, das Treffen fällt aus.")
    q = ai.do_send("email", "Schreib Anna eine Mail, dass das Treffen ausfällt", True, "de", Rnd())
    assert q.question == "Mail an Anna Weber, Betreff Treffen: „Hallo Anna, das Treffen fällt aus.“ Soll ich sie senden?"
    assert q.action() == "Die Mail ist gesendet."
    msg = FakeSMTP.sent[0]
    assert msg["To"] == "Anna Weber <a.weber@example.com>" and msg["From"] == "Me <me@example.net>"
    assert msg["Subject"] == "Treffen" and msg.get_content().strip() == "Hallo Anna, das Treffen fällt aus."
    assert msg["Message-ID"].endswith("@example.net>")
    assert FakeSMTP.last.log == [("open", "smtp.example.net", 587, "FakeSMTP"), ("starttls",),
                                 ("login", "me", "secret-smtp-password"), ("quit",)]
    imap = FakeIMAP.last.log
    assert imap[0] == ("open", "imap.example.net", 993, "FakeIMAPSSL") and imap[1] == ("login", "me", "secret-imap-password")
    assert imap[2] == ("select", '"Gesendete Objekte"')
    assert imap[3] == ("search", "HEADER", "Message-ID", '"' + msg["Message-ID"] + '"')
    assert imap[4][:3] == ("append", '"Gesendete Objekte"', "(\\Seen)") and imap[4][3] == msg.as_bytes()
    assert imap[-1] == ("logout",)


def test_mail_already_filed_by_the_server_is_not_added_again(ai, anna, mail, monkeypatch):
    FakeIMAP.found = b"7"
    ai.send_mail("Anna Weber", "anna@example.org", "Hallo", "Hallo Anna")
    assert not [e for e in FakeIMAP.last.log if e[0] == "append"] and FakeIMAP.last.log[-1] == ("logout",)


def test_gmail_files_the_sent_mail_itself(ai, mail):
    bus, _ = mail
    bus.accounts = {"/a": account(ProviderType="google")}
    FakeIMAP.last = None
    ai.send_mail("Anna", "anna@example.org", "Hallo", "Hallo Anna")
    assert FakeSMTP.sent and FakeIMAP.last is None


def test_mail_with_a_token_signs_in_by_xoauth2(ai, mail):
    bus, _ = mail
    acc = account(SmtpUseSsl=True, SmtpUseTls=False, SmtpHost="smtp.example.net:2465", ImapUseSsl=False, ImapUseTls=True)
    del acc["org.gnome.OnlineAccounts.PasswordBased"]
    acc["org.gnome.OnlineAccounts.OAuth2Based"] = {}
    bus.accounts = {"/a": acc}
    ai.send_mail("Anna", "anna@example.org", "Hallo", "Hallo Anna")
    assert FakeSMTP.last.log[0] == ("open", "smtp.example.net", 2465, "FakeSMTPSSL")
    assert FakeSMTP.last.log[1] == ("auth", "XOAUTH2", "user=me\x01auth=Bearer token\x01\x01")
    assert FakeIMAP.last.log[:3] == [("open", "imap.example.net", 143, "FakeIMAP"), ("starttls",),
                                     ("authenticate", "XOAUTH2", b"user=me\x01auth=Bearer token\x01\x01")]


def test_mail_without_imap_or_sent_folder_is_only_sent(ai, mail):
    bus, _ = mail
    bus.accounts = {"/a": account(ImapSupported=False)}
    FakeIMAP.last = None
    ai.send_mail("Anna", "anna@example.org", "Hallo", "Hallo Anna")
    assert FakeSMTP.sent and FakeIMAP.last is None
    bus.accounts = {"/a": account()}
    FakeIMAP.folders = [b'(\\HasNoChildren) "/" "INBOX"', b'(\\HasNoChildren) "/" {5}', ("x", "y")]
    ai.send_mail("Anna", "anna@example.org", "Hallo", "Hallo Anna")
    assert FakeIMAP.last.log[-1] == ("logout",) and not [e for e in FakeIMAP.last.log if e[0] in ("select", "append")]


def test_a_failing_sent_folder_keeps_the_mail_sent(ai, anna, mail, monkeypatch):
    _, logged = mail
    monkeypatch.setattr(FakeIMAP, "append", lambda *a: (_ for _ in ()).throw(OSError("gone")))
    monkeypatch.setattr(ai, "llm", lambda *a, **k: "Anna | Hallo | Hallo Anna")
    assert ai.do_send("email", "Mail an Anna: Hallo", False, "en", Rnd()).action() == "Email sent."
    assert logged == [{"error": "sent folder: OSError"}]


def test_a_failing_imap_sign_in_closes_the_connection(ai, mail, monkeypatch):
    monkeypatch.setattr(FakeIMAP, "login", lambda *a: (_ for _ in ()).throw(OSError("no")))
    with pytest.raises(OSError):
        ai.imap_open(ai.mail_account())
    assert FakeIMAP.last.log[-1] == ("shutdown",)


@pytest.mark.parametrize("folders, sent", [
    ([b'(\\HasNoChildren) "." "INBOX.Sent"'], "INBOX.Sent"),
    ([b'(\\HasNoChildren) NIL Sent'], "Sent"),
    ([b'(\\HasNoChildren) "/" "Envoy\\"s"', b'(\\Noselect) "/" "Gesendet"'], "Gesendet"),
    ([b'(\\HasNoChildren) "/" "Archive"', b'(\\Sent) "/" "Postausgang alt"'], "Postausgang alt"),
    ([b'(\\HasNoChildren) "/" "Archive"'], None),
])
def test_the_sent_folder_by_its_mark_or_its_name(ai, folders, sent):
    m = types.SimpleNamespace(list=lambda: ("OK", folders))
    assert ai.sent_folder(m) == sent
    assert ai.sent_folder(types.SimpleNamespace(list=lambda: ("NO", None))) is None


def test_imap_names_are_quoted(ai):
    assert ai.imap_quote('Sent "old" \\ x') == '"Sent \\"old\\" \\\\ x"'


@pytest.mark.parametrize("host, ssl_, tls, port", [("h", True, False, 465), ("h", False, True, 587),
                                                     ("h", False, False, 25), ("h:2525", False, True, 2525)])
def test_host_and_port(ai, host, ssl_, tls, port):
    assert ai.host_port(host, ssl_, tls, (465, 587, 25)) == ("h", port)


def test_tls_context_takes_the_accounts_choice_on_certificates(ai):
    assert ai.tls_context(False).verify_mode == ai.ssl.CERT_REQUIRED
    ctx = ai.tls_context(True)
    assert ctx.verify_mode == ai.ssl.CERT_NONE and not ctx.check_hostname


@pytest.mark.parametrize("error, said", [
    ("no account", "Es ist kein Mail-Konto eingerichtet. Das geht in den Einstellungen unter Online-Konten."),
    ("no goa", "Es ist kein Mail-Konto eingerichtet. Das geht in den Einstellungen unter Online-Konten."),
    ("password", "Das Mail-Konto lässt mich nicht rein. Die Mail ist nicht gesendet."),
    ("auth", "Das Mail-Konto lässt mich nicht rein. Die Mail ist nicht gesendet."),
    ("refused", "Der Mail-Server hat die Mail abgelehnt."),
    ("network", "Der Mail-Server ist nicht erreichbar. Die Mail ist nicht gesendet."),
])
def test_mail_that_does_not_go_out_says_why(ai, anna, mail, monkeypatch, error, said):
    bus, _ = mail
    if error == "no account":
        bus.accounts = {"/a": account(SmtpSupported=False)}
    elif error == "no goa":
        bus.fail = ("GetManagedObjects",)
    elif error == "password":
        bus.fail = ("GetPassword",)
    else:
        FakeSMTP.error = {"auth": ai.smtplib.SMTPAuthenticationError(535, b"no"),
                          "refused": ai.smtplib.SMTPRecipientsRefused({}),
                          "network": ConnectionRefusedError()}[error]
    monkeypatch.setattr(ai, "llm", lambda *a, **k: "Anna | Hallo | Hallo Anna")
    assert ai.do_send("email", "Mail an Anna: Hallo", False, "de", Rnd()).action() == said


def test_sms_goes_to_the_mobile_number_through_chatty(ai, anna, mail, monkeypatch):
    bus, _ = mail
    monkeypatch.setattr(ai, "llm", lambda *a, **k: "Anna | Komme später.")
    q = ai.do_send("message", "Schreib Anna, dass ich später komme", False, "fr", Rnd())
    assert q.question == "SMS à Anna Weber : « Komme später. » Je l'envoie ?"
    assert q.action() == "Le SMS est parti."
    assert bus.calls[-1] == ("sm.puri.Chatty", "/sm/puri/Chatty", "SendSms", ("+49 170 222", "Komme später."))


def test_sms_to_spoken_digits(ai, mail, monkeypatch):
    monkeypatch.setattr(ai, "llm", lambda *a, **k: "0 1 7 0 1 2 3 | Bin da")
    q = ai.do_send("message", "SMS an 0170123: bin da", True, "en", Rnd())
    assert q.question == "Text to 0 1 7 0 1 2 3: “Bin da” Send it?" and q.action() == "Your text is on its way."
    assert mail[0].calls[-1][2:] == ("SendSms", ("0170123", "Bin da"))


@pytest.mark.parametrize("chatty, fail", [(False, ()), (True, ("SendSms",))])
def test_sms_without_chatty_says_so(ai, anna, mail, monkeypatch, chatty, fail):
    bus, _ = mail
    bus.chatty, bus.fail = chatty, fail
    monkeypatch.setattr(ai, "llm", lambda *a, **k: "Anna | Hallo")
    assert ai.do_send("message", "SMS an Anna: Hallo", False, "de", Rnd()).action() == \
        "Die Nachrichten-App läuft nicht. Die SMS ist nicht gesendet."


@pytest.mark.parametrize("error, lang, said", [
    ("org.plinius.Chatty1.Error.NoModem", "de", "Ohne Mobilfunk geht keine SMS raus. Die SMS ist nicht gesendet."),
    ("org.plinius.Chatty1.Error.NoModem", "en", "There's no mobile network to send with. The text was not sent."),
    ("org.plinius.Chatty1.Error.NoModem", "fr", "Pas de réseau mobile pour l'envoyer. Le SMS n'est pas parti."),
    ("org.plinius.Chatty1.Error.NoModem", "es", "No hay red móvil para enviarlo. El SMS no se ha enviado."),
    # Chatty does not take it from this program (not under its AppArmor profile) or not as one number
    ("org.plinius.Chatty1.Error.NotAllowed", "de", "Die SMS ist nicht gesendet."),
    ("org.freedesktop.DBus.Error.InvalidArgs", "en", "The text was not sent."),
    # An older Chatty without the interface: as good as none running
    ("org.freedesktop.DBus.Error.UnknownMethod", "de", "Die Nachrichten-App läuft nicht. Die SMS ist nicht gesendet."),
])
def test_sms_chatty_refuses_says_why(ai, anna, mail, monkeypatch, error, lang, said):
    bus, logged = mail
    real = bus.__call__

    def refuse(*a, **k):
        if a[4] == "SendSms":
            raise ai.Gio.DBusError.new_for_dbus_error(error, "no")
        return real(*a, **k)
    monkeypatch.setattr(ai, "call", refuse)
    monkeypatch.setattr(ai, "llm", lambda *a, **k: "Anna | Hallo")
    assert ai.do_send("message", "SMS an Anna: Hallo", False, lang, Rnd()).action() == said
    assert {"error": "sms: " + error} in logged


def test_sms_with_several_mobiles_asks_which(ai, monkeypatch):
    c = ("Tom", [("TEL", "CELL,HOME", "+49 170 1"), ("TEL", "CELL,WORK", "+49 170 2"), ("TEL", "HOME", "+49 30 3")])
    rnd = Rnd()
    assert ai.send_to("message", c, "", "Hallo", False, "de", rnd) == \
        "Tom hat 2 Nummern. Welche: Handy privat oder Handy geschäftlich?"
    q, _ = ask(ai, "geschäftlich")
    assert q.question == "SMS an Tom: „Hallo“ Senden?"


def test_nothing_to_send_to(ai, monkeypatch):
    assert ai.send_to("email", ("Tom", [("TEL", "CELL", "1")]), "s", "b", True, "en", Rnd()) == \
        "Tom has no email address saved."
    assert ai.send_to("message", ("Tom", [("EMAIL", "", "t@example.org")]), "", "b", False, "de", Rnd()) == \
        "Bei Tom ist keine Nummer eingetragen."
    assert ai.send_to("message", ("Tom", [("TEL", "HOME", "+49 30 3")]), "", "b", False, "de", Rnd()).question == \
        "SMS an Tom: „b“ Senden?"


def test_a_message_without_text_asks_for_it(ai, monkeypatch):
    monkeypatch.setattr(ai, "llm", lambda *a, **k: "Anna")
    assert ai.do_send("message", "Schreib Anna", False, "en", Rnd()) == "To whom, and what should it say?"


def test_dry_runs_send_nothing(ai, anna, mail, monkeypatch):
    monkeypatch.setattr(ai, "DRY", True)
    monkeypatch.setattr(ai, "llm", lambda *a, **k: "Anna | Hallo")
    assert ai.do_send("message", "SMS an Anna: Hallo", False, "de", Rnd()).action() is None
    assert mail[0].calls == []


def test_unknown_reason_still_says_not_sent(ai):
    assert ai.not_sent("?", "message", False, "en") == "The text was not sent."


# --- calendar: delete and move ------------------------------------------------------------------------------
def change(ai, monkeypatch, text, stage2, f=False, lang="de"):
    monkeypatch.setattr(ai, "llm", lambda *a, **k: stage2)
    return ai.do_calendar(text, f, lang, Rnd())


@pytest.mark.parametrize("text, stage2, question", [
    ("Lösch den Zahnarzt heute", "delete | heute | Zahnarzt", "Zahnarzt heute um 10 Uhr löschen?"),
    ("Lösch den Zahnarzttermin", "delete | - | Zahnarzttermin", "Zahnarzt heute um 10 Uhr löschen?"),
    ("Lösch den Termin um 15 Uhr", "delete | - | -", "Elternabend heute um 15 Uhr löschen?"),
    ("Lösch den Urlaub morgen", "delete | morgen | Urlaub", "Urlaub morgen löschen?"),
    ("Verschieb den Zahnarzt auf morgen um 16 Uhr", "move | morgen um 16 Uhr | Zahnarzt",
     "Zahnarzt von heute um 10 Uhr auf morgen um 16 Uhr verschieben?"),
    ("Verschieb den Zahnarzt auf 12 Uhr", "move | 12 Uhr | Zahnarzt", "Zahnarzt von heute um 10 Uhr auf heute um 12 Uhr verschieben?"),
    ("Verschieb den Elternabend um 15 Uhr auf morgen", "move | morgen | Elternabend",
     "Elternabend von heute um 15 Uhr auf morgen um 15 Uhr verschieben?"),
    ("Verschieb den Urlaub auf übermorgen", "move | übermorgen | Urlaub", "Urlaub von morgen auf übermorgen verschieben?"),
])
def test_an_event_is_deleted_or_moved_after_yes(ai, cal, monkeypatch, text, stage2, question):
    q = change(ai, monkeypatch, text, stage2)
    assert isinstance(q, ai.Confirm) and q.question == question


def test_moving_names_the_day_without_its_article(ai, cal, monkeypatch):
    name = ai.DAYS["en"][(TODAY.weekday() + 2) % 7]  # never today, whatever day the tests run on
    q = change(ai, monkeypatch, f"Move the dentist to {name}", f"move | {name} | dentist Zahnarzt", lang="en")
    friday = TODAY + datetime.timedelta(2)
    to = ai.when_words(ai.datetime.datetime(friday.year, friday.month, friday.day, 10).astimezone(), False, "en", TODAY, True)
    assert q.question == f"Move Zahnarzt from today at 10 am to {to}?" and not to.startswith("on ")


@pytest.mark.parametrize("text, stage2, said", [
    ("Lösch den Friseur", "delete | - | Friseur", "Find keinen passenden Termin."),
    ("Lösch den Termin", "delete | - | -", "Find keinen passenden Termin."),
    ("Verschieb den Zahnarzt", "move | - | Zahnarzt", "Auf wann soll Zahnarzt? Sag zum Beispiel: auf Freitag um 10 Uhr."),
    ("Verschieb den Zahnarzt auf 10 Uhr", "move | 10 Uhr | Zahnarzt", "Zahnarzt ist schon dann."),
])
def test_an_event_change_that_cannot_be_asked(ai, cal, monkeypatch, text, stage2, said):
    assert change(ai, monkeypatch, text, stage2) == said


def test_the_soonest_of_several_and_only_on_the_day_said(ai, cal, monkeypatch):
    days, asked = cal
    days[3] = [ai.Event(at(10, day=3), False, "Zahnarzt Kontrolle", at(11, day=3))]
    assert change(ai, monkeypatch, "Lösch den Zahnarzt", "delete | - | Zahnarzt").question.startswith("Zahnarzt heute")
    assert asked[-1] == (TODAY, 60)
    assert change(ai, monkeypatch, "Lösch den Zahnarzt", "delete | in drei Tagen | Zahnarzt").question.startswith(
        "Zahnarzt Kontrolle")  # the day said, not the soonest
    day3 = ai.say_day(TODAY + datetime.timedelta(3), "de", TODAY)
    q = ai.find_event("Zahnarzt", (TODAY + datetime.timedelta(3), 1), None, ai.datetime.datetime.now().astimezone())
    assert q.summary == "Zahnarzt Kontrolle" and asked[-1] == (TODAY + datetime.timedelta(3), 1) and day3


@pytest.mark.parametrize("title, summary, fits", [("Zahnarzttermin", "Zahnarzt", True), ("Zahnarzt", "Zahnarzt Kontrolle", True),
                                                   ("Elternabend", "Zahnarzt", False), ("den Termin", "Termin beim Arzt", False),
                                                   ("Arzttermin", "Zahnarzt", True), ("Team Meeting", "Team", True)])
def test_title_fits(ai, title, summary, fits):
    assert ai.title_fits(title, summary) is fits


@pytest.mark.parametrize("text, question", [
    ("Lösch den zweiten", "Elternabend heute um 15 Uhr löschen?"),
    ("Verschieb den Zahnarzt auf 12 Uhr", "Zahnarzt von heute um 10 Uhr auf heute um 12 Uhr verschieben?"),
    ("Sag den Zahnarzt ab", "Zahnarzt heute um 10 Uhr löschen?"),
])
def test_changing_an_event_just_named(ai, cal, text, question):
    ai.calendar_list((TODAY, 1), False, "de", Rnd())
    q, _ = ask(ai, text)
    assert isinstance(q, ai.Confirm) and q.question == question


# --- calendar: dates said with their day, how many, the day asked about ------------------------------------
DAY0 = datetime.date(2026, 12, 11)  # a Friday


@pytest.mark.parametrize("text, day", [
    ("Was habe ich am 24. Dezember?", datetime.date(2026, 12, 24)),
    ("Termine am 24.12.", datetime.date(2026, 12, 24)),
    ("Termine am 24.12", datetime.date(2026, 12, 24)),
    ("am 3.1.2028", datetime.date(2028, 1, 3)),
    ("am 3.1.28", datetime.date(2028, 1, 3)),
    ("Was ist am vierundzwanzigsten Dezember?", datetime.date(2026, 12, 24)),
    ("Hab ich am ersten Januar was?", datetime.date(2027, 1, 1)),
    ("am 5. März", datetime.date(2027, 3, 5)),                     # passed this year: the next one
    ("Freitag, 18. Dezember 2026", datetime.date(2026, 12, 18)),
    ("What's on December 24th?", datetime.date(2026, 12, 24)),
    ("on the 24th of December", datetime.date(2026, 12, 24)),
    ("le 1er janvier", datetime.date(2027, 1, 1)),
    ("Qu'est-ce que j'ai le 24 décembre ?", datetime.date(2026, 12, 24)),
    ("¿Qué tengo el 24 de diciembre?", datetime.date(2026, 12, 24)),
    ("Was ist am 24.?", datetime.date(2026, 12, 24)),              # the day alone: this month
    ("Was ist am 5.?", datetime.date(2027, 1, 5)),                 # ... or the next
    ("Was ist am dritten?", datetime.date(2027, 1, 3)),
    ("on the 20th", datetime.date(2026, 12, 20)),
    ("¿Y el 20?", datetime.date(2026, 12, 20)),
    ("in drei Tagen", datetime.date(2026, 12, 14)),
    ("in einer Woche", datetime.date(2026, 12, 18)),
    ("in 2 weeks", datetime.date(2026, 12, 25)),
    ("dans 3 jours", datetime.date(2026, 12, 14)),
    ("dentro de dos semanas", datetime.date(2026, 12, 25)),
    ("in zwölf Tagen", datetime.date(2026, 12, 23)),
])
def test_dates_said_with_their_day(ai, text, day):
    assert ai.parse_day(text, DAY0) == (day, 1)


@pytest.mark.parametrize("text", ["um 10.30", "am 31.02.", "am 30. Februar", "Dezember", "am nächsten Tag",
                                  "in vielen Tagen", "am Termin", "el dentista"])
def test_no_date_in_it(ai, text):
    assert ai.explicit_date(text, DAY0) is None
    assert ai.parse_day(text, DAY0) is None


def test_the_day_alone_skips_a_month_without_it(ai):
    assert ai.parse_day("am 31.", datetime.date(2027, 2, 10)) == (datetime.date(2027, 3, 31), 1)
    assert ai.parse_day("am 31.", datetime.date(2027, 1, 31)) == (datetime.date(2027, 1, 31), 1)


@pytest.mark.parametrize("word, n", [("ersten", 1), ("erste", 1), ("dritten", 3), ("sechsten", 6), ("siebten", 7),
                                     ("achten", 8), ("elften", 11), ("zwanzigsten", 20), ("vierundzwanzigsten", 24),
                                     ("einunddreißigsten", 31), ("nächsten", None), ("letzten", None),
                                     ("kosten", None), ("te", None)])
def test_de_ordinal(ai, word, n):
    assert ai.de_ordinal(word) == n


@pytest.mark.parametrize("text, model, intent", [
    ("Lösch den Zahnarzt.", "contact", "calendar"),           # measured: stage 1 took it for a contact
    ("Verschieb das Training auf Freitag", "other", "calendar"),
    ("Sag den Friseur ab", "question", "calendar"),
    ("Cancel the dentist", "contact", "calendar"),
    ("Supprime le dentiste", "other", "calendar"),
    ("Borra la cita del dentista", "contact", "calendar"),
    ("Lösch die Nummer von Anna", "contact", "contact"),      # a contact named
    ("Lösch den Kontakt Tom", "contact", "contact"),
    ("Lösch den Wecker um sieben", "contact", "alarm"),       # alarms keep theirs
    ("Lösch das Lied aus der Playlist", "music", "music"),    # another category stays
    ("Report a problem", "other", "other"),
])
def test_changing_an_event_is_the_calendar(ai, text, model, intent):
    assert ai.rules(text, model) == intent


@pytest.mark.parametrize("title, none", [("Termin", True), ("einen Termin", True), ("einen neuen Termin", True), ("-", True),
                                         ("", True), (None, True), ("an appointment", True), ("un rendez-vous", True),
                                         ("una cita", True), ("Zahnarzttermin", False), ("Termin beim Arzt", False),
                                         ("Meeting mit Tom", False)])
def test_no_title(ai, title, none):
    assert ai.no_title(title) is none


def test_how_many_says_the_number(ai, cal):
    assert ai.calendar_list((TODAY, 1), False, "de", Rnd(), count=True) == \
        "Heute hast du 2 Termine: um 10 Uhr Zahnarzt und um 15 Uhr Elternabend."
    assert ai.calendar_list((TODAY + datetime.timedelta(1), 1), True, "de", Rnd(), count=True) == \
        "Morgen haben Sie 1 Termin: ganztägig Urlaub."
    assert ai.calendar_list((TODAY, 1), False, "en", Rnd(), count=True).startswith("2 events today: ")
    assert ai.calendar_list((TODAY + datetime.timedelta(1), 1), False, "en", Rnd(), count=True).startswith("1 event tomorrow: ")
    assert ai.calendar_list((TODAY, 1), False, "fr", Rnd(), count=True).startswith("2 rendez-vous aujourd'hui : ")
    assert ai.calendar_list((TODAY, 1), False, "es", Rnd(), count=True).startswith("Hoy tienes 2 citas: ")
    assert ai.calendar_list((TODAY + datetime.timedelta(1), 1), True, "es", Rnd(), count=True).startswith(
        "Mañana tiene 1 cita: ")
    assert ai.calendar_list((TODAY + datetime.timedelta(5), 1), False, "de", Rnd(), count=True).endswith("nichts vor.")


def test_how_many_from_the_request(ai, cal, monkeypatch):
    monkeypatch.setattr(ai, "llm", lambda *a, **k: "list | heute | -")
    assert ai.do_calendar("Wie viele Termine habe ich heute?", False, "de", Rnd()).startswith("Heute hast du 2 Termine")
    assert ai.do_calendar("Was habe ich heute?", False, "de", Rnd()).startswith("Heute: ")


def test_a_new_event_is_no_question_about_the_list(ai, cal):
    ai.calendar_list((TODAY, 1), False, "de", Rnd())
    assert ask(ai, "Trag um 15 Uhr Training ein")[0] is None  # not "Elternabend", which is at 15 Uhr
    assert ask(ai, "Add a meeting at 3 pm", lang="en")[0] is None


@pytest.mark.parametrize("text", ["Verschieb das Training auf morgen", "Verschieb den Zahnarzt vom Mittwoch auf den Tag",
                                  "Lösch die Probe", "Lösch den Termin übermorgen"])
def test_changing_an_event_not_in_the_list_is_a_new_request(ai, cal, text):
    ai.calendar_list((TODAY, 1), False, "de", Rnd())
    assert ask(ai, text)[0] is None


def test_changing_with_only_fillers_still_asks_which(ai, cal):
    ai.calendar_list((TODAY, 1), False, "de", Rnd())
    reply, rnd = ask(ai, "Lösch bitte das")
    assert reply == "Welchen: Zahnarzt oder Elternabend?" and rnd.listen == ai.FOLLOW_ASK


def test_moving_to_the_day_asked_about(ai, cal, monkeypatch):
    ai.calendar_list((TODAY + datetime.timedelta(5), 1), False, "de", Rnd())  # nothing that day
    day5 = ai.say_day(TODAY + datetime.timedelta(5), "de", TODAY).removeprefix("am ")
    q = change(ai, monkeypatch, "Verschieb den Zahnarzt auf den Tag", "move | den Tag | Zahnarzt")
    assert q.question == f"Zahnarzt von heute um 10 Uhr auf {day5} um 10 Uhr verschieben?"
    q = change(ai, monkeypatch, "Verschieb den Zahnarzt dahin", "move | - | Zahnarzt")
    assert q.question == f"Zahnarzt von heute um 10 Uhr auf {day5} um 10 Uhr verschieben?"
    q = change(ai, monkeypatch, "Verschieb den Zahnarzt auf da um 12", "move | da um 12 | Zahnarzt")
    assert q.question == f"Zahnarzt von heute um 10 Uhr auf {day5} um 12 Uhr verschieben?"
    ai.forget()  # without a day asked about, "auf den Tag" says nothing
    assert change(ai, monkeypatch, "Verschieb den Zahnarzt auf den Tag", "move | den Tag | Zahnarzt").startswith(
        "Auf wann soll Zahnarzt?")


def test_a_change_looks_at_the_day_asked_about_first(ai, cal, monkeypatch):
    days, asked = cal
    days[3] = [ai.Event(at(10, day=3), False, "Zahnarzt Kontrolle", at(11, day=3))]
    days[4] = []
    ai.calendar_list((TODAY + datetime.timedelta(3), 1), False, "de", Rnd())
    assert change(ai, monkeypatch, "Lösch den Zahnarzt", "delete | - | Zahnarzt").question.startswith("Zahnarzt Kontrolle")
    ai.calendar_list((TODAY + datetime.timedelta(4), 1), False, "de", Rnd())  # not there: the next 60 days
    assert change(ai, monkeypatch, "Lösch den Zahnarzt", "delete | - | Zahnarzt").question.startswith("Zahnarzt heute")
    assert asked[-2:] == [(TODAY + datetime.timedelta(4), 1), (TODAY, 60)]


def test_changing_the_event_in_focus(ai, cal):
    ai.calendar_list((TODAY, 1), False, "de", Rnd())
    ask(ai, "Wo ist der Zahnarzt?")
    q, _ = ask(ai, "Verschieb ihn auf morgen")
    assert q.question == "Zahnarzt von heute um 10 Uhr auf morgen um 10 Uhr verschieben?"


class Comp:
    def __init__(self, rid=None, dtend=True):
        self.rid, self.dtend, self.set = rid, dtend, {}

    def clone(self):
        return self

    def get_recurrenceid(self):
        return self.rid

    def get_uid(self):
        return "uid-1"

    def get_first_property(self, kind):
        return object() if self.dtend else None

    def set_dtstart(self, t):
        self.set["start"] = t

    def set_dtend(self, t):
        self.set["end"] = t


class Rid:
    def __init__(self, null=False):
        self.null = null

    def is_null_time(self):
        return self.null

    def as_ical_string(self):
        return "20261207T090000Z"


class CalClient:
    def __init__(self, error=None):
        self.done, self.error = [], error

    def remove_object_sync(self, uid, rid, mod, flags, cancel):
        if self.error:
            raise self.error
        self.done.append(("remove", uid, rid, mod))

    def modify_object_sync(self, comp, mod, flags, cancel):
        self.done.append(("modify", comp.set, mod))


@pytest.fixture
def ical(ai, monkeypatch):
    monkeypatch.setattr(ai, "ICalGLib", Proxy(Stub(), Time=types.SimpleNamespace(new_from_string=lambda s: s),
                                              PropertyKind=Stub()))


@pytest.mark.parametrize("rid, kept", [(None, None), (Rid(null=True), None), (Rid(), "20261207T090000Z")])
def test_deleting_takes_only_the_one_of_a_series(ai, ical, rid, kept):
    client = CalClient()
    e = ai.Event(at(10), False, "Training", at(11), comp=Comp(rid), client=client)
    ai.event_apply(e, None)
    assert client.done == [("remove", "uid-1", kept, ai.ECal.ObjModType.THIS if kept else ai.ECal.ObjModType.ALL)]


def test_moving_keeps_the_length(ai, ical):
    client = CalClient()
    e = ai.Event(at(10), False, "Zahnarzt", at(11, 30), comp=Comp(), client=client)
    new = at(16, day=1)
    ai.event_apply(e, new)
    z = lambda d: d.astimezone(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    assert client.done == [("modify", {"start": z(new), "end": z(at(17, 30, day=1))}, ai.ECal.ObjModType.ALL)]


def test_moving_an_all_day_event_and_one_without_an_end(ai, ical):
    client = CalClient()
    e = ai.Event(at(0, day=1), True, "Urlaub", at(0, day=2), comp=Comp(), client=client)
    ai.event_apply(e, at(0, day=3))
    d = lambda n: (TODAY + datetime.timedelta(n)).strftime("%Y%m%d")
    assert client.done[-1][1] == {"start": d(3), "end": d(4)}
    e = ai.Event(at(9), False, "Anruf", at(10), comp=Comp(dtend=False), client=client)
    ai.event_apply(e, at(12))
    assert set(client.done[-1][1]) == {"start"}


def test_yes_changes_the_calendar_or_says_why_not(ai, ical, monkeypatch):
    client = CalClient()
    e = ai.Event(at(10), False, "Zahnarzt", at(11), comp=Comp(), client=client)
    assert ai.change_event(e, "delete", "", False, "de").action() is None and client.done[0][0] == "remove"
    client.error = GLib.Error("read-only")
    assert ai.change_event(e, "delete", "", True, "en").action() == "The calendar didn't allow that."
    assert ai.change_event(e._replace(comp=None), "delete", "", False, "fr").action() == "Le calendrier ne l'a pas permis."
    monkeypatch.setattr(ai, "DRY", True)
    client.error = None
    assert ai.change_event(e, "move", "morgen", False, "de").action() is None and len(client.done) == 1


# --- emergency calls --------------------------------------------------------------------------------------------
class Calls:
    """Calls' org.gnome.Calls.EmergencyCalls on the bus."""

    def __init__(self, contacts=(("112", "Polizei, Rettungsdienst, Feuerwehr"),), fail=()):
        self.contacts, self.fail, self.dialled, self.asked, self.dial_calls = list(contacts), fail, [], 0, 0

    def __call__(self, bus, name, path, iface, method, args=None, rtype=None, timeout=5000):
        assert (name, path) == ("org.gnome.Calls", "/org/gnome/Calls")
        assert (iface, method) in {("org.gnome.Calls.EmergencyCalls", "GetEmergencyContacts"),
                                   ("org.gnome.Calls.EmergencyCalls", "CallEmergencyContact"), ("org.plinius.Calls1", "Dial")}
        if method in self.fail:
            raise GLib.Error(method)
        if method == "GetEmergencyContacts":
            self.asked += 1
            return ([(n, name_, 1, {}) for n, name_ in self.contacts],)
        self.dial_calls += method == "Dial"
        self.dialled.append(args.unpack()[0])
        return ()


@pytest.fixture
def calls(ai, monkeypatch):
    c = Calls()
    monkeypatch.setattr(ai, "call", c)
    monkeypatch.setattr(ai, "SYSLANG", "de")
    return c


@pytest.mark.parametrize("text, number, lang", [
    ("Notruf", "112", "de"),
    ("Ruf den Notruf!", "112", "de"),
    ("Hab einen Unfall, ruf den Notruf", "112", "de"),
    ("Ruf die Polizei", "112", "de"),
    ("Hol einen Krankenwagen", "112", "de"),
    ("Wähl eins eins zwei", "112", "de"),
    ("Wähl 1 1 2", "112", "de"),
    ("Call an ambulance", "112", "en"),
    ("Call 911", "911", "en"),
    ("Appelle les pompiers", "112", "fr"),
    ("Kannst du den Notruf rufen?", "112", "de"),
])
def test_emergency_requests(ai, calls, text, number, lang):
    got = ai.emergency_request(text)
    if text == "Wähl eins eins zwei":  # the recogniser writes numbers as digits; words stay a normal call
        assert got is None
        return
    assert got == (number, lang)


@pytest.mark.parametrize("text", ["Wie ist die Notrufnummer?", "Was ist die Nummer der Polizei?", "Ruf Anna an",
                                  "Ruf das Polizeirevier Mitte an", "Spiel was von The Police", "Wähl 0170 1122 33",
                                  "Wähl 110"])
def test_no_emergency_requests(ai, calls, text):
    assert ai.emergency_request(text) is None


def test_calls_is_asked_only_when_it_may_be_one(ai, calls):
    ai.emergency_request("Ruf Anna an")
    assert calls.asked == 0
    ai.emergency_request("Ruf die Feuerwehr")
    assert calls.asked == 1


def test_the_service_said_picks_its_number(ai, calls):
    calls.contacts = [("117", "Police"), ("144", "Ambulance"), ("118", "Fire Brigade")]
    assert ai.emergency_request("Ruf die Feuerwehr")[0] == "118"
    assert ai.emergency_request("Call the police")[0] == "117"
    assert ai.emergency_request("Hol den Notarzt")[0] == "144"
    assert ai.emergency_request("Notruf")[0] == "117"  # no 112 there: the first
    assert ai.emergency_request("Wähl 144")[0] == "144"


def test_without_calls_the_emergency_number_is_still_112(ai, calls):
    calls.fail = ("GetEmergencyContacts",)
    assert ai.emergency_request("Ruf die Polizei") == ("112", "de")


def test_the_emergency_call_is_dialled_after_yes(ai, calls, monkeypatch):
    q = ai.emergency_confirm("112", True, "de")
    assert q.question == "Soll ich den Notruf 1 1 2 wählen?"
    assert ai.emergency_confirm("112", False, "en").question == "Call the emergency number 1 1 2?"
    assert q.action() is None and calls.dialled == ["112"]


def test_an_emergency_call_calls_refuses_goes_out_as_a_call(ai, calls, monkeypatch):
    monkeypatch.setattr(ai, "log", lambda entry: None)
    calls.fail = ("CallEmergencyContact",)
    # Dialled at once through org.plinius.Calls1, not left in the dial pad as a tel: URI would be
    assert ai.emergency_confirm("110", False, "de").action() is None and calls.dialled == ["110"]
    assert calls.dial_calls == 1
    calls.fail = ("CallEmergencyContact", "Dial")
    assert ai.emergency_confirm("110", False, "de").action() == \
        "Der Notruf ging nicht raus. Wähl bitte selbst die 1 1 0."


def test_dry_runs_dial_no_emergency_call(ai, calls, monkeypatch):
    monkeypatch.setattr(ai, "DRY", True)
    assert ai.emergency_confirm("112", False, "fr").action() is None and calls.dialled == []


def test_an_emergency_call_on_the_locked_phone_with_the_assistant_kept_off_it(ai, dialog, calls, monkeypatch):
    said, rounds, logged = dialog
    monkeypatch.setattr(ai, "locked", lambda: True)
    monkeypatch.setattr(ai, "prefs", lambda: dict(ai.PREFS, **{"lock-screen": False, "data-access": []}))
    r = ai.Round()
    ai.CURRENT = r
    r.handle("Notruf")
    assert said[-1][0] == "Notruf 1 1 2 wählen?" and logged[-1]["intent"] == "emergency" and logged[-1]["asks"]


# --- reading the inbox ------------------------------------------------------------------------------------------
def raw_mail(sender, subject, body, html_=False):
    msg = __import__("email.message", fromlist=["EmailMessage"]).EmailMessage()
    msg["From"], msg["Subject"] = sender, subject
    if html_:
        msg.set_content("x")
        msg.make_alternative()
        msg.get_payload()[0].set_content(body)  # placeholder replaced below
        msg.set_payload([])
        msg.add_alternative(body, subtype="html")
    else:
        msg.set_content(body)
    return msg.as_bytes().replace(b"\n", b"\r\n")


@pytest.fixture
def inbox(ai, mail, monkeypatch):
    FakeIMAP.inbox = {b"4": raw_mail("Anna Weber <anna@example.org>", "Treffen", "Hallo, wir treffen uns um acht.\n> alt\n-- \nAnna"),
                      b"7": raw_mail("shop@example.com", "Ihre Bestellung", "<p>Ist <b>versandt</b>&nbsp;heute</p><style>p{}</style>", True),
                      b"9": raw_mail("Tom <tom@example.org>", "", "Kurz: ja.")}
    monkeypatch.setattr(FakeIMAP, "no_inbox", False)
    monkeypatch.setattr(ai, "ACCESS", set(ai.AREAS))
    ai.forget()
    return FakeIMAP.inbox


@pytest.mark.parametrize("text", ["Hab ich neue Mails?", "Gibt es ungelesene E-Mails?", "Any new emails?",
                                  "Lies meine Mails vor", "Ai-je des nouveaux mails ?"])
def test_mail_questions_go_to_the_inbox(ai, text):
    assert ai.rules(text, "email") == "news"


@pytest.mark.parametrize("text", ["Schreib Anna eine Mail", "Schick Tom eine neue Mail"])
def test_writing_a_mail_stays_writing(ai, text):
    assert ai.rules(text, "email") == "email"


def test_unread_mails_are_counted_and_named_newest_first(ai, inbox):
    rnd = Rnd()
    assert ai.do_news("Hab ich neue Mails?", False, "de", rnd) == \
        "3 ungelesene Mails, von Tom, shop@example.com und Anna Weber."
    log = FakeIMAP.last.log
    assert ("select", "INBOX", "readonly") in log and not [e for e in log if "BODY[]" in " ".join(map(str, e))]
    assert all("PEEK" in e[3] for e in log if e[:2] == ("uid", "FETCH"))
    q, _ = ask(ai, "Lies sie vor")
    assert q == ("Tom: ohne Betreff. Kurz: ja. shop@example.com: Ihre Bestellung. Ist versandt heute. "
                 "Anna Weber: Treffen. Hallo, wir treffen uns um acht.")


def test_one_unread_mail_and_more_than_named(ai, inbox, monkeypatch):
    del inbox[b"4"], inbox[b"7"]
    assert ai.do_news("Any new emails?", True, "en", Rnd()) == "One unread email from Tom."
    inbox.update({str(n).encode(): raw_mail(f"P{n} <p{n}@example.org>", "s", "b") for n in range(10, 16)})
    assert ai.do_news("Hab ich neue Mails?", True, "de", Rnd()) == \
        "7 ungelesene Mails, von P15, P14 und P13 und weiteren."


def test_read_at_once_and_big_mails_only_named(ai, inbox, monkeypatch):
    monkeypatch.setattr(ai, "MAIL_READ_MAX", 10)
    assert ai.do_news("Lies meine Mails vor", False, "fr", Rnd()) == \
        "Tom: sans objet. shop@example.com: Ihre Bestellung. Anna Weber: Treffen."


def test_no_unread_mail(ai, inbox):
    inbox.clear()
    assert ai.do_news("Hab ich neue Mails?", True, "de", Rnd()) == "Sie haben keine ungelesenen Mails."


def test_inbox_that_cannot_be_reached(ai, inbox, mail, monkeypatch):
    bus, _ = mail
    FakeIMAP.no_inbox = True
    assert ai.do_news("Hab ich neue Mails?", False, "de", Rnd()) == "Komm grad nicht an deinen Posteingang."
    FakeIMAP.no_inbox = False
    monkeypatch.setattr(FakeIMAP, "login", lambda *a: (_ for _ in ()).throw(ai.IMAP_ERROR("no")))
    assert ai.do_news("Any new emails?", False, "en", Rnd()) == "I can't reach your inbox right now."
    monkeypatch.setattr(FakeIMAP, "login", lambda *a: (_ for _ in ()).throw(OSError("down")))
    assert ai.do_news("Any new emails?", False, "en", Rnd()) == "I can't reach your inbox right now."
    bus.accounts = {"/a": account(ImapSupported=False)}
    assert ai.do_news("Hab ich neue Mails?", False, "de", Rnd()) == "Es ist kein Mail-Konto zum Empfangen eingerichtet."
    bus.fail = ("GetManagedObjects",)
    assert ai.do_news("Hab ich neue Mails?", False, "de", Rnd()) == "Es ist kein Mail-Konto zum Empfangen eingerichtet."


def test_reading_when_the_inbox_went_away(ai, inbox, mail, monkeypatch):
    ai.do_news("Hab ich neue Mails?", False, "de", Rnd())
    FakeIMAP.no_inbox = True
    assert ask(ai, "Lies sie vor")[0] == "Komm grad nicht an deinen Posteingang."


def test_mail_switched_off_in_the_settings(ai, inbox, monkeypatch):
    ai.do_news("Hab ich neue Mails?", False, "de", Rnd())
    monkeypatch.setattr(ai, "ACCESS", set(ai.AREAS) - {"email"})
    assert ask(ai, "Lies sie vor")[0] == ai.no_access("email", False, "de")
    assert ai.do_news("Hab ich neue Mails?", False, "de", Rnd()) == ai.no_access("email", False, "de")


@pytest.mark.parametrize("parts, said", [
    ([], ""),
    ([("plain", "a\n\n  b")], "a b"),
])
def test_plain_text_of_odd_mails(ai, parts, said):
    import email.message as em
    msg = em.EmailMessage()
    if parts:
        msg.set_content(parts[0][1])
    else:
        msg["Content-Type"] = "image/png"
    assert ai.plain_text(msg) == said


def test_plain_text_with_a_broken_charset(ai):
    import email
    msg = email.message_from_bytes(b"Content-Type: text/plain; charset=nonsense-9\r\n\r\nhallo",
                                   policy=email.policy.default)
    assert ai.plain_text(msg) == ""


def test_long_mails_are_cut_at_a_word(ai, inbox):
    inbox[b"9"] = raw_mail("Tom <t@example.org>", "Lang", "wort " * 100)
    text = ai.mail_texts([b"9"], chars=20)[b"9"]
    assert text == "wort wort wort wort …"


def test_a_server_without_sign_in_and_a_sent_folder_that_cannot_be_opened(ai, mail, monkeypatch):
    bus, _ = mail
    bus.accounts = {"/a": account(SmtpUseAuth=False)}
    monkeypatch.setattr(FakeIMAP, "select", lambda self, box, readonly=False: ("NO", [b""]))
    appended = []
    monkeypatch.setattr(FakeIMAP, "append", lambda self, *a: appended.append(a[0]))
    ai.send_mail("Anna", "anna@example.org", "Hallo", "Hallo Anna")
    assert FakeSMTP.last.log == [("open", "smtp.example.net", 587, "FakeSMTP"), ("starttls",), ("quit",)]
    assert appended == ['"Gesendete Objekte"']  # not checked for a copy: added


# --- opening apps -----------------------------------------------------------------------------------------------
class App:
    def __init__(self, id_, name, generic="", keywords=(), show=True):
        self.id, self.name, self.generic, self.keywords, self.show = id_, name, generic, list(keywords), show

    def should_show(self):
        return self.show

    def get_id(self):
        return self.id

    def get_display_name(self):
        return self.name

    def get_name(self):
        return self.name

    def get_generic_name(self):
        return self.generic

    def get_keywords(self):
        return self.keywords


APPS = [App("org.gnome.Snapshot.desktop", "Kamera", "Camera", ["Foto", "Video"]),
        App("firefox.desktop", "Firefox Web Browser", "Webbrowser"),
        App("org.gnome.clocks.desktop", "Uhr", "", ["Wecker", "Timer", "Stoppuhr"]),
        App("org.gnome.Settings.desktop", "Einstellungen"),
        App("waydroid.com.android.settings.desktop", "Einstellungen"),
        App("waydroid.org.example.bank.desktop", "Meine Bank"),
        App("hidden.desktop", "Kamera Geheim", show=False)]


@pytest.fixture
def apps(ai, monkeypatch):
    monkeypatch.setattr(ai.Gio, "AppInfo", types.SimpleNamespace(get_all=lambda: list(APPS)))
    launched = []
    monkeypatch.setattr(ai, "launch_app", launched.append)
    return launched


@pytest.mark.parametrize("text, app", [
    ("Öffne die Kamera", "org.gnome.Snapshot.desktop"),
    ("Öffne bitte die Kamera-App", "org.gnome.Snapshot.desktop"),
    ("Starte Firefox", "firefox.desktop"),
    ("Mach die Uhr auf", "org.gnome.clocks.desktop"),
    ("Open the camera", "org.gnome.Snapshot.desktop"),
    ("Öffne die Einstellungen", "org.gnome.Settings.desktop"),  # the phone's own before Android's
    ("Starte meine Bank", "waydroid.org.example.bank.desktop"),
    ("Lance le Webbrowser", "firefox.desktop"),
    ("Öffne die Stoppuhr", "org.gnome.clocks.desktop"),
])
def test_apps_are_opened_by_name(ai, apps, text, app):
    assert ai.rules(text, "other") == "app"
    rnd = Rnd()
    ai.do_app(text, False, "de", rnd)
    assert apps == [app] and rnd.silent and rnd.raw2 == app


@pytest.mark.parametrize("text, model", [
    ("Starte einen Timer über 5 Minuten", "timer"), ("Starte das Radio", "music"), ("Öffne die Tür", "other"),
    ("Mach das Licht an", "setting"), ("Starte den Hotspot", "setting"), ("Ruf Anna an", "call"),
    ("Starte Kamera Geheim", "other"), ("Wie spät ist es?", "time"), ("Starte die Uhr", "timer"),
])
def test_other_requests_open_no_app(ai, apps, text, model):
    assert ai.rules(text, model) != "app"


def test_an_app_that_is_not_there(ai, apps):
    assert ai.do_app("Öffne Photoshop", True, "en", Rnd()) == "I can't find an app called Photoshop."
    assert ai.do_app("Kamera", False, "de", Rnd()) == "Ich finde keine App „“."


@pytest.mark.parametrize("text, target", [("Öffne die Kamera-App", "Kamera"), ("Starte mir mal Firefox", "Firefox"),
                                          ("Mach bitte die Uhr auf", "Uhr"), ("Öffne", None), ("Öffne 7 Zwerge", None),
                                          ("Open my banking app please", "banking"), ("Kamera", None)])
def test_app_target(ai, text, target):
    assert ai.app_target(text) == target


def test_app_score_of_an_empty_name(ai):
    assert ai.app_score("x", "") == 0


# --- the phone ringing ----------------------------------------------------------------------------------------
class Ringing:
    """The bus with Calls running: one call per path, as its object manager lists them."""

    def __init__(self, calls=None, running=True):
        self.calls = calls if calls is not None else {"/org/gnome/Calls/Call/1": {
            "Inbound": True, "State": 5, "DisplayName": "Anna Weber", "Id": "+49 170 222"}}
        self.running, self.done = running, []

    def __call__(self, bus, name, path, iface, method, args=None, rtype=None, timeout=5000):
        if method == "NameHasOwner":
            return (self.running,)
        if method == "GetManagedObjects":
            return ({p: {"org.gnome.Calls.Call": c} for p, c in self.calls.items()},)
        self.done.append((path, method))
        return ()


@pytest.fixture
def ringing(ai, monkeypatch):
    r = Ringing()
    monkeypatch.setattr(ai, "call", r)
    monkeypatch.setattr(ai, "ACCESS", set(ai.AREAS))
    return r


@pytest.mark.parametrize("text, method, said", [
    ("Annehmen", "Accept", "Angenommen."), ("Geh ran", "Accept", "Angenommen."), ("Nimm den Anruf an", "Accept", "Angenommen."),
    ("Nicht rangehen", "Hangup", "Abgelehnt."), ("Ablehnen", "Hangup", "Abgelehnt."), ("Drück ihn weg", "Hangup", "Abgelehnt."),
    ("Leise", "Silence", "Leise."), ("Answer it", "Accept", "Angenommen."),
])
def test_the_ringing_phone_is_answered_without_a_word(ai, ringing, text, method, said):
    ring = ai.ringing_request(text)
    rnd = Rnd()
    assert ai.answer_ringing(ring, False, "de", rnd) == said and rnd.silent
    assert ringing.done == [("/org/gnome/Calls/Call/1", method)]


def test_who_is_calling(ai, ringing, monkeypatch):
    assert ai.answer_ringing(ai.ringing_request("Wer ruft an?"), False, "de", Rnd()) == "Anna Weber ruft an."
    ringing.calls["/org/gnome/Calls/Call/1"]["DisplayName"] = ""
    assert ai.answer_ringing(ai.ringing_request("Who's calling?"), False, "en", Rnd()) == \
        "plus 4 9 1 7 0 2 2 2 is calling."
    ringing.calls["/org/gnome/Calls/Call/1"]["Id"] = ""
    assert ai.answer_ringing(ai.ringing_request("Qui appelle ?"), False, "fr", Rnd()) == "Un numéro masqué."
    monkeypatch.setattr(ai, "ACCESS", set())
    assert ai.answer_ringing(ai.ringing_request("Wer ruft an?"), False, "de", Rnd()) == ai.no_access("calls", False, "de")


@pytest.mark.parametrize("calls, running", [({}, True), ({"/c": {"Inbound": False, "State": 5}}, True),
                                            ({"/c": {"Inbound": True, "State": 1}}, True), (None, False)])
def test_no_ringing_no_answer(ai, monkeypatch, calls, running):
    r = Ringing(calls, running)
    monkeypatch.setattr(ai, "call", r)
    assert ai.ringing_request("Annehmen") is None and ai.ringing_request("Wie spät ist es?") is None
    ai.hush_ringing()
    assert r.done == []


def test_without_calls_on_the_bus(ai, monkeypatch):
    def gone(*a, **k):
        raise GLib.Error("no bus")
    monkeypatch.setattr(ai, "call", gone)
    assert ai.incoming_call() is None


def test_the_button_hushes_the_ringtone(ai, ringing, monkeypatch):
    ai.hush_ringing()
    assert ringing.done == [("/org/gnome/Calls/Call/1", "Silence")]
    monkeypatch.setattr(ai, "DRY", True)
    ai.hush_ringing()
    assert len(ringing.done) == 1
    assert ai.answer_ringing(ai.ringing_request("Annehmen"), False, "de", Rnd()) == "Angenommen." and len(ringing.done) == 1


def test_answering_on_the_locked_phone(ai, dialog, ringing, monkeypatch):
    said, rounds, logged = dialog
    monkeypatch.setattr(ai, "locked", lambda: True)
    monkeypatch.setattr(ai, "prefs", lambda: dict(ai.PREFS, **{"lock-screen": False}))
    r = ai.Round()
    ai.CURRENT = r
    r.handle("Geh ran")
    assert ringing.done == [("/org/gnome/Calls/Call/1", "Accept")] and logged[-1]["intent"] == "call"
    assert logged[-1]["silent"] and "text" not in logged[-1]


# --- new SMS read aloud -----------------------------------------------------------------------------------------
def chatty_db(path, rows=()):
    db = sqlite3.connect(path)
    db.executescript("CREATE TABLE threads (id INTEGER PRIMARY KEY, name TEXT, alias TEXT, visibility INT, last_read_id INT);"
                     "CREATE TABLE messages (id INTEGER PRIMARY KEY, thread_id INT, body TEXT, body_type INT, direction INT, time INT);"
                     "INSERT INTO threads VALUES (1, '+49 170 222', 'Anna', 0, 0), (2, '+49 30 999', '+49 30 999', 0, 0),"
                     " (3, '+49 30 555', 'Archiv', 1, 0);")
    for r in rows:
        db.execute("INSERT INTO messages (thread_id, body, body_type, direction, time) VALUES (?, ?, ?, ?, ?)", r)
    db.commit()
    return db


@pytest.fixture
def aloud(ai, tmp_path, monkeypatch):
    path = tmp_path / "chatty.db"
    db = chatty_db(path, [(1, "alt", 0, 1, int(datetime.datetime.now().timestamp()))])
    monkeypatch.setattr(ai, "CHATTY_DB", str(path))
    monkeypatch.setattr(ai, "READ_ALOUD", {"last": None})
    said = []
    monkeypatch.setattr(ai, "speak", lambda text, lang, then=None: said.append((text, lang)))
    monkeypatch.setattr(ai, "record", lambda kind, text="": None)
    monkeypatch.setattr(ai, "SYSLANG", "de")
    monkeypatch.setattr(ai, "CURRENT", None)
    monkeypatch.setattr(ai, "SPEAKING", None)
    monkeypatch.setattr(ai, "calls_busy", lambda: False)
    monkeypatch.setattr(ai, "locked", lambda: False)
    monkeypatch.setattr(ai, "prefs", lambda: dict(ai.PREFS))
    monkeypatch.setattr(ai, "read_messages_mode", lambda: "headset")
    monkeypatch.setattr(ai, "default_sink", lambda: "bluez_output.00_11.1")
    monkeypatch.setattr(ai, "contacts_by_number", lambda: {ai.tail("+49 170 222"): ("Anna Weber", [])})
    ai.watch_messages()  # the first look: what is there is old

    def new(*rows):
        now = int(datetime.datetime.now().timestamp())
        for thread, body, kind in rows:
            db.execute("INSERT INTO messages (thread_id, body, body_type, direction, time) VALUES (?, ?, ?, 1, ?)",
                       (thread, body, kind, now))
        db.commit()
    return said, new, db


def test_a_new_sms_is_read_aloud_with_the_headset(ai, aloud):
    said, new, _ = aloud
    assert said == []
    new((1, "Bin gleich da", 0))
    assert ai.watch_messages() is True
    assert said == [("Neue Nachricht von Anna Weber: Bin gleich da.", "de")]
    ai.watch_messages()
    assert len(said) == 1  # once


def test_several_new_ones_and_who_they_are_from(ai, aloud, monkeypatch):
    said, new, _ = aloud
    monkeypatch.setattr(ai, "contacts_by_number", lambda: {})
    new((1, "Eins!", 0), (2, "<b>Zwei</b>", 3), (1, "x", 7), (1, "Vier", 0), (3, "archiviert", 0))
    ai.watch_messages()
    assert said[-1][0] == ("4 neue Nachrichten. Anna: Eins! einer unbekannten Nummer: Zwei. Anna: ein Anhang. "
                           "Und 1 weitere.")


def test_without_the_contacts_area_the_chats_own_name(ai, aloud, monkeypatch):
    said, new, _ = aloud
    monkeypatch.setattr(ai, "prefs", lambda: dict(ai.PREFS, **{"data-access": ["messages"]}))
    monkeypatch.setattr(ai, "contacts_by_number", lambda: pytest.fail("contacts are not read"))
    new((1, "Hallo &amp; tschüss", 2))
    ai.watch_messages()
    assert said[-1][0] == "Neue Nachricht von Anna: Hallo & tschüss."


@pytest.mark.parametrize("change", ["off", "no headset", "no messages", "locked"])
def test_not_read_aloud_and_not_later_either(ai, aloud, monkeypatch, change):
    said, new, _ = aloud
    if change == "off":
        monkeypatch.setattr(ai, "read_messages_mode", lambda: "off")
    elif change == "no headset":
        monkeypatch.setattr(ai, "default_sink", lambda: "hal_output")
    elif change == "no messages":
        monkeypatch.setattr(ai, "prefs", lambda: dict(ai.PREFS, **{"data-access": ["contacts"]}))
    else:
        monkeypatch.setattr(ai, "locked", lambda: True)
        monkeypatch.setattr(ai, "prefs", lambda: dict(ai.PREFS, **{"lock-screen": False}))
    new((1, "geheim", 0))
    ai.watch_messages()
    monkeypatch.setattr(ai, "read_messages_mode", lambda: "always")
    monkeypatch.setattr(ai, "default_sink", lambda: "hal_output")
    monkeypatch.setattr(ai, "prefs", lambda: dict(ai.PREFS))
    monkeypatch.setattr(ai, "locked", lambda: False)
    ai.watch_messages()
    assert said == []


def test_always_reads_through_the_speaker(ai, aloud, monkeypatch):
    said, new, _ = aloud
    monkeypatch.setattr(ai, "read_messages_mode", lambda: "always")
    monkeypatch.setattr(ai, "default_sink", lambda: "hal_output")
    new((1, "Hallo", 0))
    ai.watch_messages()
    assert said == [("Neue Nachricht von Anna Weber: Hallo.", "de")]


@pytest.mark.parametrize("sink, rows, spoken", [
    # The loudspeaker of the locked phone: who wrote, never what (a one-time code)
    ("hal_output", [(1, "Code 123456", 0)], "Neue Nachricht von Anna Weber."),
    ("hal_output", [(1, "Eins", 0), (2, "Zwei", 0), (1, "Drei", 0)],
     "3 neue Nachrichten, von Anna Weber und einer unbekannten Nummer."),
    ("hal_output", [(1, "a", 0), (1, "b", 0), (1, "c", 0), (2, "d", 0)], "4 neue Nachrichten."),
    # Into a headset the text as unlocked
    ("bluez_output.00_11.1", [(1, "Code 123456", 0)], "Neue Nachricht von Anna Weber: Code 123456."),
])
def test_the_locked_phone_says_aloud_only_who_wrote(ai, aloud, monkeypatch, sink, rows, spoken):
    said, new, _ = aloud
    monkeypatch.setattr(ai, "read_messages_mode", lambda: "always")
    monkeypatch.setattr(ai, "locked", lambda: True)
    monkeypatch.setattr(ai, "default_sink", lambda: sink)
    new(*rows)
    ai.watch_messages()
    assert said == [(spoken, "de")]


@pytest.mark.parametrize("busy", ["call", "conversation", "speaking"])
def test_messages_wait_for_the_call_or_the_conversation(ai, aloud, monkeypatch, busy):
    said, new, _ = aloud
    target = {"call": ("calls_busy", lambda: True), "conversation": ("CURRENT", object()),
              "speaking": ("SPEAKING", object())}[busy]
    monkeypatch.setattr(ai, *target)
    new((1, "Später", 0))
    ai.watch_messages()
    assert said == []
    monkeypatch.setattr(ai, *{"call": ("calls_busy", lambda: False), "conversation": ("CURRENT", None),
                              "speaking": ("SPEAKING", None)}[busy])
    ai.watch_messages()
    assert said == [("Neue Nachricht von Anna Weber: Später.", "de")]


def test_old_ones_and_a_new_database_are_not_read(ai, aloud, monkeypatch):
    said, new, db = aloud
    db.execute("INSERT INTO messages (thread_id, body, body_type, direction, time) VALUES (1, 'uralt', 0, 1, 1)")
    db.commit()
    ai.watch_messages()
    assert said == []
    db.execute("DELETE FROM messages")
    db.commit()
    ai.watch_messages()  # fewer than before: a new database, taken as it is
    assert ai.READ_ALOUD["last"] == 0
    new((1, "Neu", 0))
    ai.watch_messages()
    assert said == [("Neue Nachricht von Anna Weber: Neu.", "de")]


def test_without_chattys_history_nothing_happens(ai, aloud, monkeypatch, tmp_path):
    monkeypatch.setattr(ai, "CHATTY_DB", str(tmp_path / "missing.db"))
    assert ai.watch_messages() is True and aloud[0] == []


def test_a_failure_costs_a_log_line(ai, aloud, monkeypatch):
    said, new, _ = aloud
    logged = []
    monkeypatch.setattr(ai, "log", logged.append)
    monkeypatch.setattr(ai, "speak", lambda *a, **k: (_ for _ in ()).throw(GLib.Error("no voice")))
    new((1, "x", 0))
    assert ai.watch_messages() is True and logged == [{"error": "read aloud: Error"}]


def test_long_messages_are_cut(ai):
    assert ai.message_body("wort " * 100, 0, "de").endswith("wort …")
    assert ai.message_body(None, 1, "en") == ""


def test_dry_runs_read_nothing_aloud(ai, aloud, monkeypatch):
    said, new, _ = aloud
    monkeypatch.setattr(ai, "DRY", True)
    new((1, "x", 0))
    ai.watch_messages()
    assert said == []


@pytest.mark.parametrize("has, value, mode", [(False, None, "headset"), (True, "off", "off"), (True, "always", "always")])
def test_read_messages_mode_from_the_settings(ai, monkeypatch, has, value, mode):
    schema = types.SimpleNamespace(has_key=lambda k: has)
    monkeypatch.setattr(ai.Gio, "SettingsSchemaSource", types.SimpleNamespace(
        get_default=lambda: types.SimpleNamespace(lookup=lambda s, r: schema)))
    monkeypatch.setattr(ai.Gio, "Settings", types.SimpleNamespace(new=lambda s: types.SimpleNamespace(get_string=lambda k: value)))
    assert ai.read_messages_mode() == mode
    monkeypatch.setattr(ai.Gio, "SettingsSchemaSource", types.SimpleNamespace(get_default=lambda: None))
    assert ai.read_messages_mode() == "headset"


@pytest.mark.parametrize("running, calls, busy", [
    (False, {}, False), (True, {}, False), (True, {"/c": {"org.gnome.Calls.Call": {"State": 1}}}, True),
    (True, {"/c": {"org.gnome.Calls.Call": {"State": 6}}}, False), (True, {"/c": {}}, False)])
def test_calls_busy(ai, monkeypatch, running, calls, busy):
    def bus(b, name, path, iface, method, args=None, *rest, **kw):
        return (running,) if method == "NameHasOwner" else (calls,)
    monkeypatch.setattr(ai, "call", bus)
    assert ai.calls_busy() is busy
    monkeypatch.setattr(ai, "call", lambda *a, **k: (_ for _ in ()).throw(GLib.Error("x")))
    assert ai.calls_busy() is False


# --- the phone's own figures ------------------------------------------------------------------------------------
@pytest.mark.parametrize("text, kind", [
    ("Wie viel Daten habe ich verbraucht?", "data"), ("Wie ist mein Datenverbrauch?", "data"),
    ("How much data have I used?", "data"), ("Wie viel mobile Daten noch übrig?", "data"),
    ("Wie lange war ich heute am Handy?", "screen"), ("Bildschirmzeit gestern", "screen"), ("What's my screen time?", "screen"),
    ("Was verbraucht so viel Akku?", "energy"), ("Welche App frisst meinen Akku?", "energy"),
    ("Which app drains the battery?", "energy"), ("Qu'est-ce qui consomme la batterie ?", "energy"),
])
def test_figures_of_the_phone(ai, text, kind):
    assert ai.stats_kind(text) == kind and ai.rules(text, "question") == "stats"


@pytest.mark.parametrize("text", ["Wie voll ist der Akku?", "Mobile Daten aus", "Wie spät ist es?"])
def test_no_figures(ai, text):
    assert ai.stats_kind(text) is None


class SystemBus:
    def __init__(self, sims, usage, fail=False):
        self.sims, self.usage, self.fail = sims, usage, fail

    def __call__(self, bus, name, path, iface, method, args=None, *rest, **kw):
        if self.fail:
            raise GLib.Error("no modem")
        if method == "GetManagedObjects":
            return ({f"/org/freedesktop/ModemManager1/SIM/{i}": {"org.freedesktop.ModemManager1.Sim": {"SimIdentifier": s}}
                     for i, s in enumerate(self.sims)} | {"/m": {"other": {}}},)
        return (self.usage[args.unpack()[0]],)


def usage(used, limit=0, active=True, paused=False, end_days=10):
    end = datetime.datetime.combine(TODAY + datetime.timedelta(end_days), datetime.time(12)).timestamp()
    return {"received": used - 10 ** 6, "sent": 10 ** 6, "limit": limit, "active": active, "paused": paused,
            "cycle-end": int(end)}


def test_data_usage_of_the_sim_with_data(ai, monkeypatch):
    monkeypatch.setattr(ai, "call", SystemBus(["8949000000000000001", "8949000000000000002"],
                                              {"8949000000000000001": usage(5 * 10 ** 8, active=False),
                                               "8949000000000000002": usage(3_200_000_000, 10 ** 10, end_days=1)}))
    assert ai.do_stats("Wie viel Daten habe ich verbraucht?", False, "de", Rnd()) == \
        "Seit Beginn des Abrechnungszeitraums 3,2 Gigabyte mobile Daten, von 10 Gigabyte. Er endet morgen."


def test_data_usage_paused_and_without_a_sim_with_data(ai, monkeypatch):
    monkeypatch.setattr(ai, "call", SystemBus(["1"], {"1": usage(10 ** 10, 10 ** 10, active=False, paused=True, end_days=0)}))
    assert ai.do_stats("How much data have I used?", False, "en", Rnd()) == \
        ("10 gigabytes of mobile data this billing period, of 10 gigabytes. It ends today. "
         "Mobile data is paused for the limit.")
    monkeypatch.setattr(ai, "call", SystemBus(["1"], {"1": {"received": 400 * 10 ** 6, "sent": 0}}))
    assert ai.do_stats("Combien de données mobiles consommées ?", False, "fr", Rnd()) == \
        "400 mégaoctets de données mobiles sur cette période."


@pytest.mark.parametrize("bus", [SystemBus([], {}), SystemBus([], {}, fail=True)])
def test_data_usage_without_figures(ai, monkeypatch, bus):
    monkeypatch.setattr(ai, "call", bus)
    assert ai.do_stats("Datenverbrauch?", True, "de", Rnd()) == "Zum Datenverbrauch habe ich gerade keine Zahlen."


def test_screen_time_today_and_yesterday(ai, monkeypatch, tmp_path):
    hist = tmp_path / "history.json"
    midnight = datetime.datetime.combine(TODAY, datetime.time()).astimezone().timestamp()
    hist.write_text(json.dumps([
        {"oldState": 0, "newState": 1, "wallTimeSecs": midnight - 3600},  # from yesterday 23:00 into today
        {"oldState": 1, "newState": 0, "wallTimeSecs": midnight + 1800},
        {"oldState": 0, "newState": 1, "wallTimeSecs": midnight + 7200},
        {"oldState": 1, "newState": 1, "wallTimeSecs": midnight + 7300},
        {"oldState": 1, "newState": 0, "wallTimeSecs": midnight + 7200 + 2 * 3600 + 60}, "junk"]))
    monkeypatch.setattr(ai, "SCREEN_HISTORY", str(hist))
    monkeypatch.setattr(ai.time, "time", lambda: midnight + 20 * 3600)
    assert ai.do_stats("Wie lange war ich heute am Handy?", False, "de", Rnd()) == \
        "Heute 2 Stunden und 31 Minuten am Telefon."
    assert ai.do_stats("Screen time yesterday?", False, "en", Rnd()) == "Yesterday 1 hour on the phone."
    hist.write_text(json.dumps([{"oldState": 0, "newState": 1, "wallTimeSecs": midnight + 19 * 3600 + 59 * 60}]))
    assert ai.do_stats("Temps d'écran ?", False, "fr", Rnd()) == "Aujourd'hui, 1 minute sur le téléphone."
    hist.write_text("{}")
    assert ai.do_stats("Bildschirmzeit", False, "de", Rnd()) == "Heute 0 Minuten am Telefon."
    hist.unlink()
    assert ai.do_stats("Bildschirmzeit", False, "de", Rnd()) == "Die Bildschirmzeit wird nicht aufgezeichnet."


def test_battery_use_by_app(ai, monkeypatch, tmp_path):
    f = tmp_path / "usage"
    now = int(ai.time.time() // 3600)
    f.write_text("# plinius-energy 1: hour key mJ-on mJ-off ms-on ms-off name\n"
                 f"{now}\tapp/firefox\t500.0\t100.0\t1\t1\tfirefox\n"
                 f"{now - 1}\tapp/firefox\t200.0\t0.0\t1\t1\tfirefox\n"
                 f"{now}\tandroid/com.example\t150.0\t50.0\t1\t1\tx\n"
                 f"{now}\tsystem/phosh.service\t150.0\t0\t1\t1\tphosh\n"
                 f"{now}\tapp/hidden\t50.0\t0\t1\t1\th\n"
                 f"{now - 30}\tapp/firefox\t9999.0\t0\t1\t1\told\n"
                 f"{now}\tapp/firefox\tx\t0\t1\t1\tbroken\n"
                 "short line\n")
    monkeypatch.setattr(ai, "ENERGY_FILE", str(f))

    infos = [App("firefox.desktop", "Firefox"), App("hidden.desktop", "Hidden", show=False)]
    monkeypatch.setattr(ai.Gio, "AppInfo", types.SimpleNamespace(get_all=lambda: infos))
    assert ai.do_stats("Welche App frisst meinen Akku?", False, "de", Rnd()) == \
        "In den letzten 24 Stunden brauchten am meisten: Firefox 67 Prozent und Android 17 Prozent."
    f.write_text("# empty\n")
    assert ai.do_stats("Which app drains the battery?", False, "en", Rnd()) == "No figures for the last 24 hours yet."
    f.unlink()
    assert ai.do_stats("Qu'est-ce qui consomme la batterie ?", False, "fr", Rnd()) == \
        "Je ne peux pas lire la consommation des applications."


@pytest.mark.parametrize("n, lang, said", [(60, "de", "1 Minute"), (1, "de", "0 Minuten"), (3600, "en", "1 hour"), (7260, "fr", "2 heures et 1 minute")])
def test_say_duration(ai, n, lang, said):
    assert ai.say_duration(n, lang) == said


# --- maps ---------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("text, req", [
    ("Navigiere zum Hauptbahnhof", ("dest", "Hauptbahnhof")), ("Bring mich nach Hamburg", ("dest", "Hamburg")),
    ("Wie komme ich zur Post?", ("dest", "Post")), ("Take me to the airport", ("dest", "airport")),
    ("Emmène-moi à la gare", ("dest", "gare")), ("Navigier zu Anna", ("dest", "Anna")),
    ("Wo bin ich?", ("here", None)), ("Where am I", ("here", None)),
    ("Wie spät ist es?", None), ("Bring mich zum Lachen", ("dest", "Lachen")),
])
def test_maps_requests(ai, text, req):
    assert ai.maps_request(text) == req


@pytest.mark.parametrize("text, model, intent", [("Navigiere zum Hauptbahnhof", "other", "maps"), ("Wo bin ich?", "question", "maps"),
                                                 ("Schreib Anna: navigier zu mir", "message", "message")])
def test_maps_rule(ai, text, model, intent):
    assert ai.rules(text, model) == intent


@pytest.fixture
def maps(ai, monkeypatch, book):
    opened = []
    monkeypatch.setattr(ai.Gio, "AppInfo", types.SimpleNamespace(launch_default_for_uri=lambda uri, ctx: opened.append(uri)))
    monkeypatch.setattr(ai, "ACCESS", set(ai.AREAS))
    return opened


def test_a_place_is_shown_in_the_maps_app(ai, maps):
    rnd = Rnd()
    assert ai.do_maps("Navigiere zum Hauptbahnhof Süd", False, "de", rnd) == "Ich zeige Hauptbahnhof Süd in der Karte."
    assert maps == ["maps:q=Hauptbahnhof%20S%C3%BCd"] and not rnd.silent


def test_where_am_i_opens_the_map(ai, maps):
    rnd = Rnd()
    assert ai.do_maps("Wo bin ich?", True, "en", rnd) == "The map shows where you are."
    assert maps == ["maps:"] and rnd.silent


def test_a_contact_is_found_at_their_address(ai, maps, monkeypatch):
    monkeypatch.setattr(ai, "find_contacts", lambda name: (name, [("Anna Weber", [("ADR", "HOME", ";;Hauptstraße 1;Berlin;;10115;")])]))
    assert ai.do_maps("Navigier zu Anna", False, "fr", Rnd()) == "J'affiche Anna Weber sur la carte."
    assert maps == ["maps:q=" + ai.urllib.parse.quote("Hauptstraße 1, Berlin, 10115")]
    monkeypatch.setattr(ai, "ACCESS", set(ai.AREAS) - {"contacts"})
    monkeypatch.setattr(ai, "find_contacts", lambda name: pytest.fail("the contacts are not read"))
    ai.do_maps("Navigier zu Anna", False, "de", Rnd())
    assert maps[-1] == "maps:q=Anna"


def test_a_contact_without_an_address_is_a_place(ai, maps, monkeypatch):
    monkeypatch.setattr(ai, "find_contacts", lambda name: (name, [("Anna Weber", [("TEL", "CELL", "1")])]))
    ai.do_maps("Navigier zu Anna", False, "de", Rnd())
    assert maps == ["maps:q=Anna"]


def test_without_a_maps_app(ai, monkeypatch):
    def none(uri, ctx):
        raise GLib.Error("no handler")
    monkeypatch.setattr(ai.Gio, "AppInfo", types.SimpleNamespace(launch_default_for_uri=none))
    assert ai.do_maps("Wo bin ich?", False, "de", Rnd()) == "Es ist keine Karten-App installiert."


def test_dry_runs_open_no_map(ai, maps, monkeypatch):
    monkeypatch.setattr(ai, "DRY", True)
    ai.do_maps("Wo bin ich?", False, "de", Rnd())
    assert maps == []


# --- photos -------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("text, model, intent", [
    ("Mach ein Foto", "other", "photo"), ("Mach in 5 Sekunden ein Foto", "timer", "photo"), ("Take a picture", "other", "photo"),
    ("Prends une photo", "other", "photo"), ("Mach ein Bildschirmfoto", "setting", "setting"),
    ("Schick Anna ein Foto", "message", "message"), ("Wie mache ich ein Foto?", "question", "question"),
])
def test_photo_rule(ai, text, model, intent):
    assert ai.rules(text, model) == intent


class Snap:
    def __init__(self, windows=(), fail=()):
        self.windows, self.fail, self.done = list(windows), fail, []

    def __call__(self, bus, name, path, iface, method, args=None, *rest, **kw):
        if method in self.fail:
            raise GLib.Error(method)
        if method == "Introspect":
            return ("<node>" + "".join(f'<node name="{w}"/>' for w in self.windows) + "</node>",)
        self.done.append((path, args.unpack()[0]))
        return ()


@pytest.fixture
def camera(ai, monkeypatch):
    glib = FakeGLib()
    monkeypatch.setattr(ai, "GLib", glib)
    snap = Snap()
    monkeypatch.setattr(ai, "call", snap)
    launched, logged = [], []
    monkeypatch.setattr(ai, "launch_app", launched.append)
    monkeypatch.setattr(ai, "log", logged.append)
    return glib, snap, launched, logged


def test_a_photo_once_the_camera_is_up(ai, camera):
    glib, snap, launched, _ = camera
    rnd = Rnd()
    assert ai.do_photo("Mach ein Foto", False, "de", rnd) == "Foto." and rnd.silent and rnd.raw2 == "photo 0"
    assert launched == ["org.gnome.Snapshot.desktop"]
    look = glib.of_kind("timeout")[0]
    assert glib.fire(look) is True  # no window yet
    snap.windows = ["1", "2"]
    assert glib.fire(look) is False
    shot = glib.of_kind("timeout")[0]
    assert glib.sources[shot][1] == 2500
    glib.fire(shot)
    assert snap.done == [("/org/gnome/Snapshot/window/2", "take-picture")]


def test_a_photo_in_some_seconds_is_said(ai, camera):
    glib, snap, _, _ = camera
    snap.windows = ["1"]
    rnd = Rnd()
    assert ai.do_photo("Mach in 5 Sekunden ein Foto", False, "en", rnd) == "Photo in 5 seconds." and not rnd.silent
    glib.fire(glib.of_kind("timeout")[0])
    assert glib.sources[glib.of_kind("timeout")[0]][1] == 7500
    assert ai.do_photo("Prends une photo dans 99 secondes", False, "fr", Rnd()) == "Photo dans 30 secondes."


def test_no_camera_window_comes(ai, camera):
    glib, snap, _, logged = camera
    snap.fail = ("Introspect",)
    ai.do_photo("Mach ein Foto", False, "de", Rnd())
    look = glib.of_kind("timeout")[0]
    while glib.fire(look):
        pass
    assert logged == [{"error": "photo: no camera window"}] and snap.done == []


def test_a_shutter_that_fails_costs_a_log_line(ai, camera):
    glib, snap, _, logged = camera
    snap.fail = ("Activate",)
    assert ai.shoot("/org/gnome/Snapshot/window/1") is False and logged == [{"error": "photo: Error"}]


def test_dry_runs_take_no_photo(ai, camera, monkeypatch):
    monkeypatch.setattr(ai, "DRY", True)
    ai.do_photo("Mach ein Foto", False, "de", Rnd())
    assert camera[2] == []


# --- the new kinds of request reach their handlers ---------------------------------------------------------------
@pytest.mark.parametrize("intent,handler", [("email", "do_send"), ("message", "do_send"), ("app", "do_app"),
                                            ("stats", "do_stats"), ("maps", "do_maps"), ("photo", "do_photo")])
def test_each_new_kind_goes_to_its_handler(ai, closing, monkeypatch, intent, handler):
    hear, said, logged, ended = closing
    monkeypatch.setattr(ai, "llm", lambda *a, **k: f"{intent} - casual de")
    monkeypatch.setattr(ai, "rules", lambda text, model: model)
    monkeypatch.setattr(ai, "locked", lambda: False)
    called = []
    monkeypatch.setattr(ai, handler, lambda *a: called.append(a) or "Erledigt.")
    hear("Mach das bitte für mich", kind="command")
    assert called and logged[-1]["intent"] == intent
    assert said[-1][0] == "Erledigt."


# --- alarms of GNOME Clocks (gnome-clocks-plinius rings them, from suspend too) -----------------------------------
CLOCKS_XML = """<schemalist><schema id="org.gnome.clocks" path="/org/gnome/clocks/">
<key name="alarms" type="aa{sv}"><default>[]</default></key></schema></schemalist>"""
NOW = datetime.datetime(2026, 12, 7, 22, 15, 30).astimezone()  # a Monday evening


@pytest.fixture
def clocks(ai, settings, monkeypatch, tmp_path):
    new = settings(("org.gnome.clocks.gschema.xml", CLOCKS_XML))
    wake = tmp_path / "plinius-alarm-wake"
    wake.write_text("")
    monkeypatch.setattr(ai, "ALARM_WAKE", str(wake))
    now = [NOW]
    monkeypatch.setattr(ai, "clock_now", lambda: now[0])
    monkeypatch.setattr(ai, "locked", lambda: False)
    clock = new("org.gnome.clocks")

    def stored():
        return clock.get_value("alarms").unpack()

    def put(*alarms):
        clock.set_value("alarms", GLib.Variant("aa{sv}", list(alarms)))

    def ask(text, f=False, lang="de"):
        rnd = types.SimpleNamespace(silent=False, listen=0)
        return ai.do_alarm(text, f, lang, rnd), rnd
    return types.SimpleNamespace(stored=stored, put=put, ask=ask, now=now, wake=wake)


def an_alarm(hour, minute, ring=None, days=(), id="a1", **more):
    a = {"name": GLib.Variant("s", "Wecker"), "id": GLib.Variant("s", id), "hour": GLib.Variant("i", hour),
         "minute": GLib.Variant("i", minute), "days": GLib.Variant("ai", list(days)),
         "snooze_minutes": GLib.Variant("i", 10), "ring_minutes": GLib.Variant("i", 5)}
    if ring is not None:
        a["ring_time"] = GLib.Variant("s", ring.isoformat())
    a.update(more)
    return a


def on_day(day, hour, minute=0):
    return datetime.datetime(2026, 12, day, hour, minute).astimezone()


def ring_of(a):
    return datetime.datetime.fromisoformat(a["ring_time"])


@pytest.mark.parametrize("text, ring, days, said", [
    ("Weck mich um halb sieben", on_day(8, 6, 30), [], "Wecker morgen um 6:30 Uhr ist gestellt."),
    ("Stell den Wecker auf 7 Uhr", on_day(8, 7), [], "Wecker morgen um 7 Uhr ist gestellt."),
    ("Wecker übermorgen um sieben", on_day(9, 7), [], "Wecker übermorgen um 7 Uhr ist gestellt."),
    ("Weck mich um 23 Uhr", on_day(7, 23), [], "Wecker heute um 23 Uhr ist gestellt."),
    ("Wecker werktags um 6 Uhr", on_day(8, 6), [1, 2, 3, 4, 5],
     "Wecker werktags um 6 Uhr, zuerst morgen um 6 Uhr."),
    ("Jeden Samstag um 9 Uhr wecken", on_day(12, 9), [6],
     "Wecker samstags um 9 Uhr, zuerst am Samstag, 12. Dezember um 9 Uhr."),
    ("Wecker täglich um 6:45", on_day(8, 6, 45), [1, 2, 3, 4, 5, 6, 7],
     "Wecker täglich um 6:45 Uhr, zuerst morgen um 6:45 Uhr."),
    ("Weck mich montags und mittwochs um 6", on_day(9, 6), [1, 3],
     "Wecker montags und mittwochs um 6 Uhr, zuerst übermorgen um 6 Uhr."),
    ("Weck mich in 20 Minuten", on_day(7, 22, 36), [], "Wecker heute um 22:36 Uhr ist gestellt."),
    ("Weck mich in einer halben Stunde", on_day(7, 22, 46), [], "Wecker heute um 22:46 Uhr ist gestellt."),
    ("Weck mich in einer Stunde", on_day(7, 23, 16), [], "Wecker heute um 23:16 Uhr ist gestellt."),
])
def test_an_alarm_is_set(ai, clocks, text, ring, days, said):
    reply, rnd = clocks.ask(text)
    assert reply == said and rnd.silent
    (a,) = clocks.stored()
    assert ring_of(a) == ring and a["days"] == days and a["name"] == "Wecker"
    assert (a["hour"], a["minute"]) == (ring.hour, ring.minute) and a["ring_minutes"] == 5 and a["snooze_minutes"] == 10
    assert len(a["id"]) == 32 and "sound_uri" not in a


def test_an_alarm_in_english_and_french(ai, clocks):
    assert clocks.ask("Wake me at 7", lang="en")[0] == "The alarm rings tomorrow at 7 am."
    assert clocks.ask("Réveille-moi à 7 h 30", lang="fr")[0] == "Le réveil sonnera demain à 7 h 30."
    assert [a["name"] for a in clocks.stored()] == ["Alarm", "Réveil"]
    assert clocks.ask("Wake me on weekdays at 6", lang="en")[0] == \
        "The alarm rings on weekdays at 6 am, first tomorrow at 6 am."
    assert clocks.ask("Weck mich jeden Montag um 6", f=True)[0] == \
        "Der Wecker klingelt montags um 6 Uhr, zuerst am Montag, 14. Dezember um 6 Uhr."
    assert clocks.ask("Weck mich jeden Montag und Freitag um 7", lang="en")[0].startswith(
        "The alarm rings on Mondays and Fridays at 7 am")
    assert clocks.ask("Réveil le lundi et le mardi à 8 h tous les", lang="fr")[0].startswith(
        "Le réveil sonne le lundi et mardi à 8 h")


def test_the_sound_of_clocks_alarms_is_kept(ai, clocks):
    clocks.put(an_alarm(5, 0, sound_uri=GLib.Variant("s", "file:///usr/share/sounds/beep.oga")))
    clocks.ask("Weck mich um 7")
    assert clocks.stored()[1]["sound_uri"] == "file:///usr/share/sounds/beep.oga"


def test_the_same_alarm_is_switched_on_again(ai, clocks):
    clocks.put(an_alarm(6, 30))
    reply, rnd = clocks.ask("Weck mich um halb sieben")
    (a,) = clocks.stored()
    assert ring_of(a) == on_day(8, 6, 30) and a["id"] == "a1" and reply == "Wecker morgen um 6:30 Uhr ist gestellt."
    # Already on: nothing written, the same answer
    assert clocks.ask("Wecker um halb sieben")[0] == "Wecker morgen um 6:30 Uhr ist gestellt."
    assert len(clocks.stored()) == 1


def test_a_time_that_has_passed(ai, clocks):
    reply, rnd = clocks.ask("Wecker heute um 6")
    assert reply == "Heute um 6 Uhr ist schon vorbei." and clocks.stored() == []
    assert clocks.ask("Alarm today at 6", lang="en")[0] == "6 am today has passed already."
    assert clocks.ask("Réveil aujourd'hui à 6 h", lang="fr")[0] == "6 h aujourd'hui, c'est déjà passé."


def test_no_time_asks_for_one(ai, clocks):
    assert clocks.ask("Stell einen Wecker")[0] == "Wann soll der Wecker klingeln?"
    assert clocks.ask("Wecker", f=True)[0] == "Für wann soll ich den Wecker stellen?"
    clocks.put(an_alarm(6, 30, on_day(8, 6, 30)))
    assert clocks.ask("Hab ich einen Wecker?")[0] == "Der Wecker klingelt morgen um 6:30 Uhr."


def test_the_alarms_are_named(ai, clocks):
    assert clocks.ask("Welche Wecker sind gestellt?")[0] == "Es ist kein Wecker gestellt."
    clocks.put(an_alarm(7, 0, on_day(12, 7), days=[6], id="b"), an_alarm(6, 30, on_day(8, 6, 30)), an_alarm(5, 0, id="off"))
    assert clocks.ask("Wann klingelt mein Wecker?")[0] == \
        "2 Wecker sind gestellt: morgen um 6:30 Uhr und am Samstag, 12. Dezember um 7 Uhr."
    assert clocks.ask("Which alarms are set?", lang="en")[0] == \
        "2 alarms are set: tomorrow at 6:30 am and on Saturday, December 12 at 7 am."
    assert clocks.ask("Quels réveils sont réglés ?", lang="fr")[0].startswith("2 réveils sont réglés : demain à 6 h 30")
    clocks.put(an_alarm(6, 30, on_day(8, 6, 30)))
    assert clocks.ask("Is an alarm set?", lang="en")[0] == "The alarm rings tomorrow at 6:30 am."
    clocks.put()
    assert clocks.ask("Is an alarm set?", lang="en")[0] == "No alarm is set."


def test_an_alarm_is_switched_off_after_a_yes(ai, clocks):
    clocks.put(an_alarm(6, 30, on_day(8, 6, 30)), an_alarm(7, 0, on_day(8, 7), id="b"))
    reply, rnd = clocks.ask("Mach den Wecker um halb sieben aus")
    assert isinstance(reply, ai.Confirm) and reply.question == "Den Wecker morgen um 6:30 Uhr ausschalten?"
    assert len(clocks.stored()) == 2 and "ring_time" in clocks.stored()[0]  # nothing before the yes
    assert reply.action() == "Erledigt."
    first, second = clocks.stored()
    assert "ring_time" not in first and first["id"] == "a1" and ring_of(second) == on_day(8, 7)


def test_an_alarm_is_deleted_by_day(ai, clocks):
    clocks.put(an_alarm(6, 30, on_day(8, 6, 30)), an_alarm(6, 30, on_day(12, 6, 30), days=[6], id="sat"))
    reply, rnd = clocks.ask("Lösch den Wecker am Samstag")
    assert reply.question == "Den Wecker am Samstag, 12. Dezember um 6:30 Uhr löschen?"
    reply.action()
    assert [a["id"] for a in clocks.stored()] == ["a1"]
    # An alarm that is off is deleted by its time
    clocks.put(an_alarm(5, 15))
    reply, rnd = clocks.ask("Delete the alarm at 5:15", lang="en")
    assert reply.question == "Delete the alarm at 5:15 am?"
    reply.action()
    assert clocks.stored() == []


def test_switch_off_or_delete_what_is_not_there(ai, clocks):
    assert clocks.ask("Wecker aus")[0] == "Es ist kein Wecker gestellt."
    clocks.put(an_alarm(6, 30, on_day(8, 6, 30)))
    assert clocks.ask("Wecker um 8 aus")[0] == "Da ist kein Wecker gestellt."
    assert clocks.ask("Remove the alarm at 8", lang="en")[0] == "There is no such alarm."
    assert clocks.ask("Supprime le réveil", lang="fr")[0].question == "Supprimer le réveil demain à 6 h 30 ?"
    clocks.put()
    assert clocks.ask("Désactive le réveil", lang="fr")[0] == "Aucun réveil n'est réglé."
    assert clocks.ask("Turn off the alarm", lang="en")[0] == "No alarm is set."
    clocks.put(an_alarm(6, 30))
    assert clocks.ask("Désactive le réveil à 9 h", lang="fr")[0] == "Il n'y a pas ce réveil."


def test_all_alarms(ai, clocks):
    clocks.put(an_alarm(6, 30, on_day(8, 6, 30)), an_alarm(7, 0, on_day(8, 7), id="b"))
    reply, rnd = clocks.ask("Lösch alle Wecker")
    assert reply.question == "Alle 2 Wecker löschen?"
    reply.action()
    assert clocks.stored() == []
    clocks.put(an_alarm(6, 30, on_day(8, 6, 30)), an_alarm(7, 0, on_day(8, 7), id="b"))
    reply, rnd = clocks.ask("Switch off all alarms", lang="en")
    assert reply.question == "Switch off all 2 alarms?"
    reply.action()
    assert all("ring_time" not in a for a in clocks.stored())
    assert clocks.ask("Désactive tous les réveils", lang="fr")[0] == "Aucun réveil n'est réglé."
    clocks.put(an_alarm(6, 30, on_day(8, 6, 30)), an_alarm(7, 0, on_day(8, 7), id="b"))
    assert clocks.ask("Supprime tous les réveils", lang="fr")[0].question == "Supprimer les 2 réveils ?"


def test_which_alarm_is_asked(ai, clocks):
    clocks.put(an_alarm(6, 30, on_day(8, 6, 30)), an_alarm(7, 0, on_day(8, 7), id="b"))
    reply, rnd = clocks.ask("Lösch den Wecker")
    assert reply == "Welchen: 6:30 Uhr oder 7 Uhr?" and rnd.listen == ai.FOLLOW_ASK
    ctx = ai.context()
    assert ctx.kind == "alarms"
    r2 = types.SimpleNamespace(silent=False, listen=0)
    confirm = ai.follow_up(ctx, "Den um sieben", False, "de", r2)
    assert confirm.question == "Den Wecker morgen um 7 Uhr löschen?" and ai.context() is None
    confirm.action()
    assert [a["id"] for a in clocks.stored()] == ["a1"]


def test_which_alarm_answers(ai, clocks):
    clocks.put(an_alarm(6, 30, on_day(8, 6, 30)), an_alarm(7, 0, on_day(8, 7), id="b"))
    clocks.ask("Mach den Wecker aus", f=True)
    r = types.SimpleNamespace(silent=False, listen=0)
    assert ai.follow_up(ai.context(), "Den zweiten", True, "de", r).question == "Den Wecker morgen um 7 Uhr ausschalten?"
    clocks.ask("Mach den Wecker aus")
    assert ai.follow_up(ai.context(), "Hm?", False, "de", r) == "Welchen: 6:30 Uhr oder 7 Uhr?"
    assert ai.follow_up(ai.context(), "Den fünften", False, "de", r) == ai.only_n(2, False, "de")
    assert ai.follow_up(ai.context(), "Wie wird das Wetter morgen in Berlin?", False, "de", r) is None
    assert ai.follow_up(ai.context(), "Keinen", False, "de", r) == "Abgebrochen." and ai.context() is None
    clocks.ask("Turn off the alarm", lang="en")
    assert ai.follow_up(ai.context(), "Hm?", False, "en", r) == "Which alarm: 6:30 am or 7 am?"


def test_which_alarm_on_the_lock_screen(ai, clocks, monkeypatch):
    monkeypatch.setattr(ai, "locked", lambda: True)
    clocks.put(an_alarm(6, 30, on_day(8, 6, 30)), an_alarm(7, 0, on_day(8, 7), id="b"))
    reply, rnd = clocks.ask("Lösch den Wecker", f=True)
    assert reply == "Es sind 2 Wecker gestellt: 6:30 Uhr oder 7 Uhr. Sagen Sie bitte die Uhrzeit dazu."
    assert ai.context() is None


def test_a_ringing_alarm_is_stopped(ai, clocks):
    clocks.put(an_alarm(22, 14, on_day(7, 22, 14)), an_alarm(22, 14, on_day(7, 22, 14), days=[1, 2], id="rep"),
               an_alarm(6, 30, on_day(8, 6, 30), id="later"))
    reply, rnd = clocks.ask("Stopp den Wecker")
    assert reply == "Wecker aus." and rnd.silent
    once, rep, later = clocks.stored()
    # As Clocks' stop: once is off, the repeating one rings next on Tuesday, the other stays
    assert "ring_time" not in once and ring_of(rep) == on_day(8, 22, 14) and ring_of(later) == on_day(8, 6, 30)


def test_a_ringing_alarm_is_snoozed(ai, clocks):
    clocks.put(an_alarm(22, 14, on_day(7, 22, 14)))
    reply, rnd = clocks.ask("Schlummern")
    assert reply == "Okay, gleich nochmal." and rnd.silent
    assert ring_of(clocks.stored()[0]) == NOW.replace(microsecond=0) + datetime.timedelta(minutes=10)
    assert clocks.ask("Schlummern")[0] == "Gerade klingelt kein Wecker."  # it rings again in ten minutes
    clocks.put(an_alarm(22, 14, on_day(7, 22, 14)))
    assert clocks.ask("Snooze", lang="en")[0] == "Snoozed."


def test_an_alarm_long_rung_out_is_not_ringing(ai, clocks):
    clocks.put(an_alarm(22, 0, on_day(7, 22, 0)))   # 15 minutes ago, rings 5
    reply, rnd = clocks.ask("Wecker aus")
    assert reply.question == "Den Wecker heute um 22 Uhr ausschalten?"


def test_without_gnome_clocks_plinius(ai, clocks, monkeypatch, tmp_path):
    clocks.wake.unlink()
    assert clocks.ask("Weck mich um 7")[0] == "Für Wecker brauchst du die App Uhr aus Software."
    monkeypatch.setattr(ai.Gio, "SettingsSchemaSource", types.SimpleNamespace(get_default=lambda: None))
    assert clocks.ask("Wake me at 7", lang="en")[0] == "For alarms, please install the Clocks app from Software."


def test_unreadable_ring_time(ai, clocks):
    clocks.put(an_alarm(6, 30, ring_time=GLib.Variant("s", "soon")))
    assert clocks.ask("Welche Wecker sind gestellt?")[0] == "Es ist kein Wecker gestellt."


def test_the_setting_alarm_goes_to_the_alarms(ai, clocks, monkeypatch):
    monkeypatch.setattr(ai, "llm", lambda *a, **k: "alarm 06:30")
    rnd = types.SimpleNamespace(silent=False, listen=0, raw2=None)
    assert ai.do_setting("Weck mich um halb sieben", False, "de", rnd) == "Wecker morgen um 6:30 Uhr ist gestellt."


@pytest.mark.parametrize("text, days", [("täglich", [1, 2, 3, 4, 5, 6, 7]), ("am Wochenende", [6, 7]),
                                        ("every Tuesday", [2]), ("morgen", []), ("Montag", [])])
def test_alarm_days(ai, text, days):
    assert ai.alarm_days(text) == days


def test_an_alarm_in_a_while_is_unclear(ai):
    assert ai.alarm_in("in ein paar Minuten", NOW) is None
    assert ai.alarm_in("in vielen Minuten", NOW) is None
    assert ai.clock_now().tzinfo is not None
    assert ai.alarm_in("dans 2 heures", NOW) == on_day(8, 0, 16)


# --- the weather: Open-Meteo, only as an online source switched on --------------------------------------------
FORECAST = {"current": {"temperature_2m": 3.6, "weather_code": 3},
            "daily": {"weather_code": [3, 61, 71, 0, 95, 45, 2], "temperature_2m_max": [6.2, 7.5, 1, 9, 12, 4, 5],
                      "temperature_2m_min": [1.1, 2.4, -3, 0, 5, 1, 0],
                      "precipitation_probability_max": [10, 80, 60, 0, 90, 20, 5]}}


@pytest.fixture
def weather(ai, monkeypatch):
    asked, where = [], {"pos": (50.11, 8.68)}
    monkeypatch.setattr(ai, "ONLINE", {"weather"})
    monkeypatch.setattr(ai, "clock_now", lambda: NOW)

    def http(url, params):
        asked.append((url, params))
        if url == ai.GEOCODING:
            return {"results": [{"latitude": 52.52, "longitude": 13.41, "name": "Berlin"}]} \
                if params["name"] != "Nirgendwo" else {}
        return FORECAST
    monkeypatch.setattr(ai, "http_json", http)
    monkeypatch.setattr(ai, "here", lambda: where["pos"])

    def ask(text, f=False, lang="de"):
        return ai.do_weather(text, f, lang, types.SimpleNamespace(silent=False, listen=0))
    return types.SimpleNamespace(ask=ask, asked=asked, where=where)


@pytest.mark.parametrize("text, said", [
    ("Wie wird das Wetter?", "Heute: jetzt 4 Grad, bewölkt, höchstens 6 Grad."),
    ("Regnet es morgen?", "Morgen: Regen, 2 bis 8 Grad, Regen zu 80 Prozent."),
    ("Wetter übermorgen", "Übermorgen: Schnee, -3 bis 1 Grad, Regen zu 60 Prozent."),
    ("Wie wird das Wetter am Samstag?", "Am Samstag, 12. Dezember: Nebel, 1 bis 4 Grad, Regen zu 20 Prozent."),
])
def test_the_weather_where_the_phone_is(ai, weather, text, said):
    assert weather.ask(text) == said
    (url, params), = weather.asked
    # Only the rounded position leaves the phone
    assert url == ai.FORECAST and (params["latitude"], params["longitude"]) == (50.11, 8.68)
    assert params["forecast_days"] == 7 and params["timezone"] == "auto"


def test_the_weather_of_a_place_named(ai, weather):
    assert weather.ask("Wie wird das Wetter morgen in Berlin?") == \
        "Morgen in Berlin: Regen, 2 bis 8 Grad, Regen zu 80 Prozent."
    (geo, params), (url, fc) = weather.asked
    assert geo == ai.GEOCODING and params == {"name": "Berlin", "count": 1, "language": "de", "format": "json"}
    assert (fc["latitude"], fc["longitude"]) == (52.52, 13.41)
    assert weather.ask("What's the weather in Berlin today?", lang="en") == \
        "Today in Berlin: now 4 degrees, cloudy, up to 6 degrees."
    assert weather.ask("Quel temps fait-il demain à Berlin ?", lang="fr") == \
        "Demain à Berlin : pluie, de 2 à 8 degrés, pluie à 80 pour cent."
    assert weather.ask("Weather on Friday", lang="en") == "On Friday, December 11: thunderstorms, 5 to 12 degrees, 90 percent chance of rain."
    assert weather.ask("Météo aujourd'hui", f=True, lang="fr") == \
        "Aujourd'hui : actuellement 4 degrés, couvert, jusqu'à 6 degrés."
    assert weather.ask("Wetter in Nirgendwo") == "Den Ort Nirgendwo finde ich nicht."


def test_the_weather_off_unless_switched_on(ai, weather, monkeypatch):
    monkeypatch.setattr(ai, "ONLINE", set())
    assert weather.ask("Wie wird das Wetter?", f=True) == \
        "Das Wetter ist aus. Sie schalten es unter Einstellungen, Assistent, Online-Quellen ein."
    assert weather.asked == []


def test_the_weather_without_a_location_or_too_far(ai, weather):
    weather.where["pos"] = None
    assert weather.ask("Wie wird das Wetter?") == "Ich weiß gerade nicht, wo du bist. Sag den Ort dazu."
    assert weather.ask("Wetter am Donnerstag") == "Ich weiß gerade nicht, wo du bist. Sag den Ort dazu."
    assert weather.ask("Wetter am 30.12.") == "So weit reicht die Vorhersage nicht."


def test_the_weather_service_unreachable(ai, weather, monkeypatch):
    logged = []
    monkeypatch.setattr(ai, "log", logged.append)

    def down(url, params):
        raise ai.Unreachable("timed out")
    monkeypatch.setattr(ai, "http_json", down)
    assert weather.ask("Wie wird das Wetter?") == "Der Wetterdienst ist gerade nicht erreichbar."
    assert logged == [{"weather": "timed out"}]


@pytest.mark.parametrize("text, place", [("Wetter in Bad Homburg morgen", "Bad Homburg"), ("Wetter in der Nacht", None),
                                         ("weather for London today", "London"), ("Wetter", None),
                                         ("Wetter in 2 Stunden", None), ("météo à Lyon demain", "Lyon")])
def test_weather_place(ai, text, place):
    assert ai.weather_place(text) == place


def test_sky_words(ai):
    assert [ai.sky(c, "de") for c in (0, 2, 45, 53, 81, 86, 42)] == [
        "klar", "heiter", "Nebel", "Nieselregen", "Regenschauer", "Schneeschauer", "wechselhaft"]
    assert ai.sky(3, "en") == "cloudy" and ai.sky(42, "fr") == "variable"


def test_http_json(ai, monkeypatch):
    seen = []

    class Reply(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def urlopen(req, timeout):
        seen.append((req.full_url, req.get_header("User-agent"), timeout))
        return Reply(b'{"ok": 1}')
    monkeypatch.setattr(ai.urllib.request, "urlopen", urlopen)
    assert ai.http_json("https://example.org/a", {"q": "Bad Homburg", "n": 1}) == {"ok": 1}
    assert seen == [("https://example.org/a?q=Bad+Homburg&n=1", "plinius-ai", 8)]

    def fails(req, timeout):
        raise OSError("no network")
    monkeypatch.setattr(ai.urllib.request, "urlopen", fails)
    with pytest.raises(ai.Unreachable, match="no network"):
        ai.http_json("https://example.org/a", {})


def test_here_asks_geoclue_and_stops(ai, monkeypatch):
    calls, props = [], {"Location": ["/", "/org/freedesktop/GeoClue2/Location/1"]}
    monkeypatch.setattr(ai.Gio, "bus_get_sync", lambda kind: "bus")
    monkeypatch.setattr(ai.time, "sleep", lambda s: None)

    def call(bus, name, path, iface, method, args=None, *rest):
        calls.append((path, method))
        return ("/org/freedesktop/GeoClue2/Client/1",) if method == "GetClient" else None

    def prop_get(bus, name, path, iface, prop):
        if prop == "Location":
            return props["Location"].pop(0) if len(props["Location"]) > 1 else props["Location"][0]
        return {"Latitude": 50.112345, "Longitude": 8.683456}[prop]
    set_props = []
    monkeypatch.setattr(ai, "call", call)
    monkeypatch.setattr(ai, "prop_get", prop_get)
    monkeypatch.setattr(ai, "prop_set", lambda bus, name, path, iface, prop, v: set_props.append((prop, v.unpack())))
    assert ai.here() == (50.11, 8.68)
    assert set_props == [("DesktopId", "org.plinius.Assistant"), ("RequestedAccuracyLevel", 4)]
    assert [m for _, m in calls] == ["GetClient", "Start", "Stop"]
    # No location in time: None, stopped all the same
    props["Location"] = ["/"]
    calls.clear()
    assert ai.here(timeout=0) is None and calls[-1][1] == "Stop"


# --- translating with the local model, spoken in the voice of the language -------------------------------------
@pytest.fixture
def translate(ai, monkeypatch):
    asked, spoken, recorded = [], [], []

    def llm(system, text, grammar=None, n=16, temp=0.0):
        asked.append((system, text, n))
        return {"Polish": "„Dziękuję“", "English": "Thank you", "German": "Danke", "French": ""}.get(
            system.split(" in ")[1].split(".")[0], "?")
    monkeypatch.setattr(ai, "llm", llm)
    monkeypatch.setattr(ai, "voices", lambda: {"de": "thorsten", "pl": "gosia", "en": "amy"})
    monkeypatch.setattr(ai, "speak", lambda text, lang, then=None: spoken.append((text, lang)))
    monkeypatch.setattr(ai, "record", lambda who, text: recorded.append((who, text)))

    def ask(text, f=False, lang="de"):
        rnd = types.SimpleNamespace(silent=False, listen=0, raw2=None)
        return ai.do_translate(text, f, lang, rnd), rnd
    return types.SimpleNamespace(ask=ask, asked=asked, spoken=spoken, recorded=recorded)


def test_a_translation_is_spoken_in_its_language(ai, translate):
    reply, rnd = translate.ask("Was heißt Danke auf Polnisch?")
    assert isinstance(reply, ai.SpeakThen) and reply == "Auf Polnisch:" and rnd.raw2 == "Dziękuję"
    system, text, n = translate.asked[0]
    assert "in Polish" in system and text == "Was heißt Danke auf Polnisch?" and n == 60
    reply.then()
    assert translate.spoken == [("Dziękuję", "pl")]
    assert translate.recorded == [("a", "Auf Polnisch: Dziękuję")]


def test_a_translation_without_a_voice_of_its_own(ai, translate):
    # The user's language, or one without a voice: one reply in the user's voice
    assert translate.ask("Was bedeutet thank you?")[0] == "Auf Deutsch: Danke"
    assert translate.ask("How do you say thanks in English?", lang="en")[0] == "In English: Thank you"
    assert translate.ask("Translate thanks into Russian", lang="en")[0] == "In Russian: ?"
    assert translate.ask("Comment dit-on merci en français ?", lang="fr")[0] == "Je ne sais pas traduire cela."


@pytest.mark.parametrize("text, lang, target", [("Übersetz das ins Englische", "de", "en"),
                                                ("Was heißt Hallo auf Niederländisch?", "de", "nl"),
                                                ("Que veut dire bonjour en espagnol ?", "fr", "es"),
                                                ("Was heißt Danke auf Deutsch auf Italienisch?", "de", "it"),
                                                ("Was bedeutet merci?", "de", "de")])
def test_target_language(ai, text, lang, target):
    assert ai.target_language(text, lang) == target


# --- files and photos in the own folders ------------------------------------------------------------------------
@pytest.fixture
def files(ai, monkeypatch, tmp_path):
    home = tmp_path / "files"
    docs, down, pics = home / "Dokumente", home / "Downloads", home / "Bilder"
    for d in (docs / "Steuer", down, pics / "Kamera", docs / ".cache"):
        d.mkdir(parents=True)

    def put(path, day, hour=12):
        path.write_text("x")
        t = datetime.datetime(2026, 12, day, hour).timestamp()
        os.utime(path, (t, t))
    put(docs / "Steuer" / "Rechnung März.pdf", 1)
    put(down / "rechnung-strom.pdf", 5)
    put(down / "Urlaub.odt", 2)
    put(docs / ".cache" / "rechnung-alt.pdf", 6)       # hidden folder: not searched
    put(down / ".rechnung.pdf", 6)                     # hidden file
    put(pics / "Kamera" / "IMG_1.jpg", 6, 9)
    put(pics / "Kamera" / "IMG_2.jpg", 6, 18)
    put(pics / "Kamera" / "IMG_3.png", 7, 8)
    put(pics / "notes.txt", 6)
    monkeypatch.setattr(ai, "own_dirs", lambda kinds=ai.FILE_DIRS: [str(pics)] if kinds == ("PICTURES",)
                        else [str(docs), str(down), str(pics)])
    monkeypatch.setattr(ai, "clock_now", lambda: NOW)
    opened = []
    monkeypatch.setattr(ai, "open_file", opened.append)

    def ask(text, f=False, lang="de"):
        rnd = types.SimpleNamespace(silent=False, listen=0, raw2=None)
        return ai.do_files(text, f, lang, rnd), rnd
    return types.SimpleNamespace(ask=ask, opened=opened, docs=docs, down=down, pics=pics)


def test_a_file_found_is_opened_after_a_yes(ai, files):
    reply, rnd = files.ask("Such die Datei Urlaub")
    assert isinstance(reply, ai.Confirm) and reply.question == "Urlaub.odt in Downloads. Öffnen?"
    assert files.opened == []
    reply.action()
    assert files.opened == [str(files.down / "Urlaub.odt")]


def test_several_files_ask_which(ai, files):
    reply, rnd = files.ask("Such die Datei namens Rechnung")
    # Newest first; hidden files and folders are left out
    assert reply == "2 Dateien: rechnung-strom.pdf und Rechnung März.pdf. Welche?" and rnd.listen == ai.FOLLOW_ASK
    r = types.SimpleNamespace(silent=False, listen=0)
    assert ai.follow_up(ai.context(), "Die mit März", False, "de", r) == "Ist offen." and r.silent
    assert files.opened == [str(files.docs / "Steuer" / "Rechnung März.pdf")] and ai.context() is None
    files.ask("Find the file called rechnung", lang="en")
    assert ai.follow_up(ai.context(), "the second", False, "en", r) == "Opened."
    files.ask("Such die Datei Rechnung")
    assert ai.follow_up(ai.context(), "Hm", False, "de", r) == "Welche: die erste, zweite …?"
    assert ai.follow_up(ai.context(), "die fünfte", False, "de", r) == ai.only_n(2, False, "de")
    assert ai.follow_up(ai.context(), "Wie wird das Wetter morgen in Berlin", False, "de", r) is None
    assert ai.follow_up(ai.context(), "keine", False, "de", r) == "Abgebrochen."


def test_many_files_and_none(ai, files, monkeypatch):
    for i in range(6):
        (files.down / f"Rechnung {i}.pdf").write_text("x")
    reply, rnd = files.ask("Find the file rechnung", lang="en")
    assert reply.startswith("8 files: ") and reply.endswith(" and 4 more. Which one should I open?")
    assert files.ask("Such die Datei Steuerbescheid")[0] == "Keine Datei mit „Steuerbescheid“ gefunden."
    assert files.ask("Cherche le fichier Steuerbescheid", lang="fr")[0] == "Aucun fichier « Steuerbescheid » trouvé."
    assert files.ask("Such eine Datei")[0] == "Wie heißt die Datei?"


def test_the_photos_of_a_day(ai, files):
    reply, rnd = files.ask("Zeig mir die Fotos von gestern")
    assert reply == "2 Fotos, das neueste ist offen." and not rnd.silent
    assert files.opened == [str(files.pics / "Kamera" / "IMG_2.jpg")]
    reply, rnd = files.ask("Zeig mir die Bilder von heute")
    assert rnd.silent and files.opened[-1] == str(files.pics / "Kamera" / "IMG_3.png")
    assert files.ask("Show me the photos", lang="en")[0] == "3 photos, the newest is open."
    assert files.ask("Zeig mir die Fotos von übermorgen")[0] == "Dazu finde ich keine Fotos."
    # Days in the past: the day before yesterday, the last Sunday, a date already gone this year
    assert files.ask("Zeig mir die Fotos von vorgestern")[0] == "Dazu finde ich keine Fotos."
    assert files.ask("Zeig mir die Fotos vom Sonntag")[0] == "2 Fotos, das neueste ist offen."
    assert files.ask("Montre-moi les photos d'hier", lang="fr")[0] == "2 photos, la plus récente est ouverte."
    assert files.ask("Zeig mir die Fotos vom 6.12.")[0] == "2 Fotos, das neueste ist offen."


def test_own_files_stop_at_depth_and_count(ai, monkeypatch, tmp_path):
    deep = tmp_path / "a" / "b" / "c" / "d" / "e" / "f"
    deep.mkdir(parents=True)
    (deep / "tief.txt").write_text("x")
    (tmp_path / "a" / "oben.txt").write_text("x")
    assert [os.path.basename(p) for p, _ in ai.own_files([str(tmp_path)])] == ["oben.txt"]
    monkeypatch.setattr(ai, "FILE_MAX", 0)
    assert list(ai.own_files([str(tmp_path)])) == []


def test_own_dirs(ai, monkeypatch, tmp_path):
    (tmp_path / "Docs").mkdir()
    special = {"DIRECTORY_DOCUMENTS": str(tmp_path / "Docs"), "DIRECTORY_DOWNLOAD": None,
               "DIRECTORY_PICTURES": os.path.expanduser("~"), "DIRECTORY_MUSIC": str(tmp_path / "missing")}
    monkeypatch.setattr(ai, "GLib", Proxy(ai.GLib, get_user_special_dir=lambda d: special.get(d)))
    monkeypatch.setattr(ai.GLib, "UserDirectory", types.SimpleNamespace(**{k: k for k in (
        "DIRECTORY_DOCUMENTS", "DIRECTORY_DOWNLOAD", "DIRECTORY_PICTURES", "DIRECTORY_MUSIC", "DIRECTORY_VIDEOS",
        "DIRECTORY_DESKTOP")}), raising=False)
    # The home itself (an unset XDG folder) is never searched as a whole
    assert ai.own_dirs() == [str(tmp_path / "Docs")]


def test_open_file_launches_the_default_app(ai, monkeypatch, tmp_path):
    launched = []
    monkeypatch.setattr(ai.Gio.AppInfo, "launch_default_for_uri", lambda uri, ctx: launched.append(uri))
    ai.open_file(str(tmp_path / "a b.pdf"))
    assert launched == [(tmp_path / "a b.pdf").as_uri()]


# --- who may speak to the assistant and for its services ---------------------------------------------------------
class OwnerBus:
    """GetNameOwner and GetConnectionUnixProcessID as the bus answers them."""

    def __init__(self, owners, pids=None):
        self.owners, self.pids, self.asked = owners, pids or {}, []

    def call_sync(self, name, path, iface, method, args, rtype, flags, timeout, cancel):
        arg = args.unpack()[0]
        self.asked.append((method, arg))
        table = self.owners if method == "GetNameOwner" else self.pids
        if arg not in table:
            raise GLib.Error("org.freedesktop.DBus.Error.NameHasNoOwner")
        return GLib.Variant("(s)" if method == "GetNameOwner" else "(u)", (table[arg],))


def test_signals_only_from_the_owner_of_the_name(ai, monkeypatch):
    bus = OwnerBus({"org.plinius.Dictate1": ":1.30"})
    monkeypatch.setattr(ai, "SESSION", bus)
    ai.OWNERS.clear()
    assert ai.from_owner("org.plinius.Dictate1", ":1.30") is True
    assert ai.from_owner("org.plinius.Dictate1", ":1.30") is True and len(bus.asked) == 1  # kept
    # Another program on the bus: refused, the owner asked again (it may have been started anew)
    assert ai.from_owner("org.plinius.Dictate1", ":1.66") is False and len(bus.asked) == 2
    bus.owners["org.plinius.Dictate1"] = ":1.31"  # started anew
    assert ai.from_owner("org.plinius.Dictate1", ":1.31") is True
    assert ai.from_owner("org.plinius.Dictate1", None) is False
    assert ai.from_owner("org.plinius.Speech1", ":1.31") is False  # nobody owns it
    assert ai.OWNERS["org.plinius.Speech1"] is None


def test_a_yes_from_another_program_is_not_heard(ai, bus, monkeypatch):
    session, _owned, calls, said, logged = bus
    monkeypatch.setattr(ai, "from_owner", lambda name, sender: sender == DICTATE)
    done = []
    r = ai.CURRENT = ai.Round("confirm", ai.Confirm("Anna anrufen?", lambda: done.append(1)), "de", "casual")
    r.on_signal(None, ":1.66", "/org/plinius/Dictate1", "org.plinius.Dictate1", "Text", GLib.Variant("(s)", ("Ja",)), None)
    r.on_signal(None, ":1.66", "/org/plinius/Dictate1", "org.plinius.Dictate1", "Activity",
                GLib.Variant("(s)", ("speech",)), None)
    assert r.listening and "speech" not in r.t and ai.GLib.of_kind("idle") == []
    heard(r, "Ja")
    run_idle(ai)
    assert done == [1]


def test_speech_finished_only_from_plinius_speech(ai, voice, monkeypatch):
    session, _calls = voice
    monkeypatch.setattr(ai, "name_owner", lambda name: SPEECH)
    after = []
    ai.speak("Zwei Termine.", "de", then=lambda: after.append(1))
    *_, fire, data = session.subs[0]
    fire(None, ":1.66", "/org/plinius/Speech1", "org.plinius.Speech1", "Finished", GLib.Variant("(ub)", (7, True)), data)
    assert session.unsubs == [] and ai.SPEAKING is not None
    finished(session, 1, 7)
    assert session.unsubs == [1]


def proc_of(ai, monkeypatch, cgroups, exes):
    """/proc/<pid>/cgroup and /proc/<pid>/exe as the assistant reads them."""
    real_open = open

    def fake_open(path, *a, **k):
        m = re.fullmatch(r"/proc/(\d+)/cgroup", str(path))
        if not m:
            return real_open(path, *a, **k)
        if int(m[1]) not in cgroups:
            raise FileNotFoundError(path)
        return io.StringIO(f"0::{cgroups[int(m[1])]}\n")

    def readlink(path):
        pid = int(path.split("/")[2])
        if pid not in exes:
            raise PermissionError(path)
        return exes[pid]
    monkeypatch.setattr(ai, "open", fake_open, raising=False)
    monkeypatch.setattr(ai, "os", Proxy(os, readlink=readlink))


APP_SLICE = "/user.slice/user-1000.slice/user@1000.service/app.slice/"


def test_press_only_from_the_button_or_the_phone(ai, monkeypatch):
    monkeypatch.setattr(ai, "SESSION", OwnerBus({}, {":1.20": 20, ":1.21": 21, ":1.22": 22, ":1.23": 23, ":1.24": 24}))
    proc_of(ai, monkeypatch, {20: APP_SLICE + "app-plinius\\x2dassist@autostart.service", 21: APP_SLICE + "app-gnome-org.example.Spy-9.scope",
                              22: "/user.slice/user-1000.slice/session-2.scope", 24: APP_SLICE + "app-x.scope"},
            {20: "/usr/bin/plinius-assist (deleted)", 21: "/usr/bin/python3", 22: "/usr/bin/bash"})
    assert ai.from_button(":1.20") is True     # the button, updated while it runs
    assert ai.from_button(":1.21") is False    # an app
    assert ai.from_button(":1.22") is True     # a login shell: outside the apps
    assert ai.from_button(":1.23") is False    # its process has gone
    assert ai.from_button(":1.24") is False    # an app whose program cannot be read
    assert ai.from_button(":1.99") is False    # not on the bus
    assert ai.from_button(None) is False


def test_headset_press_only_from_wireplumber(monkeypatch, tmp_path):
    ai = load(monkeypatch, tmp_path)  # without the fixture's stand-in for from_unit
    me = os.getuid()
    monkeypatch.setattr(ai, "SESSION", OwnerBus({}, {":1.7": 7, ":1.8": 8, ":1.9": 9}))
    proc_of(ai, monkeypatch, {7: f"/user.slice/user-{me}.slice/user@{me}.service/session.slice/wireplumber.service",
                              8: f"/user.slice/user-{me}.slice/user@{me}.service/app.slice/app-x.scope",
                              9: "/system.slice/wireplumber.service"}, {})
    assert ai.from_unit(":1.7", ai.HANDSFREE_UNITS) is True
    assert ai.from_unit(":1.8", ai.HANDSFREE_UNITS) is False
    assert ai.from_unit(":1.9", ai.HANDSFREE_UNITS) is False  # not this account's
    assert ai.from_unit(None, ai.HANDSFREE_UNITS) is False
    started = []
    monkeypatch.setattr(ai, "start_round", lambda **k: started.append(k))
    monkeypatch.setattr(ai, "log", lambda e: None)
    ai.on_voice_recognition(None, ":1.8", "/org/plinius/HandsFree1", "org.plinius.HandsFree1", "VoiceRecognition",
                            GLib.Variant("(sb)", ("00:11:22:33:44:55", True)), None)
    assert started == []


@pytest.mark.parametrize("text, yes", [
    ("Ja", True), ("Ja.", True), ("Ja, bitte.", True), ("Ja, mach das", True), ("Okay", True), ("Klar!", True),
    ("Yeah.", True), ("Yes, please", True), ("Sure, go ahead", True), ("Oui, d'accord", True), ("Vas-y", True),
    ("Sí, claro", True), ("De acuerdo", True), ("Hazlo", True), ("Gerne", True),
    ("", False), ("Nein", False), ("Ja nein", False), ("Nicht ok", False), ("Bitte", False),
    # A yes inside a longer sentence: someone talking nearby, a song
    ("Klar, dass der Zug wieder zu spät ist", False), ("Ok, ich komme gleich", False),
    ("ja ja ja ja ja", False), ("Mach das Licht aus", False),
])
def test_a_yes_is_an_answer_of_its_own(ai, text, yes):
    assert ai.is_yes(text) is yes


@pytest.mark.parametrize("intent, is_locked, logged_text", [
    ("time", False, True), ("setting", False, True), ("timer", False, True),
    ("time", True, False),                       # nothing of what is heard on the locked phone
    ("question", False, False), ("translate", False, False), ("music", False, False), ("weather", False, False),
    ("contact", False, False), ("other", False, False),
])
def test_only_requests_to_the_phone_itself_are_logged_with_their_words(ai, dialog, intent, is_locked, logged_text):
    _said, _rounds, logged = dialog
    r = ai.Round()
    r.prefs, r.locked, r.raw2 = dict(ai.PREFS), is_locked, "raw"
    r.error = "ValueError: Anna Weber"
    r.reply("Wie spät ist es?", intent, "-", False, "de", "Zehn Uhr.")
    entry = logged[-1]
    assert ("text" in entry and "reply" in entry) is logged_text
    assert (entry["stage2"] == "raw") is logged_text
    assert entry["error"] == ("ValueError: Anna Weber" if logged_text else "ValueError")


def test_no_open_microphone_after_an_answer_on_the_locked_phone(ai, dialog, monkeypatch):
    said, _rounds, logged = dialog
    monkeypatch.setattr(ai, "locked", lambda: True)  # the lock screen allows the assistant (default)
    monkeypatch.setattr(ai, "llm", lambda *a, **k: "time - casual de")
    r = ai.CURRENT = ai.Round()
    r.handle("Wie spät ist es?")
    (text, then), = said
    assert then is None and "listen" not in logged[-1] and ai.CURRENT is None
    # A question it asks still waits for its answer
    r = ai.CURRENT = ai.Round()
    r.prefs, r.locked, r.listen = dict(ai.PREFS), True, ai.FOLLOW_ASK
    r.reply("x", "alarm", "-", False, "de", "Welcher Wecker?")
    assert said[-1][1] is not None and logged[-1]["listen"] == ai.FOLLOW_ASK


def test_a_reply_outside_a_request_asks_the_lock_screen(ai, dialog, monkeypatch):
    _said, _rounds, logged = dialog
    monkeypatch.setattr(ai, "locked", lambda: True)
    r = ai.Round()
    r.prefs = dict(ai.PREFS)
    r.reply("Wie spät ist es?", "time", "-", False, "de", "Zehn Uhr.")  # an emergency's or a ringing call's path
    assert "text" not in logged[-1] and "listen" not in logged[-1]


def test_music_down_whenever_the_microphone_opens(ai, bus):
    _session, _owned, calls, *_ = bus
    for kind in ("command", "follow", "confirm"):
        calls.clear()
        ai.Round(kind, ai.Confirm("Anrufen?", lambda: None) if kind == "confirm" else None)
        assert calls[:2] == ["duck", "Start"]


def test_the_model_through_a_missing_socket(ai, monkeypatch, tmp_path):
    monkeypatch.setattr(ai, "LLM_SOCKET", str(tmp_path / "none.sock"))
    with pytest.raises(OSError):
        ai.llm("system", "Wie spät ist es")


# --- calendar: weeks, months, spans, times of day, titles ------------------------------------------------------
SAT, WED = datetime.date(2026, 12, 12), datetime.date(2026, 12, 16)
D = datetime.date


@pytest.mark.parametrize("text, today, first, days", [
    ("Wie viele Termine habe ich nächste Woche", SAT, D(2026, 12, 14), 7),  # a week runs Monday to Sunday
    ("Die Anzahl der Termine nächster Woche.", SAT, D(2026, 12, 14), 7),     # heard so on the phone
    ("habe ich in der nächsten Woche was", WED, D(2026, 12, 21), 7),
    ("kommende Woche", WED, D(2026, 12, 21), 7), ("übernächste Woche", SAT, D(2026, 12, 21), 7),
    ("diese Woche", WED, WED, 5), ("Montag nächste Woche", WED, D(2026, 12, 21), 1),
    ("nächste Woche am Freitag", SAT, D(2026, 12, 18), 1), ("diese Woche Freitag", WED, D(2026, 12, 18), 1),
    ("übernächsten Freitag", WED, D(2026, 12, 25), 1),
    ("nächstes Wochenende", WED, D(2026, 12, 19), 2), ("nächstes Wochenende", SAT, D(2026, 12, 19), 2),
    ("diesen Monat", SAT, SAT, 20), ("im Dezember", SAT, SAT, 20), ("nächsten Monat", SAT, D(2027, 1, 1), 31),
    ("übernächsten Monat", SAT, D(2027, 2, 1), 28), ("im Januar", SAT, D(2027, 1, 1), 31),
    ("im März", SAT, D(2027, 3, 1), 31), ("in den nächsten drei Tagen", SAT, SAT, 3),
    ("die nächsten 2 Wochen", SAT, SAT, 14), ("bis Freitag", SAT, SAT, 7), ("von Montag bis Mittwoch", SAT, D(2026, 12, 14), 3),
    ("bis Ende des Monats", SAT, SAT, 20), ("bis morgen", SAT, SAT, 2), ("bis zum 20.", SAT, SAT, 9),
    ("bis Ende der Woche", WED, WED, 5),
    ("next week", SAT, D(2026, 12, 14), 7), ("the week after next", SAT, D(2026, 12, 21), 7),
    ("next month", SAT, D(2027, 1, 1), 31), ("in March", SAT, D(2027, 3, 1), 31), ("the next 5 days", SAT, SAT, 5),
    ("until Friday", SAT, SAT, 7), ("monday next week", SAT, D(2026, 12, 14), 1),
    ("la semaine prochaine", SAT, D(2026, 12, 14), 7), ("le mois prochain", SAT, D(2027, 1, 1), 31),
    ("en janvier", SAT, D(2027, 1, 1), 31), ("les 3 prochains jours", SAT, SAT, 3), ("jusqu'à vendredi", SAT, SAT, 7),
    ("la semana que viene", SAT, D(2026, 12, 14), 7), ("el mes que viene", SAT, D(2027, 1, 1), 31),
    ("en enero", SAT, D(2027, 1, 1), 31), ("los próximos 3 días", SAT, SAT, 3), ("hasta el viernes", SAT, SAT, 7),
])
def test_spans(ai, text, today, first, days):
    assert ai.parse_day(text, today) == (first, days)


@pytest.mark.parametrize("text", ["bis wann geht das", "um 9 bis 10 Uhr", "die nächsten Tage", "in vielen Wochen"])
def test_no_span_in_it(ai, text):
    assert ai.parse_day(text, SAT) is None


@pytest.mark.parametrize("day, lang, words", [
    ((D(2026, 12, 14), 7), "de", "nächste Woche"), ((D(2026, 12, 21), 7), "de", "übernächste Woche"),
    ((D(2026, 12, 14), 7), "en", "next week"), ((D(2026, 12, 21), 7), "fr", "dans deux semaines"),
    ((D(2026, 12, 14), 7), "es", "la semana que viene"),
    ((SAT, 2), "de", "am Wochenende"), ((D(2026, 12, 19), 2), "de", "nächstes Wochenende"),
    ((D(2026, 12, 19), 2), "en", "next weekend"), ((SAT, 2), "fr", "ce week-end"),
    ((D(2027, 1, 1), 31), "de", "im Januar"), ((D(2027, 1, 1), 31), "en", "in January"),
    ((D(2027, 1, 1), 31), "fr", "en janvier"), ((D(2027, 1, 1), 31), "es", "en enero"), ((SAT, 20), "de", "im Dezember"),
    ((SAT, 7), "de", "bis Freitag, 18. Dezember"), ((SAT, 7), "en", "until Friday, December 18"),
    ((SAT, 7), "fr", "jusqu'au vendredi 18 décembre"), ((SAT, 7), "es", "hasta el viernes 18 de diciembre"),
    ((D(2026, 12, 15), 3), "de", "von Dienstag, 15. Dezember bis Donnerstag, 17. Dezember"),
    ((D(2026, 12, 15), 3), "en", "from Tuesday, December 15 to Thursday, December 17"),
    ((D(2026, 12, 15), 3), "fr", "du mardi 15 décembre au jeudi 17 décembre"),
    ((D(2026, 12, 15), 3), "es", "del martes 15 de diciembre al jueves 17 de diciembre"),
    ((D(2026, 12, 13), 3), "de", "von morgen bis Dienstag, 15. Dezember"),
    ((D(2026, 12, 13), 3), "fr", "de demain au mardi 15 décembre"),
    ((D(2026, 12, 13), 3), "es", "desde mañana hasta el martes 15 de diciembre"),
    ((SAT, 3), "de", "bis übermorgen"), ((SAT, 3), "fr", "jusqu'à après-demain"),
    ((SAT, 4), "fr", "jusqu'au mardi 15 décembre"), ((SAT, 4), "es", "hasta el martes 15 de diciembre"),
])
def test_say_span(ai, day, lang, words):
    assert ai.say_span(day, lang, SAT) == words


def test_say_span_this_week(ai):
    assert ai.say_span((WED, 5), "de", WED) == "diese Woche" and ai.say_span((WED, 5), "es", WED) == "esta semana"
    assert ai.say_span((WED, 1), "de", WED) == "heute"


@pytest.mark.parametrize("day, k, lang, words", [
    (SAT, 3, "de", "heute Abend"), (D(2026, 12, 13), 0, "de", "morgen Vormittag"),
    (D(2026, 12, 18), 3, "de", "am Freitagabend, 18. Dezember"), (SAT, 3, "en", "this evening"),
    (D(2026, 12, 13), 3, "en", "tomorrow evening"), (D(2026, 12, 13), 1, "en", "tomorrow at noon"),
    (D(2026, 12, 18), 2, "en", "on Friday, December 18 in the afternoon"), (SAT, 2, "fr", "cet après-midi"),
    (D(2026, 12, 13), 0, "fr", "demain matin"), (D(2026, 12, 18), 3, "fr", "le vendredi 18 décembre au soir"),
    (SAT, 3, "es", "esta noche"), (D(2026, 12, 18), 0, "es", "el viernes 18 de diciembre por la mañana"),
])
def test_say_part(ai, day, k, lang, words):
    assert ai.say_part(day, k, lang, SAT) == words


NEXT_MON = TODAY - datetime.timedelta(TODAY.weekday()) + datetime.timedelta(7)


def on(day, h, m=0):
    return datetime.datetime(day.year, day.month, day.day, h, m).astimezone()


@pytest.fixture
def week(ai, monkeypatch):
    """Next week a doctor on Friday at 13:50, the week after a dentist on Monday at 9 and a workshop on Wednesday."""
    fri, mon2, wed2 = NEXT_MON + datetime.timedelta(4), NEXT_MON + datetime.timedelta(7), NEXT_MON + datetime.timedelta(9)
    evs = [ai.Event(on(fri, 13, 50), False, "Hausarzt", on(fri, 14, 50)),
           ai.Event(on(mon2, 9), False, "Zahnarzt", on(mon2, 10), "Praxis Beispiel"),
           ai.Event(on(wed2, 15), False, "Workshop", on(wed2, 17))]
    monkeypatch.setattr(ai, "events", lambda s, e: [x for x in evs if s <= x.start < e])
    ai.forget()
    return evs


def say(ai, evs, lang="de"):
    return ai.say_dated(evs, lang, TODAY)


def calendar(ai, monkeypatch, text, raw, f=False, lang="de"):
    monkeypatch.setattr(ai, "llm", lambda *a, **k: raw)
    return ai.do_calendar(text, f, lang, Rnd())


@pytest.mark.parametrize("text, raw", [
    ("Wie viele Termine habe ich nächste Woche?", "list | nächste Woche | -"),
    ("Die Anzahl der Termine nächster Woche.", "list | nächster Woche | -"),
    ("Was steht nächste Woche an?", "list | nächste Woche | Termine"),        # "Termine" is no title
    ("Was steht nächste Woche an?", "list | nächste Woche | Arbeit"),         # nor one that was not said
    ("Wieviele Termine habe ich nächste Woche?", "next | nächste Woche | -"),  # counted, not the first only
])
def test_next_week_is_monday_to_sunday(ai, week, monkeypatch, text, raw):
    assert calendar(ai, monkeypatch, text, raw) == f"Nächste Woche hast du einen Termin: {say(ai, week[:1])}."


def test_spans_answered(ai, week, monkeypatch):
    assert calendar(ai, monkeypatch, "Habe ich übernächste Woche einen Termin?", "list | übernächste Woche | -") == \
        f"Ja, übernächste Woche hast du 2 Termine: {say(ai, week[1:])}."
    assert calendar(ai, monkeypatch, "Habe ich nächste Woche einen Arzttermin?", "list | nächste Woche | Arzttermin") == \
        f"Ja, nächste Woche hast du einen Termin: {say(ai, week[:1])}."
    assert calendar(ai, monkeypatch, "Habe ich nächste Woche Zahnarzt?", "list | nächste Woche | Zahnarzt", f=True) == \
        "Nein, nächste Woche finde ich nichts zu Zahnarzt."
    assert calendar(ai, monkeypatch, "Habe ich nächste Woche Zeit?", "list | nächste Woche | -") == \
        f"Nächste Woche hast du einen Termin: {say(ai, week[:1])}."
    assert calendar(ai, monkeypatch, "Do I have anything next week?", "list | next week | -", lang="en") == \
        f"Yes, next week you have one event: {say(ai, week[:1], 'en')}."
    assert calendar(ai, monkeypatch, "¿Cuántas citas tengo la semana que viene?", "list | la semana que viene | -",
                    lang="es") == f"La semana que viene tienes una cita: {say(ai, week[:1], 'es')}."
    assert calendar(ai, monkeypatch, "Combien de rendez-vous la semaine prochaine ?", "list | la semaine prochaine | -",
                    lang="fr") == f"La semaine prochaine, vous avez un rendez-vous : {say(ai, week[:1], 'fr')}."


def test_an_empty_span_and_one_not_understood(ai, week, monkeypatch):
    third = NEXT_MON + datetime.timedelta(14)
    assert calendar(ai, monkeypatch, "Was ist in drei Wochen los?", f"list | {third:%d.%m.} bis {third + datetime.timedelta(6):%d.%m.} | -",
                    f=True).endswith("haben Sie keine Termine.")
    rnd = Rnd()
    monkeypatch.setattr(ai, "llm", lambda *a, **k: "list | dieses Jahr | -")
    month = ai.MONTHS["de"][TODAY.month % 12]
    assert ai.do_calendar("Wie viele Termine habe ich dieses Jahr?", False, "de", rnd) == \
        f"Welchen Zeitraum meinst du? Zum Beispiel diese Woche, nächste Woche oder im {month}."
    assert rnd.listen == ai.FOLLOW_ASK


def test_by_title(ai, week, monkeypatch):
    assert calendar(ai, monkeypatch, "Wann ist der Zahnarzt?", "list | - | Zahnarzt") == ai.say_one(week[1], "de")
    assert calendar(ai, monkeypatch, "Wann ist mein nächster Zahnarzttermin?", "next | - | Zahnarzttermin") == \
        ai.say_one(week[1], "de")
    assert calendar(ai, monkeypatch, "Wann ist der Steuerberater?", "list | - | Steuerberater") == \
        "In den nächsten zwölf Monaten find ich nichts zu Steuerberater."
    assert calendar(ai, monkeypatch, "When is the dentist?", "next | - | dentist", lang="en") == \
        "Nothing about dentist in the next twelve months."
    reply, _ = ask(ai, "Wo ist das?")  # the one found can be asked about
    assert reply is None or "dentist" not in reply
    calendar(ai, monkeypatch, "Wann ist der Zahnarzt?", "list | - | Zahnarzt")
    assert ask(ai, "Wo ist das?")[0] == "Zahnarzt: Praxis Beispiel."


def test_first_and_last_of_a_span(ai, week, monkeypatch):
    assert calendar(ai, monkeypatch, "Wann ist mein erster Termin übernächste Woche?", "next | übernächste Woche | -") == \
        ai.say_one(week[1], "de")
    assert ai.context().focus == 0
    assert calendar(ai, monkeypatch, "Was ist mein letzter Termin übernächste Woche?", "next | übernächste Woche | -") == \
        ai.say_one(week[2], "de")
    assert ask(ai, "Und davor?")[0] == ai.say_one(week[1], "de")[:-1] + ", Praxis Beispiel."
    assert ask(ai, "Und davor?")[0] == "Davor nichts."
    empty = TODAY + datetime.timedelta(40)  # nothing that day: said as for a list
    assert calendar(ai, monkeypatch, "Wann ist mein erster Termin dann?", f"next | {empty:%d.%m.%Y} | -") == \
        f"{ai.upper_first(ai.say_day(empty, 'de', TODAY))} hast du nichts vor."


def test_at_a_time(ai, week, monkeypatch):
    fri = NEXT_MON + datetime.timedelta(4)
    day = ai.say_day(fri, "de", TODAY)
    assert calendar(ai, monkeypatch, "Was ist am Freitag nächste Woche um 14 Uhr?", "list | Freitag nächste Woche um 14 Uhr | -") == \
        f"{ai.upper_first(day)} um 13:50 Uhr Hausarzt."
    assert calendar(ai, monkeypatch, "Habe ich am Freitag nächste Woche um 16 Uhr Zeit?", "list | Freitag nächste Woche um 16 Uhr | -") == \
        f"Ja, {day} um 16 Uhr hast du nichts vor."
    assert calendar(ai, monkeypatch, "Bin ich am Freitag nächste Woche um 14 Uhr frei?", "list | Freitag nächste Woche um 14 Uhr | -",
                    f=True) == f"Nein, {day} um 13:50 Uhr Hausarzt."
    assert calendar(ai, monkeypatch, "Habe ich am Freitag nächste Woche um 9 einen Termin?", "list | Freitag nächste Woche um 9 | -") == \
        f"Nein, {day} um 9 Uhr hast du nichts vor."
    assert calendar(ai, monkeypatch, "Habe ich am Freitag nächste Woche um 13 Uhr einen Termin?", "list | Freitag nächste Woche um 13 Uhr | -") == \
        f"Ja, {day} um 13:50 Uhr Hausarzt."  # in the hour from 13
    assert calendar(ai, monkeypatch, "Habe ich am Freitag nächste Woche um 15 Uhr einen Termin?", "list | Freitag nächste Woche um 15 Uhr | -") == \
        f"Nein, {day} um 15 Uhr hast du nichts vor."  # it ended at 14:50
    assert calendar(ai, monkeypatch, "Is anything on Friday next week at 2 pm?", "list | Friday next week at 2 pm | -", lang="en") == \
        f"Yes, {ai.say_day(fri, 'en', TODAY)} at 1:50 pm Hausarzt."
    assert calendar(ai, monkeypatch, "What is on Friday next week at 5 pm?", "list | Friday next week at 5 pm | -", lang="en") == \
        f"Nothing {ai.say_day(fri, 'en', TODAY)} at 5 pm."
    assert ask(ai, "Und um 14 Uhr?")[0] == f"{ai.upper_first(day)} um 13:50 Uhr Hausarzt."


@pytest.fixture
def today_evs(ai, monkeypatch):
    now = datetime.datetime(TODAY.year, TODAY.month, TODAY.day, 12).astimezone()
    monkeypatch.setattr(ai, "clock_now", lambda: now)
    evs = [ai.Event(at(8), False, "Frühstück", at(9)), ai.Event(at(14), False, "Arbeit", at(16)),
           ai.Event(at(19, 30), False, "Kino", at(22)), ai.Event(at(0), True, "Geburtstag", at(0, day=1))]
    monkeypatch.setattr(ai, "events", lambda s, e: sorted((x for x in evs if s <= x.start < e), key=lambda x: x.start))
    ai.forget()
    return evs


@pytest.mark.parametrize("text, raw, reply", [
    ("Was habe ich heute Abend vor?", "list | heute Abend | -", "Heute Abend: um 19:30 Uhr Kino."),
    ("Was ist heute Vormittag?", "list | heute Vormittag | -", "Heute Vormittag: um 8 Uhr Frühstück."),
    ("Habe ich heute Nachmittag einen Termin?", "list | heute Nachmittag | -", "Ja, um 14 Uhr."),
    ("Was steht heute noch an?", "list | heute | -",
     "Heute: ganztägig Geburtstag, um 14 Uhr Arbeit und um 19:30 Uhr Kino."),
    ("Wie viele Termine habe ich heute noch?", "list | heute | -",
     "Heute hast du 3 Termine: ganztägig Geburtstag, um 14 Uhr Arbeit und um 19:30 Uhr Kino."),
    ("Habe ich heute Mittag Zeit?", "list | heute Mittag | -", "Ja, heute Mittag hast du nichts vor."),
])
def test_parts_of_the_day_and_what_is_left(ai, today_evs, monkeypatch, text, raw, reply):
    assert calendar(ai, monkeypatch, text, raw) == reply


def test_part_of_the_day_in_other_languages(ai, today_evs, monkeypatch):
    assert calendar(ai, monkeypatch, "What do I have this evening?", "list | this evening | -", lang="en") == \
        "This evening: at 7:30 pm Kino."
    assert calendar(ai, monkeypatch, "Qu'est-ce que j'ai ce soir ?", "list | ce soir | -", lang="fr") == \
        f"Ce soir : {ai.say_events(today_evs[2:3], 'fr', TODAY)}."
    assert calendar(ai, monkeypatch, "¿Qué tengo esta noche?", "list | esta noche | -", lang="es").startswith("Esta noche: ")


# --- calendar: follow-ups over a span ---------------------------------------------------------------------------
def test_which_one_on_a_day_of_the_week_listed(ai, week, monkeypatch):
    calendar(ai, monkeypatch, "Was steht übernächste Woche an?", "list | übernächste Woche | -")
    # "am Montag" is the Monday of the week listed, not the coming one
    reply, _ = ask(ai, "Welcher Termin war das am Montag um 9 Uhr?")
    assert reply == f"{ai.upper_first(ai.say_day(week[1].start.date(), 'de', TODAY))} um 9 Uhr Zahnarzt, Praxis Beispiel."
    assert ask(ai, "Was ist am Mittwoch?")[0] == f"{ai.upper_first(ai.say_day(week[2].start.date(), 'de', TODAY))} um 15 Uhr Workshop."
    assert ask(ai, "Und am Montag?")[0] == f"{ai.upper_first(ai.say_day(week[1].start.date(), 'de', TODAY))}: um 9 Uhr Zahnarzt."
    assert ask(ai, "Und nächste Woche?")[0] == f"Nächste Woche hast du einen Termin: {say(ai, week[:1])}."


def test_after_goes_past_the_list(ai, week, monkeypatch):
    calendar(ai, monkeypatch, "Was steht nächste Woche an?", "list | nächste Woche | -")
    reply, _ = ask(ai, "Welcher Termin kommt danach?")
    assert reply == f"{ai.upper_first(ai.say_day(week[1].start.date(), 'de', TODAY))} um 9 Uhr Zahnarzt, Praxis Beispiel."
    assert ask(ai, "Und dann?")[0] == f"{ai.upper_first(ai.say_day(week[2].start.date(), 'de', TODAY))} um 15 Uhr Workshop."
    assert ask(ai, "Und danach?")[0] == "Danach nichts mehr."
    assert ask(ai, "Und davor?")[0] == f"{ai.upper_first(ai.say_day(week[1].start.date(), 'de', TODAY))} um 9 Uhr Zahnarzt, Praxis Beispiel."


def test_a_day_or_time_not_in_the_span_is_a_new_request(ai, week, monkeypatch):
    calendar(ai, monkeypatch, "Was steht übernächste Woche an?", "list | übernächste Woche | -")
    assert ask(ai, "Was war am Montag um 11 Uhr?")[0] is None  # nothing listed then: asked anew
    ai.calendar_list((NEXT_MON + datetime.timedelta(7), 3), False, "de", Rnd())  # Monday to Wednesday
    assert ask(ai, "Was ist am Freitag?")[0] is None
    rest = ai.say_span((TODAY, 7 - TODAY.weekday()), "de", TODAY)  # "diese Woche", "am Wochenende" on a Saturday
    assert ask(ai, "Und bis Ende der Woche?")[0] == f"{ai.upper_first(rest)} hast du nichts vor."


# --- calendar: what Gemma made of real sentences on the phone ----------------------------------------------------
@pytest.mark.parametrize("text, model, intent", [
    ("Was ist am Freitag um 14 Uhr?", "time", "calendar"), ("Habe ich morgen um 10 Uhr Zeit?", "question", "calendar"),
    ("Bin ich am Freitag um 15 Uhr frei?", "question", "calendar"), ("Habe ich morgen frei?", "question", "calendar"),
    ("Wann habe ich wieder Hausarzt?", "question", "calendar"),
    ("Wann ist der nächste Zahnarzttermin?", "question", "calendar"),
    ("Do I have time tomorrow at 10?", "question", "calendar"), ("¿Qué tengo el viernes a las tres?", "other", "calendar"),
    ("Hast du heute Zeit für mich?", "question", "question"), ("Wann ist Ostern?", "question", "question"),
    ("Was ist um 14 Uhr?", "time", "time"), ("Wie spät ist es?", "time", "time"),
])
def test_schedule_questions_go_to_the_calendar(ai, text, model, intent):
    assert ai.rules(text, model) == intent


@pytest.mark.parametrize("text, raw", [
    ("Die Anzahl der Termine nächster Woche.", "list | nächster Woche | Die Anzahl der Termine"),
    ("Wieviele Termine habe ich nächste Woche?", "list | nächste Woche | Termine"),
])
def test_question_words_are_no_title(ai, week, monkeypatch, text, raw):
    assert calendar(ai, monkeypatch, text, raw) == f"Nächste Woche hast du einen Termin: {say(ai, week[:1])}."


def test_what_gemma_gave(ai, week, monkeypatch):
    # "add" for questions: no event is added, the one asked for is said
    assert calendar(ai, monkeypatch, "Wann ist mein erster Termin übernächste Woche?",
                    "add | übernächste Woche | erster Termin") == ai.say_one(week[1], "de")
    assert calendar(ai, monkeypatch, "Wann habe ich wieder Zahnarzt?", "add | wieder Zahnarzt | Zahnarzt") == \
        ai.say_one(week[1], "de")
    # "bis" dropped by the model: the sentence's span is the wider one
    fri = NEXT_MON + datetime.timedelta(4)
    span = ai.say_span((TODAY, (fri - TODAY).days + 1), "de", TODAY)
    assert calendar(ai, monkeypatch, "Habe ich bis Freitag nächste Woche noch was?", "list | Freitag | -") == \
        f"Ja, {span} hast du einen Termin: {say(ai, week[:1])}."


# --- the first day of the week, from Settings › Region › Formats -------------------------------------------------
def test_weeks_start_on_sunday_in_the_us(ai, monkeypatch):
    monkeypatch.setattr(ai, "first_weekday", lambda: 6)
    assert ai.parse_day("next week", SAT) == (D(2026, 12, 13), 7)       # Sunday to Saturday
    assert ai.parse_day("this week", WED) == (WED, 4)
    assert ai.parse_day("monday next week", SAT) == (D(2026, 12, 14), 1)
    assert ai.parse_day("sunday next week", SAT) == (D(2026, 12, 13), 1)
    assert ai.say_span((D(2026, 12, 13), 7), "en", SAT) == "next week"


@pytest.mark.parametrize("region, env, week, first", [
    ("de_DE.UTF-8", {}, ("2", "19971130"), 0), ("", {"LANG": "en_US.UTF-8"}, ("1", "19971130"), 6),
    ("", {"LC_TIME": "ar_EG.UTF-8"}, ("7", "19971130"), 5), ("xx_YY", {}, None, 0), ("C.UTF-8", {}, ("7", "19971130"), 0),
])
def test_first_weekday_follows_the_formats(tmp_path, monkeypatch, region, env, week, first):
    ai = load(monkeypatch, tmp_path)
    for k in ("LC_ALL", "LC_TIME", "LANG"):
        monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(ai, "gset", lambda schema, key: region)
    monkeypatch.setattr(ai.Gio, "SettingsSchemaSource", types.SimpleNamespace(
        get_default=lambda: types.SimpleNamespace(lookup=lambda schema, rec: schema == ai.LOCALE_SCHEMA)))
    asked = []
    monkeypatch.setattr(ai, "locale_week", lambda name: asked.append(name) or week)
    assert ai.first_weekday() == first
    assert ai.first_weekday() == first and len(asked) <= 1  # asked once per locale
    assert ai.formats_locale() == (region or next(iter(env.values()), "C"))


def test_formats_without_the_schema(tmp_path, monkeypatch):
    ai = load(monkeypatch, tmp_path)
    monkeypatch.setattr(ai.Gio, "SettingsSchemaSource", types.SimpleNamespace(get_default=lambda: None))
    for k in ("LC_ALL", "LC_TIME", "LANG"):
        monkeypatch.delenv(k, raising=False)
    assert ai.formats_locale() == "C"


def test_locale_week_asks_glibc(tmp_path, monkeypatch):
    ai = load(monkeypatch, tmp_path)
    runs = []

    def run(argv, **kw):
        runs.append((argv, kw["env"]["LC_ALL"]))
        return types.SimpleNamespace(returncode=0, stdout=out[0], stderr=err[0])
    out, err = ["first_weekday=2\nweek-1stday=19971130\n"], [""]
    monkeypatch.setattr(ai.subprocess, "run", run)
    assert ai.locale_week("de_DE.UTF-8") == ("2", "19971130")
    assert runs[-1] == (["locale", "-k", "first_weekday", "week-1stday"], "de_DE.UTF-8")
    err[0] = "locale: Cannot set LC_ALL to default locale"  # not installed
    assert ai.locale_week("xx_YY") is None
    out[0], err[0] = "first_weekday=2\n", ""
    assert ai.locale_week("de_DE") is None

    def broken(*a, **k):
        raise OSError("no locale")
    monkeypatch.setattr(ai.subprocess, "run", broken)
    assert ai.locale_week("de_DE") is None

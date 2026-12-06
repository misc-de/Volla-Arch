# plinius-ai: the voice assistant (prototype 2) and its units. The Evolution namespaces and the
# session bus are faked; nothing talks to a bus, a device or the language model.

import configparser
import datetime
import io
import json
import re
import sqlite3

import pytest
from gi.repository import Gio, GLib

from conftest import PKG
from desktop_fakes import Proxy, Stub, load_gui

DIR = PKG / "plinius-ai"
SCRIPT = DIR / "plinius-ai-assistant.py"
EVOLUTION = ("EDataServer", "EBook", "EBookContacts", "ECal", "ICalGLib")


def load(monkeypatch, tmp_path, state=True):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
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


# --- the assistant button ------------------------------------------------------------------------------------
def write_input(sysfs, event, name):
    d = sysfs / event / "device"
    d.mkdir(parents=True)
    (d / "name").write_text(name + "\n")


def test_key_device_is_gpio_keys_whatever_its_number(ai, tmp_path):
    sysfs = tmp_path / "sys"
    write_input(sysfs, "event0", "mtk-pmic-keys")
    write_input(sysfs, "event3", "gpio-keys")
    write_input(sysfs, "event5", "NVTCapacitiveTouchScreen")
    assert ai.key_device(str(sysfs), "/dev/input") == "/dev/input/event3"


def test_key_device_missing_ends_the_service(ai, tmp_path):
    write_input(tmp_path / "sys", "event0", "mtk-pmic-keys")
    with pytest.raises(SystemExit, match="gpio-keys"):
        ai.key_device(str(tmp_path / "sys"), "/dev/input")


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

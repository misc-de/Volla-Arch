# plinius-ai: the data the assistant may use, set in GNOME Settings > Assistant > Access to Your Data (data-access in
# org.plinius.ai). An area switched off is neither read nor used: the request says where it is switched off,
# "Gibt's was Neues?" names only what is open, a follow-up into an area closed since is a new request. The
# Evolution namespaces, the session bus, the language model and the databases are faked.

import datetime
import types

import pytest
from gi.repository import Gio

from conftest import PKG
from desktop_fakes import FakeGLib, Proxy, Stub, load_gui

DIR = PKG / "plinius-ai"
SCRIPT = DIR / "plinius-ai-assistant.py"
EVOLUTION = ("EDataServer", "EBook", "EBookContacts", "ECal", "ICalGLib")
ALL = ["contacts", "calls", "messages", "email", "calendar", "notifications", "media", "files"]

ANNA = ("Anna Beispiel", [("FN", "", "Anna Beispiel"), ("TEL", "CELL", "+491701234567")])
TOM = ("Tom Muster", [("FN", "", "Tom Muster"), ("TEL", "CELL", "+4930555123")])


@pytest.fixture
def ai(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    mod = load_gui(SCRIPT, "plinius_ai_assistant", fakes=EVOLUTION, Gio=Proxy(Gio, bus_get_sync=lambda *a: Stub()))
    mod.first_weekday = lambda: 0  # weeks from Monday, whatever this computer's formats
    mod.forget()
    return mod


def without(ai, *areas):
    """The areas of this request, as handle() takes them from data-access."""
    ai.ACCESS = set(ALL) - set(areas)


class Rnd:
    def __init__(self):
        self.raw2, self.error = None, None
        self.silent, self.listen = False, 0


def test_the_areas_are_all_open_by_default(ai):
    assert list(ai.AREAS) == ALL and ai.ACCESS == set(ALL) and ai.PREFS["data-access"] == ALL
    assert set(ai.INTENT_AREA.values()) | set(ai.CONTEXT_AREA.values()) <= set(ai.AREAS)
    for lang in ("de", "en", "fr"):
        assert set(ai.AREA_NAMES[lang]) == set(ai.AREAS)


@pytest.mark.parametrize("area, f, lang, said", [
    ("contacts", False, "de", "Kein Zugriff auf Kontakte erlaubt."),
    ("calendar", True, "de", "Kein Zugriff auf den Kalender erlaubt."),
    ("email", False, "en", "No access to email allowed."),
    ("media", True, "fr", "Accès à la musique et aux podcasts non autorisé."),
    ("calls", False, "es", "No tengo permitido el acceso a las llamadas."),
    ("calls", False, "it", "No access to calls allowed."),  # the assistant's fallback: English
])
def test_no_access_says_where_it_is_switched_off(ai, area, f, lang, said):
    assert ai.no_access(area, f, lang) == said


# --- a request into an area switched off -------------------------------------------------------------------
@pytest.fixture
def dialog(ai, monkeypatch):
    said, logged, asked = [], [], []
    monkeypatch.setattr(ai, "GLib", FakeGLib())
    monkeypatch.setattr(ai, "locked", lambda: False)
    monkeypatch.setattr(ai, "feedback", lambda e: None)
    monkeypatch.setattr(ai, "log", logged.append)
    monkeypatch.setattr(ai, "speak", lambda text, lang, then=None: said.append(text))
    monkeypatch.setattr(ai, "duck", lambda: None)
    monkeypatch.setattr(ai, "default_source", lambda: "hal_input")
    access = {"data-access": list(ALL)}
    monkeypatch.setattr(ai, "prefs", lambda: dict(ai.PREFS, **access))
    stage1 = {"answer": "other - casual de"}

    def llm(system, text, grammar=None, n=16, temp=0.0):
        asked.append(system)
        assert system == ai.S1, "an area switched off never gets to its second stage"
        return stage1["answer"]

    monkeypatch.setattr(ai, "llm", llm)

    def ask(text, intent, areas):
        access["data-access"] = areas
        stage1["answer"] = f"{intent} - casual de"
        r = ai.Round.__new__(ai.Round)
        r.t, r.kind, r.kw, r.listening, r.stopped = {"press": 0.0}, "command", {}, True, False
        r.raw2, r.silent, r.listen = None, False, 0
        r.stop = lambda: None
        ai.CURRENT = r
        r.handle(text)
        return said[-1]

    ai.CURRENT = None
    return types.SimpleNamespace(ask=ask, said=said, logged=logged, asked=asked)


@pytest.mark.parametrize("text, intent, area, said", [
    ("Wie ist die Nummer von Anna?", "contact", "contacts", "Kein Zugriff auf Kontakte erlaubt."),
    ("Ruf Anna an", "call", "calls", "Kein Zugriff auf Anrufe erlaubt."),
    ("Schreib Tom eine Mail, dass das Treffen ausfällt", "email", "email",
     "Kein Zugriff auf E-Mails erlaubt."),
    ("Schick Anna eine SMS: bin unterwegs", "message", "messages",
     "Kein Zugriff auf Nachrichten erlaubt."),
    ("Was steht heute an?", "calendar", "calendar", "Kein Zugriff auf den Kalender erlaubt."),
    ("Such die Datei Rechnung", "files", "files", "Kein Zugriff auf Dateien und Fotos erlaubt."),
])
def test_a_request_into_a_closed_area(ai, dialog, monkeypatch, text, intent, area, said):
    for name in ("do_contact", "do_call", "do_send", "do_calendar", "do_files", "own_files"):
        monkeypatch.setattr(ai, name, lambda *a: pytest.fail("nothing of the area is read"))
    assert dialog.ask(text, intent, [a for a in ALL if a != area]) == said
    assert ai.ACCESS == set(ALL) - {area}
    assert dialog.logged[-1]["intent"] == intent and "text" not in dialog.logged[-1]  # still personal: not logged


def test_other_areas_closed_leave_the_request_alone(ai, dialog, monkeypatch):
    monkeypatch.setattr(ai, "do_calendar", lambda text, f, lang, rnd: "Heute nichts.")
    assert dialog.ask("Was steht heute an?", "calendar", ["calendar"]) == "Heute nichts."
    # What needs no data works with every area closed
    monkeypatch.setattr(ai, "battery", lambda: (80, False))
    assert dialog.ask("Wie voll ist der Akku?", "battery", []) == "80 Prozent."


# --- contacts: no lookup by name ---------------------------------------------------------------------------
def test_no_contact_looked_up(ai, monkeypatch):
    monkeypatch.setattr(ai, "lookup_contacts", lambda name: pytest.fail("the contacts are closed"))
    without(ai, "contacts")
    assert ai.pick_contact("Anna", False, "de") == "Kein Zugriff auf Kontakte erlaubt."
    assert ai.pick_contact("Anna", True, "en", Rnd(), lambda c, r: "ok") == \
        "No access to contacts allowed."
    assert ai.context() is None


def test_a_number_said_as_digits_needs_no_contacts(ai, monkeypatch):
    monkeypatch.setattr(ai, "llm", lambda *a, **k: "any 01234567")
    monkeypatch.setattr(ai, "lookup_contacts", lambda name: pytest.fail("digits are not looked up"))
    without(ai, "contacts")
    reply = ai.do_call("Wähl null eins zwei drei vier fünf sechs sieben", False, "de", Rnd())
    assert isinstance(reply, ai.Confirm) and "0 1 2 3 4 5 6 7" in reply.question


# --- music: Emilia's library, stations, subscriptions and memos -----------------------------------------------
@pytest.mark.parametrize("tool", ["play_any | Nena", "play_station | Radio Bremen", "play_genre | Reggae",
                                  "play_podcast | Lage der Nation", "play_youtube | Wonderwall", "subscriptions | -",
                                  "memo | -"])
def test_emilia_closed(ai, monkeypatch, tool):
    monkeypatch.setattr(ai, "llm", lambda *a, **k: tool)
    monkeypatch.setattr(ai, "locked", lambda: False)
    for name in ("play_by_name", "play_genre", "play_podcast", "play_youtube", "new_in_subscriptions", "start_memo",
                 "directory_station"):
        monkeypatch.setattr(ai, name, lambda *a: pytest.fail("Emilia is not asked"))
    without(ai, "media")
    assert ai.do_music("…", False, "de", Rnd()) == "Kein Zugriff auf Musik und Podcasts erlaubt."


def test_the_player_works_without_media(ai, monkeypatch):
    monkeypatch.setattr(ai, "llm", lambda *a, **k: "next | -")
    monkeypatch.setattr(ai, "locked", lambda: False)
    monkeypatch.setattr(ai, "player", lambda: "Playing")
    monkeypatch.setattr(ai, "DRY", True)
    without(ai, "media")
    rnd = Rnd()
    assert ai.do_music("Nächstes Lied", False, "de", rnd) == "Nächstes." and rnd.silent


# --- news: only the open areas -------------------------------------------------------------------------------
def at_today(h, m=0):
    d = datetime.date.today()
    return datetime.datetime(d.year, d.month, d.day, h, m).astimezone()


@pytest.fixture
def sources(ai, monkeypatch):
    s = {"missed": [("+491701234567", 2), ("+4940777888", 1)], "chats": [(7, "+4930555123", None, 1, 107)],
         "notes": [("org.example.Mail.desktop", "Mail", "Neue Mail von Tom"), ("", "Firefox", "Download fertig.")],
         "events": [ai.Event(at_today(23, 59), False, "Zahnarzt")]}
    book = {ai.tail(ANNA[1][1][2]): ANNA, ai.tail(TOM[1][1][2]): TOM}
    read = []

    def reading(name, value):
        def f(*a):
            read.append(name)
            return value() if callable(value) else s[value]
        return f

    monkeypatch.setattr(ai, "contacts_by_number", reading("contacts", lambda: book))
    monkeypatch.setattr(ai, "missed_calls", reading("calls", "missed"))
    monkeypatch.setattr(ai, "unread_messages", reading("messages", "chats"))
    monkeypatch.setattr(ai, "notifications", reading("notifications", "notes"))
    monkeypatch.setattr(ai, "events", reading("calendar", "events"))
    monkeypatch.setattr(ai, "mail_app", lambda app: app == "org.example.Mail.desktop")
    s["read"] = read
    return s


def test_news_with_everything_open(ai, sources):
    reply = ai.do_news("Gibt's was Neues?", False, "de", Rnd())
    assert reply.startswith("3 verpasste Anrufe, von Anna Beispiel und einer unbekannten Nummer. "
                            "Eine neue Nachricht von Tom Muster. 2 Benachrichtigungen: Mail, Neue Mail von Tom. "
                            "Firefox, Download fertig. Heute noch: um ")
    assert set(sources["read"]) == {"contacts", "calls", "messages", "notifications", "calendar"}


def test_news_without_contacts_names_nobody(ai, sources):
    without(ai, "contacts")
    sources["chats"].append((8, "+4940111222", "Chorgruppe", 2, 108))
    reply = ai.do_news("Gibt's was Neues?", False, "de", Rnd())
    # No "from" for numbers only; a chat with a name of its own keeps it, the others count as unknown
    assert reply.startswith("3 verpasste Anrufe. 3 neue Nachrichten, von Chorgruppe und einer unbekannten Nummer. ")
    assert "contacts" not in sources["read"]
    sources["chats"] = [(7, "+4930555123", None, 1, 107)]
    sources["missed"] = [("+491701234567", 1)]
    assert ai.do_news("What's new?", False, "en", Rnd()).startswith("A missed call. A new message. ")
    assert ai.do_news("Quoi de neuf ?", False, "fr", Rnd()).startswith("Un appel manqué. Un nouveau message. ")
    sources["missed"], sources["chats"] = [("+491701234567", 2)], [(7, "+4930555123", None, 4, 107)]
    assert ai.do_news("What's new?", False, "en", Rnd()).startswith("2 missed calls. 4 new messages. ")
    assert ai.do_news("Quoi de neuf ?", False, "fr", Rnd()).startswith("2 appels manqués. 4 nouveaux messages. ")


def test_news_without_calls_messages_and_calendar(ai, sources):
    without(ai, "calls", "messages", "calendar")
    reply = ai.do_news("Gibt's was Neues?", False, "de", Rnd())
    assert reply == "2 Benachrichtigungen: Mail, Neue Mail von Tom. Firefox, Download fertig."
    assert set(sources["read"]) == {"contacts", "notifications"}
    assert ai.context() is None  # nothing to call back or read out


def test_news_without_email_leaves_the_mail_apps_out(ai, sources):
    without(ai, "email", "calls", "messages", "calendar")
    assert ai.do_news("Gibt's was Neues?", False, "de", Rnd()) == "Eine Benachrichtigung: Firefox, Download fertig."


def test_news_without_notifications(ai, sources):
    without(ai, "notifications", "calls", "messages")
    reply = ai.do_news("Gibt's was Neues?", False, "de", Rnd())
    assert reply.startswith("Nix verpasst. Heute noch: um ") and "notifications" not in sources["read"]


@pytest.mark.parametrize("text, area, said", [
    ("Wer hat angerufen?", "calls", "Kein Zugriff auf Anrufe erlaubt."),
    ("Hab ich neue Nachrichten?", "messages", "Kein Zugriff auf Nachrichten erlaubt."),
])
def test_news_about_a_closed_area_alone(ai, sources, text, area, said):
    without(ai, area)
    assert ai.do_news(text, False, "de", Rnd()) == said
    assert sources["read"] == []


@pytest.mark.parametrize("f, lang, said", [
    (False, "de", "Kein Zugriff für Neuigkeiten erlaubt."),
    (True, "de", "Kein Zugriff für Neuigkeiten erlaubt."),  # one form for both
    (False, "en", "No access allowed for news."),
    (False, "fr", "Aucun accès autorisé pour les nouveautés."),
])
def test_news_with_nothing_open(ai, sources, f, lang, said):
    without(ai, "calls", "messages", "notifications", "calendar")
    assert ai.do_news("Gibt's was Neues?", f, lang, Rnd()) == said
    assert sources["read"] == []


def test_follow_ups_of_the_news_after_their_area_closed(ai, sources, monkeypatch):
    rnd = Rnd()
    ai.do_news("Gibt's was Neues?", False, "de", rnd)
    ctx = ai.context()
    monkeypatch.setattr(ai, "message_texts", lambda tid, lang: pytest.fail("messages are closed"))
    without(ai, "calls", "messages")
    assert ai.follow_news(ctx, "Ruf zurück", False, "de", Rnd()) == \
        "Kein Zugriff auf Anrufe erlaubt."
    assert ai.follow_news(ctx, "Lies sie vor", False, "de", Rnd()) == \
        "Kein Zugriff auf Nachrichten erlaubt."
    assert ai.follow_news(ctx, "Ruf Anna an", False, "de", Rnd()) is None  # a new request: its own check


def test_follow_up_into_an_area_closed_since(ai, monkeypatch):
    without(ai)
    ai.remember(Rnd(), "events", [ai.Event(at_today(23, 59), False, "Zahnarzt")], "de")
    r = ai.Round.__new__(ai.Round)
    r.raw2, r.silent, r.listen, r.kind, r.prefs = None, False, 0, "command", dict(ai.PREFS)
    monkeypatch.setattr(ai, "follow_up", lambda *a: "Zahnarzt: Praxis.")
    assert r.follow("Wo ist der erste?", False) == (False, "de", "Zahnarzt: Praxis.")
    without(ai, "calendar")
    assert r.follow("Wo ist der erste?", False) is None and ai.context() is None
    # A context of the news has its own checks
    without(ai)
    ai.remember(Rnd(), "news", [("call", ANNA)], "de")
    without(ai, "contacts", "calendar")
    assert r.follow("Ruf zurück", False) == (False, "de", "Zahnarzt: Praxis.")


# --- mail apps -----------------------------------------------------------------------------------------------
class Info:
    def __init__(self, categories):
        self.categories = categories

    def get_categories(self):
        return self.categories


@pytest.mark.parametrize("app, found, mail", [
    ("org.example.Mail.desktop", Info("GNOME;GTK;Office;Email;"), True),
    ("org.example.Notes.desktop", Info("Office;"), False),
    ("org.example.Bare.desktop", Info(None), False),
    ("gone.desktop", None, False),
    ("", "never asked", False),
])
def test_mail_app_by_its_categories(ai, monkeypatch, app, found, mail):
    def new(name):
        assert found != "never asked"
        return found
    monkeypatch.setattr(ai, "Gio", Proxy(Gio, DesktopAppInfo=types.SimpleNamespace(new=new)))
    assert ai.mail_app(app) is mail


def test_mail_app_with_a_name_gio_refuses(ai, monkeypatch):
    def new(name):
        raise TypeError("not a desktop file id")
    monkeypatch.setattr(ai, "Gio", Proxy(Gio, DesktopAppInfo=types.SimpleNamespace(new=new)))
    assert ai.mail_app("weird") is False

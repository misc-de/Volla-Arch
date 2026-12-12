# plinius-ai: "Gibt's was Neues?" - missed calls from Calls' records.db, unread messages from Chatty's
# history, the other notifications from Phosh (phosh-plinius 0143) and the rest of today, and the follow-ups
# "Ruf zurück" and "Lies sie vor". The databases are built here with the tables of Calls and Chatty; the
# Evolution namespaces and the session bus are faked.

import datetime
import sqlite3
import time
import types

import pytest
from gi.repository import Gio, GLib

from conftest import PKG
from desktop_fakes import Proxy, Stub, load_gui

DIR = PKG / "plinius-ai"
SCRIPT = DIR / "plinius-ai-assistant.py"
EVOLUTION = ("EDataServer", "EBook", "EBookContacts", "ECal", "ICalGLib")


@pytest.fixture
def ai(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    mod = load_gui(SCRIPT, "plinius_ai_assistant", fakes=EVOLUTION, Gio=Proxy(Gio, bus_get_sync=lambda *a: Stub()))
    mod.first_weekday = lambda: 0  # weeks from Monday, whatever this computer's formats
    mod.forget()
    return mod


class Rnd:
    def __init__(self):
        self.raw2 = None
        self.silent, self.listen = False, 0


def test_the_databases_are_the_users_own(ai, tmp_path):
    assert ai.CALLS_DB == str(tmp_path / "data" / "calls" / "records.db")
    assert ai.CHATTY_DB == str(tmp_path / "home" / ".purple" / "chatty" / "db" / "chatty-history.db")


# --- the rule ---------------------------------------------------------------------------------------------
@pytest.mark.parametrize("text, model", [
    ("Neuigkeiten.", "question"),
    ("Gibt's was Neues?", "question"),
    ("Gibt es etwas Neues?", "other"),
    ("Gibt es Neues", "other"),
    ("Hab ich was verpasst?", "question"),
    ("Habe ich Anrufe verpasst?", "call"),
    ("Hab ich neue Nachrichten?", "message"),
    ("Wer hat angerufen?", "question"),
    ("What's new?", "question"),
    ("Anything new", "other"),
    ("Quoi de neuf ?", "question"),
    ("Qui m'a appelé ?", "question"),
])
def test_news_by_rule_whatever_the_model_says(ai, text, model):
    assert ai.rules(text, model) == "news"


@pytest.mark.parametrize("text, model, intent", [
    ("Spiel was Neues", "music", "music"),
    ("Schreib Anna eine neue Nachricht: bin unterwegs", "message", "message"),
    ("Schick Tom eine neue SMS", "message", "message"),
    ("Ruf den verpassten Anruf zurück", "call", "call"),
    ("Mach die Taschenlampe an", "setting", "setting"),
    ("Wie spät ist es?", "time", "time"),
])
def test_other_requests_stay_what_they_are(ai, text, model, intent):
    assert ai.rules(text, model) == intent


def test_news_is_personal_and_waits_for_unlocking(ai):
    assert "news" in ai.PERSONAL and "news" not in ai.LOCKED_OK


# --- missed calls ------------------------------------------------------------------------------------------
NOW = 1_800_000_000.0


def stamp(seconds_ago):
    t = datetime.datetime.fromtimestamp(NOW - seconds_ago, datetime.timezone.utc)
    return t.strftime("%Y-%m-%dT%H:%M:%S.%fZ")  # as Calls (GOM) writes a GDateTime


def calls_db(path, rows):
    """Calls' table, as in records.db; rows (target, inbound, seconds ago, answered)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE 'calls' ('id' INTEGER PRIMARY KEY AUTOINCREMENT,'target' TEXT,'inbound' INTEGER,"
               "'start' BLOB,'answered' BLOB,'end' BLOB, 'protocol' TEXT)")
    for target, inbound, ago, answered in rows:
        db.execute("INSERT INTO calls (target, inbound, start, answered, end, protocol) VALUES (?, ?, ?, ?, ?, 'tel')",
                   (target, inbound, stamp(ago), stamp(ago - 5) if answered else None, stamp(ago - 30)))
    db.commit()
    db.close()
    return str(path)


def test_missed_calls_newest_first_and_counted(ai, tmp_path):
    path = calls_db(tmp_path / "records.db", [
        ("tel:+491701234567", 1, 3000, False),
        ("+4930555123", 1, 2000, False),
        ("01701234567", 1, 1000, False),  # the same line as the first, written nationally
    ])
    assert ai.missed_calls(NOW, path) == [("01701234567", 2), ("+4930555123", 1)]


def test_a_missed_call_dealt_with_is_not_new(ai, tmp_path):
    path = calls_db(tmp_path / "records.db", [
        ("+491701234567", 1, 5000, False),
        ("+491701234567", 0, 4000, False),  # called back (whether answered or not)
        ("+4930555123", 1, 3000, False),
        ("+4930555123", 1, 2000, True),     # rang again and was answered
        ("+4940777888", 1, 1000, False),
    ])
    assert ai.missed_calls(NOW, path) == [("+4940777888", 1)]


def test_missed_calls_older_than_a_day_and_odd_rows_are_left_out(ai, tmp_path):
    path = calls_db(tmp_path / "records.db", [("+491701234567", 1, ai.MISSED_SPAN + 60, False),
                                              ("", 1, 100, False)])
    db = sqlite3.connect(path)
    db.execute("INSERT INTO calls (target, inbound, start) VALUES ('+4930555123', 1, 'garbage')")
    db.execute("INSERT INTO calls (target, inbound, start) VALUES ('+4930555124', 1, NULL)")
    db.commit()
    db.close()
    assert ai.missed_calls(NOW, path) == []


def test_no_calls_database_no_missed_calls(ai, tmp_path, monkeypatch):
    assert ai.missed_calls(NOW, str(tmp_path / "missing.db")) == []
    assert not (tmp_path / "missing.db").exists()  # read-only: never created
    monkeypatch.setattr(ai, "CALLS_DB", str(tmp_path / "missing.db"))
    assert ai.missed_calls() == []


def test_the_calls_database_is_never_written(ai, tmp_path):
    path = calls_db(tmp_path / "records.db", [])
    assert ai.read_db(path, "INSERT INTO calls (target) VALUES ('x')") == []
    assert sqlite3.connect(path).execute("SELECT COUNT(*) FROM calls").fetchone() == (0,)


# --- unread messages ---------------------------------------------------------------------------------------
def chatty_db(path):
    """Chatty's tables as far as the assistant reads them (chatty-history.c)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE threads (id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, alias TEXT,
            avatar_id INTEGER, account_id INTEGER NOT NULL, type INTEGER NOT NULL, encrypted INTEGER DEFAULT 0,
            last_read_id INTEGER REFERENCES messages(id), visibility INT NOT NULL DEFAULT 0,
            notification INTEGER NOT NULL DEFAULT 1, UNIQUE (name, account_id, type));
        CREATE TABLE messages (id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT, uid TEXT NOT NULL,
            thread_id INTEGER NOT NULL REFERENCES threads(id) ON DELETE CASCADE, sender_id INTEGER,
            user_alias TEXT, body TEXT NOT NULL, body_type INTEGER NOT NULL, direction INTEGER NOT NULL,
            time INTEGER NOT NULL, status INTEGER, encrypted INTEGER DEFAULT 0, preview_id INTEGER,
            subject TEXT, UNIQUE (uid, thread_id, body, time));
    """)
    return db


def add_thread(db, name, alias=None, visibility=0):
    return db.execute("INSERT INTO threads (name, alias, account_id, type, visibility) VALUES (?, ?, 1, 0, ?)",
                      (name, alias, visibility)).lastrowid


def add_message(db, thread, body, direction=1, kind=1, t=0):
    mid = db.execute("INSERT INTO messages (uid, thread_id, body, body_type, direction, time) VALUES (?, ?, ?, ?, ?, ?)",
                     (f"u{thread}-{body}-{t}", thread, body, kind, direction, t)).lastrowid
    return mid


def mark_unread_from(db, thread, mid):
    db.execute("UPDATE threads SET last_read_id = ? WHERE id = ?", (mid, thread))


@pytest.fixture
def chatty(ai, tmp_path):
    path = tmp_path / "chatty-history.db"
    db = chatty_db(path)
    anna = add_thread(db, "+491701234567")
    add_message(db, anna, "Altes", t=1)
    first = add_message(db, anna, "Bin unterwegs.", t=10)
    add_message(db, anna, "Meine Antwort", direction=-1, t=11)  # sent by the user: not unread
    add_message(db, anna, "Kommst du?", t=12)
    mark_unread_from(db, anna, first)  # Chatty counts the message last_read_id names as unread
    tom = add_thread(db, "+4930555123", alias="Tom Beispiel")
    mark_unread_from(db, tom, add_message(db, tom, "<b>Hallo</b> &amp; tschüss", kind=3, t=20))
    read = add_thread(db, "+4940777888")
    add_message(db, read, "Gelesen", t=30)  # last_read_id NULL: all read
    archived = add_thread(db, "+4940777999", visibility=2)
    mark_unread_from(db, archived, add_message(db, archived, "Archiviert", t=40))
    db.commit()
    db.close()
    return str(path), anna, tom


def test_unread_chats_newest_first(ai, chatty):
    path, anna, tom = chatty
    assert ai.unread_messages(path) == [(tom, "+4930555123", "Tom Beispiel", 1, 5), (anna, "+491701234567", None, 2, 4)]


def test_the_texts_of_a_chat_without_markup(ai, chatty):
    path, anna, tom = chatty
    assert ai.message_texts(anna, "de", path) == ["Bin unterwegs.", "Kommst du?"]
    assert ai.message_texts(tom, "de", path) == ["Hallo & tschüss"]


def test_escaped_text_files_and_long_texts(ai, tmp_path):
    path = tmp_path / "c.db"
    db = chatty_db(path)
    t = add_thread(db, "+491701234567")
    first = add_message(db, t, "a &lt; b", kind=2, t=1)
    add_message(db, t, "file:///x.jpg", kind=9, t=2)
    add_message(db, t, "wort " * 60, t=3)
    add_message(db, t, "   ", t=4)
    mark_unread_from(db, t, first)
    db.commit()
    db.close()
    escaped, picture, long_, *rest = ai.message_texts(t, "en", str(path))
    assert escaped == "a < b" and picture == "an attachment" and rest == []
    assert long_.endswith(" …") and len(long_) <= 202


def test_no_chatty_no_messages(ai, tmp_path, monkeypatch):
    monkeypatch.setattr(ai, "CHATTY_DB", str(tmp_path / "missing.db"))
    assert ai.unread_messages() == [] and ai.message_texts(1, "de") == []


# --- notifications from Phosh ------------------------------------------------------------------------------
def test_notifications_without_calls_and_messages(ai, monkeypatch):
    asked = []

    def call(bus, name, path, iface, method, args=None, rtype=None, timeout=5000):
        asked.append((name, path, iface, method, rtype.dup_string()))
        return [[("org.gnome.Calls.desktop", "Calls", "Missed call", 1),
                 ("sm.puri.Chatty.desktop", "Chats", "Anna", 2),
                 ("org.gnome.Fractal.desktop", "Fractal", "Neue Nachricht im Raum", 3),
                 ("", "Firefox", "Download fertig", 4),
                 ("org.example.Empty.desktop", "", "", 5)]]
    monkeypatch.setattr(ai, "call", call)
    assert ai.notifications() == [("org.gnome.Fractal.desktop", "Fractal", "Neue Nachricht im Raum"),
                                  ("", "Firefox", "Download fertig")]
    assert asked == [("org.freedesktop.Notifications", "/org/plinius/Notifications", "org.plinius.Notifications1",
                      "List", "(a(sssx))")]


def test_no_notifications_without_the_phosh_patch_or_when_refused(ai, monkeypatch):
    def refused(*a, **k):
        raise GLib.Error("org.freedesktop.DBus.Error.AccessDenied: The phone is locked")
    monkeypatch.setattr(ai, "call", refused)
    assert ai.notifications() == []


# --- contacts by number ------------------------------------------------------------------------------------
def test_contacts_by_number_match_the_last_nine_digits(ai, monkeypatch):
    class Contact:
        def __init__(self, vcard):
            self.vcard = vcard

        def to_string(self):
            return self.vcard

    anna = Contact("BEGIN:VCARD\nFN:Anna Beispiel\nTEL;TYPE=CELL:+49 170 1234567\nEND:VCARD")
    noname = Contact("BEGIN:VCARD\nTEL:+4930555123\nEND:VCARD")

    class Client:
        def get_contacts_sync(self, sexp, cancellable):
            assert sexp == '(contains "x-evolution-any-field" "")'
            return True, [anna, noname]

    class Broken:
        def get_contacts_sync(self, *a):
            raise GLib.Error("gone")

    sources = [Stub(), Stub()]
    monkeypatch.setattr(ai, "REG", types.SimpleNamespace(list_enabled=lambda ext: sources))
    monkeypatch.setattr(ai, "client_for", lambda src, kind: Client() if src is sources[0] else Broken())
    book = ai.contacts_by_number()
    assert list(book) == [ai.tail("01701234567")] and book[ai.tail("+491701234567")][0] == "Anna Beispiel"


# --- the answer --------------------------------------------------------------------------------------------
ANNA = ("Anna Beispiel", [("FN", "", "Anna Beispiel"), ("TEL", "CELL", "+491701234567")])
TOM = ("Tom Muster", [("FN", "", "Tom Muster"), ("TEL", "CELL", "+4930555123")])


def at_today(h, m=0):
    d = datetime.date.today()
    return datetime.datetime(d.year, d.month, d.day, h, m).astimezone()


@pytest.fixture
def sources(ai, monkeypatch):
    """What there is: set the lists, do_news reads them."""
    s = {"missed": [], "chats": [], "notes": [], "events": []}
    book = {ai.tail(ANNA[1][1][2]): ANNA, ai.tail(TOM[1][1][2]): TOM}
    monkeypatch.setattr(ai, "contacts_by_number", lambda: book)
    monkeypatch.setattr(ai, "missed_calls", lambda: s["missed"])
    monkeypatch.setattr(ai, "unread_messages", lambda: s["chats"])
    monkeypatch.setattr(ai, "notifications", lambda: s["notes"])
    monkeypatch.setattr(ai, "events", lambda start, end: s["events"])
    return s


def test_everything_in_one_answer(ai, sources):
    sources["missed"] = [("+491701234567", 2), ("+4940777888", 1)]
    sources["chats"] = [(7, "+4930555123", None, 1, 107)]
    sources["notes"] = [("", "Firefox", "Download fertig.")]
    rnd = Rnd()
    reply = ai.do_news("Gibt's was Neues?", False, "de", rnd)
    assert reply == ("3 verpasste Anrufe, von Anna Beispiel und einer unbekannten Nummer. "
                     "Eine neue Nachricht von Tom Muster. Eine Benachrichtigung: Firefox, Download fertig.")
    ctx = ai.context()
    assert ctx.kind == "news" and rnd.listen == ai.FOLLOW_LISTEN
    assert ctx.items == [("call", ANNA), ("call", ("plus 4 9 4 0 7 7 7 8 8 8", [("TEL", "CELL", "+4940777888")])),
                         ("chat", ai.Chat(7, "+4930555123", "Tom Muster", 1))]


def test_one_of_each_in_english_and_french(ai, sources):
    sources["missed"] = [("+491701234567", 1)]
    sources["chats"] = [(7, "+4940777888", "Chorgruppe", 3, 107)]
    assert ai.do_news("What's new?", False, "en", Rnd()) == \
        "A missed call from Anna Beispiel. 3 new messages, from Chorgruppe."
    sources["chats"] = [(7, "+4940777888", "+49 40 777888", 1, 107), (8, "+4940777999", None, 1, 108)]
    assert ai.do_news("Quoi de neuf ?", True, "fr", Rnd()) == \
        "Un appel manqué de Anna Beispiel. 2 nouveaux messages, de 2 numéros inconnus."


def test_many_notifications_and_the_rest_of_today(ai, sources):
    sources["notes"] = [("", f"App{i}", f"Text {i}") for i in range(5)] + [("", "Stumm", "")]
    sources["events"] = [ai.Event(at_today(23, 58), False, "Spät"), ai.Event(at_today(0, 0), True, "Urlaub"),
                         ai.Event(at_today(0, 1), False, "Vorbei")]
    reply = ai.do_news("Neuigkeiten", False, "de", Rnd())
    assert reply.startswith("6 Benachrichtigungen: App0, Text 0. App1, Text 1. App2, Text 2, und 3 weitere. ")
    assert "Heute noch: um " in reply and "Spät" in reply and "ganztägig Urlaub" in reply and "Vorbei" not in reply
    assert ai.context() is None  # nothing to call back or read out


def test_only_today_left(ai, sources):
    sources["events"] = [ai.Event(at_today(23, 59), False, "Zahnarzt")]
    assert ai.do_news("Neuigkeiten", True, "de", Rnd()).startswith("Sie haben nichts verpasst. Heute noch: um ")
    assert ai.do_news("Anything new", False, "en", Rnd()).startswith("Nothing missed. Still today: at ")


@pytest.mark.parametrize("f, lang, said", [
    (False, "de", "Nix Neues."), (True, "de", "Es gibt nichts Neues."),
    (False, "en", "Nothing new."), (False, "fr", "Rien de nouveau."),
])
def test_nothing_new(ai, sources, f, lang, said):
    assert ai.do_news("Neuigkeiten", f, lang, Rnd()) == said


def test_asked_about_calls_only(ai, sources):
    sources["chats"] = [(7, "+4930555123", None, 1, 107)]
    sources["notes"] = [("", "Firefox", "Download fertig")]
    assert ai.do_news("Wer hat angerufen?", False, "de", Rnd()) == "Keine verpassten Anrufe."
    sources["missed"] = [("+491701234567", 1)]
    assert ai.do_news("Hab ich Anrufe verpasst?", True, "de", Rnd()) == "Ein verpasster Anruf von Anna Beispiel."
    assert ai.context().items == [("call", ANNA)]
    assert ai.do_news("Who called?", False, "en", Rnd()) == "A missed call from Anna Beispiel."


def test_asked_about_messages_only(ai, sources):
    sources["missed"] = [("+491701234567", 1)]
    assert ai.do_news("Hab ich neue Nachrichten?", True, "de", Rnd()) == "Sie haben keine neuen Nachrichten."
    assert ai.do_news("Nouveaux messages ?", False, "fr", Rnd()) == "Aucun nouveau message."
    sources["chats"] = [(7, "+4930555123", None, 2, 107)]
    rnd = Rnd()
    assert ai.do_news("Neue SMS?", False, "de", rnd) == "2 neue Nachrichten, von Tom Muster. Vorlesen?"
    ctx = ai.context()  # read one by one from here: "Ja" reads Tom's
    assert ctx.kind == "sms" and ctx.asks == "read" and rnd.listen == ai.FOLLOW_ASK
    assert ctx.items == [ai.Chat(7, "+4930555123", "Tom Muster", 2)]
    assert ai.do_news("Missed calls?", False, "en", Rnd()) == "A missed call from Anna Beispiel."


# --- follow-ups --------------------------------------------------------------------------------------------
def news(ai, items, lang="de"):
    ai.remember(Rnd(), "news", items, lang)
    return ai.context()


def ask(ai, text, f=False, lang="de"):
    rnd = Rnd()
    return ai.follow_up(ai.context(), text, f, lang, rnd), rnd


def test_call_back_the_only_missed_caller(ai):
    news(ai, [("call", ANNA), ("chat", (7, "Tom Muster"))])
    reply, _ = ask(ai, "Ruf zurück")
    assert isinstance(reply, ai.Confirm) and reply.question == "Anna Beispiel anrufen?"
    assert ai.context() is None


def test_call_back_by_name_or_count(ai):
    news(ai, [("call", ANNA), ("call", TOM)])
    assert ask(ai, "Ruf Tom an")[0].question == "Tom Muster anrufen?"
    news(ai, [("call", ANNA), ("call", TOM)])
    assert ask(ai, "Ruf den ersten zurück", True)[0].question == "Soll ich Anna Beispiel anrufen?"
    news(ai, [("call", ANNA)])
    assert ask(ai, "Ruf Anna an")[0].question == "Anna Beispiel anrufen?"


def test_call_back_whom_when_several(ai, monkeypatch):
    monkeypatch.setattr(ai, "DRY", True)
    news(ai, [("call", ANNA), ("call", TOM)])
    reply, rnd = ask(ai, "Ruf zurück")
    assert reply == "Wen meinst du: Anna Beispiel oder Tom Muster?" and rnd.listen == ai.FOLLOW_ASK
    reply, _ = ask(ai, "Tom")
    assert reply.question == "Tom Muster anrufen?" and reply.action() is None


def test_call_back_counted_past_the_list(ai):
    news(ai, [("call", ANNA), ("call", TOM)])
    reply, rnd = ask(ai, "Ruf den dritten zurück")
    assert reply == "Waren nur 2." and rnd.listen == ai.FOLLOW_ASK


def test_a_call_to_someone_else_is_a_new_request(ai):
    news(ai, [("call", ANNA)])
    assert ask(ai, "Ruf Oma an")[0] is None
    news(ai, [("chat", (7, "Tom Muster"))])
    assert ask(ai, "Ruf zurück")[0] is None  # no missed call: the pipeline decides


@pytest.fixture
def texts(ai, monkeypatch):
    """Tom's two unread, the choir's three; each message's id and time with it."""
    by_thread = {7: [(1, 100, "Bin unterwegs."), (2, 110, "Kommst du")], 8: [(3, 120, "Eins"), (4, 130, "Zwei"),
                                                                           (5, 140, "Drei")]}
    monkeypatch.setattr(ai, "chat_rows", lambda tid, lang, n=None: by_thread.get(tid, [])[-n:] if n else
                        by_thread.get(tid, []))
    monkeypatch.setattr(ai, "unread_messages", lambda: [(7, "+4930555123", None, 2, 2), (8, "+4940777888", "Chor", 3, 5)])
    monkeypatch.setattr(ai, "contacts_by_number", lambda: {})
    ai.ACCESS = set(ai.AREAS)
    return by_thread


def chats(ai):
    return [("chat", ai.Chat(7, "+4930555123", "Tom Muster", 2)), ("chat", ai.Chat(8, "+4940777888", "Chor", 3))]


def test_read_the_messages_out(ai, texts):
    news(ai, [("call", ANNA)] + chats(ai))
    reply, rnd = ask(ai, "Lies sie vor")
    assert reply == "Tom Muster: Bin unterwegs. Kommst du. Antworten?" and isinstance(reply, ai.Ask)
    assert rnd.listen == ai.FOLLOW_ASK and ai.context().kind == "sms" and ai.context().asks == "reply"


def test_read_one_chat_by_name(ai, texts):
    news(ai, chats(ai))
    assert ask(ai, "Was schreibt der Chor?")[0] == "Chor: Eins. Zwei. Drei. Antworten?"
    assert ask(ai, "Lies die Nachrichten vor")[0].startswith("Chor, ")  # read out already: the newest, with its time


def test_read_with_nothing_to_read(ai, texts):
    news(ai, [("call", ANNA)])
    assert ask(ai, "Lies vor")[0] == "Nix zum Vorlesen."
    news(ai, [("chat", ai.Chat(9, "+4940111222", "Paul"))], lang="en")
    assert ask(ai, "Read them", lang="en")[0] == "Nothing to read."


def test_anything_else_after_the_news_is_a_new_request(ai):
    news(ai, [("call", ANNA), ("chat", (7, "Tom"))])
    assert ask(ai, "Wie spät ist es?")[0] is None
    assert ask(ai, "Mach das WLAN aus und lies mir dann bitte alle Nachrichten von heute vor")[0] is None
    assert ask(ai, "Hotspot an")[0] is None


# --- a whole round -----------------------------------------------------------------------------------------
def test_a_round_answers_and_logs_no_personal_data(ai, sources, monkeypatch):
    sources["missed"] = [("+491701234567", 1)]
    said, logged = [], []
    monkeypatch.setattr(ai, "GLib", Proxy(GLib, idle_add=lambda *a: 0))
    monkeypatch.setattr(ai, "locked", lambda: False)
    monkeypatch.setattr(ai, "log", logged.append)
    monkeypatch.setattr(ai, "record", lambda kind, text="": None)
    monkeypatch.setattr(ai, "set_phase", lambda phase: None)
    monkeypatch.setattr(ai, "end_round", lambda: None)
    monkeypatch.setattr(ai, "speak", lambda text, lang, then=None: said.append(text))
    monkeypatch.setattr(ai, "prefs", lambda: dict(ai.PREFS, **{"follow-up-listening": False}))
    monkeypatch.setattr(ai, "llm", lambda *a, **k: "question - casual de")
    r = ai.Round.__new__(ai.Round)
    r.t, r.kind, r.raw2, r.silent, r.listen, r.prefs = {"press": time.monotonic()}, "command", None, False, 0, {}
    r.handle("Gibt's was Neues?")
    assert said == ["Ein verpasster Anruf von Anna Beispiel."]
    entry, = logged
    assert entry["intent"] == "news" and entry["model"] == "question"
    assert "text" not in entry and "reply" not in entry


def test_a_locked_phone_says_unlock_first(ai, sources, monkeypatch):
    said = []
    monkeypatch.setattr(ai, "locked", lambda: True)
    monkeypatch.setattr(ai, "log", lambda e: None)
    monkeypatch.setattr(ai, "record", lambda kind, text="": None)
    monkeypatch.setattr(ai, "set_phase", lambda phase: None)
    monkeypatch.setattr(ai, "end_round", lambda: None)
    monkeypatch.setattr(ai, "speak", lambda text, lang, then=None: said.append(text))
    monkeypatch.setattr(ai, "prefs", lambda: dict(ai.PREFS, **{"follow-up-listening": False}))
    monkeypatch.setattr(ai, "llm", lambda *a, **k: "question - casual de")
    monkeypatch.setattr(ai, "missed_calls", lambda: pytest.fail("nothing personal is read while locked"))
    r = ai.Round.__new__(ai.Round)
    r.t, r.kind, r.raw2, r.silent, r.listen, r.prefs = {"press": time.monotonic()}, "command", None, False, 0, {}
    r.handle("Gibt's was Neues?")
    assert said == ["Entsperr erst mal das Handy."]

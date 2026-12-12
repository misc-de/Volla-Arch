# plinius-ai: hearing the user's own words. Every request passes plinius-dictate the words it is likely to hear
# (hotwords: command words, contact names, Emilia's stations, podcasts and artists, the apps; each area only
# while it is open). A contact name heard only roughly alike is asked about ("Meinst du …?"); what the user
# confirms there, or with the "ja" before calling or writing to a contact found by sound, is learned and found at
# once the next time. The Evolution namespaces, the session bus and Emilia's library are faked.

import json
import sqlite3
import types

import pytest
from gi.repository import Gio, GLib

from conftest import PKG
from desktop_fakes import FakeGLib, Proxy, Stub, load_gui
from test_desktop_plinius_ai import Rnd, Session, bus, heard, run_idle  # noqa: F401 (bus: a fixture)

SCRIPT = PKG / "plinius-ai" / "plinius-ai-assistant.py"
EVOLUTION = ("EDataServer", "EBook", "EBookContacts", "ECal", "ICalGLib")
ALL = ["contacts", "calls", "messages", "email", "calendar", "notifications", "media", "files"]


@pytest.fixture
def ai(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    mod = load_gui(SCRIPT, "plinius_ai_assistant", fakes=EVOLUTION, Gio=Proxy(Gio, bus_get_sync=lambda *a: Stub()))
    mod.first_weekday = lambda: 0  # weeks from Monday, whatever this computer's formats
    mod.forget()
    mod.ACCESS = set(ALL)
    mod.LEARN = None
    return mod


class Card:
    def __init__(self, fn, nick=""):
        self.vcard = f"BEGIN:VCARD\nFN:{fn}\n" + (f"NICKNAME:{nick}\n" if nick else "") + \
            "TEL;TYPE=CELL:+49 170 0000000\nEND:VCARD"

    def to_string(self):
        return self.vcard


@pytest.fixture
def book(ai, monkeypatch):
    """One address book; the cards can be changed by the test."""
    cards = [Card("Krzysztof Nowak"), Card("Zeynep Özdemir"), Card("Anna Müller", "Anni"), Card("Daniel Weber"),
             Card("Danielle Webber"), Card("Siobhan Kelly"), Card(""), Card("…")]

    class Client:
        def get_contacts_sync(self, sexp, cancellable):
            if sexp == '(contains "x-evolution-any-field" "")':
                return True, list(cards)
            q = sexp.split('"full_name" "')[1].split('"')[0].lower()
            return True, [c for c in cards if q in c.vcard.lower()]

    src = Stub()
    monkeypatch.setattr(ai, "REG", types.SimpleNamespace(list_enabled=lambda ext: [src]))
    monkeypatch.setattr(ai, "client_for", lambda s, kind: Client())
    return cards


def test_eds_is_read_as_it_is_without_waiting_for_the_server(ai, monkeypatch):
    """Books and calendars open on EDS's own copy at once (-1: never wait to connect), once each, kept after."""
    opened = []

    class Book:
        @staticmethod
        def connect_sync(src, wait, cancellable):
            opened.append(("book", src.get_uid(), wait))
            return f"book {src.get_uid()}"

    class Cal:
        @staticmethod
        def connect_sync(src, kind, wait, cancellable):
            opened.append((kind, src.get_uid(), wait))
            return f"cal {src.get_uid()}"

    monkeypatch.setattr(ai, "EBook", types.SimpleNamespace(BookClient=Book))
    monkeypatch.setattr(ai, "ECal", types.SimpleNamespace(Client=Cal, ClientSourceType=types.SimpleNamespace(EVENTS="events")))
    monkeypatch.setattr(ai, "CLIENTS", {})
    src = types.SimpleNamespace(get_uid=lambda: "carddav-1")
    assert ai.client_for(src, "book") == "book carddav-1" and ai.client_for(src, "cal") == "cal carddav-1"
    assert ai.client_for(src, "book") == "book carddav-1"  # connected once, kept
    assert opened == [("book", "carddav-1", 0xFFFFFFFF), ("events", "carddav-1", 0xFFFFFFFF)]
    assert ai.NO_WAIT == 2 ** 32 - 1  # -1 as EDS's guint32


def names(found):
    return [fn for fn, _ in found]


# --- the words of a request ------------------------------------------------------------------------------------
def vocab(ai, contacts=(), media=(), apps=()):
    ai.VOCAB.update(contacts=list(contacts), media=list(media), apps=list(apps))


def test_hotwords_command_words_then_the_open_areas(ai):
    vocab(ai, ["Anna Müller"], ["1LIVE"], ["Snapshot"])
    words = ai.hotwords("de", set(ALL))
    assert words[:9] == ["Ruf", "Spiel", "Öffne", "Mach", "Stell", "Ja", "Nein", "Stopp", "Danke"]
    assert words[9:] == ["Anna Müller", "1LIVE", "Snapshot"]
    # Closed areas give nothing; the apps are no one's data
    assert ai.hotwords("de", {"calls"})[9:] == ["Snapshot"]
    # English, French and Spanish have their own command words; a language without any gets the names alone
    assert ai.hotwords("en", set(ALL)) == ["Call", "Play", "Open", "Turn", "Set", "Yes", "No", "Stop", "Thanks",
                                           "Anna Müller", "1LIVE", "Snapshot"]
    assert ai.hotwords("fr", set())[:10] == ["Appelle", "Joue", "Ouvre", "Mets", "Allume", "Éteins", "Oui", "Non",
                                             "Stop", "Merci"]
    assert ai.hotwords("es", set())[:3] == ["Llama", "Pon", "Abre"]
    assert ai.hotwords("it", set(ALL)) == ["Anna Müller", "1LIVE", "Snapshot"]


def test_hotwords_follow_the_system_language_when_automatic(ai, monkeypatch):
    vocab(ai)
    monkeypatch.setattr(ai, "SYSLANG", "de")
    assert ai.hotwords("auto", set())[0] == "Ruf"
    assert ai.hotwords(None, set())[0] == "Ruf"
    monkeypatch.setattr(ai, "SYSLANG", "fr")
    assert ai.hotwords("auto", set())[0] == "Appelle"
    monkeypatch.setattr(ai, "SYSLANG", "it")
    assert ai.hotwords("auto", set()) == []


def test_hotwords_take_the_follow_up_days_while_events_can_be_asked_about(ai, monkeypatch):
    vocab(ai, ["Anna Müller"])
    ai.remember(None, "events", [], "de")
    words = ai.hotwords("de", set(ALL))
    # After the command words, before the names: "Und morgen?" was heard as "T S F"
    assert words[9:15] == ["Und heute", "Und morgen", "Und übermorgen", "Und nächste Woche", "Und am Wochenende",
                           "Und nächsten Monat"]
    assert words[15:22] == [f"Und am {d}" for d in ai.DAYS["de"]] and words[22:] == ["Anna Müller"]
    # Each language its own, in the form of its follow-up question
    assert "And tomorrow" in ai.hotwords("en", set(ALL)) and "And on Friday" in ai.hotwords("en", set(ALL))
    assert "Et demain" in ai.hotwords("fr", set(ALL)) and "Et vendredi" in ai.hotwords("fr", set(ALL))
    assert "Y mañana" in ai.hotwords("es", set(ALL)) and "Y el viernes" in ai.hotwords("es", set(ALL))
    assert ai.hotwords("it", set(ALL)) == ["Anna Müller"]  # no follow-up questions in Italian
    # Not with the calendar closed, not for another kind of answer, not once the context is gone
    assert "Und morgen" not in ai.hotwords("de", set(ALL) - {"calendar"})
    ai.remember(None, "contacts", [], "de")
    assert "Und morgen" not in ai.hotwords("de", set(ALL))
    ai.remember(None, "events", [], "de")
    monkeypatch.setattr(ai.LAST, "at", ai.LAST.at - ai.FOLLOW_CONTEXT - 1)
    assert "Und morgen" not in ai.hotwords("de", set(ALL)) and ai.context() is None


def test_follow_up_days_are_what_follow_events_takes(ai, monkeypatch):
    """Every phrase passed as a hotword, said as such, lists that day: none is a phrase the assistant ignores."""
    listed = []
    monkeypatch.setattr(ai, "calendar_list", lambda day, f, lang, rnd, **kw: listed.append(day) or "ok")
    for lang in ai.FOLLOW_DAYS:
        ai.remember(None, "events", [], lang)
        for phrase in ai.follow_words(lang, set(ALL)):
            assert ai.follow_up(ai.context(), phrase + "?", False, lang, Rnd()) == "ok", phrase
    assert len(listed) == 4 * 13


def test_hotwords_once_each_and_at_most_600(ai):
    vocab(ai, ["Danke", "anna müller", "Anna Müller", " ", "Ánna Müller"] + [f"Name {i}" for i in range(700)])
    words = ai.hotwords("de", set(ALL))
    # Folded alike counts once (the first stays); empty ones are left out
    assert words[9:11] == ["anna müller", "Name 0"] and len(words) == ai.VOCAB_MAX == 600


@pytest.mark.parametrize("language,words,opts", [
    ("auto", ["Ruf", "Anna"], {"hotwords": ["Ruf", "Anna"]}),
    ("de", ["Ruf"], {"language": "de", "hotwords": ["Ruf"]}),
    ("auto", [], None),
])
def test_dictation_gets_the_hotwords(ai, monkeypatch, language, words, opts):
    got = []
    monkeypatch.setattr(ai, "call", lambda bus, name, path, iface, method, args=None, *a, **k:
                        got.append((method, args)))
    ai.start_dictation(language, words=words)
    (method, args), = got
    if opts is None:
        assert method == "Start" and args is None
    else:
        assert method == "StartWith" and args.get_type_string() == "(a{sv})" and args.unpack() == (opts,)
        if "hotwords" in opts:
            assert args.get_child_value(0).lookup_value("hotwords", None).get_type_string() == "as"


def test_a_round_passes_the_words_of_its_areas(ai, bus, monkeypatch):
    got = []
    monkeypatch.setattr(ai, "call", lambda bus, name, path, iface, method, args=None, *a, **k:
                        got.append(args.unpack() if args is not None else None))
    monkeypatch.setattr(ai, "prefs", lambda: dict(ai.PREFS, language="de", **{"data-access": ["media"]}))
    monkeypatch.setattr(ai, "hotwords", lambda language, access: [language, *sorted(access)])
    ai.CURRENT = ai.Round()
    assert got == [({"language": "de", "hotwords": ["de", "media"]},)]


# --- the names, read between requests ----------------------------------------------------------------------------
@pytest.fixture
def readers(ai, monkeypatch):
    read = []
    for key in ("contact", "media", "app"):
        monkeypatch.setattr(ai, f"{key}_names", lambda key=key: read.append(key) or [key.title()])
    access = {"data-access": list(ALL)}
    monkeypatch.setattr(ai, "prefs", lambda: dict(ai.PREFS, **access))
    clock = [1000.0]
    monkeypatch.setattr(ai.time, "monotonic", lambda: clock[0])
    ai.VOCAB.update(at=None, access=set(), contacts=[], media=[], apps=[])
    return read, access, clock


def test_names_read_when_old(ai, readers):
    read, access, clock = readers
    assert ai.refresh_vocab() is False  # as a GLib source: once
    assert read == ["contact", "media", "app"] and ai.VOCAB["contacts"] == ["Contact"]
    clock[0] += ai.VOCAB_EVERY - 1
    ai.refresh_vocab()
    assert len(read) == 3  # still fresh
    ai.refresh_vocab(force=True)
    assert len(read) == 6
    clock[0] += ai.VOCAB_EVERY
    ai.refresh_vocab()
    assert len(read) == 9


def test_names_only_of_open_areas_and_anew_when_they_change(ai, readers):
    read, access, clock = readers
    access["data-access"] = ["calls"]
    ai.refresh_vocab()
    assert read == ["app"] and ai.VOCAB["contacts"] == [] and ai.VOCAB["media"] == []
    access["data-access"] = ["calls", "contacts"]
    ai.refresh_vocab()  # fresh, but the areas changed
    assert read == ["app", "contact", "app"] and ai.VOCAB["contacts"] == ["Contact"]


def test_a_failing_reader_leaves_its_names_empty(ai, readers, monkeypatch):
    logged = []
    monkeypatch.setattr(ai, "log", logged.append)
    monkeypatch.setattr(ai, "contact_names", lambda: 1 / 0)
    ai.VOCAB["contacts"] = ["old"]
    ai.refresh_vocab()
    assert ai.VOCAB["contacts"] == [] and ai.VOCAB["media"] == ["Media"]
    assert logged == [{"vocab": "contacts", "error": "ZeroDivisionError"}]


def test_names_read_again_after_a_request(ai, monkeypatch):
    glib = FakeGLib()
    monkeypatch.setattr(ai, "GLib", glib)
    ai.end_round()
    (sid,) = glib.of_kind("seconds")
    assert glib.sources[sid][1:3] == (2, ai.refresh_vocab)


def test_contact_names_with_nicknames(ai, book):
    assert ai.contact_names() == ["Krzysztof Nowak", "Zeynep Özdemir", "Anna Müller", "Anni", "Daniel Weber",
                                  "Danielle Webber", "Siobhan Kelly", "…"]


def emilia_library(home, tables=True):
    d = home / ".local" / "share" / "emilia"
    d.mkdir(parents=True)
    con = sqlite3.connect(d / "library.db")
    if tables:
        con.execute("create table stream (name text)")
        con.execute("create table podcast (title text)")
        con.execute("create table track (artist text)")
        con.executemany("insert into stream values (?)", [("1LIVE",), ("WDR 2",), ("",)])
        con.executemany("insert into podcast values (?)", [("Lage der Nation",), ("c't 4004 – der c't-3003-Podcast",),
                                                         ("Logbuch: Netzpolitik",)])
        con.executemany("insert into track values (?)", [("Grönemeyer",)] * 3 + [("Adele",)] * 5 + [("",), (None,)])
    con.commit()
    con.close()
    return d / "library.db"


def test_media_names_from_emilias_library(ai, tmp_path, monkeypatch):
    emilia_library(tmp_path / "home")
    monkeypatch.setattr(ai, "launch_app", lambda *a: pytest.fail("Emilia is not started for it"))
    # Stations, podcasts, then the artists with the most tracks; no FM table in this Emilia
    # a podcast's name also without its tagline, as it is said
    assert ai.media_names() == ["1LIVE", "WDR 2", "Lage der Nation", "c't 4004 – der c't-3003-Podcast", "c't 4004",
                                "Logbuch: Netzpolitik", "Logbuch", "Adele", "Grönemeyer"]
    monkeypatch.setattr(ai, "VOCAB_ARTISTS", 1)
    assert ai.media_names()[-1] == "Adele"


def test_media_names_without_emilia(ai, tmp_path):
    assert ai.media_names() == []
    emilia_library(tmp_path / "home", tables=False)
    assert ai.media_names() == []


def test_media_names_read_only(ai, tmp_path):
    db = emilia_library(tmp_path / "home")
    before = db.stat().st_mtime_ns
    ai.media_names()
    assert db.stat().st_mtime_ns == before and not (db.parent / "library.db-journal").exists()


def test_app_names(ai, monkeypatch):
    class App:
        def __init__(self, name, show):
            self.name, self.show = name, show

        def should_show(self):
            return self.show

        def get_display_name(self):
            return self.name

    apps = [App("Snapshot", True), App("Hidden", False), App("", True)]
    monkeypatch.setattr(ai, "Gio", Proxy(Gio, AppInfo=types.SimpleNamespace(get_all=lambda: apps)))
    assert ai.app_names() == ["Snapshot"]


# --- contacts heard roughly alike: a guess, asked about ------------------------------------------------------
@pytest.mark.parametrize("said,word,least", [("Christoph", "Krzysztof", 0.9), ("Edstinger", "Özdemir", 0.9),
                                             ("Edmir", "Özdemir", 0.85)])
def test_sound_codes_alike(ai, said, word, least):
    assert ai.sound_likeness(said, word) >= least


def test_short_codes_are_not_judged(ai):
    assert ai.sound_likeness("Al", "Ali") == 0.0 and ai.sound_likeness("Anna", "Anne") == 0.0


def test_lookup_by_spelling_sound_and_guess(ai, book):
    assert ai.lookup_contacts("Anna")[1:] == ([("Anna Müller", ai.vcard_fields(book[2]))], "exact")
    name, found, how = ai.lookup_contacts("Zooban Kelly")  # by sound (Kölner Phonetik: 816 both)
    assert how == "near" and names(found) == ["Siobhan Kelly"]
    name, found, how = ai.lookup_contacts("Christoph")  # a word Parakeet knows for a name it does not
    assert (name, names(found), how) == ("Christoph", ["Krzysztof Nowak"], "guess")
    assert names(ai.lookup_contacts("Edstinger")[1]) == ["Zeynep Özdemir"]
    assert ai.lookup_contacts("Bartholomäus")[1:] == ([], "none")
    assert ai.lookup_contacts("Herr ?") == ("", [], "none")
    # Nothing to compare: no spoken word, or a name without one ("…")
    assert ai.guess_contacts("?!") == [] and ai.near_contacts("?!") == []


def test_a_guess_finds_nobody_where_nobody_asks(ai, book):
    # The maps, for one, would take it without a question
    assert ai.find_contacts("Christoph") == ("Christoph", [])
    assert names(ai.find_contacts("Zooban Kelly")[1]) == ["Siobhan Kelly"]


def test_a_guess_is_asked_about_and_yes_resumes_and_teaches(ai, book):
    rnd, done = Rnd(), []
    q = ai.pick_contact("Christoph", False, "de", rnd, lambda c, r: done.append(c[0]) or "angerufen")
    assert q == "Meinst du Krzysztof Nowak?" and rnd.listen == ai.FOLLOW_ASK and done == []
    assert ai.follow_up(ai.context(), "Ja", False, "de", Rnd()) == "angerufen"
    assert done == ["Krzysztof Nowak"] and ai.context() is None
    assert ai.learned_contacts() == {"christoph": "Krzysztof Nowak"}
    # Next time at once, no question
    assert ai.lookup_contacts("Christoph")[1:] == ([("Krzysztof Nowak", ai.vcard_fields(book[0]))], "learned")
    assert ai.pick_contact("christoph", True, "de", Rnd(), lambda c, r: "x")[0] == "Krzysztof Nowak"


def test_a_guess_said_no_to_asks_for_the_full_name(ai, book):
    rnd = Rnd()
    ai.pick_contact("Christoph", False, "de", Rnd(), lambda c, r: pytest.fail("not this one"))
    assert ai.follow_up(ai.context(), "Nein, nicht der", False, "de", rnd) == "Dann sag bitte den ganzen Namen."
    assert ai.context() is None and rnd.listen == ai.FOLLOW_ASK and ai.learned_contacts() == {}


def test_a_guess_answered_by_name(ai, book):
    ai.pick_contact("Christoph", True, "de", Rnd(), lambda c, r: c[0])
    # Neither yes nor no: as with several, the words of the name pick it
    assert ai.follow_up(ai.context(), "Nowak", True, "de", Rnd()) == "Krzysztof Nowak"
    assert ai.learned_contacts() == {"christoph": "Krzysztof Nowak"}


@pytest.mark.parametrize("lang,question", [("en", "Do you mean Krzysztof Nowak?"),
                                           ("fr", "Vous voulez dire Krzysztof Nowak ?")])
def test_a_guess_in_other_languages(ai, book, lang, question):
    assert ai.pick_contact("Christoph", True, lang, Rnd(), lambda c, r: "x") == question


def test_a_guess_asked_formally(ai, book):
    assert ai.pick_contact("Christoph", True, "de", Rnd(), lambda c, r: "x") == "Meinen Sie Krzysztof Nowak?"
    assert ai.follow_up(ai.context(), "Nein", True, "de", Rnd()) == "Dann sagen Sie bitte den ganzen Namen."


def test_a_guess_without_an_action_finds_nobody(ai, book):
    assert ai.pick_contact("Christoph", True, "de") == "Ich finde keinen Kontakt „Christoph“."


def test_several_guesses_are_named(ai, book):
    book.append(Card("Krzysztof Kowalski"))
    q = ai.pick_contact("Christoph", False, "de", Rnd(), lambda c, r: c[0])
    assert q == "Meinst du Krzysztof Nowak oder Krzysztof Kowalski?"
    assert ai.follow_up(ai.context(), "den zweiten", True, "de", Rnd()) == "Krzysztof Kowalski"
    assert ai.learned_contacts() == {"christoph": "Krzysztof Kowalski"}


def test_a_learned_contact_gone_is_forgotten(ai, book):
    ai.learn_contact("Christoph", "Krzysztof Nowak")
    del book[0]
    assert ai.lookup_contacts("Christoph")[2] == "none"
    assert ai.learned_contacts() == {}


# --- by sound and confirmed: learned ----------------------------------------------------------------------------
def test_one_found_by_sound_is_learned_once_the_call_is_confirmed(ai, book, bus):
    c = ai.pick_contact("Zooban Kelly", True, "de", Rnd(), lambda c, r: "x")
    assert c[0] == "Siobhan Kelly" and ai.LEARN == ("Zooban Kelly", "Siobhan Kelly")
    r = ai.CURRENT = ai.Round("confirm", ai.Confirm("Anrufen?", lambda: None), "de", "casual")
    heard(r, "Ja, genau")
    run_idle(ai)
    assert ai.learned_contacts() == {"zooban kelly": "Siobhan Kelly"} and ai.LEARN is None


@pytest.mark.parametrize("answer", ["Nein", "Nine.", ""])
def test_not_confirmed_not_learned(ai, book, bus, answer):
    ai.pick_contact("Zooban Kelly", True, "de", Rnd(), lambda c, r: "x")
    r = ai.CURRENT = ai.Round("confirm", ai.Confirm("Anrufen?", lambda: pytest.fail("no call")), "de", "casual")
    if answer:
        heard(r, answer)
        run_idle(ai)
    else:
        r.give_up()  # silence
    assert ai.learned_contacts() == {} and ai.LEARN is None


def test_spelled_alike_or_learned_teaches_nothing(ai, book):
    ai.pick_contact("Anna", True, "de", Rnd(), lambda c, r: "x")
    assert ai.LEARN is None


def test_a_new_request_drops_what_was_found_by_sound(ai, bus, monkeypatch):
    monkeypatch.setattr(ai, "llm", lambda *a, **k: "time - casual de")
    ai.LEARN = ("Zooban", "Siobhan Kelly")
    r = ai.CURRENT = ai.Round()
    heard(r, "Wie spät ist es")
    run_idle(ai)
    assert ai.LEARN is None


def test_several_by_sound_teach_the_one_picked(ai, book):
    rnd = Rnd()
    q = ai.pick_contact("Danyel Webr", False, "de", rnd, lambda c, r: c[0])
    assert q.startswith("Hab 2 gefunden") and ai.context().learn == "Danyel Webr"
    assert ai.follow_up(ai.context(), "Danielle", True, "de", Rnd()) == "Danielle Webber"
    assert ai.learned_contacts() == {"danyel webr": "Danielle Webber"}


def test_several_spelled_alike_teach_nothing(ai, book):
    ai.pick_contact("Dani", True, "de", Rnd(), lambda c, r: c[0])  # in both names, a whole word of neither
    assert ai.context().learn is None
    ai.follow_up(ai.context(), "den ersten", True, "de", Rnd())
    assert ai.learned_contacts() == {}


# --- the store of learned names ---------------------------------------------------------------------------------
def test_learned_names_are_kept_in_the_data_directory(ai, tmp_path):
    ai.learn_contact(" Christoph ", "Krzysztof Nowak")
    path = tmp_path / "data" / "plinius-ai" / "learned.json"
    assert json.loads(path.read_text()) == {"contacts": {"christoph": "Krzysztof Nowak"}}
    assert not (path.parent / "learned.json.tmp").exists()


def test_a_name_heard_as_it_is_is_not_learned(ai):
    ai.learn_contact("Anna Müller", "Anna Müller")
    ai.learn_contact("  ", "Anna Müller")
    assert ai.learned_contacts() == {}


def test_learned_names_newest_last_and_at_most_200(ai, monkeypatch):
    logged = []
    monkeypatch.setattr(ai, "log", logged.append)
    for i in range(ai.LEARN_MAX + 2):
        ai.learn_contact(f"heard {i}", f"Name {i}")
    ai.learn_contact("heard 5", "Other")  # learned again: newest
    names = ai.learned_contacts()
    assert len(names) == ai.LEARN_MAX and "heard 0" not in names and "heard 1" not in names
    assert list(names)[-1] == "heard 5" and names["heard 5"] == "Other"
    # The log never holds the names
    assert logged[-1] == {"learned": "contact"}


@pytest.mark.parametrize("content", ["not json", "[]", '{"contacts": []}', '{"other": 1}'])
def test_a_broken_store_is_empty(ai, tmp_path, content):
    path = tmp_path / "data" / "plinius-ai" / "learned.json"
    path.parent.mkdir(parents=True)
    path.write_text(content)
    assert ai.learned_contacts() == {}
    ai.learn_contact("Christoph", "Krzysztof Nowak")
    assert ai.learned_contacts() == {"christoph": "Krzysztof Nowak"}


def test_unlearning_what_was_never_learned_writes_nothing(ai, tmp_path):
    ai.unlearn_contact("christoph")
    assert not (tmp_path / "data" / "plinius-ai" / "learned.json").exists()


# --- "Ja" after "Meinst du …?" is an answer, not a stray sound -----------------------------------------------
def test_a_short_yes_answers_a_question(ai, book, bus):
    session, _owned, _calls, said, logged = bus
    ai.pick_contact("Christoph", True, "de", Rnd(), lambda c, r: "Angerufen.")
    r = ai.CURRENT = ai.Round("follow", seconds=7)
    heard(r, "Ja")
    run_idle(ai)
    assert said == ["Angerufen."] and logged[-1]["intent"] == "followup"


def test_a_short_yes_without_a_question_ends_it(ai, bus):
    session, _owned, _calls, said, logged = bus
    r = ai.CURRENT = ai.Round("follow", seconds=5)
    heard(r, "Ja")
    run_idle(ai)
    assert said == [] and logged[-1]["result"] == "closed"


# --- the language model warmed up after a start -----------------------------------------------------------------
class Llama:
    """llama-server as warm_prompts sees it: /health answers status by status, then every POST with 200."""

    def __init__(self, health=(200,), post=200):
        self.health, self.post, self.asked = list(health), post, []

    def connection(self, host, port=None, timeout=None):
        server = self

        class Conn:
            def request(self, method, path, body, headers):
                server.asked.append((method, path, json.loads(body) if body else None))
                if server.health and server.health[0] is OSError:
                    server.health.pop(0)
                    raise ConnectionRefusedError()

            def getresponse(self):
                method, path, _ = server.asked[-1]
                status = (server.health.pop(0) if len(server.health) > 1 else server.health[0]) \
                    if method == "GET" else server.post
                return types.SimpleNamespace(status=status, read=lambda: b"")

            def close(self):
                pass
        assert (host, port, timeout) == ("localhost", None, 60)  # through the Unix socket (llm_connection)
        return Conn()


@pytest.fixture
def warm(ai, monkeypatch):
    logged = []
    monkeypatch.setattr(ai, "GLib", types.SimpleNamespace(idle_add=lambda fn, entry: logged.append((fn, entry))))
    monkeypatch.setattr(ai, "CURRENT", None)

    def run(server, **kw):
        logged.clear()
        monkeypatch.setattr(ai.http.client, "HTTPConnection", server.connection)
        ai.warm_prompts(**kw)
        (fn, entry), = logged
        assert fn is ai.log
        return entry
    return run


def test_warm_up_reads_every_fixed_prompt_once_when_the_model_is_there(ai, warm):
    server = Llama(health=(OSError, 503, 200))  # not listening yet, then loading, then there
    slept = []
    entry = warm(server, sleep=slept.append)
    assert slept == [ai.WARM_POLL, ai.WARM_POLL]
    posts = [body for method, path, body in server.asked if method == "POST"]
    assert [b["messages"][0]["content"] for b in posts] == [ai.S1, *ai.S2.values()]
    assert all(b["max_tokens"] == 1 and b["messages"][1] == {"role": "user", "content": "."} for b in posts)
    assert all(path == "/v1/chat/completions" for method, path, _ in server.asked if method == "POST")
    assert entry["warm"] == entry["of"] == 1 + len(ai.S2) and "stopped" not in entry


def test_warm_up_gives_way_to_a_request(ai, warm, monkeypatch):
    server = Llama()
    real = server.connection

    def busy_after_two(*a, **kw):
        if sum(1 for m, _, _ in server.asked if m == "POST") == 2:
            monkeypatch.setattr(ai, "CURRENT", object())  # the button was pressed
        return real(*a, **kw)
    server.connection = busy_after_two
    entry = warm(server)
    # The prompt being read when the button came is finished, no other one starts
    assert entry["warm"] == 3 and entry["stopped"] == "request"


def test_warm_up_stops_on_an_error_and_without_a_model(ai, warm, monkeypatch):
    assert warm(Llama(post=500)) | {"t": 0} == {"warm": 0, "of": 1 + len(ai.S2), "stopped": "error", "t": 0}
    clock = iter(range(0, 1000, 100))
    monkeypatch.setattr(ai.time, "monotonic", lambda: next(clock))
    server = Llama(health=(503,))  # loading for ever: no model linked
    entry = warm(server, sleep=lambda s: None)
    assert entry["stopped"] == "no model" and entry["warm"] == 0
    assert not any(m == "POST" for m, _, _ in server.asked)

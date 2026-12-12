# plinius-ai: an SMS conversation by voice - who wrote, read out, reply, the next one. Chatty's history is a
# database built here with its tables; contacts, sending and the model are faked.

import time
import types

import pytest

from test_desktop_plinius_ai_news import (ANNA, TOM, Rnd, add_message, add_thread, ai, chatty_db,  # noqa: F401
                                          mark_unread_from)

NOW = int(time.time())


@pytest.fixture
def phone(ai, tmp_path, monkeypatch):
    """Tom wrote last (unread), Anna twice before (unread), an unknown number long ago (read)."""
    path = tmp_path / "chatty-history.db"
    db = chatty_db(path)
    w = types.SimpleNamespace(sent=[], fail=None)
    w.unknown = add_thread(db, "+4940777888")
    add_message(db, w.unknown, "Paket ist da.", t=NOW - 86400)
    w.anna = add_thread(db, "+491701234567")
    add_message(db, w.anna, "Alt und gelesen.", t=NOW - 7200)
    add_message(db, w.anna, "Danke!", direction=-1, t=NOW - 7100)
    mark_unread_from(db, w.anna, add_message(db, w.anna, "Kommst du heute?", t=NOW - 900))
    add_message(db, w.anna, "Bring Brot mit.", t=NOW - 800)
    w.tom = add_thread(db, "+4930555123")
    mark_unread_from(db, w.tom, add_message(db, w.tom, "Ruf mal an.", t=NOW - 60))
    db.commit()
    db.close()
    monkeypatch.setattr(ai, "CHATTY_DB", str(path))
    book = {ai.tail(ANNA[1][1][2]): ANNA, ai.tail(TOM[1][1][2]): TOM}
    monkeypatch.setattr(ai, "contacts_by_number", lambda: book)
    monkeypatch.setattr(ai, "lookup_contacts", lambda name: (name, [c for c in (ANNA, TOM) if name.lower() in c[0].lower()],
                                                            "exact"))

    def send(number, text):
        if w.fail:
            raise ai.NotSent(w.fail)
        w.sent.append((number, text))
    monkeypatch.setattr(ai, "send_sms", send)
    ai.ACCESS = set(ai.AREAS)
    return w


def ask(ai, text, f=False, lang="de"):
    rnd = Rnd()
    return ai.follow_up(ai.context(), text, f, lang, rnd), rnd


def news(ai, text, f=False, lang="de"):
    rnd = Rnd()
    return ai.do_news(text, f, lang, rnd), rnd


def test_the_whole_conversation(ai, phone):
    reply, rnd = news(ai, "Hab ich neue SMS?")
    assert reply == "3 neue Nachrichten, von Tom Muster und Anna Beispiel. Vorlesen?" and rnd.listen == ai.FOLLOW_ASK
    reply, rnd = ask(ai, "Ja")
    assert reply == "Tom Muster: Ruf mal an. Antworten?" and rnd.listen == ai.FOLLOW_ASK
    assert ask(ai, "Nein")[0] == "Noch 2 neue Nachrichten von Anna Beispiel. Vorlesen?"
    assert ask(ai, "Ja bitte")[0] == "Anna Beispiel: Kommst du heute? Bring Brot mit. Antworten?"
    reply, rnd = ask(ai, "Ja")
    assert reply == "Was soll ich antworten?" and rnd.listen == ai.FOLLOW_ASK
    reply, _ = ask(ai, "bin gleich da")
    assert isinstance(reply, ai.Confirm) and reply.question == "„Bin gleich da“ an Anna Beispiel senden?"
    assert reply.action() == "SMS ist unterwegs."  # Tom was passed over: no more to offer
    assert phone.sent == [("+491701234567", "Bin gleich da")]
    assert ask(ai, "Gibt es noch eine?")[0] == "Keine weiteren neuen Nachrichten."


def test_after_sending_the_next_is_offered_and_listened_for(ai, phone):
    news(ai, "Neue Nachrichten?")
    assert ask(ai, "Lies vor")[0] == "Tom Muster: Ruf mal an. Antworten?"
    reply, _ = ask(ai, "Antworte: Mach ich gleich")
    assert reply.question == "„Mach ich gleich“ an Tom Muster senden?"
    said = reply.action()
    assert said == "SMS ist unterwegs. Noch 2 neue Nachrichten von Anna Beispiel. Vorlesen?" and isinstance(said, ai.Ask)
    assert ai.context().asks == "read"
    assert ask(ai, "Ja")[0].startswith("Anna Beispiel: Kommst du heute?")


def test_who_wrote_then_read(ai, phone):
    reply, rnd = news(ai, "Von wem ist die SMS?")
    assert reply == "Neue Nachrichten von Tom Muster und Anna Beispiel. Vorlesen?" and rnd.listen == ai.FOLLOW_ASK
    assert ask(ai, "Von wem?")[0] == "Von Tom Muster und Anna Beispiel. Vorlesen?"
    assert ask(ai, "Lies die von Anna vor")[0] == "Anna Beispiel: Kommst du heute? Bring Brot mit. Antworten?"
    assert ask(ai, "Wer war das?")[0] == "Von Anna Beispiel. Antworten?"


def test_the_next_one_read_at_once(ai, phone):
    news(ai, "Lies mir die neuen Nachrichten vor")
    assert ai.context().asks == "reply"  # read at once: Tom's
    assert ask(ai, "Lies die nächste vor")[0] == "Anna Beispiel: Kommst du heute? Bring Brot mit. Antworten?"
    assert ask(ai, "Weiter")[0] == "Keine weiteren neuen Nachrichten."


def test_reply_said_indirectly_goes_through_the_model(ai, phone, monkeypatch):
    monkeypatch.setattr(ai, "llm", lambda *a, **k: "Anna | Ich komme später.")
    news(ai, "Lies die SMS von Anna vor")
    reply, _ = ask(ai, "Antworte ihr, dass ich später komme", f=True)
    assert reply.question == "Soll ich „Ich komme später.“ an Anna Beispiel senden?"


@pytest.mark.parametrize("text, body", [
    ("Antworte: bin unterwegs", "Bin unterwegs"), ("bitte antworten, blablabla", "Blablabla"),
    ("Schreib ihr zurück „Okay“", "Okay"), ("Antworte ihr bitte: Ja gerne.", "Ja gerne."),
])
def test_reply_bodies(ai, text, body):
    assert ai.reply_body(text) == body


def test_reply_asks_what_when_nothing_follows_and_can_be_cancelled(ai, phone):
    news(ai, "Lies die neue SMS vor")
    reply, rnd = ask(ai, "Antworten")
    assert reply == "Was soll ich antworten?" and rnd.listen == ai.FOLLOW_ASK
    assert ask(ai, "Abbrechen")[0] == "Abgebrochen."
    assert phone.sent == []


def test_an_unknown_number(ai, phone):
    reply, _ = news(ai, "Wer hat mir eine SMS geschickt?")
    assert reply.startswith("Neue Nachrichten von Tom Muster")
    ai.SMS_SEEN.update({phone.tom: 10 ** 6, phone.anna: 10 ** 6})  # read out already: the newest is said
    reply, rnd = news(ai, "Wer hat mir zuletzt geschrieben?")
    assert reply.startswith("Die letzte Nachricht kam heute um ") and reply.endswith(" von Tom Muster. Vorlesen?")
    assert ask(ai, "Ja")[0].startswith("Tom Muster, heute um ")
    ai.forget()
    ctx = ai.sms_context(Rnd(), [ai.Chat(phone.unknown, "+4940777888", None)], "de")
    assert ai.follow_sms(ctx, "Wer ist das?", False, "de", Rnd()) == \
        "Von einer unbekannten Nummer, plus 4 9 4 0 7 7 7 8 8 8. Vorlesen?"
    assert ai.follow_sms(ctx, "Lies vor", False, "de", Rnd()).startswith("Unbekannte Nummer, gestern um ")
    reply = ai.follow_sms(ctx, "Antworte: Danke", False, "de", Rnd())
    assert reply.question == "„Danke“ an die Nummer plus 4 9 4 0 7 7 7 8 8 8 senden?"
    reply.action()
    assert phone.sent == [("+4940777888", "Danke")]


def test_no_new_messages(ai, phone):
    ai.SMS_SEEN.update({phone.tom: 10 ** 6, phone.anna: 10 ** 6})
    assert news(ai, "Lies die neue Nachricht vor")[0] == "Keine neuen Nachrichten."
    assert news(ai, "Lies die letzte Nachricht vor")[0].startswith("Tom Muster, heute um ")


def test_from_a_contact_by_name(ai, phone):
    assert news(ai, "Was hat Tom geschrieben?")[0] == "Tom Muster: Ruf mal an. Antworten?"
    assert news(ai, "Was hat mir Tom geschrieben?")[0].startswith("Tom Muster, heute um ")  # read out already
    assert news(ai, "What did Anna text?", lang="en")[0] == "Anna Beispiel: Kommst du heute? Bring Brot mit. Reply?"
    ai.ACCESS.discard("contacts")
    assert news(ai, "Was hat Tom geschrieben?")[0] == "Kein Zugriff auf Kontakte erlaubt."


def test_from_a_contact_who_never_wrote(ai, phone, monkeypatch):
    monkeypatch.setattr(ai, "lookup_contacts", lambda name: (name, [("Oma", [("TEL", "CELL", "+4989111")])], "exact"))
    assert news(ai, "Lies die Nachricht von Oma vor")[0] == "Von Oma finde ich keine Nachricht."


def test_call_back_and_when(ai, phone):
    news(ai, "Lies die neue SMS vor")
    reply, _ = ask(ai, "Wann kam die?")
    assert reply.startswith("Heute um ")
    reply, _ = ask(ai, "Ruf ihn zurück")
    assert isinstance(reply, ai.Confirm) and reply.question == "Tom Muster anrufen?"


def test_not_sent(ai, phone):
    phone.fail = "modem"
    news(ai, "Lies die neue SMS vor")
    reply, _ = ask(ai, "Antworte: Gleich")
    assert reply.action() == "Ohne Mobilfunk geht keine SMS raus. Die SMS ist nicht gesendet."


def test_other_requests_are_not_taken(ai, phone):
    news(ai, "Lies die neue SMS vor")
    assert ask(ai, "Mach den Hotspot an")[0] is None
    assert ask(ai, "Wie wird das Wetter morgen?")[0] is None


def test_without_messages_area(ai, phone):
    ai.ACCESS.discard("messages")
    assert news(ai, "Von wem ist die SMS?")[0] == "Kein Zugriff auf Nachrichten erlaubt."


@pytest.mark.parametrize("text, model, intent", [
    ("Von wem ist die SMS?", "question", "news"), ("Wer hat mir geschrieben?", "question", "news"),
    ("Lies mir die neue Nachricht vor", "message", "news"), ("Was hat Tom geschrieben?", "question", "news"),
    ("Lies die letzte SMS von Anna vor", "message", "news"), ("Read my new texts", "message", "news"),
    ("Who texted me?", "question", "news"), ("Qui m'a écrit ?", "question", "news"),
    ("¿Quién me ha escrito?", "question", "news"), ("Schreib Anna eine SMS: bin da", "message", "message"),
])
def test_rules(ai, text, model, intent):
    assert ai.rules(text, model) == intent


def test_in_other_languages(ai, phone):
    assert news(ai, "Any new texts?", lang="en")[0] == "3 new messages, from Tom Muster and Anna Beispiel. Read them?"
    assert ask(ai, "Yes", lang="en")[0] == "Tom Muster: Ruf mal an. Reply?"
    assert ask(ai, "Reply: on my way", lang="en")[0].question == "Send “On my way” to Tom Muster?"
    ai.forget()
    assert news(ai, "Nouveaux messages ?", lang="fr")[0].endswith("Je les lis ?")
    assert ask(ai, "Suivant", lang="fr")[0] == "Encore 2 nouveaux messages de Anna Beispiel. Je lis ?"
    assert ask(ai, "Oui", lang="fr")[0].endswith("Vous répondez ?")
    assert ask(ai, "Réponds: d'accord", lang="fr")[0].question == "J'envoie « D'accord » à Anna Beispiel ?"
    ai.forget()
    ai.SMS_SEEN.clear()  # all read out by now: anew
    assert news(ai, "¿Mensajes nuevos?", lang="es")[0].endswith("¿Los leo?")
    assert ask(ai, "Sí", lang="es")[0].endswith("¿Respondes?")
    assert ask(ai, "Responde: vale", lang="es")[0].question == "¿Mando «Vale» a Tom Muster?"


def test_a_message_read_aloud_as_it_came_can_be_answered(ai, phone, monkeypatch):
    monkeypatch.setattr(ai, "read_messages_mode", lambda: "always")
    monkeypatch.setattr(ai, "prefs", lambda: dict(ai.PREFS, **{"data-access": list(ai.AREAS)}))
    monkeypatch.setattr(ai, "default_sink", lambda: "")
    monkeypatch.setattr(ai, "locked", lambda: False)
    monkeypatch.setattr(ai, "calls_busy", lambda: False)
    monkeypatch.setattr(ai, "speak", lambda *a, **k: None)
    monkeypatch.setattr(ai, "READ_ALOUD", {"last": 1})
    ai.announce_messages()
    ctx = ai.context()
    assert ctx.kind == "sms" and ctx.items[ctx.focus].name == "Tom Muster"
    assert ask(ai, "Antworte: Mach ich")[0].question == "„Mach ich“ an Tom Muster senden?"
    assert news(ai, "Gibt es neue SMS?")[0] == "2 neue Nachrichten, von Anna Beispiel. Vorlesen?"  # Tom read out, Anna too old


def test_more_than_three_senders(ai):
    chats = [ai.Chat(k, f"+49170{k}", name) for k, name in enumerate(("Anna", "Tom", "Uli", "Eva", "Max"))]
    assert ai.offer_read(chats, False, "de") == "Neue Nachrichten von Anna, Tom, Uli und 2 weiteren. Vorlesen?"


def test_counted(ai, phone):
    news(ai, "Neue SMS?")
    assert ask(ai, "Lies die zweite vor")[0].startswith("Anna Beispiel: Kommst du heute?")


def test_call_back_an_unknown_number(ai, phone):
    ctx = ai.sms_context(Rnd(), [ai.Chat(phone.unknown, "+4940777888", None)], "de")
    reply = ai.follow_sms(ctx, "Ruf zurück", False, "de", Rnd())
    assert isinstance(reply, ai.Confirm) and "4 9 4 0 7 7 7 8 8 8" in reply.question


def test_nothing_to_go_on(ai, phone):
    ctx = ai.sms_context(Rnd(), [], "de")
    assert ai.follow_sms(ctx, "Lies vor", False, "de", Rnd()) is None


def test_an_empty_history(ai, tmp_path, monkeypatch):
    path = tmp_path / "empty.db"
    chatty_db(path).close()
    monkeypatch.setattr(ai, "CHATTY_DB", str(path))
    monkeypatch.setattr(ai, "contacts_by_number", lambda: {})
    ai.ACCESS = set(ai.AREAS)
    assert news(ai, "Lies die letzte Nachricht vor")[0] == "Da ist keine Nachricht."


def test_a_dry_run_sends_nothing(ai, phone, monkeypatch):
    monkeypatch.setattr(ai, "DRY", True)
    news(ai, "Lies die neue SMS vor")
    assert ask(ai, "Antworte: Gleich")[0].action() is None and phone.sent == []


def test_a_sent_reply_that_offers_the_next_listens_for_the_answer(ai, monkeypatch):
    said, heard = [], []
    monkeypatch.setattr(ai, "speak", lambda text, lang, then=None: said.append(text) or then and then())
    monkeypatch.setattr(ai, "listen_again", heard.append)
    monkeypatch.setattr(ai, "locked", lambda: False)
    monkeypatch.setattr(ai, "end_round", lambda: heard.append("end"))
    r = ai.Round.__new__(ai.Round)
    r.t, r.lang, r.style = {"press": 0.0}, "de", "casual"
    r.confirm = ai.Confirm("„Okay“ an Tom senden?", lambda: ai.Ask("SMS ist unterwegs. Noch eine. Vorlesen?"))
    assert r.finish_confirm("Ja") is False
    assert said == ["SMS ist unterwegs. Noch eine. Vorlesen?"] and heard == [ai.FOLLOW_ASK]

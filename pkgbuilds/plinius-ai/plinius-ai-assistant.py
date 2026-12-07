#!/usr/bin/env python3
"""Voice assistant on the assistant button (prototype 2, plinius-ai-assistant.service, off by default).

The language model answers on 127.0.0.1:8099 (plinius-ai-llm.service: llama-server with the model at
~/.local/share/plinius-ai/models/assistant.gguf). The log goes to ~/.local/state/plinius-ai/assistant.log.

Assistant button -> org.plinius.Dictate1 -> stage 1 (category, Gemma 4 E2B with a grammar) -> service rules ->
stage 2 (details with a grammar per category) -> action -> reply from templates -> org.plinius.Speech1.
Calls, calendar entries and switching Wi-Fi off ask back ("ja"/"nein") before they act.
"Gibt's was Neues?" names the missed calls (Calls), the unread messages (Chatty), the other notifications
(Phosh's list, phosh-plinius 0143) and what is left of today; "Ruf zurück" and "Lies sie vor" refer to it.
Emilia (her MCP) plays by name, by genre ("Spiel Reggae": the library's tracks of it shuffled, else a saved
station tagged with it), the newest or an earlier episode of a subscribed podcast ("die vorletzte Folge von …"),
the first YouTube hit for a song, tells what is new in the subscriptions (episodes not started, videos not
played, from the last week) and records a voice memo: announced first, then recorded until the assistant
button (any press set for the assistant, or a long press at "Nothing") ends and saves it.
Mail and SMS stay drafts. Personal data never reaches the log: for contact, call, calendar, mail and SMS
rounds only the category and timings are logged.
Follow-up questions ("Wo ist der zweite?", "Und morgen?", "Den zweiten") refer to the events or contacts the
last answer named; that context stays in memory only, for two minutes, and is dropped when the phone locks.
After a spoken answer the microphone stays open five seconds (follow-up-listening): the next question or command
needs no button.
What it does now is on the session bus (org.plinius.Assistant1, property State: idle, listening, working):
Phosh lights the notch from it, a wobbling rim while it listens and pulsing waves while it works.
Every turn (what was heard, what it said, a command carried out without a word) goes into the conversation
history ~/.local/share/plinius-ai/conversations.sqlite and out as the signal Turn: the Assistant app
(plinius-ai-conversations) shows the conversations, the current one live. A turn more than ten minutes after
the last starts a new conversation; conversations older than history-days (org.plinius.ai) are dropped, 0
keeps none. Unlike the log, the history holds what was said, personal data included: it stays in the user's
home and nowhere else.
The button is plinius-assist's: the press set for the voice assistant in GNOME Settings > Assistant Button
(org.plinius.assistant-button, short, double or long) calls Press on org.plinius.Assistant1. The first start
puts the assistant on a short press unless a press has it already (button-claimed in org.plinius.ai); after
that the setting alone decides. Pressed again while the assistant listens, the button ends the request (a
question it asked counts as no); three seconds without a word after the button end it too. While the assistant
thinks or speaks the button interrupts: what it says stops, what it heard or was working on is dropped, a
question it asked counts as no, and it listens anew. A long press left at "Nothing" calls Stop: it only stops.
Music it interrupts stays turned down until the new request is done.
With a Bluetooth headset or car kit as the input (audio-hal-bridge's source hal_headset_input), it listens
through the headset's microphone, and a long press on the headset (AT+BVRA, pipewire-audio-plinius 0004:
signal org.plinius.HandsFree1.VoiceRecognition) starts a request as the button does; pressed again it ends it.
The whole conversation then stays in hands-free (a recording to nowhere holds the voice link), the windows for
words start once the link stands, and two short notes in the headset say so.
"""
import collections, contextlib, datetime, difflib, glob, html, http.client, json, math, os, re, signal, socket, sqlite3, struct, subprocess, sys
import threading, time
import unicodedata, urllib.parse, urllib.request, uuid
import gi
gi.require_version("Gio", "2.0")
gi.require_version("EDataServer", "1.2")
gi.require_version("EBook", "1.2")
gi.require_version("EBookContacts", "1.2")
gi.require_version("ECal", "2.0")
gi.require_version("ICalGLib", "4.0")
from gi.repository import Gio, GLib, EDataServer, EBook, EBookContacts, ECal, ICalGLib

LLM = "http://127.0.0.1:8099/v1/chat/completions"
STATE = os.path.join(os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state"), "plinius-ai")
LOG = os.path.join(STATE, "assistant.log")
DATA = os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), "plinius-ai")
HISTORY = os.path.join(DATA, "conversations.sqlite")
GAP = 600  # seconds after the last turn a new conversation starts (plinius-ai-conversations uses the same)
APP_ID = "org.plinius.AI"
SYSLANG = (os.environ.get("LANG") or "de").split("_")[0] or "de"
QUIET = 3  # seconds without a word after the button (or after a sound that held none): the request ends
DRY = False
PERSONAL = {"contact", "call", "email", "message", "calendar", "followup", "news"}
LOCKED_OK = {"time", "date", "battery", "timer", "question", "other"}
LOCKED_SETTINGS = {"torch", "silent", "volume", "brightness"}
LOCKED_MUSIC = {"pause", "resume", "next", "previous", "now_playing", "seek", "sleep", "memo"}

G1 = (
    'root ::= intent " " minutes " " style " " lang\n'
    'intent ::= "time" | "date" | "battery" | "timer" | "setting" | "contact" | "call" | "email" | "message" '
    '| "calendar" | "music" | "question" | "other"\n'
    'minutes ::= "-" | [1-9] | [1-9] [0-9] | [1-9] [0-9] [0-9]\n'
    'style ::= "formal" | "casual"\n'
    'lang ::= "de" | "en" | "fr" | "es" | "it" | "nl" | "pl" | "pt" | "ru" | "other"\n'
)
S1 = (
    "Classify what the user said to a phone's voice assistant. Output four words: intent minutes style lang.\n"
    "intent: time, date, battery, timer (countdown of some minutes), "
    "setting (switch or change something on the phone: torch/light, silent/sound, wifi, bluetooth, mobile data, "
    "airplane mode, location, hotspot, brightness, volume, do not disturb, dark mode, night light, rotation, alarm clock / wake up, "
    "NFC, USB, file sharing, VNC desktop, streaming, business card, VPN, keep the screen on, take a screenshot), "
    "contact (look up a person's number, email, address or birthday), call (phone someone or a number), "
    "email (write an email), message (write an SMS), calendar (appointments: list, next, add, move, delete), "
    "music (play, pause, skip music, radio, podcasts, YouTube, a genre, playlists, what is playing, music sleep timer, "
    "new podcast episodes or videos of subscriptions, recording a voice memo), "
    "question (any other question, also questions about a setting's state), other (anything else).\n"
    "minutes: timer length in minutes, else -.\n"
    "style: formal (Sie, vous, please, would you) or casual (du, tu, slang, fragments); German du-forms are casual even with bitte.\n"
    "lang: language of the user's words.\n"
    "Examples:\n"
    "Ey, Uhr jetzt -> time - casual de\n"
    "Wie spät ist es bitte? -> time - formal de\n"
    "Wecker in 'ner halben Stunde -> timer 30 casual de\n"
    "Mach bitte das Licht an. -> setting - casual de\n"
    "Handy auf lautlos -> setting - casual de\n"
    "Lauter -> setting - casual de\n"
    "Weck mich um halb sieben -> setting - casual de\n"
    "Würden Sie bitte das WLAN ausschalten? -> setting - formal de\n"
    "Mach ein Bildschirmfoto -> setting - casual de\n"
    "Ist Bluetooth an? -> question - casual de\n"
    "Wie ist die Nummer von Anna? -> contact - casual de\n"
    "Wann hat Tom Geburtstag? -> contact - casual de\n"
    "Ruf bitte Anna an. -> call - casual de\n"
    "Wähl 0 1 2 3 4 -> call - casual de\n"
    "Schreib Tom eine Mail, dass das Treffen ausfällt -> email - casual de\n"
    "Schick Anna eine SMS: bin unterwegs -> message - casual de\n"
    "Schreib Paul, dass ich später komme -> message - casual de\n"
    "Was steht heute an? -> calendar - casual de\n"
    "Spiel was von Nena -> music - casual de\n"
    "Mach Radio Bremen an -> music - casual de\n"
    "Welches Lied ist das? -> music - casual de\n"
    "Schlaf-Timer 20 Minuten -> music - casual de\n"
    "Spiel Reggae -> music - casual de\n"
    "Spiel das Lied Wonderwall bei YouTube -> music - casual de\n"
    "Gibt es neue Folgen bei meinen Podcasts? -> music - casual de\n"
    "Starte ein Memo -> music - casual de\n"
    "Wie spät ist es in Tokio? -> question - casual de\n"
    "Pourriez-vous couper le son ? -> setting - formal fr"
)

TXT = r'[^\n|]{1,60}'
G2 = {
    "setting": ('root ::= name " " value\n'
                'name ::= "torch" | "silent" | "wifi" | "bluetooth" | "mobile_data" | "airplane" | "location" | "hotspot" | "brightness" '
                '| "volume" | "dnd" | "dark_mode" | "night_light" | "rotation" | "alarm" | "nfc" | "cellular" | "usb_files" | "usb_network" '
                '| "usb_internet" | "usb" | "file_sharing" | "vnc" | "cardshare" | "cast" | "vpn" | "caffeine" | "screenshot" | "other"\n'
                'value ::= "on" | "off" | "up" | "down" | [0-9] | [1-9] [0-9] | "100" | [0-2] [0-9] ":" [0-5] [0-9]\n'),
    "contact": f'root ::= field " " name\nfield ::= "phone" | "email" | "address" | "birthday" | "all" | "other"\nname ::= {TXT}\n',
    "call": f'root ::= kind " " target\nkind ::= "mobile" | "home" | "work" | "any"\ntarget ::= {TXT}\n',
    "email": f'root ::= to " | " body\nto ::= {TXT}\nbody ::= [^\\n]{{1,200}}\n',
    "message": f'root ::= to " | " body\nto ::= {TXT}\nbody ::= [^\\n]{{1,200}}\n',
    "calendar": (f'root ::= action " | " when " | " title\naction ::= "list" | "next" | "add" | "move" | "delete"\n'
                 f'when ::= "-" | {TXT}\ntitle ::= "-" | {TXT}\n'),
    "music": (f'root ::= tool " | " arg\n'
              'tool ::= "play_any" | "play_album" | "play_playlist" | "play_station" | "play_podcast" | "play_genre" | "play_youtube" '
              '| "pause" | "resume" | "next" | "previous" | "now_playing" | "shuffle_on" | "shuffle_off" | "repeat_on" | "repeat_off" '
              '| "sleep" | "favorite" | "seek" | "subscriptions" | "memo"\n'
              f'arg ::= "-" | {TXT}\n'),
}
S2 = {
    "setting": "Which phone setting and which new value? Output: name value. Values: on, off, up, down, a percent "
               "number, or HH:MM (24 h) for the alarm clock. torch is the flashlight, silent is the ringer off (silent on = mute).\n"
               "Examples:\nLicht an -> torch on\nHandy lautlos -> silent on\nTon wieder an -> silent off\nWLAN aus -> wifi off\nMach das Display heller -> brightness up\n"
               "Helligkeit auf 40 Prozent -> brightness 40\nWeck mich morgen um halb sieben -> alarm 06:30\n"
               "Bitte nicht stören an -> dnd on\nLauter -> volume up\nLeiser -> volume down\nBlaufilter an -> night_light on\nDunkelmodus aus -> dark_mode off\nNFC einschalten -> nfc on\n"
               "Mobile Daten aus -> mobile_data off\nMobilfunk ausschalten -> cellular off\nFlugmodus an -> airplane on\n"
               "Hotspot an -> hotspot on\nDateifreigabe aktivieren -> file_sharing on\nUSB-Dateifreigabe an -> usb_files on\n"
               "USB-Netzwerk an -> usb_network on\nInternet über USB teilen -> usb_internet on\nUSB aus -> usb off\n"
               "VNC-Desktop einschalten -> vnc on\nVisitenkarte teilen -> cardshare on\nStreaming beenden -> cast off\n"
               "VPN verbinden -> vpn on\nBildschirm anlassen -> caffeine on\nLass den Bildschirm an -> caffeine on\n"
               "Bildschirm darf wieder ausgehen -> caffeine off\nMach ein Bildschirmfoto -> screenshot on\n"
               "Schalte den Energiesparmodus an -> other on",
    "contact": "Which detail of which person? Output: field name (the name as said).\nExamples:\n"
               "Wie ist die Nummer von Anna? -> phone Anna\nWann hat Tom Geburtstag? -> birthday Tom\n"
               "Wo wohnt Oma? -> address Oma\nGib mir Toms Mailadresse -> email Tom\nWie alt ist Tom? -> other Tom\nWer ist Toms Chef? -> other Tom",
    "call": "Whom to call? Output: kind target (name as said, or the digits).\nExamples:\n"
            "Use any unless the user names the line: Handy/mobile/portable -> mobile, Büro/Arbeit/work/office/bureau -> work, "
            "zu Hause/Festnetz/home/maison -> home.\n"
            "Ruf Anna auf dem Handy an -> mobile Anna\nRuf Tom an -> any Tom\nCall Sue at work -> work Sue\n"
            "Appelle Luc -> any Luc\nWähl null eins zwei drei vier -> any 01234",
    "email": "Recipient and the text of the email in the user's language and style, written as the user would "
             "send it. Output: recipient | text.\nExamples:\nSchreib Tom eine Mail, dass das Treffen ausfällt -> "
             "Tom | Hallo Tom, das Treffen fällt aus. Viele Grüße",
    "message": "Recipient and the text of the SMS, short, as the user would send it. Output: recipient | text.\n"
               "Examples:\nSchick Anna eine SMS: bin unterwegs -> Anna | Bin unterwegs.\n"
               "Schreib Paul, dass ich später komme -> Paul | Ich komme später.",
    "calendar": "Calendar action, the time words copied exactly as the user said them, in the user's language (never translate), and the title. Output: action | when | title "
                "(- if missing).\nExamples:\nWas steht heute an? -> list | heute | -\nWann ist mein nächster Termin? -> next | - | -\n"
                "Trag morgen um 15 Uhr Zahnarzt ein -> add | morgen um 15 Uhr | Zahnarzt\n"
                "Verschieb den Zahnarzt auf Freitag -> move | Freitag | Zahnarzt\nLösch das Training am Montag -> delete | Montag | Training",
    "music": "Which music action and its argument (name as said, seconds, minutes). Output: tool | arg (- if none). "
             "Use play_any for a name unless the user says the kind: Album, Playlist, Sender/Radio/station, Podcast/Folge/episode, "
             "YouTube; play_genre for a kind of music (Reggae, Rap, Hip-Hop, Jazz, Klassik); the argument of play_podcast is the "
             "show's name only. subscriptions: new episodes or videos of what the user subscribed to; memo: start recording a voice memo.\n"
             "Examples:\nSpiel was von Nena -> play_any | Nena\nPlay Thriller -> play_any | Thriller\nMach Radio Bremen an -> play_station | Radio Bremen\n"
             "Spiel den Radiosender eins live -> play_station | eins live\nMach Big FM an -> play_station | Big FM\n"
             "Spiel meine Playlist Sport -> play_playlist | Sport\nSpiel das Album Mensch -> play_album | Mensch\nPause -> pause | -\nNächstes Lied -> next | -\n"
             "Spiel bitte Reggae-Musik -> play_genre | Reggae\nSpiel Hip-Hop -> play_genre | Hip-Hop\n"
             "Spiel das Lied Wonderwall bei YouTube -> play_youtube | Wonderwall\n"
             "Spiel die vorletzte Folge von Lage der Nation -> play_podcast | Lage der Nation\n"
             "Spiel einen Podcast von Logbuch Netzpolitik -> play_podcast | Logbuch Netzpolitik\n"
             "Gibt es neue Videos bei meinen YouTube-Abos? -> subscriptions | -\nStarte eine Sprachnotiz -> memo | -\n"
             "Welches Lied ist das? -> now_playing | -\nSchlaf-Timer 20 Minuten -> sleep | 20\nSpul 30 Sekunden vor -> seek | 30",
}

QFORM = re.compile(r"^(wie|was|wann|welche[rsn]?|wo|wer|warum|ist|sind|hab|habe|hast|hat|bin|gibt|how|what|when|which|who|where|is|are|do|does|did|have|has|"
                   r"combien|quel|quelle|qui|où|est-ce|pourquoi)\b", re.I)
ALARM = re.compile(r"weck|wake|alarm|réveil", re.I)
SLEEP = re.compile(r"schlaf|sleep|sommeil", re.I)
DURATION = re.compile(r"minute|stunde|sekunde|hour|second|heure|\bmin\b", re.I)
ACTIONS = {"setting", "timer", "call", "email", "message"}


NOW_PLAYING = re.compile(r"(was|welche[sr]?) (läuft|spielt|lied|song)|what('s| is) (playing|this song)|"
                         r"qu'est-ce qui (joue|passe)|quelle chanson", re.I)


DATE_Q = re.compile(r"\b(datum|wochentag|welche[rn]? tag|was für (ein|einen) tag|date|what day|weekday|quel jour|"
                    r"quelle date|on est quel)\b", re.I)
TILE = re.compile(r"\b(nfc|usb|dateifreigabe|file sharing|vnc|visitenkarte|vpn|bildschirmfoto|screenshot|hotspot|"
                  r"flugmodus|airplane|mobilfunk|mobile daten|koffein|streaming)\b", re.I)


SUBSCRIBED = re.compile(r"\b(youtube|podcasts?|abos?|abonnements?|subscriptions?|folgen|episoden?|episodes?|videos?|"
                        r"beitr[aä]ge?|uploads?|[ée]pisodes?)\b", re.I)
NEW = re.compile(r"\b(neu\w*|new\w*|nouve\w*)\b", re.I)
MEMO = re.compile(r"\b(memo|sprachnotiz\w*|sprachmemo\w*|nimm (\w+ ){0,2}auf|aufnahme (starten|beginnen)|starte? (\w+ )?aufnahme|"
                  r"voice (memo|note)|record (a )?(memo|note)|start recording|m[ée]mo vocal|enregistre\w*)\b", re.I)


def rules(text, intent):
    if SUBSCRIBED.search(text) and NEW.search(text) and not SENDING.search(text):
        return "music"  # new episodes or videos: Emilia's, before the phone's news ("Gibt's was Neues bei YouTube?")
    if MEMO.search(text) and not QFORM.search(text):
        return "music"
    if re.search(r"visitenkarte|business card|carte de visite", text, re.I) and re.search(
            r"teil|share|partag|send|schick|empfang|receive|stopp|beend|aus\b", text, re.I) and not QFORM.search(text):
        return "setting"
    if TILE.search(text) and intent in ("other", "music", "message", "email") and not QFORM.search(text):
        return "setting"
    if NEWS.search(text) and intent not in ("music", "setting", "timer", "email", "contact") \
            and not SENDING.search(text) and not re.match(r"\s*(ruf|call|appelle)", text, re.I):
        return "news"  # no category of the model: rules alone, like the date
    if NOW_PLAYING.search(text):
        return "music"
    if DATE_Q.search(text) and intent in ("time", "question", "other"):
        return "date"  # the model mixes up date and time, and must never make a weekday up
    if re.search(r"timer|wecker|minuteur|countdown", text, re.I) and (CANCEL.search(text) or REMAIN.search(text)):
        return "timer"
    if ALARM.search(text) and intent in ("timer", "setting", "other", "question") and not QFORM.search(text):
        return "setting"
    if intent == "timer" and SLEEP.search(text):
        return "music"
    if intent == "timer" and not DURATION.search(text) and not re.search(r"halbe|viertel|half|quart", text, re.I):
        return "question"
    if intent in ACTIONS and QFORM.search(text):
        return "question"
    return intent



ANSWER = ("You are the voice assistant of a phone; your reply is read aloud. Reply in {lang} only, in one or two "
          "short sentences, no lists, no emojis. {style} If you are not sure, say so.")
STYLE = {"formal": "Be polite and formal.", "casual": "Be casual, very short, everyday words."}
LANGNAME = {"de": "German", "en": "English", "fr": "French", "es": "Spanish", "it": "Italian",
            "nl": "Dutch", "pl": "Polish", "pt": "Portuguese", "ru": "Russian"}

DAYS = {"de": ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"],
        "en": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"],
        "fr": ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]}
MONTHS = {"de": ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober",
                 "November", "Dezember"],
          "en": ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
                 "November", "December"],
          "fr": ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre",
                 "novembre", "décembre"]}

# --- style, language, rules ---------------------------------------------------------------------------------
FORMAL = re.compile(r"(?<!^)\b(Sie|Ihnen|Ihr|Ihre[nmrs]?)\b|\bvous\b|\bvotre\b|\bplease\b|\b(could|would) you\b")
CASUAL = re.compile(r"\b(du|dich|dir|dein\w*|tu|toi|te|ton|ta|tes)\b", re.I)
LAST_STYLE = "casual"
SHORT_PLAYER = re.compile(r"^(weiter|pause|stopp?|nächst\w*|zurück|skip|next|resume|continue|suivant|reprends)\b", re.I)
# The conversation is over: a reply made only of thanks or goodbye words ends it (thanks get a short "gladly"),
# never "can't do that yet" followed by another open microphone. "Stopp", "Halt" and "Ende" only while nothing
# plays: then they mean the music. "Okay", "gut" and the like only when the last answer left nothing to ask
# about: then they may answer it.
THANKS = {"danke", "dankeschön", "dank", "thanks", "thank", "merci"}
CLOSING = THANKS | {"tschüss", "tschüs", "tschau", "ciao", "bye", "goodbye", "passt", "nichts", "nothing", "rien",
                    "tout", "revoir", "ende", "stopp", "stop", "schluss", "fertig", "halt", "war's", "wars", "war",
                    "that's", "thats", "all"} | {"ok", "okay", "gut", "super", "prima", "klar", "alright"}
CLOSING_SOFT = {"ok", "okay", "gut", "super", "prima", "klar", "alright"}
CLOSING_TOO = {"ja", "jo", "das", "dir", "ihnen", "sehr", "schön", "vielen", "you", "very", "much", "it", "mehr",
               "schon", "no", "nein", "au", "c'est", "so", "beaucoup", "is", "then", "alles", "yeah", "ah", "oh", "na",
               "nee"}
MUSIC_STOP = {"stopp", "stop", "halt", "ende", "schluss"}


def style_of(text):
    global LAST_STYLE
    if FORMAL.search(text):
        LAST_STYLE = "formal"
    elif CASUAL.search(text) or not QFORM.search(text):
        LAST_STYLE = "casual"
    return LAST_STYLE


def P(lang, f, **t):
    """Pick a template: t[lang] is (formal, casual) or one string for both."""
    v = t.get(lang) or t["de"]
    return (v[0] if f else v[1]) if isinstance(v, tuple) else v


# --- small helpers ------------------------------------------------------------------------------------------
def call(bus, name, path, iface, method, args=None, rtype=None, timeout=5000):
    r = bus.call_sync(name, path, iface, method, args, rtype, 0, timeout, None)
    return r.unpack() if r is not None else None


def prop_get(bus, name, path, iface, prop):
    return call(bus, name, path, "org.freedesktop.DBus.Properties", "Get", GLib.Variant("(ss)", (iface, prop)))[0]


def prop_set(bus, name, path, iface, prop, variant):
    if DRY:
        return
    call(bus, name, path, "org.freedesktop.DBus.Properties", "Set", GLib.Variant("(ssv)", (iface, prop, variant)))


def gset(schema, key, value=None):
    s = Gio.Settings.new(schema)
    if value is None:
        return s.get_value(key).unpack()
    if not DRY:
        s.set_value(key, value)
        Gio.Settings.sync()


AI_SCHEMA = "org.plinius.ai"
PREFS = {"follow-up-listening": True, "address": "auto", "language": "auto", "lock-screen": True, "history-days": 30}


def prefs():
    """GNOME Settings > AI (org.plinius.ai), read at every press; the defaults without the schema."""
    source = Gio.SettingsSchemaSource.get_default()
    if source is None or source.lookup(AI_SCHEMA, True) is None:
        return dict(PREFS)
    s = Gio.Settings.new(AI_SCHEMA)
    return {"follow-up-listening": s.get_boolean("follow-up-listening"), "address": s.get_string("address"),
            "language": s.get_string("language"), "lock-screen": s.get_boolean("lock-screen"),
            "history-days": s.get_uint("history-days")}


def apply_prefs(p, f, lang):
    """A form of address or a language set in Settings wins over the one heard."""
    if p["address"] != "auto":
        f = p["address"] == "formal"
    if p["language"] != "auto":
        lang = p["language"]
    return f, lang


def locked():
    try:
        return bool(call(SESSION, "org.gnome.ScreenSaver", "/org/gnome/ScreenSaver", "org.gnome.ScreenSaver",
                         "GetActive")[0])
    except GLib.Error:
        return False


class Cancelled(BaseException):
    """The button came while the model was thinking. Not an Exception: no "that didn't work" catches it."""


WORK = []  # the model's answers being waited for; the button cancels them


def llm(system, text, grammar=None, n=16, temp=0.0):
    """Ask the model. The answer is awaited in a thread while the main loop keeps running, so the button
    still works: it raises Cancelled here and drops the connection, which ends the model's work on it."""
    body = {"model": "x", "temperature": temp, "max_tokens": n,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": text}],
            "chat_template_kwargs": {"enable_thinking": False}}
    if grammar:
        body["grammar"] = grammar
    url = urllib.parse.urlsplit(LLM)
    job = {"conn": http.client.HTTPConnection(url.hostname, url.port, timeout=60), "done": False,
           "cancelled": False, "result": None, "error": None}
    ctx = GLib.MainContext.default()

    def ask():
        try:
            job["conn"].request("POST", url.path, json.dumps(body).encode(), {"Content-Type": "application/json"})
            r = job["conn"].getresponse()
            if r.status != 200:
                raise OSError(f"language model: HTTP {r.status}")
            job["result"] = (json.load(r)["choices"][0]["message"].get("content") or "").strip()
        except Exception as e:
            job["error"] = e
        finally:
            job["done"] = True
            ctx.wakeup()

    WORK.append(job)
    try:
        threading.Thread(target=ask, daemon=True).start()
        while not job["done"] and not job["cancelled"]:
            ctx.iteration(True)
    finally:
        WORK.remove(job)
    if job["cancelled"]:
        raise Cancelled()
    if job["error"] is not None:
        raise job["error"]
    return job["result"]


def cancel_work():
    for job in WORK:
        job["cancelled"] = True
        sock = job["conn"].sock
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


def fold(s):
    return unicodedata.normalize("NFKD", s.lower()).encode("ascii", "ignore").decode()


# --- time, date, battery ------------------------------------------------------------------------------------
def de_casual_time(now):
    m5 = int(round(now.minute / 5.0)) * 5
    h = now.hour % 12 or 12
    nxt = (now.hour + 1) % 12 or 12
    words = {0: f"{h} Uhr", 5: f"fünf nach {h}", 10: f"zehn nach {h}", 15: f"Viertel nach {h}",
             20: f"zwanzig nach {h}", 25: f"fünf vor halb {nxt}", 30: f"halb {nxt}", 35: f"fünf nach halb {nxt}",
             40: f"zwanzig vor {nxt}", 45: f"Viertel vor {nxt}", 50: f"zehn vor {nxt}", 55: f"fünf vor {nxt}",
             60: f"{nxt} Uhr"}[m5]
    off = now.minute - m5
    pre = "gleich " if off < 0 else ("kurz nach " if off > 0 and m5 in (0, 60) else "")
    return (pre + words)[0].upper() + (pre + words)[1:] + "."


def say_clock(h, m, lang):
    if lang == "en":
        return f"{h % 12 or 12}{':%02d' % m if m else ''} {'pm' if h >= 12 else 'am'}"
    if lang == "fr":
        return f"{h} h {m:02d}" if m else f"{h} h"
    return f"{h}:{m:02d} Uhr" if m else f"{h} Uhr"


def say_day(d, lang, today):
    delta = (d - today).days
    rel = {"de": {0: "heute", 1: "morgen", 2: "übermorgen"}, "en": {0: "today", 1: "tomorrow"},
           "fr": {0: "aujourd'hui", 1: "demain", 2: "après-demain"}}[lang]
    if delta in rel:
        return rel[delta]
    if lang == "en":
        return f"on {DAYS['en'][d.weekday()]}, {MONTHS['en'][d.month - 1]} {d.day}"
    if lang == "fr":
        return f"le {DAYS['fr'][d.weekday()]} {d.day} {MONTHS['fr'][d.month - 1]}"
    return f"am {DAYS['de'][d.weekday()]}, {d.day}. {MONTHS['de'][d.month - 1]}"


def battery():
    sysb = Gio.bus_get_sync(Gio.BusType.SYSTEM)
    dev = "/org/freedesktop/UPower/devices/DisplayDevice"
    p = prop_get(sysb, "org.freedesktop.UPower", dev, "org.freedesktop.UPower.Device", "Percentage")
    s = prop_get(sysb, "org.freedesktop.UPower", dev, "org.freedesktop.UPower.Device", "State")
    return int(round(p)), s in (1, 4)


def reply_basic(intent, f, lang):
    now = datetime.datetime.now()
    if intent == "time":
        return P(lang, f, de=(f"Es ist {now:%H:%M} Uhr.", de_casual_time(now)),
                 en=(f"It is {now:%I:%M %p}.".replace(" 0", " "), f"It's {now:%I:%M}.".replace(" 0", " ")),
                 fr=(f"Il est {now.hour} heures {now.minute:02d}.", f"{now.hour} h {now.minute:02d}."))
    if intent == "date":
        d, m = now.weekday(), now.month - 1
        return P(lang, f, de=(f"Heute ist {DAYS['de'][d]}, der {now.day}. {MONTHS['de'][m]} {now.year}.",
                              f"{DAYS['de'][d]}, der {now.day}. {MONTHS['de'][m]}."),
                 en=(f"Today is {DAYS['en'][d]}, {MONTHS['en'][m]} {now.day}, {now.year}.",
                     f"{DAYS['en'][d]}, {MONTHS['en'][m]} {now.day}."),
                 fr=(f"Nous sommes le {DAYS['fr'][d]} {now.day} {MONTHS['fr'][m]} {now.year}.",
                     f"{DAYS['fr'][d].capitalize()} {now.day} {MONTHS['fr'][m]}."))
    if intent == "battery":
        p, ch = battery()
        return P(lang, f, de=(f"Der Akku ist zu {p} Prozent geladen" + (" und lädt gerade." if ch else "."),
                              f"{p} Prozent" + (", lädt grad." if ch else ".")),
                 en=(f"The battery is at {p} percent" + (" and charging." if ch else "."),
                     f"{p} percent" + (", charging." if ch else ".")),
                 fr=(f"La batterie est à {p} pour cent" + (" et en charge." if ch else "."),
                     f"{p} pour cent" + (", en charge." if ch else ".")))
    return P(lang, f, de=("Das kann ich leider noch nicht.", "Kann ich noch nicht."),
             en=("I'm afraid I can't do that yet.", "Can't do that yet."),
             fr=("Je ne sais pas encore faire cela.", "Je sais pas encore faire ça."))


# --- timer --------------------------------------------------------------------------------------------------
TIMERS = []  # [source id, end monotonic, minutes, lang]
CANCEL = re.compile(r"abbrech|beend|stopp|stop\b|lösch|aus\b|cancel|annule|arrête", re.I)
REMAIN = re.compile(r"wie lange|noch\b|übrig|remaining|how long|left|combien de temps|reste", re.I)


def do_timer(text, minutes, f, lang, rnd):
    if CANCEL.search(text):
        n = len(TIMERS)
        for t in TIMERS:
            GLib.source_remove(t[0])
        TIMERS.clear()
        if not n:
            return P(lang, f, de="Es läuft kein Timer.", en="No timer is running.", fr="Aucun minuteur en cours.")
        rnd.silent = True
        return P(lang, f, de=("Der Timer ist beendet.", "Timer ist aus."), en="Timer cancelled.", fr="Minuteur annulé.")
    if REMAIN.search(text) or not minutes:
        if not TIMERS:
            return P(lang, f, de="Es läuft kein Timer.", en="No timer is running.", fr="Aucun minuteur en cours.")
        left = max(0, TIMERS[0][1] - time.monotonic())
        mm, ss = int(left // 60), int(left % 60)
        return P(lang, f, de=f"Noch {mm} Minuten und {ss} Sekunden." if mm else f"Noch {ss} Sekunden.",
                 en=f"{mm} minutes and {ss} seconds left." if mm else f"{ss} seconds left.",
                 fr=f"Encore {mm} minutes et {ss} secondes." if mm else f"Encore {ss} secondes.")
    entry = [0, time.monotonic() + minutes * 60, minutes, lang]
    entry[0] = GLib.timeout_add_seconds(int(minutes * 60), timer_done, entry)
    TIMERS.append(entry)
    rnd.silent = True
    unit = {"de": "Minute" if minutes == 1 else "Minuten", "en": "minute" if minutes == 1 else "minutes",
            "fr": "minute" if minutes == 1 else "minutes"}.get(lang, "Minuten")
    return P(lang, f, de=(f"Gerne, der Timer läuft {minutes} {unit}.", f"Okay, {minutes} {unit}."),
             en=(f"Certainly, the timer is set for {minutes} {unit}.", f"Okay, {minutes} {unit}."),
             fr=(f"Bien sûr, le minuteur de {minutes} {unit} est lancé.", f"Ok, {minutes} {unit}."))


def timer_done(entry):
    if entry in TIMERS:
        TIMERS.remove(entry)
    m, lang = entry[2], entry[3]
    feedback("alarm-clock-elapsed")
    said = P(lang, False, de=f"Die {m} Minuten sind um.", en=f"Your {m} minutes are up.",
             fr=f"Les {m} minutes sont écoulées.")
    record("a", said)
    speak(said, lang)
    return False


# --- settings -----------------------------------------------------------------------------------------------
NM = ("org.freedesktop.NetworkManager", "/org/freedesktop/NetworkManager", "org.freedesktop.NetworkManager")
BLUEZ = ("org.bluez", "/org/bluez/hci0", "org.bluez.Adapter1")
LABEL = {"torch": ("Taschenlampe", "torch", "lampe"), "silent": ("Lautlos", "silent mode", "mode silencieux"),
         "wifi": ("WLAN", "Wi-Fi", "le Wi-Fi"), "bluetooth": ("Bluetooth", "Bluetooth", "le Bluetooth"),
         "mobile_data": ("Mobile Daten", "mobile data", "les données mobiles"),
         "airplane": ("Flugmodus", "airplane mode", "le mode avion"), "location": ("Standort", "location", "la localisation"),
         "hotspot": ("Hotspot", "hotspot", "le partage de connexion"), "brightness": ("Helligkeit", "brightness", "la luminosité"),
         "volume": ("Lautstärke", "volume", "le volume"), "dnd": ("Nicht stören", "Do not disturb", "Ne pas déranger"),
         "dark_mode": ("Dunkles Design", "dark mode", "le mode sombre"), "night_light": ("Nachtlicht", "night light", "l'éclairage nocturne"),
         "rotation": ("Automatisch drehen", "auto-rotate", "la rotation automatique"), "alarm": ("Wecker", "alarm", "le réveil"),
         "nfc": ("NFC", "NFC", "le NFC"), "cellular": ("Mobilfunk", "cellular", "le réseau mobile"),
         "usb_files": ("USB-Dateifreigabe", "USB file sharing", "le partage de fichiers USB"),
         "usb_network": ("USB-Netzwerk", "USB networking", "le réseau USB"),
         "usb_internet": ("Internetfreigabe über USB", "USB internet sharing", "le partage Internet USB"),
         "usb": ("USB", "USB", "l'USB"), "file_sharing": ("Dateifreigabe", "file sharing", "le partage de fichiers"),
         "vnc": ("VNC-Desktop", "VNC desktop", "le bureau VNC"), "cardshare": ("Visitenkarte", "business card", "la carte de visite"),
         "cast": ("Streaming", "streaming", "le streaming"), "vpn": ("VPN", "VPN", "le VPN"),
         "caffeine": ("Bildschirm anlassen", "keep screen on", "l'écran toujours allumé"),
         "screenshot": ("Bildschirmfoto", "screenshot", "la capture d'écran")}


def label(name, lang):
    return LABEL[name][{"de": 0, "en": 1, "fr": 2}.get(lang, 0)]


def torch_level():
    return int(open("/sys/class/leds/white:torch/brightness").read()), int(open("/sys/class/leds/white:torch/max_brightness").read())


def backlight():
    b = glob.glob("/sys/class/backlight/*")[0]
    return os.path.basename(b), int(open(b + "/brightness").read()), int(open(b + "/max_brightness").read())


def logind_brightness(subsystem, name, value):
    if DRY:
        return
    call(Gio.bus_get_sync(Gio.BusType.SYSTEM), "org.freedesktop.login1", "/org/freedesktop/login1/session/auto",
         "org.freedesktop.login1.Session", "SetBrightness", GLib.Variant("(ssu)", (subsystem, name, int(value))))


def volume():
    out = subprocess.run(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"], capture_output=True, text=True).stdout
    m = re.search(r"([\d.]+)", out)
    return int(round(float(m.group(1)) * 100)) if m else 0, "MUTED" in out


NFC = ("org.sailfishos.nfc.settings", "/", "org.sailfishos.nfc.Settings")  # as the NFC tile
RFKILL = ("org.gnome.SettingsDaemon.Rfkill", "/org/gnome/SettingsDaemon/Rfkill", "org.gnome.SettingsDaemon.Rfkill")
USB = ("org.plinius.Usb", "/org/plinius/Usb", "org.plinius.Usb")
SHARING = ("org.gnome.SettingsDaemon.Sharing", "/org/gnome/SettingsDaemon/Sharing", "org.gnome.SettingsDaemon.Sharing")
CARD = ("org.plinius.CardShare", "/org/plinius/CardShare", "org.plinius.CardShare")
CAST = ("de.cais.Schwupp", "/de/cais/Schwupp/Cast", "de.cais.Schwupp.Cast1")
WEBDAV = "gnome-user-share-webdav"
VNC_ON = os.path.expanduser("~/.config/systemd/user/graphical-session.target.wants/plinius-desktop.socket")
USB_FN = {"usb_files": "mtp", "usb_network": "ncm", "usb_internet": "gateway"}
CAFFEINE = []  # cookie of our own idle/suspend inhibitor; it ends with this process


class Refuse(Exception):
    """A switch that cannot be done now, with what to tell the user: Refuse(de=..., en=..., fr=...)."""
    def __init__(self, **t):
        super().__init__(t.get("en", ""))
        self.t = t


def nmcli(*args):
    return subprocess.run(["nmcli", "-t", *args], capture_output=True, text=True, timeout=30, check=True).stdout


def nm_conns():
    """Saved connections as dicts name, uuid, type, active, ts."""
    out = []
    for line in nmcli("-f", "NAME,UUID,TYPE,ACTIVE,TIMESTAMP", "connection", "show").splitlines():
        f_ = [x.replace("\\:", ":") for x in re.split(r"(?<!\\):", line)]
        if len(f_) == 5:
            out.append({"name": f_[0], "uuid": f_[1], "type": f_[2], "active": f_[3] == "yes",
                        "ts": int(f_[4] or 0)})
    return out


def nm_get(uuid, field):
    return nmcli("-g", field, "connection", "show", uuid).strip()


def hotspot_conn(active):
    """The running hotspot (active=True: an active Wi-Fi connection with shared IPv4) or a saved one (mode ap)."""
    for c in nm_conns():
        if c["type"] != "802-11-wireless":
            continue
        if active and c["active"] and nm_get(c["uuid"], "ipv4.method") == "shared":
            return c
        if not active and nm_get(c["uuid"], "802-11-wireless.mode") == "ap":
            return c
    return None


def usb_functions():
    sysb = Gio.bus_get_sync(Gio.BusType.SYSTEM)
    if not prop_get(sysb, *USB, "Connected"):
        raise Refuse(de="Es ist kein Computer per USB angeschlossen.", en="No computer is connected over USB.",
                     fr="Aucun ordinateur n'est branché en USB.")
    return list(prop_get(sysb, *USB, "Functions"))


def sharing_on():
    net = prop_get(SESSION, *SHARING, "CurrentNetwork")
    nets = call(SESSION, *SHARING, "ListNetworks", GLib.Variant("(s)", (WEBDAV,)))[0]
    return bool(net) and any(n[0] == net for n in nets)


def vpn_conns():
    return sorted((c for c in nm_conns() if c["type"] in ("vpn", "wireguard")), key=lambda c: -c["ts"])


def state(name):
    """Current state as bool (switches) or int percent (levels); None if unknown."""
    sysb = Gio.bus_get_sync(Gio.BusType.SYSTEM)
    if name == "torch":
        return torch_level()[0] > 0
    if name == "silent":
        return prop_get(SESSION, "org.sigxcpu.Feedback", "/org/sigxcpu/Feedback", "org.sigxcpu.Feedback", "Profile") == "silent"
    if name == "wifi":
        return bool(prop_get(sysb, *NM, "WirelessEnabled"))
    if name == "bluetooth":  # as the tile: gsd-rfkill's Bluetooth airplane mode, not bluez
        return bool(prop_get(SESSION, *RFKILL, "BluetoothHasAirplaneMode")) and not prop_get(SESSION, *RFKILL, "BluetoothAirplaneMode")
    if name == "brightness":
        _, v, mx = backlight()
        return int(round(v * 100 / mx))
    if name == "volume":
        return volume()[0]
    if name == "dnd":
        return not gset("org.gnome.desktop.notifications", "show-banners")
    if name == "dark_mode":
        return gset("org.gnome.desktop.interface", "color-scheme") == "prefer-dark"
    if name == "night_light":
        return gset("org.gnome.settings-daemon.plugins.color", "night-light-enabled")
    if name == "location":
        return gset("org.gnome.system.location", "enabled")
    if name == "rotation":
        return not gset("org.gnome.settings-daemon.peripherals.touchscreen", "orientation-lock")
    if name == "nfc":
        return bool(call(sysb, *NFC, "GetEnabled")[0])
    if name == "airplane":
        return bool(prop_get(SESSION, *RFKILL, "AirplaneMode") or prop_get(SESSION, *RFKILL, "HardwareAirplaneMode"))
    if name == "cellular":
        return bool(prop_get(sysb, *NM, "WwanEnabled"))
    if name == "mobile_data":
        return any(c["active"] for c in nm_conns() if c["type"] in ("gsm", "cdma"))
    if name == "hotspot":
        return hotspot_conn(True) is not None
    if name in USB_FN:
        try:
            return USB_FN[name] in usb_functions()
        except Refuse:
            return False
    if name == "file_sharing":
        return sharing_on()
    if name == "vnc":
        return os.path.exists(VNC_ON)
    if name == "cardshare":
        return prop_get(SESSION, *CARD, "State") != "idle"
    if name == "cast":
        return prop_get(SESSION, *CAST, "State") != "idle" and bool(prop_get(SESSION, *CAST, "ActiveDevice"))
    if name == "vpn":
        return any(c["active"] for c in vpn_conns())
    if name == "caffeine":
        return bool(CAFFEINE)
    return None


def apply_setting(name, on):
    sysb = Gio.bus_get_sync(Gio.BusType.SYSTEM)
    if name == "torch":
        logind_brightness("leds", "white:torch", torch_level()[1] if on else 0)
    elif name == "silent":
        prop_set(SESSION, "org.sigxcpu.Feedback", "/org/sigxcpu/Feedback", "org.sigxcpu.Feedback", "Profile",
                 GLib.Variant("s", "silent" if on else "full"))
    elif name == "wifi":
        prop_set(sysb, *NM, "WirelessEnabled", GLib.Variant("b", on))
    elif name == "bluetooth":
        prop_set(SESSION, *RFKILL, "BluetoothAirplaneMode", GLib.Variant("b", not on))
    elif name == "dnd":
        gset("org.gnome.desktop.notifications", "show-banners", GLib.Variant("b", not on))
    elif name == "dark_mode":
        gset("org.gnome.desktop.interface", "color-scheme", GLib.Variant("s", "prefer-dark" if on else "default"))
    elif name == "night_light":
        gset("org.gnome.settings-daemon.plugins.color", "night-light-enabled", GLib.Variant("b", on))
    elif name == "location":
        gset("org.gnome.system.location", "enabled", GLib.Variant("b", on))
    elif name == "rotation":
        gset("org.gnome.settings-daemon.peripherals.touchscreen", "orientation-lock", GLib.Variant("b", not on))
    elif name == "nfc":
        call(sysb, *NFC, "SetEnabled", GLib.Variant("(b)", (on,)))
    elif name == "airplane":
        prop_set(SESSION, *RFKILL, "AirplaneMode", GLib.Variant("b", on))
    elif name == "cellular":
        prop_set(sysb, *NM, "WwanEnabled", GLib.Variant("b", on))
    elif name == "mobile_data":  # as the tile: newest mobile connection up with autoconnect, or all down without
        gsm = sorted((c for c in nm_conns() if c["type"] in ("gsm", "cdma")), key=lambda c: -c["ts"])
        if not gsm:
            raise Refuse(de="Es ist keine Mobilfunkverbindung eingerichtet.", en="No mobile connection is set up.",
                         fr="Aucune connexion mobile n'est configurée.")
        for c in (gsm[:1] if on else [c for c in gsm if c["active"]]):
            nmcli("connection", "modify", c["uuid"], "connection.autoconnect", "yes" if on else "no")
            nmcli("connection", "up" if on else "down", c["uuid"])
    elif name == "hotspot":
        if on:
            if not prop_get(sysb, *NM, "WirelessEnabled"):
                raise Refuse(de="Dafür muss das WLAN an sein.", en="Wi-Fi needs to be on for that.",
                             fr="Il faut d'abord activer le Wi-Fi.")
            c = hotspot_conn(False)
            if c is None:
                raise Refuse(de="Richte den Hotspot bitte einmal in den Einstellungen ein.",
                             en="Please set up the hotspot in Settings once.", fr="Configurez d'abord le partage de connexion.")
            ap = os.path.exists("/sys/class/net/ap0")
            nmcli("connection", "up", c["uuid"], *(["ifname", "ap0"] if ap else []))
        else:
            c = hotspot_conn(True)
            if c:
                nmcli("connection", "down", c["uuid"])
    elif name in USB_FN or name == "usb":
        fns = usb_functions()
        if name == "usb":
            if on:
                raise Refuse(de="Was soll über USB laufen: Dateien, Netzwerk oder Internet?",
                             en="What should USB do: files, network or internet?", fr="L'USB pour quoi : fichiers, réseau ou Internet ?")
            fns = []
        elif on:
            fns = [x for x in fns if not (USB_FN[name] == "mtp" and x == "webcam")] + [USB_FN[name]]
        else:
            fns = [x for x in fns if x != USB_FN[name] and not (USB_FN[name] == "ncm" and x == "gateway")]
        call(sysb, *USB, "SetFunctions", GLib.Variant("(as)", (sorted(set(fns)),)), timeout=10000)
    elif name == "file_sharing":
        if on:
            st = prop_get(SESSION, *SHARING, "SharingStatus")
            if st != 3:
                raise Refuse(de="Die Dateifreigabe geht nur in einem geschützten WLAN.", en="File sharing only works on a protected Wi-Fi.",
                             fr="Le partage ne marche que sur un Wi-Fi protégé.")
            call(SESSION, *SHARING, "EnableService", GLib.Variant("(s)", (WEBDAV,)))
        else:
            call(SESSION, *SHARING, "DisableService",
                 GLib.Variant("(ss)", (WEBDAV, prop_get(SESSION, *SHARING, "CurrentNetwork"))))
    elif name == "vnc":
        if not os.path.exists("/usr/lib/plinius-desktop/plinius-desktop-set"):
            raise Refuse(de="Der VNC-Desktop ist nicht installiert.", en="The VNC desktop isn't installed.",
                         fr="Le bureau VNC n'est pas installé.")
        subprocess.run(["systemctl", "--user", "enable" if on else "disable", "--now", "plinius-desktop.socket"],
                       check=True, capture_output=True, timeout=20)
    elif name == "cardshare":
        call(SESSION, *CARD, "Share" if on else "Stop", timeout=20000)
    elif name == "cast":
        if on:
            raise Refuse(de="Wähl das Gerät bitte in der Streaming-Kachel.", en="Please pick the device in the streaming tile.",
                         fr="Choisissez l'appareil dans la tuile Streaming.")
        call(SESSION, *CAST, "Disconnect")
    elif name == "vpn":
        conns = vpn_conns()
        if not conns:
            raise Refuse(de="Es ist kein VPN eingerichtet.", en="No VPN is set up.", fr="Aucun VPN n'est configuré.")
        for c in (conns[:1] if on else [c for c in conns if c["active"]]):
            nmcli("connection", "up" if on else "down", c["uuid"])
    elif name == "caffeine":
        if on and not CAFFEINE:
            CAFFEINE.append(call(SESSION, "org.gnome.SessionManager", "/org/gnome/SessionManager", "org.gnome.SessionManager",
                                 "Inhibit", GLib.Variant("(susu)", (APP_ID, 0, "Assistant: keep the screen on", 12)))[0])
        elif not on and CAFFEINE:
            call(SESSION, "org.gnome.SessionManager", "/org/gnome/SessionManager", "org.gnome.SessionManager",
                 "Uninhibit", GLib.Variant("(u)", (CAFFEINE.pop(),)))
    elif name == "screenshot":
        d = os.path.join(GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_PICTURES) or os.path.expanduser("~"), "Screenshots")
        os.makedirs(d, exist_ok=True)
        fn = os.path.join(d, datetime.datetime.now().strftime("Screenshot from %Y-%m-%d %H-%M-%S.png"))
        call(SESSION, "org.gnome.Shell.Screenshot", "/org/gnome/Shell/Screenshot", "org.gnome.Shell.Screenshot",
             "Screenshot", GLib.Variant("(bbs)", (False, True, fn)))


def set_level(name, value):
    """brightness/volume: value is 'up', 'down', 'on', 'off' or a percent string. Returns the new percent."""
    cur = state(name)
    if value == "up":
        new = min(100, cur + 20)
    elif value == "down":
        new = max(5 if name == "brightness" else 0, cur - 20)
    elif value.isdigit():
        new = max(5 if name == "brightness" else 0, min(100, int(value)))
    else:
        new = cur
    if name == "brightness":
        bl, _, mx = backlight()
        logind_brightness("backlight", bl, round(new * mx / 100))
    elif not DRY:
        subprocess.run(["wpctl", "set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@", f"{new}%"], check=True)
        if value in ("on", "off"):
            subprocess.run(["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "1" if value == "off" else "0"], check=True)
    return new


def on_off_text(name, on, f, lang):
    l = label(name, lang)
    if name == "silent":
        return P(lang, f, de=("Das Telefon ist jetzt lautlos.", "Ist stumm.") if on else ("Der Ton ist wieder an.", "Ton ist wieder an."),
                 en=("The phone is now silent.", "Muted.") if on else ("Sound is back on.", "Sound's on."),
                 fr=("Le téléphone est en mode silencieux.", "Silence.") if on else ("Le son est réactivé.", "Son remis."))
    if name == "torch":
        return P(lang, f, de=("Die Taschenlampe ist eingeschaltet.", "Licht ist an.") if on else ("Die Taschenlampe ist ausgeschaltet.", "Licht ist aus."),
                 en=("The torch is on.", "Light's on.") if on else ("The torch is off.", "Light's off."),
                 fr=("La lampe est allumée.", "Lampe allumée.") if on else ("La lampe est éteinte.", "Lampe éteinte."))
    return P(lang, f, de=(f"{l} ist jetzt {'an' if on else 'aus'}.", f"{l} {'an' if on else 'aus'}."),
             en=(f"{l[0].upper() + l[1:]} is now {'on' if on else 'off'}.", f"{l[0].upper() + l[1:]} {'on' if on else 'off'}."),
             fr=(f"{l[0].upper() + l[1:]} est {'activé' if on else 'désactivé'}.", f"{l[0].upper() + l[1:]}: {'activé' if on else 'désactivé'}."))


KEEP_ON = re.compile(r"(lass|halt)\w*\s+(den |das )?(bildschirm|display)\s+an\b|(bildschirm|display)\s+an\s?lassen|"
                     r"keep (the )?screen on|écran allumé", re.I)


def do_setting(text, f, lang, rnd):
    raw = llm(S2["setting"], text, G2["setting"], 12)
    rnd.raw2 = raw
    name, _, value = raw.partition(" ")
    if KEEP_ON.search(text):  # the model hears "Bildschirm ... an" as brightness
        name, value = "caffeine", "on"
        rnd.raw2 = "caffeine on (rule)"
    if name == "other":
        return P(lang, f, de="Diese Einstellung kann ich noch nicht.", en="I can't change that setting yet.",
                 fr="Je ne sais pas encore régler cela.")
    if name == "alarm":
        return P(lang, f, de=f"{label(name, lang)} kann ich im Test noch nicht stellen.",
                 en=f"I can't change {label(name, lang)} in this test yet.",
                 fr=f"Je ne peux pas encore régler {label(name, lang)}.")
    if locked() and name not in LOCKED_SETTINGS:
        return unlock_first(f, lang)
    if name in ("brightness", "volume"):
        if value == "off" and name == "brightness":
            return P(lang, f, de="Ganz dunkel geht nicht.", en="I can't turn the screen fully dark.", fr="Impossible d'éteindre l'écran.")
        new = set_level(name, value)
        rnd.silent = True
        return P(lang, f, de=(f"{label(name, lang)} steht auf {new} Prozent.", f"{label(name, lang)}: {new} Prozent."),
                 en=f"{label(name, lang).capitalize()} is at {new} percent.", fr=f"{label(name, lang).capitalize()} : {new} pour cent.")
    on = value in ("on", "up") or (value.isdigit() and int(value) > 0) or name == "screenshot"
    if DRY:
        rnd.silent = (name, on) not in ASK
        return f"[{name} {'on' if on else 'off'}{' ?' if (name, on) in ASK else ''}]"
    if (name, on) in ASK:
        l, a = label(name, lang), ART.get(name, label(name, "de"))
        q = ASK[(name, on)]
        def go():
            try:
                apply_setting(name, on)
            except Refuse as r:
                return P(lang, f, **r.t)
            return None
        return Confirm(P(lang, f, de=(q[0].format(l=a), q[1].format(l=label(name, "de"))), en=q[2].format(l=l), fr=q[3].format(l=l)), go)
    try:
        apply_setting(name, on)
    except Refuse as r:
        return P(lang, f, **r.t)
    rnd.silent = True
    return on_off_text(name, on, f, lang)


# switches that open the phone to others or cut it off ask first (de formal, de casual, en, fr)
_OFF = ("Soll ich {l} wirklich ausschalten?", "{l} echt aus?", "Really turn {l} off?", "Vraiment couper {l} ?")
_ON = ("Soll ich {l} wirklich einschalten?", "{l} echt an?", "Really turn {l} on?", "Vraiment activer {l} ?")
ART = {"wifi": "das WLAN", "cellular": "den Mobilfunk", "airplane": "den Flugmodus", "hotspot": "den Hotspot",
       "file_sharing": "die Dateifreigabe", "vnc": "den VNC-Desktop", "usb_files": "die USB-Dateifreigabe",
       "usb_network": "das USB-Netzwerk", "usb_internet": "die Internetfreigabe über USB"}
ASK = {("wifi", False): _OFF, ("cellular", False): _OFF, ("airplane", True): _ON, ("hotspot", True): _ON,
       ("file_sharing", True): _ON, ("vnc", True): _ON, ("usb_files", True): _ON, ("usb_network", True): _ON,
       ("usb_internet", True): _ON}


STATE_Q = [("wifi", r"wlan|wi-?fi"), ("bluetooth", r"bluetooth"), ("torch", r"licht|lampe|torch|flash ?light|lumière"),
           ("silent", r"lautlos|stumm|silent|mute|silencieux"), ("brightness", r"hell|brightness|luminosit"),
           ("volume", r"lautstärke|\blaut\b|volume"), ("dnd", r"nicht stören|do not disturb|ne pas déranger"),
           ("dark_mode", r"dunkl|dark|sombre"), ("night_light", r"nachtlicht|night ?light"),
           ("location", r"standort|location|localisation"), ("rotation", r"drehen|rotation|rotate"), ("nfc", r"\bnfc\b"), ("airplane", r"flugmodus|airplane|mode avion"),
           ("hotspot", r"hotspot"), ("mobile_data", r"mobile daten|mobile data|données mobiles"), ("vpn", r"\bvpn\b"),
           ("file_sharing", r"dateifreigabe|file sharing"), ("vnc", r"\bvnc\b"), ("cast", r"streaming|stream")]


def state_answer(text, f, lang):
    """Questions about a setting are answered from the phone, not from the model."""
    if not QFORM.search(text):
        return None
    for name, rx in STATE_Q:
        if re.search(rx, text, re.I):
            v = state(name)
            if v is None:
                return None
            l = label(name, lang)
            if isinstance(v, bool):
                return P(lang, f, de=f"{'Ja' if v else 'Nein'}, {l} ist {'an' if v else 'aus'}.",
                         en=f"{'Yes' if v else 'No'}, {l} is {'on' if v else 'off'}.",
                         fr=f"{'Oui' if v else 'Non'}, {l} est {'activé' if v else 'désactivé'}.")
            return P(lang, f, de=f"{l} steht auf {v} Prozent.", en=f"{l.capitalize()} is at {v} percent.",
                     fr=f"{l.capitalize()} est à {v} pour cent.")
    return None


# --- contacts -----------------------------------------------------------------------------------------------
TITLE = re.compile(r"^(herrn?|frau|mr\.?|mrs\.?|ms\.?|dr\.?|madame|monsieur|mme|m\.)\s+", re.I)


def vcard_fields(contact):
    s = contact.to_string()
    s = re.sub(r"\r?\n[ \t]", "", s)
    out = []
    for line in s.splitlines():
        head, sep, val = line.partition(":")
        if not sep:
            continue
        name, *params = head.split(";")
        name = name.split(".")[-1].upper()
        types = ",".join(p.split("=", 1)[-1] for p in params).upper()
        out.append((name, types, val.replace("\\,", ",").replace("\\;", ";").replace("\\n", " ")))
    return out


CLIENTS = {}


def client_for(src, kind):
    """EDS clients stay connected; connecting costs about half a second per book or calendar."""
    key = (src.get_uid(), kind)
    if key not in CLIENTS:
        CLIENTS[key] = EBook.BookClient.connect_sync(src, 5, None) if kind == "book" else \
            ECal.Client.connect_sync(src, ECal.ClientSourceType.EVENTS, 5, None)
    return CLIENTS[key]


def find_contacts(name):
    name = TITLE.sub("", name.strip().rstrip("?.!")).strip()
    if not name:
        return name, []
    hits = {}
    for attempt in (name, name[:-1] if name.endswith("s") and len(name) > 3 else None):
        if not attempt:
            continue
        q = attempt.replace("\\", "").replace('"', "")
        sexp = f'(or (contains "full_name" "{q}") (contains "nickname" "{q}"))'
        for src in REG.list_enabled(EDataServer.SOURCE_EXTENSION_ADDRESS_BOOK):
            try:
                ok, contacts = client_for(src, "book").get_contacts_sync(sexp, None)
            except GLib.Error:
                continue
            for c in contacts or []:
                fields = vcard_fields(c)
                fn = next((v for n, _, v in fields if n == "FN"), "")
                nick = next((v for n, _, v in fields if n == "NICKNAME"), "")
                key = fold(fn)
                score = 2 if fold(attempt) in fold(fn + " " + nick).split() else 1
                if key not in hits or len(fields) > len(hits[key][2]):
                    hits[key] = (score, fn, fields)
        if hits:
            name = attempt
            break
    if not hits:
        return name, near_contacts(name)
    best = max((h[0] for h in hits.values()), default=0)
    return name, [(fn, fields) for score, fn, fields in hits.values() if score == best]


def cologne(word):
    """Kölner Phonetik of one word: names that sound alike in German get the same digits ('Schmidt', 'Schmitt'
    → '862'; 'Meier', 'Mayer' → '67')."""
    w = re.sub(r"[^a-z]", "", fold(word))
    out = []
    for i, c in enumerate(w):
        prev, nxt = w[i - 1] if i else "", w[i + 1] if i + 1 < len(w) else ""
        if c in "aeijouy":
            d = "0"
        elif c == "h":
            continue
        elif c == "b" or (c == "p" and nxt != "h"):
            d = "1"
        elif c in "dt":
            d = "8" if nxt in ("c", "s", "z") and nxt else "2"
        elif c in "fvw" or c == "p":
            d = "3"
        elif c in "gkq":
            d = "4"
        elif c == "c":
            if i == 0:
                d = "4" if nxt and nxt in "ahkloqrux" else "8"
            else:
                d = "4" if nxt and nxt in "ahkoqux" and prev not in ("s", "z") else "8"
        elif c == "x":
            d = "8" if prev and prev in "ckq" else "48"
        elif c == "l":
            d = "5"
        elif c in "mn":
            d = "6"
        elif c == "r":
            d = "7"
        else:  # s, z
            d = "8"
        out.append(d)
    code = re.sub(r"(\d)\1+", r"\1", "".join(out))
    return code[:1] + code[1:].replace("0", "")


def word_likeness(said, name):
    """0 to 1: how far a spoken word is the word of a name, by spelling or (from three letters) by sound."""
    a, b = fold(said), fold(name)
    if a == b:
        return 1.0
    if len(a) >= 3 and len(b) >= 3 and cologne(a) == cologne(b):
        return 0.9
    return difflib.SequenceMatcher(None, a, b).ratio()


NEAR_CONTACT = 0.8  # each spoken word must be at least this like a word of the name


def near_contacts(name):
    """The contacts whose name sounds or is written almost like the spoken one ("Catrin Meyer" for
    "Katrin Maier"): every spoken word like one word of the name or nickname; the likest ones only."""
    said = re.findall(r"\w+", name)
    if not said:
        return []
    found = {}
    for src in REG.list_enabled(EDataServer.SOURCE_EXTENSION_ADDRESS_BOOK):
        try:
            ok, contacts = client_for(src, "book").get_contacts_sync('(contains "x-evolution-any-field" "")', None)
        except GLib.Error:
            continue
        for c in contacts or []:
            fields = vcard_fields(c)
            fn = next((v for n, _, v in fields if n == "FN"), "")
            words = re.findall(r"\w+", fn + " " + next((v for n, _, v in fields if n == "NICKNAME"), ""))
            if not fn or not words:
                continue
            score = min(max(word_likeness(w, n) for n in words) for w in said)
            key = fold(fn)
            if score >= NEAR_CONTACT and (key not in found or len(fields) > len(found[key][2])):
                found[key] = (score, fn, fields)
    best = max((h[0] for h in found.values()), default=0)
    return [(fn, fields) for score, fn, fields in found.values() if score >= best - 0.05]


def phones(fields):
    out = []
    for n, types, v in fields:
        if n == "TEL":
            kind = "mobile" if "CELL" in types else "work" if "WORK" in types else "home" if "HOME" in types else "other"
            out.append((kind, re.sub(r"^tel:", "", v.strip(), flags=re.I)))
    return out


def join_names(names, lang, word=None):
    word = word or {"de": " und ", "en": " and ", "fr": " et "}
    return ", ".join(names[:-1]) + word.get(lang, word["de"]) + names[-1] if len(names) > 1 else names[0]


def pick_contact(name, f, lang, rnd=None, resume=None):
    """(fn, fields) or a reply string when nothing or too much was found. With resume(contact, round), several
    hits end in "Wen meinen Sie?" and the answer ("den zweiten", "Schmidt") resumes the action."""
    name, found = find_contacts(name)
    if not found:
        return P(lang, f, de=f"Ich finde keinen Kontakt „{name}“.", en=f"I can't find a contact called {name}.",
                 fr=f"Je ne trouve pas de contact « {name} ».")
    if len(found) > 1:
        names = [fn for fn, _ in found][:3]
        lst = join_names(names, lang)
        if resume is not None:
            remember(rnd, "contacts", found[:3], lang, resume=resume, listen=FOLLOW_ASK)
            return P(lang, f, de=(f"Ich habe {len(found)} gefunden: {lst}. Wen meinen Sie?",
                                  f"Hab {len(found)} gefunden: {lst}. Wen meinst du?"),
                     en=f"I found {len(found)}: {lst}. Who do you mean?",
                     fr=f"J'en ai trouvé {len(found)} : {lst}. Qui voulez-vous dire ?")
        return P(lang, f, de=(f"Ich habe {len(found)} gefunden: {lst}. Bitte sagen Sie den ganzen Namen.",
                              f"Hab {len(found)} gefunden: {lst}. Sag mal den ganzen Namen."),
                 en=f"I found {len(found)}: {lst}. Please say the full name.",
                 fr=f"J'en ai trouvé {len(found)} : {lst}. Dites le nom complet.")
    return found[0]


def do_contact(text, f, lang, rnd):
    raw = llm(S2["contact"], text, G2["contact"], 24)
    field, _, name = raw.partition(" ")
    rnd.raw2 = field
    if field == "other":
        return P(lang, f, de="Dazu habe ich nur Nummer, Mail, Adresse und Geburtstag.",
                 en="I only have number, email, address and birthday.",
                 fr="Je n'ai que le numéro, l'e-mail, l'adresse et l'anniversaire.")
    c = pick_contact(name, f, lang, rnd, lambda c, r: contact_reply(c, field, f, lang, r))
    return c if isinstance(c, str) else contact_reply(c, field, f, lang, rnd)


def contact_reply(c, field, f, lang, rnd):
    fn, fields = c
    kinds = {"mobile": {"de": "Mobil", "en": "Mobile", "fr": "Portable"}, "home": {"de": "Privat", "en": "Home", "fr": "Domicile"},
             "work": {"de": "Arbeit", "en": "Work", "fr": "Travail"}, "other": {"de": "Telefon", "en": "Phone", "fr": "Téléphone"}}
    lines = []
    if field in ("phone", "all"):
        lines += [f"{kinds[k].get(lang, kinds[k]['de'])}: {digits(v, lang)}" for k, v in phones(fields)]
    if field in ("email", "all"):
        lines += [f"E-Mail: {address(v, lang)}" for n, _, v in fields if n == "EMAIL"]
    if field in ("address", "all"):
        lines += [" ".join(p for p in v.split(";") if p.strip()) for n, _, v in fields if n == "ADR"]
    bday = next((v for n, _, v in fields if n == "BDAY"), None)
    if field == "birthday":
        m = re.match(r"(\d{4}|--)-?(\d\d)-?(\d\d)", bday or "")
        if not m:
            return P(lang, f, de=f"Bei {fn} ist kein Geburtstag eingetragen.", en=f"No birthday saved for {fn}.",
                     fr=f"Pas d'anniversaire enregistré pour {fn}.")
        mo, d = int(m.group(2)), int(m.group(3))
        return P(lang, f, de=f"{fn} hat am {d}. {MONTHS['de'][mo - 1]} Geburtstag.",
                 en=f"{fn}'s birthday is {MONTHS['en'][mo - 1]} {d}.", fr=f"L'anniversaire de {fn} est le {d} {MONTHS['fr'][mo - 1]}.")
    if not lines:
        return P(lang, f, de=f"Dazu ist bei {fn} nichts eingetragen.", en=f"Nothing saved for {fn}.",
                 fr=f"Rien d'enregistré pour {fn}.")
    return f"{fn}, " + ". ".join(lines) + "."


def digits(number, lang):
    """A phone number read aloud digit by digit (a voice reads 7654321 as millions)."""
    return ("plus " if number.lstrip().startswith("+") else "") + " ".join(re.sub(r"\D", "", number))


def address(mail, lang):
    """An e-mail address read aloud: @ and dots as words."""
    at, dot = {"de": (" ät ", " Punkt "), "en": (" at ", " dot "), "fr": (" arobase ", " point ")}.get(lang, (" ät ", " Punkt "))
    return re.sub(r"(?<=\w)\.(?=\w)", dot, mail.replace("@", at))


# --- calls --------------------------------------------------------------------------------------------------
def do_call(text, f, lang, rnd):
    raw = llm(S2["call"], text, G2["call"], 24)
    kind, _, target = raw.partition(" ")
    rnd.raw2 = kind
    digits = re.sub(r"[^\d+]", "", target)
    if len(digits) >= 3 and len(digits) >= len(re.sub(r"\s", "", target)) - 2:
        return call_confirm(digits, kind, f, lang, rnd)
    c = pick_contact(target, f, lang, rnd, lambda c, r: call_confirm(c, kind, f, lang, r))
    return c if isinstance(c, str) else call_confirm(c, kind, f, lang, rnd)


def call_confirm(c, kind, f, lang, rnd):
    """Ask before calling a contact (fn, fields) or a number given as digits."""
    if isinstance(c, str):
        number, who = c, " ".join(c)
    else:
        who, fields = c
        nums = phones(fields)
        if not nums:
            return P(lang, f, de=f"Bei {who} ist keine Nummer eingetragen.", en=f"{who} has no number saved.",
                     fr=f"{who} n'a pas de numéro.")
        pref = [kind] if kind != "any" else ["mobile", "home", "work", "other"]
        cand = [v for k in pref for kk, v in nums if kk == k]
        if not cand:
            if kind != "any":
                return P(lang, f, de=f"Für {who} gibt es diese Nummer nicht.", en=f"{who} has no such number.",
                         fr=f"{who} n'a pas ce numéro.")
            cand = [nums[0][1]]
        number = cand[0]
    where = {"mobile": {"de": " auf dem Handy", "en": " on the mobile", "fr": " sur le portable"},
             "home": {"de": " zu Hause", "en": " at home", "fr": " à la maison"},
             "work": {"de": " bei der Arbeit", "en": " at work", "fr": " au travail"}}.get(kind, {}).get(lang, "")
    q = P(lang, f, de=(f"Soll ich {who}{where} anrufen?", f"{who}{where} anrufen?"),
          en=f"Call {who}{where}?", fr=f"J'appelle {who}{where} ?")
    def go():
        if not DRY:
            Gio.AppInfo.launch_default_for_uri("tel:" + number, None)
        return None
    return Confirm(q, go)


# --- mail and SMS: drafts only ------------------------------------------------------------------------------
def do_draft(cat, text, f, lang, rnd):
    raw = llm(S2[cat], text, G2[cat], 90)
    to, _, body = raw.partition(" | ")
    rnd.raw2 = "draft"  # read out: nothing is shown on the screen
    c = pick_contact(to, f, lang)
    who = c[0] if isinstance(c, tuple) else to
    return P(lang, f, de=(f"Entwurf an {who}: {body} Senden kann der Test noch nicht.",
                          f"Entwurf an {who}: {body} Senden geht im Test noch nicht."),
             en=f"Draft to {who}: {body} Sending isn't part of this test.",
             fr=f"Brouillon pour {who} : {body} L'envoi n'est pas encore prévu.")


# --- calendar -----------------------------------------------------------------------------------------------
NUM = {"ein": 1, "eins": 1, "eine": 1, "zwei": 2, "drei": 3, "vier": 4, "fünf": 5, "sechs": 6, "sieben": 7, "acht": 8,
       "neun": 9, "zehn": 10, "elf": 11, "zwölf": 12, "dreizehn": 13, "vierzehn": 14, "fünfzehn": 15, "sechzehn": 16,
       "siebzehn": 17, "achtzehn": 18, "neunzehn": 19, "zwanzig": 20, "einundzwanzig": 21, "zweiundzwanzig": 22,
       "dreiundzwanzig": 23, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
       "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "noon": 12, "un": 1, "une": 1, "deux": 2, "trois": 3,
       "quatre": 4, "cinq": 5, "sept": 7, "huit": 8, "neuf": 9, "dix": 10, "onze": 11, "douze": 12, "midi": 12, "minuit": 0}
WEEKDAYS = [r"montag|monday|lundi", r"dienstag|tuesday|mardi", r"mittwoch|wednesday|mercredi", r"donnerstag|thursday|jeudi",
            r"freitag|friday|vendredi", r"samstag|sonnabend|saturday|samedi", r"sonntag|sunday|dimanche"]


def num(w):
    return int(w) if w.isdigit() else NUM.get(w.lower())


def parse_day(s, today):
    """(first day, days) for a spoken time span; None if no day words."""
    t = s.lower()
    if re.search(r"übermorgen|day after tomorrow|après-demain", t):
        return today + datetime.timedelta(2), 1
    if re.search(r"heute|today|tonight|aujourd'hui|ce soir", t):
        return today, 1
    if re.search(r"\bmorgen\b|tomorrow|demain", t) and not re.search(r"heute morgen|this morning", t):
        return today + datetime.timedelta(1), 1
    if re.search(r"wochenende|weekend|week-end", t):
        sat = today + datetime.timedelta((5 - today.weekday()) % 7)
        return (today, 7 - today.weekday()) if today.weekday() >= 5 else (sat, 2)
    if re.search(r"nächste woche|next week|semaine prochaine", t):
        return today + datetime.timedelta(7 - today.weekday()), 7
    if re.search(r"diese woche|this week|cette semaine", t):
        return today, 7 - today.weekday()
    m = re.search(r"\b(\d{1,2})\.\s?(\d{1,2})\.?", t)
    if m:
        d = datetime.date(today.year, int(m.group(2)), int(m.group(1)))
        return (d if d >= today else d.replace(year=today.year + 1)), 1
    for i, rx in enumerate(WEEKDAYS):
        if re.search(rx, t):
            delta = (i - today.weekday()) % 7
            if delta == 0 and re.search(r"nächst|next|prochain", t):
                delta = 7
            return today + datetime.timedelta(delta), 1
    return None


def parse_clock(s):
    t = s.lower()
    hw = r"(\d{1,2}|[a-zäöüé]+)"
    m = re.search(r"halb " + hw, t)
    if m and num(m.group(1)) is not None:
        h, mi = (num(m.group(1)) - 1) % 24, 30
    else:
        m = re.search(r"viertel (nach|vor) " + hw, t)
        if m and num(m.group(2)) is not None:
            h, mi = (num(m.group(2)) if m.group(1) == "nach" else num(m.group(2)) - 1) % 24, 15 if m.group(1) == "nach" else 45
        else:
            m = (re.search(r"\b(\d{1,2})[:h](\d\d)\b", t) or
                 re.search(r"\b(?:um|at|à|gegen|ab)\s+" + hw + r"(?:\s*(?:uhr|h|heures?|o'clock))?(?:\s+(\d{1,2}|[a-z]+))?", t) or
                 re.search(r"(\d{1,2})\s*(?:uhr|h\b|heures?|pm|am|o'clock)", t))
            if not m:
                return None
            h = num(m.group(1))
            if h is None:
                return None
            mi = 0
            if m.lastindex and m.lastindex >= 2 and m.group(2):
                mi = num(m.group(2)) or 0
                if mi > 59:
                    mi = 0
    if re.search(r"\bpm\b|nachmittag|abend|evening|afternoon|soir", t) and h < 12:
        h += 12
    elif 1 <= h <= 6 and not re.search(r"\bam\b|früh|morgens|morning|matin|nacht|night", t):
        h += 12
    return h % 24, mi


def calendars():
    for src in REG.list_enabled(EDataServer.SOURCE_EXTENSION_CALENDAR):
        try:
            yield src, client_for(src, "cal")
        except GLib.Error:
            continue


Event = collections.namedtuple("Event", "start allday summary end location note", defaults=(None, None, None))


def local_time(itime, local, utc):
    """An ICalGLib time as an aware datetime; all-day and floating times count as local."""
    allday = itime.is_date()
    zone = itime.get_timezone()
    if allday or not (zone or itime.is_utc()):
        return datetime.datetime(itime.get_year(), itime.get_month(), itime.get_day(),
                                 0 if allday else itime.get_hour(), 0 if allday else itime.get_minute(), tzinfo=local)
    return datetime.datetime.fromtimestamp(itime.as_timet_with_zone(zone or utc), local)


def events(start, end):
    """[Event] of all calendars between two aware datetimes, by start."""
    out = []
    local = datetime.datetime.now().astimezone().tzinfo
    utc = ICalGLib.Timezone.get_utc_timezone()
    for src, client in calendars():
        def cb(icomp, istart, iend, *rest):
            fin = local_time(iend, local, utc) if iend is not None and not iend.is_null_time() else None
            out.append(Event(local_time(istart, local, utc), istart.is_date(), icomp.get_summary() or "?", fin,
                             (icomp.get_location() or "").strip() or None, (icomp.get_description() or "").strip() or None))
            return True
        try:
            client.generate_instances_sync(int(start.timestamp()), int(end.timestamp()), None, cb, None)
        except (GLib.Error, TypeError):
            continue
    seen, uniq = set(), []
    for e in sorted(out, key=lambda e: (e[0], e[2])):
        if (e[0], e[2]) not in seen:
            seen.add((e[0], e[2]))
            uniq.append(e)
    return uniq


def say_events(evs, lang, today):
    parts = []
    for st, allday, summ, *_ in evs[:4]:
        when = {"de": "ganztägig", "en": "all day", "fr": "toute la journée"}[lang] if allday else \
            {"de": "um ", "en": "at ", "fr": "à "}[lang] + say_clock(st.hour, st.minute, lang)
        parts.append(f"{when} {summ}")
    more = len(evs) - len(parts)
    joiner = {"de": " und ", "en": " and ", "fr": " et "}[lang]
    s = ", ".join(parts[:-1]) + (joiner if len(parts) > 1 else "") + parts[-1]
    if more > 0:
        s += {"de": f", und {more} weitere", "en": f", and {more} more", "fr": f", et {more} autres"}[lang]
    return s


def vevent(title, start, minutes=60):
    def z(d):
        return d.astimezone(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    esc = title.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
    return ICalGLib.Component.new_from_string(
        "BEGIN:VEVENT\r\nUID:" + str(uuid.uuid4()) + "\r\nDTSTAMP:" + z(datetime.datetime.now().astimezone()) +
        "\r\nDTSTART:" + z(start) + "\r\nDTEND:" + z(start + datetime.timedelta(minutes=minutes)) +
        "\r\nSUMMARY:" + esc + "\r\nEND:VEVENT\r\n")


def do_calendar(text, f, lang, rnd):
    lang = lang if lang in ("de", "en", "fr") else "de"
    raw = llm(S2["calendar"], text, G2["calendar"], 40)
    p = [x.strip() for x in raw.split("|")] + ["-", "-"]
    action, when, title = p[0], p[1], p[2]
    if action == "list" and parse_day(when, datetime.date.today()) is None and re.search(r"nächste[rn]? termin|next (meeting|appointment|event)|prochain rendez", text, re.I):
        action = "next"
    rnd.raw2 = action
    now = datetime.datetime.now().astimezone()
    today = now.date()
    if action in ("move", "delete"):
        return P(lang, f, de="Verschieben und Löschen kommen im nächsten Test.", en="Moving and deleting come in the next test.",
                 fr="Déplacer et supprimer viendront au prochain essai.")
    if action == "add":
        day = parse_day(when, today) or parse_day(text, today)
        clock = parse_clock(when) or parse_clock(text)
        if not day or not clock or title in ("-", ""):
            return P(lang, f, de=("Bitte sagen Sie Tag, Uhrzeit und Titel.", "Sag mir Tag, Uhrzeit und worum's geht."),
                     en="Please tell me the day, time and title.", fr="Dites-moi le jour, l'heure et le titre.")
        start = datetime.datetime(day[0].year, day[0].month, day[0].day, clock[0], clock[1]).astimezone()
        ev = vevent(title, start)  # parsed now, so a broken entry never reaches the question
        target = REG.ref_source("system-calendar")
        if ev is None or target is None:
            raise RuntimeError("no event or no local calendar")
        dayw = say_day(start.date(), lang, today)
        q = P(lang, f, de=(f"Soll ich {title} {dayw} um {say_clock(*clock, 'de')} eintragen?",
                           f"{title} {dayw} um {say_clock(*clock, 'de')} eintragen?"),
              en=f"Add {title} {dayw} at {say_clock(*clock, 'en')}?",
              fr=f"J'ajoute {title} {dayw} à {say_clock(*clock, 'fr')} ?")
        def go():
            if not DRY:
                client_for(target, "cal").create_object_sync(ev, ECal.OperationFlags.NONE, None)
            return None
        return Confirm(q, go)
    if action == "next":
        evs = [e for e in events(now, now + datetime.timedelta(days=30)) if e[0] >= now or e[1]]
        if not evs:
            return P(lang, f, de="In den nächsten 30 Tagen steht nichts an.", en="Nothing in the next 30 days.",
                     fr="Rien dans les 30 prochains jours.")
        st = evs[0][0]
        remember(rnd, "events", evs, lang, said=1)
        return P(lang, f, de=f"{say_day(st.date(), lang, today).capitalize()} {say_events(evs[:1], lang, today)}.",
                 en=f"{say_day(st.date(), lang, today).capitalize()} {say_events(evs[:1], lang, today)}.",
                 fr=f"{say_day(st.date(), lang, today).capitalize()} {say_events(evs[:1], lang, today)}.")
    return calendar_list(parse_day(when, today) or parse_day(text, today) or (today, 1), f, lang, rnd)


def calendar_list(day, f, lang, rnd):
    """The events of a span (first day, days); remembered for follow-up questions."""
    today = datetime.date.today()
    start = datetime.datetime(day[0].year, day[0].month, day[0].day).astimezone()
    evs = events(start, start + datetime.timedelta(days=day[1]))
    span = say_day(day[0], lang, today) if day[1] == 1 else {"de": "in dem Zeitraum", "en": "in that time",
                                                             "fr": "sur cette période"}[lang]
    remember(rnd, "events", evs, lang, said=1 if day[1] > 1 else min(4, len(evs)), day=day,
             listen=FOLLOW_LISTEN if evs else 0)
    if not evs:
        return P(lang, f, de=(f"{span.capitalize()} haben Sie keine Termine.", f"{span.capitalize()} hast du nichts vor."),
                 en=f"Nothing {span}.", fr=f"Rien {span}.")
    if day[1] > 1:
        return P(lang, f, de=(f"Sie haben {len(evs)} Termine, der erste {say_day(evs[0][0].date(), lang, today)} {say_events(evs[:1], lang, today)}.",
                              f"{len(evs)} Termine, der erste {say_day(evs[0][0].date(), lang, today)} {say_events(evs[:1], lang, today)}."),
                 en=f"{len(evs)} events, the first {say_day(evs[0][0].date(), lang, today)} {say_events(evs[:1], lang, today)}.",
                 fr=f"{len(evs)} rendez-vous, le premier {say_day(evs[0][0].date(), lang, today)} {say_events(evs[:1], lang, today)}.")
    return P(lang, f, de=(f"{span.capitalize()} haben Sie {len(evs)} Termin{'e' if len(evs) > 1 else ''}: {say_events(evs, lang, today)}.",
                          f"{span.capitalize()}: {say_events(evs, lang, today)}."),
             en=f"{span.capitalize()}: {say_events(evs, lang, today)}.", fr=f"{span.capitalize()} : {say_events(evs, lang, today)}.")


# --- what is new: missed calls, unread messages, notifications, the rest of today --------------------------
CALLS_DB = os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), "calls", "records.db")
CHATTY_DB = os.path.expanduser("~/.purple/chatty/db/chatty-history.db")
MISSED_SPAN = 86400  # seconds a missed call counts as new, unless a later call with the number dealt with it
COUNTED = {"org.gnome.Calls.desktop", "sm.puri.Chatty.desktop", APP_ID + ".desktop"}  # said as calls and messages
NEWS = re.compile(r"\b(neuigkeit\w*|(was|etwas|irgendwas|nichts) neues|(gibt'?s|gibt es) neues|verpasst\w*|"
                  r"neue\w* (nachricht|sms)\w*|wer hat (mich )?angerufen|news|what'?s new|anything new|"
                  r"did i miss|have i missed|missed|who called|quoi de neuf|du nouveau|rien de nouveau|"
                  r"j'ai (raté|manqué)|manqués?|nouveaux? messages?|qui (m'a )?appelé)\b", re.I)
SENDING = re.compile(r"\b(schreib\w*|schick\w*|send\w*|write|écri\w*|envoie\w*)\b", re.I)
ONLY_CALLS = re.compile(r"\b(anruf\w*|angerufen|calls?|called|appels?|appelé)\b", re.I)
ONLY_MESSAGES = re.compile(r"\b(nachricht\w*|sms|messages?|textos?)\b", re.I)
CHATTY_UNREAD = ("SELECT t.id, t.name, t.alias, COUNT(m.id) FROM threads t "
                 "JOIN messages m ON m.thread_id = t.id AND m.id >= t.last_read_id "  # Chatty counts the same way
                 "WHERE t.last_read_id IS NOT NULL AND t.visibility = 0 AND m.direction = 1 "
                 "GROUP BY t.id ORDER BY MAX(m.time) DESC")
CHATTY_TEXTS = ("SELECT m.body, m.body_type FROM messages m JOIN threads t ON t.id = m.thread_id "
                "WHERE t.id = ? AND m.id >= t.last_read_id AND m.direction = 1 ORDER BY m.id")


def read_db(path, sql, args=()):
    """Rows of a database another app keeps (Calls, Chatty), opened read-only; none when it is missing or busy."""
    try:
        with contextlib.closing(sqlite3.connect(f"file:{urllib.parse.quote(path)}?mode=ro", uri=True, timeout=1)) as db:
            return db.execute(sql, args).fetchall()
    except sqlite3.Error:
        return []


def tail(number):
    """The last nine digits: +49 170 … and 0170 … are the same line."""
    return re.sub(r"\D", "", number or "")[-9:]


def missed_calls(now=None, path=None):
    """[(number, times)] of the calls missed in the last day, newest first, that no later call with the number
    (answered, or made by the user) has dealt with."""
    now = time.time() if now is None else now
    out = {}
    for target, inbound, start, answered in read_db(path or CALLS_DB,
                                                    "SELECT target, inbound, start, answered FROM calls ORDER BY id"):
        number = re.sub(r"^tel:", "", target or "", flags=re.I)
        try:
            at = datetime.datetime.fromisoformat(start.replace("Z", "+00:00")).timestamp()
        except (AttributeError, ValueError):
            continue
        key = tail(number)
        if not key:
            continue
        if inbound and not answered:
            if now - at <= MISSED_SPAN:
                out[key] = (number, out[key][1] + 1 if key in out else 1, at)
        else:
            out.pop(key, None)
    return [(number, times) for number, times, _ in sorted(out.values(), key=lambda c: -c[2])]


def contacts_by_number():
    """{last nine digits: (fn, fields)} of every contact with a number."""
    out = {}
    for src in REG.list_enabled(EDataServer.SOURCE_EXTENSION_ADDRESS_BOOK):
        try:
            ok, contacts = client_for(src, "book").get_contacts_sync('(contains "x-evolution-any-field" "")', None)
        except GLib.Error:
            continue
        for c in contacts or []:
            fields = vcard_fields(c)
            fn = next((v for n, _, v in fields if n == "FN"), "")
            for _, number in phones(fields):
                if fn and tail(number):
                    out.setdefault(tail(number), (fn, fields))
    return out


def unread_messages(path=None):
    """[(thread id, address, alias, count)] of the chats with unread incoming messages, newest first; archived
    and blocked chats stay out."""
    return read_db(path or CHATTY_DB, CHATTY_UNREAD)


def message_texts(thread_id, lang, path=None):
    """The unread incoming messages of a chat as text; a picture or a file only by name."""
    out = []
    for body, kind in read_db(path or CHATTY_DB, CHATTY_TEXTS, (thread_id,)):
        if kind in (3, 4):  # HTML
            body = html.unescape(re.sub(r"<[^>]+>", " ", body))
        elif kind == 2:  # HTML-escaped text
            body = html.unescape(body)
        elif kind not in (0, 1):  # a link, a place, a file, a picture
            body = {"de": "ein Anhang", "en": "an attachment", "fr": "une pièce jointe"}[lang]
        body = " ".join(body.split())
        if body:
            out.append(body if len(body) <= 200 else body[:200].rsplit(" ", 1)[0] + " …")
    return out


def notifications():
    """[(app id, app name, summary)] of Phosh's notification list (phosh-plinius 0143), without the apps whose
    calls and messages are said already; none without that Phosh or while the phone is locked."""
    try:
        items = call(SESSION, "org.freedesktop.Notifications", "/org/plinius/Notifications",
                     "org.plinius.Notifications1", "List", None, GLib.VariantType("(a(sssx))"))[0]
    except GLib.Error:
        return []
    return [(app, name, summary) for app, name, summary, _ in items if app not in COUNTED and (name or summary)]


def senders(names, unknown, lang):
    """The names after "from", the unknown numbers taken together."""
    known = [n for n in names if n]
    u = len(names) - len(known)
    if u == 1:
        known.append(unknown)
    elif u > 1:
        known.append({"de": f"{u} unbekannten Nummern", "en": f"{u} unknown numbers", "fr": f"{u} numéros inconnus"}[lang])
    return join_names(known, lang)


def do_news(text, f, lang, rnd):
    """"Gibt's was Neues?": missed calls, unread messages, the other notifications and what is left of today.
    Asked about calls or messages alone, only those. The callers and chats it names stay for "Ruf zurück" and
    "Lies sie vor"."""
    calls_only = bool(ONLY_CALLS.search(text)) and not ONLY_MESSAGES.search(text)
    messages_only = bool(ONLY_MESSAGES.search(text)) and not calls_only
    book = contacts_by_number()
    unknown = {"de": "einer unbekannten Nummer", "en": "an unknown number", "fr": "un numéro inconnu"}[lang]
    parts, items = [], []
    missed = [] if messages_only else missed_calls()
    if missed:
        names = [book[tail(n)][0] if tail(n) in book else None for n, _ in missed]
        items += [("call", book.get(tail(n)) or (digits(n, lang), [("TEL", "CELL", n)])) for n, _ in missed]
        total, who = sum(t for _, t in missed), senders(names, unknown, lang)
        parts.append(P(lang, f, de=f"Ein verpasster Anruf von {who}." if total == 1 else f"{total} verpasste Anrufe, von {who}.",
                       en=f"A missed call from {who}." if total == 1 else f"{total} missed calls, from {who}.",
                       fr=f"Un appel manqué de {who}." if total == 1 else f"{total} appels manqués, de {who}."))
    chats = [] if calls_only else unread_messages()
    if chats:
        names = []
        for tid, address, alias, _ in chats:
            c = book.get(tail(address))
            name = c[0] if c else alias if alias and not re.fullmatch(r"[\d\s+()/-]+", alias) else None
            names.append(name)
            items.append(("chat", (tid, name or unknown)))
        total, who = sum(c[3] for c in chats), senders(names, unknown, lang)
        parts.append(P(lang, f, de=f"Eine neue Nachricht von {who}." if total == 1 else f"{total} neue Nachrichten, von {who}.",
                       en=f"A new message from {who}." if total == 1 else f"{total} new messages, from {who}.",
                       fr=f"Un nouveau message de {who}." if total == 1 else f"{total} nouveaux messages, de {who}."))
    if calls_only or messages_only:
        if items:
            remember(rnd, "news", items, lang)
            return " ".join(parts)
        return P(lang, f, de=("Sie haben keine verpassten Anrufe.", "Keine verpassten Anrufe.") if calls_only else
                 ("Sie haben keine neuen Nachrichten.", "Keine neuen Nachrichten."),
                 en="No missed calls." if calls_only else "No new messages.",
                 fr="Aucun appel manqué." if calls_only else "Aucun nouveau message.")
    notes = notifications()
    if notes:
        said = [f"{name or app}, {summary}" if summary else name for app, name, summary in notes[:3]]
        more = len(notes) - len(said)
        head = P(lang, f, de="Eine Benachrichtigung: " if len(notes) == 1 else f"{len(notes)} Benachrichtigungen: ",
                 en="One notification: " if len(notes) == 1 else f"{len(notes)} notifications: ",
                 fr="Une notification : " if len(notes) == 1 else f"{len(notes)} notifications : ")
        tail_ = {"de": f", und {more} weitere", "en": f", and {more} more", "fr": f", et {more} autres"}[lang] if more else ""
        parts.append(head + ". ".join(s.rstrip(".") for s in said) + tail_ + ".")
    now = datetime.datetime.now().astimezone()
    midnight = datetime.datetime.combine(now.date() + datetime.timedelta(1), datetime.time()).astimezone()
    today = [e for e in events(now, midnight) if e.allday or e.start >= now]
    if not parts:
        if not today:
            return P(lang, f, de=("Es gibt nichts Neues.", "Nix Neues."), en="Nothing new.", fr="Rien de nouveau.")
        parts.append(P(lang, f, de=("Sie haben nichts verpasst.", "Nix verpasst."), en="Nothing missed.",
                       fr="Rien de manqué."))
    if today:
        s = say_events(today, lang, now.date())
        parts.append(P(lang, f, de=f"Heute noch: {s}.", en=f"Still today: {s}.", fr=f"Encore aujourd'hui : {s}."))
    if items:
        remember(rnd, "news", items, lang)
    return " ".join(parts)


READ = re.compile(r"\b(lies\w*|vorlesen|was (schreibt|schrieb|steht|stand|will|wollte)|read|what does|lis|lisez|"
                  r"que dit)\b", re.I)
BACK = re.compile(r"\b(zurück\w*|back|rappel\w*)\b", re.I)


def follow_news(ctx, text, f, lang, rnd):
    """"Ruf zurück" (or "Ruf Anna an", "den zweiten") calls a missed caller after asking; "Lies sie vor" reads the
    unread messages. Anything else is a new request."""
    if len(text.split()) > 10 or TILE.search(text):
        return None
    calls = [c for k, c in ctx.items if k == "call"]
    chats = [c for k, c in ctx.items if k == "chat"]
    if calls and (CALLING.search(text) or BACK.search(text)):
        i = ordinal(text, len(calls))
        if i is None:
            names = [words_of(fn) for fn, _ in calls]
            common = set.intersection(*names) if len(names) > 1 else set()
            hits = [k for k, w in enumerate(names) if (w - common) & words_of(text)]
            i = hits[0] if len(hits) == 1 else None
        if i is None and not (BACK.search(text) or PRONOUN.search(text)):
            return None  # someone else: a new request
        if i is not None and i >= len(calls):
            rnd.listen = FOLLOW_ASK
            return only_n(len(calls), f, lang)
        if i is None and len(calls) > 1:
            lst = join_names([fn for fn, _ in calls[:3]], lang, {"de": " oder ", "en": " or ", "fr": " ou "})
            remember(rnd, "contacts", calls[:3], lang, resume=lambda c, r: call_confirm(c, "any", f, lang, r),
                     listen=FOLLOW_ASK)
            return P(lang, f, de=(f"Wen meinen Sie: {lst}?", f"Wen meinst du: {lst}?"), en=f"Who do you mean: {lst}?",
                     fr=f"Qui voulez-vous dire : {lst} ?")
        forget()
        return call_confirm(calls[i or 0], "any", f, lang, rnd)
    if READ.search(text):
        if not chats:
            return P(lang, f, de=("Da ist nichts zum Vorlesen.", "Nix zum Vorlesen."), en="Nothing to read.",
                     fr="Rien à lire.")
        said = words_of(text)
        picked = [c for c in chats if words_of(c[1]) & said - STOPWORDS] or chats
        lines = []
        for tid, name in picked:
            lines += [f"{name}: {t}" for t in message_texts(tid, lang)][:4 - len(lines)]
            if len(lines) >= 4:
                break
        ctx.at = time.monotonic()
        rnd.listen = FOLLOW_LISTEN
        if not lines:
            return P(lang, f, de=("Die Nachrichten sind inzwischen gelesen.", "Schon gelesen."),
                     en="They have been read since.", fr="Ils ont été lus entre-temps.")
        return " ".join(s if s.endswith((".", "!", "?", "…")) else s + "." for s in lines)
    return None


# --- follow-up questions -----------------------------------------------------------------------------------
FOLLOW_CONTEXT = 120  # seconds the last answer can be asked about
FOLLOW_LISTEN = 5     # seconds the microphone stays open after a spoken answer, for the next request
FOLLOW_ASK = 7        # ... after "Wen meinen Sie?"
LAST = None


class Context:
    """What the last answer named (kind "events" or "contacts"). In memory only, never logged; gone after
    FOLLOW_CONTEXT seconds and when the phone locks."""

    def __init__(self, kind, items, lang, said=None, day=None, resume=None):
        self.kind, self.items, self.lang, self.day, self.resume = kind, list(items), lang, day, resume
        self.said = len(self.items) if said is None else said  # how many of them were read out
        self.focus = 0 if self.said == 1 else None              # the one asked about last
        self.at = time.monotonic()


def remember(rnd, kind, items, lang, listen=FOLLOW_LISTEN, **kw):
    global LAST
    LAST = Context(kind, items, lang, **kw)
    if rnd is not None:
        rnd.listen = listen


def forget():
    global LAST
    LAST = None


def context():
    if LAST is not None and time.monotonic() - LAST.at > FOLLOW_CONTEXT:
        forget()
    return LAST


ORDINALS = [r"erste[nmrs]?|first|premi(?:er|ère)|nummer eins|number one|numéro un",
            r"zweite[nmrs]?|second|deuxième|seconde|nummer zwei|number two|numéro deux",
            r"dritte[nmrs]?|third|troisième|nummer drei|number three|numéro trois",
            r"vierte[nmrs]?|fourth|quatrième|nummer vier|number four|numéro quatre",
            r"fünfte[nmrs]?|fifth|cinquième"]
LAST_ONE = re.compile(r"\b(letzte[nmrs]?|last( one)?|derni(er|ère))\b", re.I)
# another request, not a question about the last answer
FOREIGN = re.compile(r"\b(spiel\w*|play|album|lied|song|radio|sender|podcast|playlist|joue|timer|wecker|minuteur|"
                     r"licht|lampe|taschenlampe|torch|wlan|wi-?fi|bluetooth|lautlos|lauter|leiser|helligkeit|"
                     r"mail|e-mail|sms|nachricht|schreib\w*|write|écris|uhr ist|spät|time is it|quelle heure|akku|battery)\b", re.I)
MORE = re.compile(r"\b(welche noch|was noch|sonst noch|die (anderen|restlichen|übrigen)|den rest|und weiter|weitere|"
                  r"(the )?others|what else|any more|the rest|les autres|quoi d'autre|et encore)\b", re.I)
AFTER = re.compile(r"^(und )?(danach|dann)\b|\b(der|den|die) nächsten?\b(?!\s+(woche|monat|tag|termin))|what('s| is) (after|next)|"
                   r"\band then\b|\bafter that\b|\bet après\b|\bensuite\b", re.I)
WHERE = re.compile(r"\b(wo|wohin|ort|adresse|where|location|place|où|lieu|adresse)\b", re.I)
UNTIL = re.compile(r"\b(bis wann|wie lange|endet|ende|aufhör\w*|how long|until when|when does it end|ends?|"
                   r"jusqu'à quand|combien de temps|fin(it)?)\b", re.I)
ABOUT = re.compile(r"\b(worum|notiz|notizen|beschreibung|details?|einzelheiten|about|notes?|description|"
                   r"de quoi|détails?)\b", re.I)
WHEN = re.compile(r"\b(wann|uhrzeit|um wie viel|when|what time|quand|à quelle heure)\b", re.I)
CALLING = re.compile(r"\b(ruf\w*|anruf\w*|call|appel\w*|wähl\w*)\b", re.I)
PRONOUN = re.compile(r"\b(der|die|das|den|dem|er|sie|es|ihn|dort|da|it|that|this|there|il|elle|ça|celui|celle|là)\b", re.I)
CHANGE = re.compile(r"\b(lösch\w*|entfern\w*|streich\w*|verschieb\w*|verleg\w*|delete|remove|cancel|move|"
                    r"supprim\w*|annul\w*|déplac\w*)\b", re.I)
NOBODY = re.compile(r"\b(keine[nr]?|niemand\w*|none|neither|nobody|aucun\w*|personne|abbrech\w*|vergiss|egal|"
                    r"never ?mind|laisse tomber)\b", re.I)
STOPWORDS = {"termin", "termine", "heute", "morgen", "event", "meeting", "rendez", "vous", "danach", "noch"}


def ordinal(text, n):
    """Index the text counts to ("der zweite" -> 1, "der letzte" -> n - 1), or None."""
    if LAST_ONE.search(text):
        return n - 1
    for i, rx in enumerate(ORDINALS):
        if re.search(r"\b(" + rx + r")\b", text, re.I):
            return i
    return None


def words_of(s):
    return set(re.findall(r"\w+", fold(s)))


def only_n(n, f, lang):
    return P(lang, f, de=(f"Ich hatte nur {n} genannt.", f"Waren nur {n}."), en=f"There were only {n}.",
             fr=f"Il n'y en avait que {n}.")


def follow_up(ctx, text, f, lang, rnd):
    """Reply to a question about the last answer, or None when the text is a new request."""
    if ctx.kind == "news":  # "Lies die Nachrichten vor" names what FOREIGN takes for a new request
        return follow_news(ctx, text, f, lang, rnd)
    if len(text.split()) > 10 or FOREIGN.search(text) or TILE.search(text):
        return None
    ctx.at = time.monotonic()  # a conversation keeps its context
    return (follow_contacts if ctx.kind == "contacts" else follow_events)(ctx, text, f, lang, rnd)


def follow_contacts(ctx, text, f, lang, rnd):
    n = len(ctx.items)
    i = ordinal(text, n)
    if i is None:
        names = [words_of(fn) for fn, _ in ctx.items]
        common = set.intersection(*names)
        said = words_of(text)
        hits = [k for k, w in enumerate(names) if (w - common) & said]
        i = hits[0] if len(hits) == 1 else None
    if i is None:
        if NOBODY.search(text):
            forget()
            return P(lang, f, de="Abgebrochen.", en="Cancelled.", fr="Annulé.")
        if len(text.split()) > 3:
            return None
        rnd.listen = FOLLOW_ASK
        lst = join_names([fn for fn, _ in ctx.items], lang, {"de": " oder ", "en": " or ", "fr": " ou "})
        return P(lang, f, de=(f"Wen meinen Sie: {lst}?", f"Wen meinst du: {lst}?"), en=f"Who do you mean: {lst}?",
                 fr=f"Qui voulez-vous dire : {lst} ?")
    if i >= n:
        rnd.listen = FOLLOW_ASK
        return only_n(n, f, lang)
    forget()
    return ctx.resume(ctx.items[i], rnd)


def pick_events(ctx, text):
    """Indexes of the events the text points at: by count, by start time or by a word of the title."""
    i = ordinal(text, len(ctx.items))
    if i is not None:
        return [i]
    clock = parse_clock(text)
    if clock:
        hits = [k for k, e in enumerate(ctx.items)
                if not e.allday and (e.start.hour % 12, e.start.minute) == (clock[0] % 12, clock[1])]
        if hits:
            return hits
    said = words_of(text) - STOPWORDS
    return [k for k, e in enumerate(ctx.items) if said & {w for w in words_of(e.summary) if len(w) >= 4}]


def say_dated(evs, lang, today):
    return ", ".join(f"{say_day(e.start.date(), lang, today)} {say_events([e], lang, today)}" for e in evs)


def follow_events(ctx, text, f, lang, rnd):
    today = datetime.date.today()
    if re.match(r"\s*(und|and|et)\b", text, re.I) and len(text.split()) <= 5:
        day = parse_day(text, today)
        if day:
            return calendar_list(day, f, lang, rnd)
    if not ctx.items or CALLING.search(text):
        return None
    n = len(ctx.items)
    dated = ctx.day is None or ctx.day[1] > 1
    if MORE.search(text):
        part = ctx.items[ctx.said:ctx.said + 4]
        if not part:
            return P(lang, f, de=("Das waren alle.", "Das war's."), en="That was all.", fr="C'est tout.")
        ctx.said += len(part)
        ctx.focus = ctx.said - 1 if len(part) == 1 else None
        rnd.listen = FOLLOW_LISTEN
        s = say_dated(part, lang, today) if dated else say_events(part, lang, today)
        rest = n - ctx.said
        s += {"de": f", und {rest} weitere", "en": f", and {rest} more", "fr": f", et {rest} autres"}[lang] if rest else ""
        return s[0].upper() + s[1:] + "."
    if AFTER.search(text):
        k = (ctx.focus if ctx.focus is not None else ctx.said - 1) + 1
        if k >= n:
            return P(lang, f, de=("Danach kommt nichts mehr.", "Danach nichts mehr."), en="Nothing after that.",
                     fr="Rien après.")
        picked = [k]
        ctx.said = max(ctx.said, k + 1)
    else:
        picked = pick_events(ctx, text)
        short = len(text.split()) <= 6 and any(rx.search(text) for rx in (WHEN, WHERE, UNTIL, ABOUT))
        if not picked and short and ctx.focus is not None:
            picked = [ctx.focus]
        elif not picked and short and PRONOUN.search(text):
            rnd.listen = FOLLOW_ASK
            names = join_names([e.summary for e in ctx.items[:min(ctx.said, 4)]], lang,
                               {"de": " oder ", "en": " or ", "fr": " ou "})
            return P(lang, f, de=(f"Welchen Termin meinen Sie: {names}?", f"Welchen: {names}?"),
                     en=f"Which one: {names}?", fr=f"Lequel : {names} ?")
    if not picked:
        return None
    if picked[0] >= n:
        return only_n(n, f, lang)
    ctx.focus = picked[0]
    rnd.listen = FOLLOW_LISTEN
    if CHANGE.search(text):
        return P(lang, f, de="Verschieben und Löschen kommen im nächsten Test.", en="Moving and deleting come in the next test.",
                 fr="Déplacer et supprimer viendront au prochain essai.")
    return event_detail(ctx.items[picked[0]], text, f, lang, rnd)


def event_detail(e, text, f, lang, rnd):
    """Where, until when, what about, or just when: one event, spoken."""
    today = datetime.date.today()
    day = say_day(e.start.date(), lang, today)
    if e.allday:
        span = {"de": "ganztägig", "en": "all day", "fr": "toute la journée"}[lang]
    else:
        span = say_clock(e.start.hour, e.start.minute, lang)
        if e.end and e.end > e.start:
            to = say_clock(e.end.hour, e.end.minute, lang)
            if e.end.date() != e.start.date():
                to = f"{say_day(e.end.date(), lang, today)} {to}"
            span += {"de": " bis ", "en": " to ", "fr": " à "}[lang] + to
    s = e.summary
    if WHERE.search(text):
        if not e.location:
            return P(lang, f, de=(f"Bei {s} ist kein Ort eingetragen.", f"Bei {s} steht kein Ort."),
                     en=f"No place saved for {s}.", fr=f"Pas de lieu pour {s}.")
        return f"{s}: {e.location}."
    if UNTIL.search(text):
        if e.allday:
            return P(lang, f, de=f"{s} geht den ganzen Tag.", en=f"{s} is all day.", fr=f"{s} dure toute la journée.")
        if not (e.end and e.end > e.start):
            return P(lang, f, de=f"Bei {s} ist kein Ende eingetragen.", en=f"No end saved for {s}.",
                     fr=f"Pas de fin pour {s}.")
        return P(lang, f, de=f"{s}: {day}, {span}.", en=f"{s}: {day}, {span}.", fr=f"{s} : {day}, {span}.")
    if ABOUT.search(text):
        if not e.note:
            return P(lang, f, de=(f"Zu {s} ist nichts notiert.", f"Zu {s} steht nichts."), en=f"No notes for {s}.",
                     fr=f"Pas de note pour {s}.")
        note = e.note if len(e.note) <= 200 else e.note[:200].rsplit(" ", 1)[0] + " …"
        return f"{s}: {note}"
    where = f", {e.location}" if e.location else ""
    return f"{day.capitalize()} {say_events([e], lang, today)}{where}."


# --- music: MPRIS for the transport, Emilia's MCP for anything by name --------------------------------------
MPRIS = ("org.mpris.MediaPlayer2.playerctld", "/org/mpris/MediaPlayer2", "org.mpris.MediaPlayer2.Player")


def player():
    try:
        return prop_get(SESSION, *MPRIS, "PlaybackStatus")
    except GLib.Error:
        return None


DUCK = 0.3  # music the button interrupted plays at this share of its volume until the new request is done
DUCKED = os.path.join(STATE, "ducked-volume")  # the volume to go back to: a restart after a crash restores it


def duck():
    """Turn the music down while the request that interrupted the assistant is heard and answered (the
    assistant's own speech turns it down only while it speaks)."""
    if DRY or os.path.exists(DUCKED):
        return
    try:
        if prop_get(SESSION, *MPRIS, "PlaybackStatus") != "Playing":
            return
        volume = prop_get(SESSION, *MPRIS, "Volume")
    except GLib.Error:
        return
    os.makedirs(STATE, exist_ok=True)
    with open(DUCKED, "w") as fh:
        fh.write(repr(volume))
    try:
        prop_set(SESSION, *MPRIS, "Volume", GLib.Variant("d", volume * DUCK))
    except GLib.Error:  # a player that keeps its volume to itself
        os.remove(DUCKED)


def unduck():
    try:
        with open(DUCKED) as fh:
            raw = fh.read()
    except OSError:
        return
    os.remove(DUCKED)
    try:
        prop_set(SESSION, *MPRIS, "Volume", GLib.Variant("d", float(raw)))
    except ValueError:  # a broken note: leave the volume as it is
        pass
    except GLib.Error:  # the player has gone meanwhile
        pass


def launch_app(desktop_id):
    """Start an app in a scope of its own in app.slice, as Phosh does. Started directly it would be a
    child in this service's cgroup, and a restart of the assistant would end the app with it."""
    for d in [GLib.get_user_data_dir(), *GLib.get_system_data_dirs()]:
        path = os.path.join(d, "applications", desktop_id)
        if os.path.isfile(path):
            break
    else:
        raise RuntimeError(f"{desktop_id} is not installed")
    subprocess.run(["systemd-run", "--user", "--scope", "--slice=app.slice", "--collect", "--quiet",
                    "--", "gio", "launch", path], check=True, timeout=15)


def emilia_mcp(tool, args, timeout=10):
    db = os.path.expanduser("~/.local/share/emilia/library.db")
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    cfg = dict(con.execute("select key, value from setting where key in ('mcp_mode', 'mcp_port')").fetchall())
    con.close()
    if cfg.get("mcp_mode", "off") == "off" or not cfg.get("mcp_port"):
        return None
    health = f"http://127.0.0.1:{cfg['mcp_port']}/health"
    def up():
        try:
            return urllib.request.urlopen(health, timeout=1).status == 200
        except Exception:
            return False
    if not up():
        # the MCP server lives inside Emilia: start her and wait until it answers
        launch_app("de.cais.Emilia.desktop")
        for _ in range(30):
            time.sleep(0.5)
            if up():
                time.sleep(1.0)  # library and player settle after the server opens
                break
        else:
            raise RuntimeError("Emilia did not start")
    token = subprocess.run(["secret-tool", "lookup", "application", "emilia", "kind", "app-secret", "name", "mcp_token"],
                           capture_output=True, text=True).stdout.strip()
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}}
    req = urllib.request.Request(f"http://127.0.0.1:{cfg['mcp_port']}/mcp", json.dumps(body).encode(),
                                 {"Content-Type": "application/json", "Authorization": "Bearer " + token})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def mcp_tool(tool, args, timeout=10):
    """Result of one of Emilia's tools as JSON; None when her MCP is switched off. timeout: seconds for her
    answer (a YouTube search runs yt-dlp)."""
    r = emilia_mcp(tool, args, timeout)
    if r is None:
        return None
    res = r.get("result") or {}
    if "error" in r or res.get("isError"):
        raise RuntimeError(str(r.get("error") or res.get("content"))[:200])
    return json.loads((res.get("content") or [{}])[0].get("text") or "{}")


BY = re.compile(r"\s+(?:von|by|de|of)\s+", re.I)
DIGIT = {"eins": "1", "ein": "1", "one": "1", "un": "1", "zwei": "2", "two": "2", "deux": "2", "drei": "3", "three": "3",
         "trois": "3", "vier": "4", "four": "4", "quatre": "4", "fünf": "5", "funf": "5", "five": "5", "cinq": "5"}


def compact(s):
    """'eins live' / '1 Live' / '1LIVE' → '1live': how a spoken station name compares with its spelling."""
    return "".join(DIGIT.get(w, w) for w in re.findall(r"[a-z0-9]+", fold(s)))


def near_station(query, stations):
    """A station whose name sounds like the query ('I'm live' for 1LIVE); None below a clear likeness."""
    q = compact(query)
    best = max(((difflib.SequenceMatcher(None, q, compact(st["name"])).ratio(), st) for st in stations),
               key=lambda x: x[0], default=(0, None))
    return best[1] if best[0] >= 0.72 and len(q) >= 4 else None


RADIO_WORDS = re.compile(r"\b(radio ?sender|sender|radio ?station|station|web ?radio|radio)\b", re.I)


def station_terms(query):
    """How a spoken station name may be written in the station directory, likeliest first: 'eins live' → '1live',
    'Big F M' → 'bigfm', and with spaces ('1 live', 'radio bremen'); 'Radio' or 'Sender' around it dropped too."""
    spoken = " ".join(DIGIT.get(fold(w), w) for w in query.split())
    out = []
    for v in (RADIO_WORDS.sub(" ", spoken), spoken):
        for term in (compact(v), " ".join(v.split())):
            if len(compact(term)) >= 3 and term.lower() not in (o.lower() for o in out):  # the directory ignores case
                out.append(term)
    return out


def directory_station(query):
    """A station that is not saved: looked up in Emilia's station directory (Radio Browser, most voted first). A
    hit spelled the same wins ('BigFM' over the more voted 'bigFM Deutsch Rap'), failing that the most voted one
    starting so (from five letters); it is saved in Emilia and played. ('station', name, '') or None; 'off' when
    her MCP is off."""
    start = None
    for term in station_terms(query):
        res = mcp_tool("search_stations", {"query": term, "limit": 50}, timeout=30)
        if res is None:
            return "off"
        q = compact(term)
        hits = [h for h in res.get("results", []) if h.get("url")]
        same = [h for h in hits if compact(h.get("name") or "") == q]
        if same:
            return play_found_station(same[0])
        if start is None and len(q) >= 5:
            start = next((h for h in hits if compact(h.get("name") or "").startswith(q)), None)
    return play_found_station(start) if start else None


def play_found_station(hit):
    saved = mcp_tool("add_station", {k: hit[k] for k in ("url", "name", "favicon", "tags", "country", "codec",
                                                          "bitrate") if hit.get(k) not in (None, "")})
    mcp_tool("play_station", {"station_id": saved["id"]})
    return "station", hit["name"], ""


def play_by_name(kind, query):
    """Find the query in Emilia and play the best hit: ('artist'|'song'|'album'|'playlist'|'station', name, by),
    None when nothing matches, 'off' when her MCP is off. kind: any, album, playlist, station, podcast."""
    words = query.split()
    for n in range(len(words), 0, -1):  # speech recognition adds words ("Queen up"): drop them from the end
        q = " ".join(words[:n])
        title, artist = (BY.split(q, 1) + [""])[:2]
        ft, fa = fold(title), fold(artist)
        if n < len(words) and len(compact(title)) < 4:
            break  # a lone short word left over ("I'm") matches anything
        cands = []  # (score, order, kind, name, by, tool, args)
        def add(score_of, order, k, name, by, tool, args):
            fn = fold(name)
            word_in = lambda a, b: re.search(r"(?<!\w)" + re.escape(a) + r"(?!\w)", b) is not None
            s = 2 if fn == score_of or compact(fn) == compact(score_of) else 1 if score_of and (
                word_in(score_of, fn) or (len(fn) > 3 and word_in(fn, score_of))) else 0
            if s:
                cands.append((s, -order, k, name, by, tool, args))
        if kind in ("any", "album"):
            res = mcp_tool("search_library", {"query": title, "limit": 40})
            if res is None:
                return "off"
            for a in res.get("artists", []):
                if kind == "any" and not fa:
                    add(ft, 5, "artist", a, "", "play_artist", {"name": a})
            for s in res.get("songs", []):
                if kind == "any" and (not fa or fa in fold(s.get("artist") or "")):
                    add(ft, 4, "song", s.get("title") or "", s.get("artist") or "", "play_track", {"path": s["path"]})
            for al in res.get("albums", []):
                if not fa or fa in fold(al.get("artist") or ""):
                    add(ft, 3, "album", al.get("album") or "", al.get("artist") or "", "play_album",
                        {"artist": al.get("artist") or "", "album": al.get("album") or ""})
        if kind in ("any", "playlist"):
            res = mcp_tool("list_playlists", {})
            if res is None:
                return "off"
            for p_ in res.get("playlists", []):
                add(ft, 2, "playlist", p_["name"], "", "play_playlist", {"playlist_id": p_["id"]})
        if kind in ("any", "station"):
            res = mcp_tool("list_stations", {})
            if res is None:
                return "off"
            for st in res.get("stations", []):
                add(ft, 1, "station", st["name"], "", "play_station", {"station_id": st["id"]})
            if n == len(words) and not any(c[0] == 2 for c in cands):
                st = near_station(query, res.get("stations", []))
                if st:
                    cands.append((2, -1, "station", st["name"], "", "play_station", {"station_id": st["id"]}))
        if cands:
            s, _, k, name, by, tool, args = max(cands, key=lambda c: (c[0], c[1]))
            mcp_tool(tool, args)
            return k, name, by
    return None


def emilia_playing():
    names = call(SESSION, "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "ListNames")[0]
    if not any(n.startswith("org.mpris.MediaPlayer2.Emilia") for n in names):
        return False
    try:
        md = prop_get(SESSION, *MPRIS, "Metadata")
        return str(md.get("mpris:trackid", "")).startswith("/de/cais/Emilia/")
    except GLib.Error:
        return False


HOLD = 0  # source of a running hold_stopped(); any later music command ends it


def hold_stopped(method, seconds=12):
    """Emilia ignores Pause and Stop while a station or album is still loading, then starts playing: watch for
    that a while and send the command again as soon as she plays."""
    global HOLD
    end = time.monotonic() + seconds
    def check():
        global HOLD
        if time.monotonic() >= end:
            HOLD = 0
            return False
        try:
            if player() == "Playing":
                call(SESSION, *MPRIS, "Pause" if method == "Pause" else "Stop")
                log({"event": "stop again", "method": method})
        except GLib.Error:
            pass
        return True
    HOLD = GLib.timeout_add(500, check)


# --- Emilia beyond names: genres, podcast episodes, YouTube, subscriptions, voice memos -----------------------
NOT_GENRE = re.compile(r"\b(musik|music|musique|songs?|lieder|chansons?|sachen|zeug|bitte|please|mal)\b")
GENRE_ALIAS = {"klassik": "classical", "klassischemusik": "classical", "klassisch": "classical", "classique": "classical",
               "elektro": "electronic", "elektronisch": "electronic", "electro": "electronic", "volksmusik": "folk"}


def genre_parts(genre):
    """'Hip-Hop/Rap' → {'hiphoprap', 'hiphop', 'rap'}: a tag naming several genres matches each of them."""
    return {compact(genre)} | {compact(p) for p in re.split(r"[/,;&+|]| and | und ", genre.lower()) if compact(p)}


def matching_genres(query, genres):
    """The library genres the spoken one means: the same word (case, spaces and hyphens aside, a few German names
    too), or a tag holding it; failing that one written almost alike."""
    q = compact(NOT_GENRE.sub(" ", fold(query)))
    q = GENRE_ALIAS.get(q, q)
    if not q:
        return []
    hits = [g for g in genres if q in genre_parts(g)]
    if hits or len(q) < 4:
        return hits
    near = max(genres, key=lambda g: difflib.SequenceMatcher(None, q, compact(g)).ratio(), default=None)
    return [near] if near and difflib.SequenceMatcher(None, q, compact(near)).ratio() >= 0.8 else []


def play_genre(query):
    """Every library track of the genre, shuffled; failing that a saved station tagged with it. ('genre', name,
    tracks) or ('station', name, ''), None when neither, 'off' when her MCP is off."""
    res = mcp_tool("list_genres", {})
    if res is None:
        return "off"
    hits = matching_genres(query, [g["genre"] for g in res.get("genres", [])])
    if hits:
        r = mcp_tool("play_genre", {"genres": hits})
        return "genre", hits[0] if len(hits) == 1 else query.strip(), r.get("tracks", 0)
    q = compact(NOT_GENRE.sub(" ", fold(query)))
    for st in (mcp_tool("list_stations", {}) or {}).get("stations", []):
        if q and any(q in genre_parts(tag) for tag in (st.get("tags") or "").split(",")):
            mcp_tool("play_station", {"station_id": st["id"]})
            return "station", st["name"], ""
    return None


def best_name(query, names):
    """Index of the name the query means: spelled alike, one holding the other as words, or sounding alike; None
    below a clear likeness."""
    q, fq = compact(query), fold(query)
    word_in = lambda a, b: re.search(r"(?<!\w)" + re.escape(a) + r"(?!\w)", b) is not None
    best, score = None, 0.0
    for i, name in enumerate(names):
        fn = fold(name)
        sc = 3.0 if compact(name) == q else 2.0 if fq.strip() and fn.strip() and (word_in(fn.strip(), fq) or word_in(
            fq.strip(), fn)) else difflib.SequenceMatcher(None, q, compact(name)).ratio()
        if sc > score:
            best, score = i, sc
    return best if score >= 0.75 and len(q) >= 3 else None


ORDINAL = [(re.compile(r"\b(vorvorletzt\w*|drittletzt\w*|drittneuest\w*|third[- ](to[- ]last|latest|newest)|"
                       r"antépénultième)\b", re.I), 3),
           (re.compile(r"\b(vorletzt\w*|zweitletzt\w*|zweitneuest\w*|second[- ](to[- ]last|latest|newest)|"
                       r"one before (the )?last|previous|avant[- ]derni\w*)\b", re.I), 2)]


def episode_number(text):
    """Which episode, counted from the newest: 'die vorletzte Folge' → 2; the newest without a word for it."""
    for pattern, n in ORDINAL:
        if pattern.search(text):
            return n
    return 1


def play_podcast(text, query):
    """The newest (or the second or third newest, as said) episode of a subscribed podcast. ('episode', title,
    show, n), ('short', show, count) when it has fewer episodes, None when no podcast matches, 'off'."""
    res = mcp_tool("list_podcasts", {})
    if res is None:
        return "off"
    shows = res.get("podcasts", [])
    i = best_name(query, [p["title"] for p in shows])
    if i is None:
        return None
    show, n = shows[i], episode_number(text)
    eps = mcp_tool("list_episodes", {"podcast_id": show["id"], "limit": n}).get("episodes", [])
    if len(eps) < n:
        return "short", show["title"], len(eps)
    ep = eps[n - 1]
    mcp_tool("play_episode", {"url": ep["url"], "title": ep["title"]})
    return "episode", ep["title"], show["title"], n


ON_YOUTUBE = re.compile(r"\b(bei|auf|von|über|on|from|sur|de) youtube\b|\byoutube\b|\b(das lied|den song|the song|"
                        r"la chanson|le morceau)\b", re.I)


def play_youtube(query):
    """The first video YouTube finds for the query, through Emilia (yt-dlp). ('youtube', title, uploader), None
    when nothing is found, 'off', or 'disabled' when YouTube is off in Emilia."""
    q = re.sub(r"\s+", " ", ON_YOUTUBE.sub(" ", query)).strip(" „“\"'")
    try:
        res = mcp_tool("search_youtube", {"query": q, "kind": "video", "limit": 5}, timeout=40)
    except RuntimeError as e:
        if "youtube integration is disabled" in str(e).lower():
            return "disabled"
        raise
    if res is None:
        return "off"
    hit = next((r for r in res.get("results", []) if r.get("id")), None)
    if hit is None:
        return None
    mcp_tool("play_youtube", {"id": hit["id"], "title": hit.get("title") or q}, timeout=40)
    return "youtube", hit.get("title") or q, hit.get("uploader") or ""


NEW_DAYS = 7  # what was published in this many days counts as new


def published_at(text):
    """A feed's date ('Mon, 07 Dec 2026 06:00:00 +0000', ISO 8601, yt-dlp's 20261207) as an aware datetime, None
    for anything else."""
    import email.utils
    text = (text or "").strip()
    try:
        d = email.utils.parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError):
        d = None
    if d is None:
        try:
            d = datetime.datetime.fromisoformat(text.replace("Z", "+00:00")) if not re.fullmatch(r"\d{8}", text) \
                else datetime.datetime.strptime(text, "%Y%m%d")
        except ValueError:
            return None
    return d if d.tzinfo else d.replace(tzinfo=datetime.timezone.utc)


def is_new(text, now):
    d = published_at(text)
    return d is not None and now - datetime.timedelta(days=NEW_DAYS) <= d <= now + datetime.timedelta(days=1)


def new_in_subscriptions():
    """(podcasts, channels): {show or channel: new count}, in the order of the newest first. New is a podcast
    episode not started yet, or a video of a subscribed channel not played yet, from the last NEW_DAYS days.
    None when her MCP is off. YouTube switched off in Emilia leaves the videos out."""
    now = datetime.datetime.now(datetime.timezone.utc)
    res = mcp_tool("list_podcasts", {})
    if res is None:
        return None
    pods = {}
    for show in res.get("podcasts", []):
        eps = mcp_tool("list_episodes", {"podcast_id": show["id"], "limit": 10}).get("episodes", [])
        n = sum(1 for e in eps if not e.get("heard") and is_new(e.get("published"), now))
        if n:
            pods[show["title"]] = n
    chans = {}
    try:
        played = {v.get("id") for v in mcp_tool("list_youtube", {"limit": 200}).get("youtube", [])}
        for v in mcp_tool("list_youtube_newest", {"limit": 100}).get("videos", []):
            if v.get("id") not in played and is_new(v.get("published"), now):
                chans[v.get("channel") or "?"] = chans.get(v.get("channel") or "?", 0) + 1
    except RuntimeError as e:  # YouTube off in Emilia: only the podcasts
        if "youtube integration is disabled" not in str(e).lower():
            raise
    for tool in ("refresh_podcasts", "refresh_youtube_channels"):  # fresh for the next time
        try:
            mcp_tool(tool, {})
        except RuntimeError:
            pass
    return pods, chans


def names_list(names, lang):
    names = list(names)
    more = len(names) > 4
    names = names[:4]
    last = {"de": " und ", "en": " and ", "fr": " et "}.get(lang, " und ")
    text = names[0] if len(names) == 1 else ", ".join(names[:-1]) + last + names[-1]
    return text + ({"de": " und anderen", "en": " and others", "fr": " et d'autres"}.get(lang, "") if more else "")


def subscriptions_reply(found, f, lang):
    pods, chans = found
    np_, nv = sum(pods.values()), sum(chans.values())
    parts = []
    if np_:
        shows = names_list(pods, lang)
        parts.append(P(lang, f, de=(f"Eine neue Podcast-Folge, bei {shows}." if np_ == 1 else
                                    f"{np_} neue Podcast-Folgen, bei {shows}."),
                       en=(f"One new podcast episode, from {shows}." if np_ == 1 else
                           f"{np_} new podcast episodes, from {shows}."),
                       fr=(f"Un nouvel épisode de podcast, chez {shows}." if np_ == 1 else
                           f"{np_} nouveaux épisodes de podcast, chez {shows}.")))
    if nv:
        who = names_list(chans, lang)
        parts.append(P(lang, f, de=(f"Ein neues YouTube-Video, von {who}." if nv == 1 else
                                    f"{nv} neue YouTube-Videos, von {who}."),
                       en=(f"One new YouTube video, from {who}." if nv == 1 else f"{nv} new YouTube videos, from {who}."),
                       fr=(f"Une nouvelle vidéo YouTube, de {who}." if nv == 1 else
                           f"{nv} nouvelles vidéos YouTube, de {who}.")))
    return " ".join(parts) or P(lang, f, de=("Bei Ihren Abos gibt es nichts Neues.", "Bei deinen Abos gibt's nichts Neues."),
                                en="Nothing new in your subscriptions.",
                                fr=("Rien de nouveau dans vos abonnements.", "Rien de nouveau dans tes abonnements."))


class SpeakThen(str):
    """A reply spoken without listening afterwards; then() runs once it is spoken (a memo starts recording only
    after its announcement, which would otherwise be in it)."""
    def __new__(cls, text, then):
        obj = super().__new__(cls, text)
        obj.then = then
        return obj


MEMO_STATE = {"on": False, "lang": "de", "f": False}  # a memo the assistant started is being recorded


def memo_started(lang, f):
    """After the announcement: Emilia records from the microphone until the assistant button ends it."""
    try:
        mcp_tool("record_memo", {"action": "start"})
    except Exception as e:
        log({"memo": "start failed", "error": f"{type(e).__name__}: {e}"[:200]})
        speak(P(lang, f, de="Die Aufnahme ließ sich nicht starten.", en="The recording didn't start.",
                fr="L'enregistrement n'a pas démarré."), lang)
        return
    MEMO_STATE.update(on=True, lang=lang, f=f)
    log({"memo": "recording"})


def duration_words(ms, lang):
    m, sec = divmod(int(round((ms or 0) / 1000)), 60)
    unit = {"de": (("Minute", "Minuten"), ("Sekunde", "Sekunden")), "en": (("minute", "minutes"), ("second", "seconds")),
            "fr": (("minute", "minutes"), ("seconde", "secondes"))}.get(lang, (("Minute", "Minuten"), ("Sekunde", "Sekunden")))
    parts = ([f"{m} {unit[0][m != 1]}"] if m else []) + ([f"{sec} {unit[1][sec != 1]}"] if sec or not m else [])
    return {"de": " und ", "en": " and ", "fr": " et "}.get(lang, " und ").join(parts)


def memo_stop():
    """The button while a memo the assistant started records: it ends and is saved, and nothing new starts. False
    when no memo of the assistant's records (also one ended in Emilia meanwhile): the button acts as usual."""
    if not MEMO_STATE["on"]:
        return False
    MEMO_STATE["on"] = False
    lang, f = MEMO_STATE["lang"], MEMO_STATE["f"]
    try:
        r = mcp_tool("record_memo", {"action": "stop"}, timeout=20)
    except RuntimeError as e:
        if "no memo is being recorded" in str(e):
            return False
        r, error = None, str(e)[:200]
    except Exception as e:
        r, error = None, f"{type(e).__name__}: {e}"[:200]
    else:
        error = None
    if r is None and error is None:  # her MCP was switched off meanwhile
        return False
    if error:
        log({"memo": "stop failed", "error": error})
        text = P(lang, f, de="Das Memo ließ sich nicht speichern.", en="The memo couldn't be saved.",
                 fr="Le mémo n'a pas pu être enregistré.")
    else:
        took = duration_words((r.get("memo") or {}).get("duration_ms"), lang)
        log({"memo": "saved", "ms": (r.get("memo") or {}).get("duration_ms")})
        text = P(lang, f, de=f"Memo gespeichert, {took}.", en=f"Memo saved, {took}.", fr=f"Mémo enregistré, {took}.")
    record("a", text)
    speak(text, lang)
    return True


def start_memo(f, lang, rnd):
    """'Starte ein Memo': said first, then recorded, so neither the voice nor the assistant's listening is in it."""
    try:
        status = mcp_tool("record_memo", {"action": "status"})
    except Exception as e:
        rnd.error = f"{type(e).__name__}: {e}"
        return P(lang, f, de="Emilia antwortet nicht.", en="Emilia isn't answering.", fr="Emilia ne répond pas.")
    if status is None:
        return P(lang, f, de="Dafür muss in Emilia die MCP-Schnittstelle an sein.",
                 en="That needs Emilia's MCP interface switched on.", fr="Il faut activer l'interface MCP d'Emilia.")
    stop_hint = P(lang, f, de=("Zum Beenden drücken Sie die Assistenz-Taste.", "Zum Beenden drück die Assistenz-Taste."),
                  en="Press the assistant button to stop.",
                  fr=("Appuyez sur le bouton de l'assistant pour arrêter.", "Appuie sur le bouton de l'assistant pour arrêter."))
    if status.get("recording"):
        MEMO_STATE.update(on=True, lang=lang, f=f)
        return SpeakThen(P(lang, f, de="Es läuft schon eine Aufnahme.", en="A recording is already running.",
                           fr="Un enregistrement est déjà en cours.") + " " + stop_hint, lambda: None)
    if DRY:
        return "[MCP record_memo start]"
    return SpeakThen(P(lang, f, de="Ich nehme auf.", en="Recording.", fr="J'enregistre.") + " " + stop_hint,
                     lambda: memo_started(lang, f))


def emilia_reply(hit, arg, f, lang):
    """The spoken words for what play_genre, play_podcast or play_youtube found (not 'off', not None)."""
    kind = hit[0]
    if kind == "genre":
        return P(lang, f, de=f"Ich spiele {hit[1]}.", en=f"Playing {hit[1]}.", fr=f"Je joue {hit[1]}.")
    if kind == "station":
        return P(lang, f, de=f"Ich spiele {hit[1]}.", en=f"Playing {hit[1]}.", fr=f"Je joue {hit[1]}.")
    if kind == "youtube":
        by = hit[2]
        return P(lang, f, de=f"Ich spiele {hit[1]}" + (f" von {by}." if by else "."),
                 en=f"Playing {hit[1]}" + (f" by {by}." if by else "."), fr=f"Je joue {hit[1]}" + (f" de {by}." if by else "."))
    if kind == "short":
        return P(lang, f, de=f"{hit[1]} hat nur {hit[2]} Folgen.", en=f"{hit[1]} has only {hit[2]} episodes.",
                 fr=f"{hit[1]} n'a que {hit[2]} épisodes.")
    _, title, show, n = hit
    which = {"de": {1: "die neueste Folge", 2: "die vorletzte Folge", 3: "die drittletzte Folge"},
             "en": {1: "the latest episode", 2: "the second latest episode", 3: "the third latest episode"},
             "fr": {1: "le dernier épisode", 2: "l'avant-dernier épisode", 3: "l'antépénultième épisode"}}
    w = which.get(lang, which["de"])[n]
    return P(lang, f, de=f"Ich spiele {w} von {show}: {title}.", en=f"Playing {w} of {show}: {title}.",
             fr=f"Je joue {w} de {show} : {title}.")


def do_music(text, f, lang, rnd):
    raw = llm(S2["music"], text, G2["music"], 24)
    tool, _, arg = raw.partition(" | ")
    rnd.raw2 = tool
    global HOLD
    if HOLD:
        GLib.source_remove(HOLD)
        HOLD = 0
    if locked() and tool not in LOCKED_MUSIC:
        return unlock_first(f, lang)
    if tool == "memo":
        return start_memo(f, lang, rnd)
    if tool == "subscriptions":
        if DRY:
            return "[MCP subscriptions]"
        try:
            found = new_in_subscriptions()
        except Exception as e:
            rnd.error = f"{type(e).__name__}: {e}"
            return P(lang, f, de="Emilia antwortet nicht.", en="Emilia isn't answering.", fr="Emilia ne répond pas.")
        if found is None:
            return P(lang, f, de="Dafür muss in Emilia die MCP-Schnittstelle an sein.",
                     en="That needs Emilia's MCP interface switched on.", fr="Il faut activer l'interface MCP d'Emilia.")
        return subscriptions_reply(found, f, lang)
    status = player()
    if tool.startswith("play_"):
        if DRY:
            rnd.silent = True
            return f"[MCP {tool} {arg}]"
        try:
            if tool == "play_genre":
                hit = play_genre(arg)
                if hit is None:  # a band or song after all
                    hit = play_by_name("any", arg)
            elif tool == "play_youtube":
                hit = play_youtube(arg)
            elif tool == "play_podcast":
                hit = play_podcast(text, arg)
            else:
                hit = play_by_name(tool[5:], arg)
                if hit is None and tool == "play_any":  # "Spiel Rap": a genre after all
                    hit = play_genre(arg)
                if hit is None and (tool == "play_station" or RADIO_WORDS.search(text) or
                                    re.search(r"\bf ?m\b", arg, re.I)):  # a station not saved yet
                    hit = directory_station(arg)
        except Exception as e:
            rnd.error = f"{type(e).__name__}: {e}"
            return P(lang, f, de="Emilia antwortet nicht.", en="Emilia isn't answering.", fr="Emilia ne répond pas.")
        if hit == "off":
            return P(lang, f, de="Dafür muss in Emilia die MCP-Schnittstelle an sein.",
                     en="That needs Emilia's MCP interface switched on.", fr="Il faut activer l'interface MCP d'Emilia.")
        if hit == "disabled":
            return P(lang, f, de="Dafür muss in Emilia YouTube eingeschaltet sein.",
                     en="That needs YouTube switched on in Emilia.", fr="Il faut activer YouTube dans Emilia.")
        if hit is None:
            if tool == "play_youtube":
                return P(lang, f, de=f"Zu „{arg}“ habe ich bei YouTube nichts gefunden.", en=f"Nothing found for {arg} on YouTube.",
                         fr=f"Rien trouvé pour « {arg} » sur YouTube.")
            if tool == "play_podcast":
                return P(lang, f, de=f"Einen Podcast „{arg}“ hast du in Emilia nicht abonniert.",
                         en=f"You haven't subscribed to a podcast called {arg} in Emilia.",
                         fr=f"Tu n'es pas abonné à un podcast « {arg} » dans Emilia.")
            return P(lang, f, de=f"Zu „{arg}“ habe ich in Emilia nichts gefunden.", en=f"Nothing found for {arg} in Emilia.",
                     fr=f"Rien trouvé pour « {arg} » dans Emilia.")
        if hit[0] in ("genre", "station", "youtube", "episode", "short"):
            rnd.silent = hit[0] != "short"
            return emilia_reply(hit, arg, f, lang)
        kind, name, by = hit
        what = {"de": {"artist": f"{name}", "song": f"{name}" + (f" von {by}" if by else ""),
                       "album": f"das Album {name}" + (f" von {by}" if by else ""), "playlist": f"die Playlist {name}",
                       "station": f"{name}"},
                "en": {"artist": name, "song": name + (f" by {by}" if by else ""), "album": f"the album {name}",
                       "playlist": f"the playlist {name}", "station": name},
                "fr": {"artist": name, "song": name + (f" de {by}" if by else ""), "album": f"l'album {name}",
                       "playlist": f"la playlist {name}", "station": name}}
        w = what.get(lang, what["de"])[kind]
        rnd.silent = True
        return P(lang, f, de=f"Ich spiele {w}.", en=f"Playing {w}.", fr=f"Je joue {w}.")
    if tool == "favorite":
        return reply_basic("other", f, lang)
    if status is None:
        return P(lang, f, de="Gerade spielt nichts.", en="Nothing is playing.", fr="Rien en cours.")
    if tool == "now_playing":
        md = prop_get(SESSION, *MPRIS, "Metadata")
        title, artist = md.get("xesam:title", "?"), ", ".join(md.get("xesam:artist", []) or [])
        return P(lang, f, de=f"Gerade läuft {title}" + (f" von {artist}." if artist else "."),
                 en=f"This is {title}" + (f" by {artist}." if artist else "."), fr=f"C'est {title}" + (f" de {artist}." if artist else "."))
    method = {"pause": "Pause", "resume": "Play", "next": "Next", "previous": "Previous"}.get(tool)
    if tool == "pause" and emilia_playing():
        # Emilia's Pause is ignored unless she counts herself as playing; Stop always ends a station or
        # live stream and only pauses a track (her MPRIS handler), so it is the reliable way to stop
        method = "Stop"
    if method:
        if not DRY:
            before = player()
            call(SESSION, *MPRIS, method)
            if tool == "pause":
                hold_stopped(method)
            rnd.raw2 = f"{tool} {method} {before}"
        rnd.silent = True
        return P(lang, f, de={"pause": "Pause.", "resume": "Weiter geht's.", "next": "Nächstes.", "previous": "Zurück."}[tool],
                 en={"pause": "Paused.", "resume": "Resuming.", "next": "Next.", "previous": "Back."}[tool],
                 fr={"pause": "Pause.", "resume": "Reprise.", "next": "Suivant.", "previous": "Précédent."}[tool])
    if tool in ("shuffle_on", "shuffle_off"):
        rnd.silent = True
        prop_set(SESSION, *MPRIS, "Shuffle", GLib.Variant("b", tool == "shuffle_on"))
        return P(lang, f, de="Zufall " + ("an." if tool == "shuffle_on" else "aus."), en="Shuffle " + ("on." if tool == "shuffle_on" else "off."),
                 fr="Aléatoire " + ("activé." if tool == "shuffle_on" else "désactivé."))
    if tool in ("repeat_on", "repeat_off"):
        rnd.silent = True
        prop_set(SESSION, *MPRIS, "LoopStatus", GLib.Variant("s", "Playlist" if tool == "repeat_on" else "None"))
        return P(lang, f, de="Wiederholen " + ("an." if tool == "repeat_on" else "aus."), en="Repeat " + ("on." if tool == "repeat_on" else "off."),
                 fr="Répétition " + ("activée." if tool == "repeat_on" else "désactivée."))
    n = int(re.sub(r"\D", "", arg) or 0)
    if tool == "seek" and n:
        if not DRY:
            call(SESSION, *MPRIS, "Seek", GLib.Variant("(x)", (n * 1_000_000,)))
        rnd.silent = True
        return P(lang, f, de=f"{n} Sekunden vor.", en=f"Forward {n} seconds.", fr=f"{n} secondes en avant.")
    if tool == "sleep" and n:
        GLib.timeout_add_seconds(n * 60, lambda: (DRY or call(SESSION, *MPRIS, "Pause"), False)[1])
        rnd.silent = True
        return P(lang, f, de=f"Musik geht in {n} Minuten aus.", en=f"Music stops in {n} minutes.",
                 fr=f"La musique s'arrête dans {n} minutes.")
    return reply_basic("other", f, lang)


# --- dialog -------------------------------------------------------------------------------------------------
class Confirm:
    def __init__(self, question, action):
        self.question, self.action = question, action


YES = re.compile(r"\b(ja|jo|jap|jawohl|klar|genau|gerne?|mach|okay|ok|yes|yeah|yep|sure|oui|d'accord|vas-y)\b", re.I)


def unlock_first(f, lang):
    return P(lang, f, de=("Bitte entsperren Sie zuerst das Telefon.", "Entsperr erst mal das Handy."),
             en="Please unlock the phone first.", fr="Déverrouillez d'abord le téléphone.")


SPEECH_VOICES = ("/usr/share/plinius-speech/voices", os.path.expanduser("~/.local/share/plinius-speech/voices"))


def chosen_voices():
    """The voice per language chosen in GNOME Settings (org.plinius.speech voices), {} without the schema."""
    source = Gio.SettingsSchemaSource.get_default()
    if source is None or source.lookup("org.plinius.speech", True) is None:
        return {}
    return dict(Gio.Settings.new("org.plinius.speech").get_value("voices").unpack())


def voices():
    """Voice id per language, as plinius-speech finds them: a voice.json per folder, with one voice (Piper) or a
    list of them (Pocket TTS, Phonon); the one chosen in Settings, else a default one, else the first."""
    out, defaults, installed = {}, set(), set()
    for fn in sorted(f for d in SPEECH_VOICES for f in glob.glob(os.path.join(d, "*", "voice.json"))):
        try:
            with open(fn) as f:
                v = json.load(f)
        except (OSError, ValueError):
            continue
        lang = v.get("language") if isinstance(v, dict) else None
        entries = v.get("voices") if isinstance(v, dict) and isinstance(v.get("voices"), list) else [v]
        for e in entries:
            vid = e.get("id") if isinstance(e, dict) else None
            if not lang or not isinstance(vid, str):
                continue
            installed.add(vid)
            if lang not in out or (e.get("default") and lang not in defaults):
                out[lang] = vid
                if e.get("default"):
                    defaults.add(lang)
    out.update({lang: vid for lang, vid in chosen_voices().items() if vid in installed})
    return out


SPEAKING = None  # what the assistant says now, until then() has run: the button stops it


def speak(text, lang, then=None):
    """Speak; call then() once the speech has finished (or after a fallback delay), unless the button
    stopped it."""
    global SPEAKING
    v = voices()
    opts = {"voice": GLib.Variant("s", v[lang])} if lang in v else {}
    st = {"id": 0, "done": False, "stopped": False, "sub": 0}

    def after():
        global SPEAKING
        if SPEAKING is st:
            SPEAKING = None
        if then and not st["stopped"]:
            then()
        return False

    def fire(*args):
        params = args[5] if len(args) > 5 else None  # the signal, not the fallback timeout
        if params is not None and params.unpack()[0] != st["id"]:
            return False  # an earlier, stopped utterance
        if not st["done"]:
            st["done"] = True
            SESSION.signal_unsubscribe(st["sub"])
            GLib.timeout_add(250, after)
        return False
    st["sub"] = SESSION.signal_subscribe(None, "org.plinius.Speech1", "Finished", "/org/plinius/Speech1",
                                         None, 0, fire, None)
    GLib.timeout_add(int(1500 + 90 * len(text)), fire)
    try:
        r = call(SESSION, "org.plinius.Speech1", "/org/plinius/Speech1", "org.plinius.Speech1", "Speak",
                 GLib.Variant("(sa{sv})", (text, opts)), GLib.VariantType("(u)"))
    except GLib.Error:
        st["done"] = True
        SESSION.signal_unsubscribe(st["sub"])
        raise
    st["id"] = r[0] if r else 0
    SPEAKING = st
    return lang in v


def stop_speaking():
    """Stop what the assistant says and what was to follow it (the microphone for an answer). True if
    it was saying something."""
    global SPEAKING
    st, SPEAKING = SPEAKING, None
    if st is None:
        return False
    st["stopped"] = True
    if not st["done"]:
        st["done"] = True
        SESSION.signal_unsubscribe(st["sub"])
        try:
            call(SESSION, "org.plinius.Speech1", "/org/plinius/Speech1", "org.plinius.Speech1", "Stop",
                 GLib.Variant("(u)", (st["id"],)))
        except GLib.Error:
            pass
    return True


def feedback(event):
    try:
        call(SESSION, "org.sigxcpu.Feedback", "/org/sigxcpu/Feedback", "org.sigxcpu.Feedback", "TriggerFeedback",
             GLib.Variant("(ssa{sv}i)", (APP_ID, event, {}, -1)))
    except GLib.Error:
        pass


ASSISTANT_NAME = "org.plinius.Assistant1"
ASSISTANT_PATH = "/org/plinius/Assistant1"
ASSISTANT_XML = """<node><interface name='org.plinius.Assistant1'>
  <method name='Press'/>
  <method name='Stop'/>
  <property name='State' type='s' access='read'/>
  <signal name='Level'><arg name='level' type='d'/></signal>
  <signal name='Turn'><arg name='conversation' type='x'/><arg name='kind' type='s'/><arg name='text' type='s'/>
    <arg name='at' type='d'/></signal>
</interface></node>"""
PHASE = "idle"
EXPORTED = False


def set_phase(phase):
    """idle, listening (the microphone is open) or working (heard, the answer is being worked out)."""
    global PHASE
    if phase == PHASE:
        return
    PHASE = phase
    if EXPORTED:
        SESSION.emit_signal(None, ASSISTANT_PATH, "org.freedesktop.DBus.Properties", "PropertiesChanged",
                            GLib.Variant("(sa{sv}as)", (ASSISTANT_NAME, {"State": GLib.Variant("s", phase)}, [])))


def send_level(level):
    """The microphone's loudness (0 … 1) while listening: Phosh's beam moves with the voice."""
    if EXPORTED:
        SESSION.emit_signal(None, ASSISTANT_PATH, ASSISTANT_NAME, "Level", GLib.Variant("(d)", (level,)))


def history_db(path=None):
    """The conversation history: one row per turn. kind u (heard), a (said), d (done without a word; no text:
    a question asked back was answered yes), c (a question asked back was answered no)."""
    path = path or HISTORY
    os.makedirs(os.path.dirname(path), exist_ok=True)
    db = sqlite3.connect(path, timeout=5)
    db.execute("PRAGMA journal_mode=WAL")  # the app reads while the assistant writes
    db.execute("CREATE TABLE IF NOT EXISTS turns (id INTEGER PRIMARY KEY AUTOINCREMENT, conversation INTEGER NOT NULL, "
               "at REAL NOT NULL, kind TEXT NOT NULL, text TEXT NOT NULL)")
    db.execute("CREATE INDEX IF NOT EXISTS turns_conversation ON turns (conversation)")
    return db


def record(kind, text=""):
    """One turn into the history and out as the signal Turn. The conversation is the last one if its last turn
    is less than GAP seconds ago (the app may have deleted it meanwhile: then it starts anew), else a new one,
    named by its start in milliseconds; a new one drops the conversations older than history-days first."""
    if DRY:
        return
    days = prefs()["history-days"]
    if days <= 0:
        return
    now = time.time()
    try:
        with contextlib.closing(history_db()) as db, db:
            last = db.execute("SELECT conversation, at FROM turns ORDER BY id DESC LIMIT 1").fetchone()
            if last and now - last[1] < GAP:
                conv = last[0]
            else:
                conv = int(now * 1000)
                db.execute("DELETE FROM turns WHERE conversation IN (SELECT conversation FROM turns "
                           "GROUP BY conversation HAVING MAX(at) < ?)", (now - days * 86400,))
            db.execute("INSERT INTO turns (conversation, at, kind, text) VALUES (?, ?, ?, ?)", (conv, now, kind, text))
    except (sqlite3.Error, OSError) as e:
        log({"history": type(e).__name__})  # a full disk must not cost the answer
        return
    if EXPORTED:
        SESSION.emit_signal(None, ASSISTANT_PATH, ASSISTANT_NAME, "Turn",
                            GLib.Variant("(xssd)", (conv, kind, text, now)))


def on_get_property(conn, sender, path, iface, name):
    return GLib.Variant("s", PHASE) if name == "State" else None


def on_method_call(conn, sender, path, iface, method, params, invocation):
    """The assistant button through plinius-assist: Press as the button does, Stop only stops."""
    (press if method == "Press" else stop)()
    invocation.return_value(None)


def export_phase():
    global EXPORTED
    info = Gio.DBusNodeInfo.new_for_xml(ASSISTANT_XML)
    SESSION.register_object(ASSISTANT_PATH, info.interfaces[0], on_method_call, on_get_property, None)
    Gio.bus_own_name_on_connection(SESSION, ASSISTANT_NAME, Gio.BusNameOwnerFlags.NONE, None, None)
    EXPORTED = True


def start_dictation(language, headset=False):
    """Open the microphone (Dictate1). With a language set in Settings, plinius-dictate recognizes an utterance
    it took for another language once more in this one ("Ja." heard as "Yeah."); with headset, it records from
    the Bluetooth headset's microphone (plinius-dictate 0.4)."""
    opts = {}
    if language and language != "auto":
        opts["language"] = GLib.Variant("s", language)
    if headset:
        opts["microphone"] = GLib.Variant("s", "headset")
    if opts:
        call(SESSION, "org.plinius.Dictate1", "/org/plinius/Dictate1", "org.plinius.Dictate1", "StartWith",
             GLib.Variant("(a{sv})", (opts,)))
    else:
        call(SESSION, "org.plinius.Dictate1", "/org/plinius/Dictate1", "org.plinius.Dictate1", "Start")


# --- a Bluetooth headset: its microphone, the whole conversation in hands-free ------------------------------
HEADSET_SOURCE = "hal_headset_input"  # audio-hal-bridge's source of a headset's (or car kit's) microphone
HEADSET_WAIT = 8  # seconds for the voice link; plinius-dictate takes the phone's microphone after 4 itself
HOLD_AFTER = 1.5  # seconds hands-free stays after the last word spoken: the next turn needs no new link
HEADSET = {"on": False, "hold": None, "release": 0}  # this conversation uses the headset; its hold
PLAYER_PROPS = '{ application.name = "Assistant" node.description = "Assistant" }'


def default_source():
    """node.name of the default audio source ('' if unknown): the headset's when it is the input."""
    try:
        out = subprocess.run(["wpctl", "inspect", "@DEFAULT_AUDIO_SOURCE@"], capture_output=True, text=True,
                             timeout=3).stdout
    except (OSError, subprocess.SubprocessError):
        return ""
    m = re.search(r'node\.name = "([^"]*)"', out)
    return m.group(1) if m else ""


def hold_headset():
    """Keep the headset in hands-free for the whole conversation. A recording from its source is what makes
    audio-hal-bridge open the voice link and keep it; this one goes to /dev/null, nothing is kept. Without it
    every turn (question, answer, "ja") would switch the headset from music to hands-free and back, and an
    answer would start on a link going away."""
    if HEADSET["release"]:
        GLib.source_remove(HEADSET["release"])
        HEADSET["release"] = 0
    stop_keep_playing()  # the new conversation decides about the music
    if HEADSET["hold"] is not None or DRY:
        return
    try:
        HEADSET["hold"] = Gio.Subprocess.new(
            ["pw-record", "--raw", "--rate", "16000", "--channels", "1", "--format", "s16", "--media-role",
             "Communication", "--target", HEADSET_SOURCE, "-P", PLAYER_PROPS, "/dev/null"], Gio.SubprocessFlags.NONE)
    except GLib.Error as e:
        log({"headset": "hold failed", "error": e.message})


def release_headset():
    """The conversation is over: once nothing is said any more, HOLD_AFTER later, the headset goes back to
    music (and learns that voice recognition is over)."""
    if HEADSET["hold"] is not None and not HEADSET["release"]:
        HEADSET["release"] = GLib.timeout_add(int(HOLD_AFTER * 1000), release_when_quiet)


def release_when_quiet():
    if CURRENT is not None or SPEAKING is not None:
        return True  # a new turn or the answer still runs: look again
    HEADSET["release"] = 0
    hold, HEADSET["hold"] = HEADSET["hold"], None
    HEADSET["on"] = False
    playing = player() == "Playing"
    if hold is not None:
        hold.send_signal(signal.SIGTERM)
    if playing:
        keep_playing()
    return False


RESUME = {"source": 0}  # the watch of keep_playing(); a new conversation ends it
RESUME_FOR = 4  # seconds after the headset went back to music


def keep_playing():
    """The headset going back from hands-free to music drops its output for a moment, and Phosh pauses music
    that loses its headphones (so it does not go on from the loudspeaker); Emilia may pause herself too. Music
    that played when the headset was let go plays on: paused within RESUME_FOR seconds, it gets Play once."""
    end = time.monotonic() + RESUME_FOR

    def check():
        if time.monotonic() >= end:
            RESUME["source"] = 0
            return False
        try:
            if player() != "Paused":
                return True
            call(SESSION, *MPRIS, "Play")
        except GLib.Error:
            return True
        log({"headset": "music resumed"})
        RESUME["source"] = 0
        return False

    stop_keep_playing()
    RESUME["source"] = GLib.timeout_add(250, check)


def stop_keep_playing():
    if RESUME["source"]:
        GLib.source_remove(RESUME["source"])
        RESUME["source"] = 0


def tone():
    """Two short rising notes, 16 kHz mono s16, with soft edges (no clicks)."""
    rate, out = 16000, []
    for freq, ms in ((880, 70), (1320, 90)):
        n = rate * ms // 1000
        out += [int(8000 * min(1.0, i / 80, (n - i) / 160) * math.sin(2 * math.pi * freq * i / rate))
                for i in range(n)]
    return struct.pack("<%dh" % len(out), *out)


def ready_tone():
    """In the headset: the voice link stands, the assistant listens now. The user cannot see the notch."""
    if DRY:
        return
    try:
        p = Gio.Subprocess.new(["pw-play", "--raw", "--rate", "16000", "--channels", "1", "--format", "s16",
                                "--media-role", "Notification", "-P", PLAYER_PROPS, "-"],
                               Gio.SubprocessFlags.STDIN_PIPE)
        p.communicate_async(GLib.Bytes.new(tone()), None, None, None)
    except GLib.Error as e:
        log({"headset": "tone failed", "error": e.message})


class Round:
    """One listening turn. kind 'command' runs the pipeline, 'confirm' waits for yes/no, 'follow' (the microphone
    left open after an answer) takes the next request the same way: words must start within its seconds."""

    cancelled = False  # the button dropped it
    quiet = 0  # the QUIET timeout of a request after the button, while no word comes
    restart = False  # ... while the model was thinking: a new round starts once this one has unwound

    def __init__(self, kind="command", confirm=None, lang=None, style=None, seconds=None):
        self.kind, self.confirm, self.lang, self.style = kind, confirm, lang, style
        self.t = {"press": time.monotonic()}
        self.raw2, self.silent, self.listen, self.listening = None, False, 0, True
        self.prefs = dict(PREFS)
        self.connecting = HEADSET["on"]  # the headset's voice link is not there yet
        self.seconds = seconds or (12 if kind == "command" else 7)
        self.sub = [SESSION.signal_subscribe(None, "org.plinius.Dictate1", sig, "/org/plinius/Dictate1", None, 0,
                                             self.on_signal, None) for sig in ("Text", "Activity", "Level")]
        set_phase("listening")
        try:
            start_dictation(prefs()["language"], self.connecting)
        except GLib.Error:
            for s in self.sub:
                SESSION.signal_unsubscribe(s)
            set_phase("idle")
            raise
        self.t["listening"] = time.monotonic()
        if self.connecting:  # the windows for words start once the link stands
            self.timeout = GLib.timeout_add_seconds(HEADSET_WAIT, self.give_up)
        else:
            self.open_windows()

    def open_windows(self):
        self.timeout = GLib.timeout_add_seconds(self.seconds, self.give_up)
        if self.kind == "command":
            self.wait_quiet()

    def linked(self):
        """The headset's voice link stands (or plinius-dictate took the phone's microphone instead): a tone
        in the headset says "speak now", and the windows for words start."""
        self.connecting = False
        self.t["linked"] = time.monotonic()
        if self.timeout:
            GLib.source_remove(self.timeout)
        self.open_windows()
        ready_tone()

    def wait_quiet(self):
        """Nothing said within QUIET seconds after the button: the request ends (follow-up and yes/no
        rounds keep their own, longer windows)."""
        self.quiet = GLib.timeout_add_seconds(QUIET, self.give_up, True)

    def stop(self):
        self.listening = False
        for s in self.sub:
            SESSION.signal_unsubscribe(s)
        self.sub = []
        try:
            call(SESSION, "org.plinius.Dictate1", "/org/plinius/Dictate1", "org.plinius.Dictate1", "Stop")
        except GLib.Error:
            pass
        if self.timeout:
            GLib.source_remove(self.timeout)
            self.timeout = 0
        if self.quiet:
            GLib.source_remove(self.quiet)
            self.quiet = 0

    def give_up(self, quiet=False):
        """The listening window is over (quiet: QUIET seconds without a word); the source that fired ends
        by returning False, stop() removes the other."""
        if quiet:
            self.quiet = 0
        else:
            self.timeout = 0
        self.stop()
        set_phase("idle")
        if self.kind == "confirm":
            self.finish_confirm("")
        else:
            log({"result": "no voice link" if self.connecting else "no follow-up" if self.kind == "follow"
                 else "nothing heard", "t": self.rel()})
            end_round()
        return False

    def rel(self):
        return {k: round(v - self.t["press"], 2) for k, v in self.t.items()}

    def on_signal(self, conn, sender, path, iface, signal, params, data):
        if signal == "Level":
            send_level(params.unpack()[0])
            return
        if signal == "Activity":
            a = params.unpack()[0]
            if self.connecting and a != "connecting":
                self.linked()
            if a == "speech":
                if self.kind == "follow" and "speech" not in self.t and self.timeout:
                    # words came in time: the request may take as long as one after the button
                    GLib.source_remove(self.timeout)
                    self.timeout = GLib.timeout_add_seconds(12, self.give_up)
                self.t.setdefault("speech", time.monotonic())
                if self.quiet:  # words come: the request runs until the utterance is heard
                    GLib.source_remove(self.quiet)
                    self.quiet = 0
            if a == "listening" and self.kind == "command" and self.listening and "speech" in self.t \
                    and not self.quiet:
                self.wait_quiet()  # the sound held no words: QUIET more seconds for them
            if a == "recognizing":
                self.t["speech_end"] = time.monotonic()
            return
        text = params.unpack()[0].strip()
        if not text:
            return
        self.t["text"] = time.monotonic()
        self.stop()
        set_phase("working")  # sent before the model blocks the main loop: GDBus writes from its own thread
        GLib.idle_add(self.run, self.finish_confirm if self.kind == "confirm" else self.handle, text)

    def run(self, step, text):
        """A failure anywhere (the language model gone, a broken action) must neither leave the button dead
        nor the notch pulsing."""
        global CURRENT
        if self.cancelled:  # the button came between hearing and working
            return False
        try:
            return step(text)
        except Cancelled:
            CURRENT = None
            if self.restart:
                start_round()  # the music stays down for the new request
            else:
                set_phase("idle")
                end_round()
            return False
        except Exception as e:
            log({"error": type(e).__name__, "t": self.rel()})
            set_phase("idle")
            end_round()
            lang = self.lang or (SYSLANG if SYSLANG in ("de", "en", "fr") else "de")
            said = P(lang, self.style == "formal", de="Das hat nicht geklappt.", en="That didn't work.",
                     fr="Ça n'a pas marché.")
            record("a", said)
            try:
                speak(said, lang)
            except GLib.Error:
                pass  # no voice either: the light going out says it
            return False

    def finish_confirm(self, text):
        global CURRENT
        yes = bool(YES.search(text)) and not re.search(r"\b(nein|nee|nö|no|non|nicht)\b", text, re.I)
        try:
            # a confirmed action runs without a word; a plain "no" needs none either, silence does
            reply = self.confirm.action() if yes else None if text else P(
                self.lang, self.style == "formal", de="Abgebrochen.", en="Cancelled.", fr="Annulé.")
        except Exception as e:
            reply = P(self.lang, self.style == "formal", de="Das hat nicht geklappt.", en="That didn't work.",
                      fr="Ça n'a pas marché.")
            log({"error": type(e).__name__})
        set_phase("idle")
        if text:
            record("u", text)
        if reply:
            record("a", reply)
            speak(reply, self.lang)
        elif text:
            record("d" if yes else "c")
        log({"confirm": yes, "t": self.rel()})
        end_round()
        return False

    def closing(self, text):
        """Thanks or a goodbye (or, after an answer, a stray sound heard as a letter or two): the conversation
        ends here. Only thanks are answered, briefly, and the microphone stays closed."""
        words = re.sub(r"[^\w' ]", " ", text.lower().replace("’", "'")).split()
        said = set(words)
        bye = bool(said) and said <= CLOSING | CLOSING_TOO and bool(CLOSING & said) and not (
            said & MUSIC_STOP and player() == "Playing") and not (CLOSING & said <= CLOSING_SOFT and context())
        thanks = bool(THANKS & said)
        stray = self.kind == "follow" and len(re.sub(r"\W", "", text)) <= 2
        if not (bye or stray):
            return False
        record("u", text)
        self.t["answer"] = time.monotonic()
        thanks = thanks and bye
        set_phase("idle")
        log({"result": "closed", "thanks": thanks, "t": self.rel()})
        if thanks and not DRY:
            lang = SYSLANG if SYSLANG in ("de", "en", "fr") else "de"
            said = P(lang, self.style == "formal", de="Gern.", en="You're welcome.", fr="Avec plaisir.")
            record("a", said)
            speak(said, lang)
        end_round()
        return True

    def follow(self, text, is_locked):
        """(f, lang, reply) when the text asks about the last answer, else None."""
        if is_locked:
            forget()  # what the last answer named is personal
        ctx = context()
        if ctx is None:
            return None
        f, lang = apply_prefs(self.prefs, style_of(text) == "formal", ctx.lang)
        try:
            reply = follow_up(ctx, text, f, lang, self)
        except Exception as e:
            self.error = f"{type(e).__name__}: {e}"
            reply = P(lang, f, de="Das hat nicht geklappt.", en="That didn't work.", fr="Ça n'a pas marché.")
        return None if reply is None else (f, lang, reply)

    def handle(self, text):
        global CURRENT
        self.prefs = prefs()
        if self.closing(text):
            return False
        is_locked = locked()
        if is_locked and not self.prefs["lock-screen"]:
            forget()
            f, lang = apply_prefs(self.prefs, style_of(text) == "formal", SYSLANG if SYSLANG in ("de", "en", "fr") else "de")
            self.t["answer"] = time.monotonic()
            record("u", text)
            return self.reply(text, "locked", "-", f, lang, unlock_first(f, lang))
        fu = self.follow(text, is_locked)
        record("u", text)
        if fu is not None:
            model, intent, (f, lang, reply) = "-", "followup", fu
            self.t["answer"] = time.monotonic()
            return self.reply(text, intent, model, f, lang, reply)
        raw = llm(S1, text, G1, 16)
        self.t["stage1"] = time.monotonic()
        p = raw.split()
        model = p[0] if len(p) == 4 else "other"
        minutes = int(p[1]) if len(p) == 4 and p[1].isdigit() else None
        intent = rules(text, model)
        if intent == "other" and SHORT_PLAYER.search(text) and len(text.split()) <= 2 and player():
            intent = "music"
        f = style_of(text) == "formal"
        lang = p[3] if len(p) == 4 and len(text.split()) >= 3 else SYSLANG
        lang = lang if lang in ("de", "en", "fr") else SYSLANG
        f, lang = apply_prefs(self.prefs, f, lang)
        try:
            if is_locked and intent not in LOCKED_OK | {"setting", "music"}:
                reply = unlock_first(f, lang)
            elif intent in ("time", "date", "battery"):
                reply = reply_basic(intent, f, lang)
            elif intent == "timer":
                reply = do_timer(text, minutes, f, lang, self)
            elif intent == "setting":
                reply = do_setting(text, f, lang, self)
            elif intent == "contact":
                reply = do_contact(text, f, lang, self)
            elif intent == "call":
                reply = do_call(text, f, lang, self)
            elif intent in ("email", "message"):
                reply = do_draft(intent, text, f, lang, self)
            elif intent == "calendar":
                reply = do_calendar(text, f, lang, self)
            elif intent == "news":
                reply = do_news(text, f, lang, self)
            elif intent == "music":
                reply = do_music(text, f, lang, self)
            elif intent == "question":
                reply = state_answer(text, f, lang) or llm(
                    ANSWER.format(lang=LANGNAME.get(lang, "German"), style=STYLE["formal" if f else "casual"]),
                    text, None, 70, 0.3)
            else:
                reply = reply_basic("other", f, lang)
        except Exception as e:  # a broken action must never leave the button dead
            self.silent = False
            reply = P(lang, f, de="Das hat nicht geklappt.", en="That didn't work.", fr="Ça n'a pas marché.")
            self.error = f"{type(e).__name__}: {e}"
        self.t["answer"] = time.monotonic()
        return self.reply(text, intent, model, f, lang, reply)

    def reply(self, text, intent, model, f, lang, reply):
        """Speak the reply, ask back, or keep the microphone open for a follow-up question (no notifications)."""
        global CURRENT
        set_phase("idle")  # worked out: the light goes while the answer is spoken
        personal = intent in PERSONAL
        entry = {"intent": intent, "model": model, "stage2": self.raw2, "style": "formal" if f else "casual",
                 "lang": lang, "t": self.rel(), "silent": self.silent}
        if not personal:
            entry.update(text=text, reply=reply if isinstance(reply, str) else reply.question)
        if getattr(self, "error", None):
            entry["error"] = self.error if not personal else self.error.split(":")[0]
        record("a" if isinstance(reply, Confirm) or not self.silent else "d",
               reply.question if isinstance(reply, Confirm) else reply)
        if isinstance(reply, Confirm):
            entry["asks"] = True
            log(entry)
            if DRY:
                print("  ->", reply.question if not personal else "[question]", "(dry: answered no)")
                end_round()
                return False
            confirm = reply
            def listen():
                global CURRENT
                feedback("button-pressed")
                CURRENT = Round("confirm", confirm, lang, "formal" if f else "casual")
            speak(confirm.question, lang, then=listen)
            return False
        if DRY:
            print("  ->", "[silent]" if self.silent else "[spoken]", reply if not personal else "[reply]")
        elif isinstance(reply, SpeakThen):  # spoken, then its action; the microphone stays closed
            speak(reply, lang, then=reply.then)
        elif not self.silent:  # commands just happen; only answers and failures are spoken
            # a question ("Wen meinst du?") always waits for its answer, any other answer with the setting
            seconds = FOLLOW_ASK if self.listen == FOLLOW_ASK else FOLLOW_LISTEN if self.prefs["follow-up-listening"] \
                else 0
            speak(reply, lang, then=(lambda: listen_again(seconds)) if seconds else None)
            if seconds:
                entry["listen"] = seconds
                log(entry)
                return False  # the round lasts until the follow-up round has opened
        log(entry)
        end_round()
        return False


def listen_again(seconds):
    """After a spoken answer: the microphone stays open a few seconds for the next request."""
    global CURRENT
    feedback("button-pressed")
    try:
        CURRENT = Round("follow", seconds=seconds)
    except GLib.Error as e:
        log({"result": "dictate failed", "error": e.message})
        end_round()


def end_round():
    """The request is done: the button starts a new one, interrupted music plays at its volume again, and a
    headset goes back to music once the answer is spoken."""
    global CURRENT
    CURRENT = None
    unduck()
    release_headset()


def start_round(headset=None, touch=True):
    """A new request. headset: through the headset's microphone (its long press); None: so while a conversation
    holds the headset still, or the headset is the input. touch: the button, felt in the hand."""
    global CURRENT
    if headset is None:
        headset = HEADSET["hold"] is not None or default_source() == HEADSET_SOURCE
    HEADSET["on"] = headset
    if headset:
        hold_headset()
    if touch:
        feedback("button-pressed")
    try:
        CURRENT = Round()
    except GLib.Error as e:
        log({"result": "dictate failed", "error": e.message})
        end_round()


def interrupt():
    """The button while the assistant is busy: what it says stops, what it heard or was about to do is
    dropped, a question it asked counts as no. The music stays down until the new request is done.
    True if there was something to interrupt."""
    global CURRENT
    r = CURRENT
    if r is None and SPEAKING is None:
        return False
    duck()
    stop_speaking()
    if r is not None:  # never listening here: press() ends a listening round itself
        r.cancelled = True
        log({"result": "interrupted", "kind": r.kind, "t": r.rel()})
        if not WORK:  # else the round unwinds first (Round.run)
            CURRENT = None
    return True


def log(entry):
    entry["at"] = datetime.datetime.now().strftime("%H:%M:%S")
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    with open(LOG, "a") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    print(json.dumps(entry, ensure_ascii=False), flush=True)


def stop_listening(r, result):
    """The round listening now ends without a request; a question it asked counts as no, silently."""
    r.cancelled = True
    r.stop()
    set_phase("idle")
    log({"result": result, "kind": r.kind, "t": r.rel()})
    end_round()


def press():
    """The button: a new request, or the one listening ends, or what the assistant says or works on stops and
    it listens anew. While a memo the assistant started records, the button ends it."""
    if memo_stop():
        return
    if CURRENT is not None and CURRENT.listening:
        stop_listening(CURRENT, "stopped")  # pressed again while it listens: done, nothing new starts
        return
    interrupt()
    if WORK:  # the model is thinking further up this stack: that request unwinds, then the new one starts
        CURRENT.restart = True
        cancel_work()
        return
    start_round()


def on_voice_recognition(conn, sender, path, iface, name, params, data):
    """A headset's long press (AT+BVRA through pipewire-audio-plinius 0004). On: a request through its
    microphone, as the button starts one. Off (pressed again): listening ends, or what the assistant says or
    works on stops, and nothing new starts."""
    _address, active = params.unpack()
    log({"headset": "voice recognition " + ("on" if active else "off")})
    if active and memo_stop():
        return
    if active:
        if CURRENT is not None and CURRENT.listening:
            return
        interrupt()
        if WORK:  # the request being worked on unwinds, then the new one starts, through the headset
            HEADSET["on"] = True
            hold_headset()
            CURRENT.restart = True
            cancel_work()
            return
        start_round(headset=True, touch=False)
    else:
        stop()


def stop():
    """Listening ends, or what the assistant says or works on stops, or a memo it started ends; nothing new
    starts."""
    if memo_stop():
        return
    if CURRENT is not None and CURRENT.listening:
        stop_listening(CURRENT, "stopped")
    elif interrupt():
        if WORK:
            cancel_work()  # Round.run unwinds it and ends the round
        else:
            end_round()


BUTTON_SCHEMA = "org.plinius.assistant-button"  # plinius-assist's
BUTTON_PRESSES = ("short-press", "double-press", "long-press")


def claim_button():
    """The first start puts the assistant on a short press of the assistant button, unless a press has it
    already; from then on GNOME Settings > Assistant Button alone decides. Without plinius-assist's schema
    knowing the assistant (plinius-assist >= 0.3-4) nothing is claimed, so the next start tries again."""
    source = Gio.SettingsSchemaSource.get_default()
    ai_schema = source.lookup(AI_SCHEMA, True) if source is not None else None
    button_schema = source.lookup(BUTTON_SCHEMA, True) if source is not None else None
    if ai_schema is None or button_schema is None or \
            not button_schema.get_key("short-press").range_check(GLib.Variant("s", "assistant")):
        return
    ai = Gio.Settings.new(AI_SCHEMA)
    if ai.get_boolean("button-claimed"):
        return
    button = Gio.Settings.new(BUTTON_SCHEMA)
    if all(button.get_string(p) != "assistant" for p in BUTTON_PRESSES):
        button.set_string("short-press", "assistant")
        log({"button": "short press"})
    ai.set_boolean("button-claimed", True)
    Gio.Settings.sync()


SESSION = Gio.bus_get_sync(Gio.BusType.SESSION)
REG = EDataServer.SourceRegistry.new_sync(None)
CURRENT = None
if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--dry":
        # no microphone, no sound, nothing switched, called, written or sent; reading contacts/calendar is real
        DRY = True
        locked = lambda: False
        speak = lambda text, lang, then=None: lang in voices()
        feedback = lambda e: None
        for text in sys.argv[2:]:
            r = Round.__new__(Round)
            r.t = {"press": time.monotonic(), "text": time.monotonic()}
            r.kind, r.raw2, r.silent, r.listen = "command", None, False, 0
            r.prefs = dict(PREFS)
            r.handle(text)
        sys.exit(0)
    claim_button()
    SESSION.signal_subscribe(None, "org.plinius.HandsFree1", "VoiceRecognition", "/org/plinius/HandsFree1", None, 0,
                             on_voice_recognition, None)
    call(SESSION, "org.plinius.Speech1", "/org/plinius/Speech1", "org.plinius.Speech1", "Prepare")
    try:  # warm up the microphone path once, so the first press keeps its first words
        call(SESSION, "org.plinius.Dictate1", "/org/plinius/Dictate1", "org.plinius.Dictate1", "Start")
        time.sleep(1.5)
        call(SESSION, "org.plinius.Dictate1", "/org/plinius/Dictate1", "org.plinius.Dictate1", "Stop")
    except GLib.Error as e:
        print("warm-up:", e.message, flush=True)
    export_phase()
    unduck()  # music a crash left turned down
    log({"started": True, "version": 2, "voices": voices(), "syslang": SYSLANG})
    GLib.MainLoop().run()

#!/usr/bin/python3 -I
"""Voice assistant on the assistant button (prototype 2, plinius-ai-assistant.service, off by default).

The language model answers on a Unix socket in the user's runtime directory, $XDG_RUNTIME_DIR/plinius-ai-llm/llm.sock
(plinius-ai-llm.service: llama-server with the model at ~/.local/share/plinius-ai/models/assistant.gguf): no other
account and nothing from the network reaches it, unlike a port on the loopback address. The log goes to ~/.local/state/plinius-ai/assistant.log.

Assistant button -> org.plinius.Dictate1 -> stage 1 (category, Gemma 4 E2B with a grammar) -> service rules ->
stage 2 (details with a grammar per category) -> action -> reply from templates -> org.plinius.Speech1.
Calls, mail, SMS, calendar entries (new, moved, deleted: of a series only the one) and switching Wi-Fi off ask
back ("ja"/"nein") before they act. Days are understood as dates too ("am 24. Dezember", "am vierundzwanzigsten",
"in drei Tagen"), spans too: weeks start as Settings › Region › Formats says (Monday in Germany) ("nächste Woche", "übernächste Woche", "Montag nächste
Woche"), months ("nächsten Monat", "im Januar"), "die nächsten drei Tage", "bis Freitag"; a span not understood is
asked for, never taken for today. Over several days each event is said with its day. Asked at a time ("Was ist
Montag um 15 Uhr?", "Bin ich morgen um 10 frei?"), in a part of the day ("heute Abend"), for what is left ("noch")
or for a title ("Wann ist der Zahnarzt?"), only that is answered; "Und danach?" goes on past the list, "Und
davor?" back. "Wie viele Termine …" is answered with the number. A new event without a day goes on the day
the last calendar answer was about ("Was ist am Freitag?" - "Trag um 15 Uhr Zahnarzt ein"), as does a move "auf
den Tag"; what is still missing of title, day and time (or "ganztägig") is asked for one at a time. "Notruf", "Ruf die Polizei" or "Wähl 112" ask "Notruf 1 1 2 wählen?" and dial
it through Calls (org.gnome.Calls.EmergencyCalls) after "ja": also on the locked phone, whatever the settings
allow there, the number by the country the phone is in.
"Gibt's was Neues?" names the missed calls (Calls), the unread messages (Chatty), the other notifications
(Phosh's list, phosh-plinius 0143) and what is left of today; "Ruf zurück" and "Lies sie vor" refer to it.
Emilia (her MCP) plays by name, by genre ("Spiel Reggae": the library's tracks of it shuffled, else a saved
station tagged with it), the newest or an earlier episode of a subscribed podcast ("die vorletzte Folge von …";
numbers said as words match a name spelled with digits, "CT Viertausendvier" is "c't 4004 – der c't-3003-Podcast";
with no show named the newest episode of them all),
the first YouTube hit for a song, tells what is new in the subscriptions (episodes not started, videos not
played, from the last week) and records a voice memo: announced first, then recorded until the assistant
button (any press set for the assistant, or a long press at "Nothing") ends and saves it.
Which data it may use is set in GNOME Settings > Assistant > Access to Your Data (data-access in org.plinius.ai): contacts,
calls, messages, email, calendar, notifications, music (Emilia) and files and photos. A request into an area switched off there
reads nothing of it and says so; "Gibt's was Neues?" names only what is open.
Mail and SMS are written by the model, read out and sent after "ja": mail through the online account's server
(GNOME Online Accounts: SMTP, then a copy into the IMAP Sent folder), SMS through Chatty (chatty-plinius 0003,
org.plinius.Chatty1). Calls are dialled through Calls (gnome-calls-plinius 0006, org.plinius.Calls1): both act only
for this program's AppArmor profile, plinius.ai. Python runs isolated (-I): no PYTHONPATH or user site.
Personal data never reaches the log: what was heard and said is logged only for requests to the phone itself
(time, date, battery, timer, alarm, settings) on the unlocked phone; for every other round only the category and
timings. The log is the file alone, never the journal.
Follow-up questions ("Wo ist der zweite?", "Und morgen?", "Den zweiten") refer to the events or contacts the
last answer named; that context stays in memory only, for two minutes, and is dropped when the phone locks.
After a spoken answer the microphone stays open five seconds (follow-up-listening): the next question or command
needs no button; not on the locked phone. A question it asked is answered by a yes alone ("Ja", "Ja, bitte"), never by
a "klar" or "ok" inside a longer sentence. While the microphone is open and until the request is done, music plays
turned down.
What it does now is on the session bus (org.plinius.Assistant1, property State: idle, listening, working):
Phosh lights the notch from it, a wobbling rim while it listens and pulsing waves while it works.
Every turn (what was heard, what it said, a command carried out without a word) goes into the conversation
history ~/.local/share/plinius-ai/conversations.sqlite and as the signal Turn to the Assistant app alone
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
Music stays turned down until the request is done.
To hear names right, every request passes plinius-dictate the words it is likely to hear (hotwords, plinius-dictate
0.5): command words, the names of the contacts, Emilia's stations, podcasts and artists (each only with its area
open) and the apps; they are read anew after a request when older than ten minutes. While the events of a
calendar answer can be asked about, the follow-up questions on other days ("Und morgen", "Und am Freitag") are
among them too. What is heard as letters alone ("T S F") is asked again ("Wie bitte?"), the context kept,
instead of taken for a request it cannot do. Contacts and calendars are read as EDS holds them, never waiting for a
CardDAV or CalDAV server, and right after the start the model reads its fixed prompts once in the background
(its prompt cache): the first request after a start is as quick as the next. A contact name heard only
roughly alike ("Christoph" for Krzysztof) is asked about ("Meinst du Krzysztof Nowak?"); what the user confirms
there, or by the "ja" before a call or message to a contact found by sound, is learned
(~/.local/share/plinius-ai/learned.json, at most 200 names) and found at once the next time.
With a Bluetooth headset or car kit as the input (audio-hal-bridge's source hal_headset_input), it listens
through the headset's microphone, and a long press on the headset (AT+BVRA, pipewire-audio-plinius 0004:
signal org.plinius.HandsFree1.VoiceRecognition) starts a request as the button does; pressed again it ends it.
The whole conversation then stays in hands-free (a recording to nowhere holds the voice link), the windows for
words start once the link stands, and two short notes in the headset say so.
"""
import collections, contextlib, datetime, difflib, email.message, email.policy, email.utils, glob, html, http.client, imaplib
import json, math, os, re, signal, smtplib, socket, sqlite3, ssl, struct, subprocess, sys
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

RUNTIME = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
LLM_SOCKET = os.path.join(RUNTIME, "plinius-ai-llm", "llm.sock")  # plinius-ai-llm.service's RuntimeDirectory
LLM = "/v1/chat/completions"
STATE = os.path.join(os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state"), "plinius-ai")
LOG = os.path.join(STATE, "assistant.log")
DATA = os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), "plinius-ai")
HISTORY = os.path.join(DATA, "conversations.sqlite")
GAP = 600  # seconds after the last turn a new conversation starts (plinius-ai-conversations uses the same)
APP_ID = "org.plinius.AI"
SYSLANG = (os.environ.get("LANG") or "de").split("_")[0] or "de"
LANGS = ("de", "en", "fr", "es")  # the languages the assistant speaks: its templates, patterns and examples
QUIET = 3  # seconds without a word after the button (or after a sound that held none): the request ends
DRY = False
PERSONAL = {"contact", "call", "email", "message", "calendar", "followup", "news", "maps", "emergency", "files"}
# Only these rounds log what was heard and said: requests to the phone itself, which name no one. Any other
# (a free question, a translation, music, weather, a request into personal data or one taken for another
# intent) and every round on the locked phone log only the category and timings.
LOGGED_TEXT = {"time", "date", "battery", "timer", "alarm", "setting", "update"}
LOCKED_OK = {"time", "date", "battery", "timer", "alarm", "weather", "translate", "question", "other", "update"}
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
    "style: formal (Sie, vous, usted, please, would you) or casual (du, tu, tú, slang, fragments); German du-forms are casual even "
    "with bitte.\n"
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
    "Pourriez-vous couper le son ? -> setting - formal fr\n"
    "¿Qué hora es? -> time - casual es\n"
    "Pon un temporizador de diez minutos -> timer 10 casual es\n"
    "¿Podría apagar el wifi, por favor? -> setting - formal es\n"
    "Llama a Ana -> call - casual es\n"
    "Mándale un SMS a Pablo: llego tarde -> message - casual es\n"
    "¿Qué tengo mañana? -> calendar - casual es\n"
    "Pon algo de Rosalía -> music - casual es"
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
    "email": f'root ::= to " | " subject " | " body\nto ::= {TXT}\nsubject ::= {TXT}\nbody ::= [^\\n]{{1,300}}\n',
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
               "Schalte den Energiesparmodus an -> other on\nEnciende la linterna -> torch on\nApaga el wifi -> wifi off\n"
               "Despiértame a las siete y media -> alarm 07:30\nSube el volumen -> volume up",
    "contact": "Which detail of which person? Output: field name (the name as said).\nExamples:\n"
               "Wie ist die Nummer von Anna? -> phone Anna\nWann hat Tom Geburtstag? -> birthday Tom\n"
               "Wo wohnt Oma? -> address Oma\nGib mir Toms Mailadresse -> email Tom\nWie alt ist Tom? -> other Tom\nWer ist Toms Chef? -> other Tom\n"
               "¿Cuál es el número de Ana? -> phone Ana\n¿Cuándo es el cumpleaños de Pablo? -> birthday Pablo",
    "call": "Whom to call? Output: kind target (name as said, or the digits).\nExamples:\n"
            "Use any unless the user names the line: Handy/mobile/portable -> mobile, Büro/Arbeit/work/office/bureau -> work, "
            "zu Hause/Festnetz/home/maison -> home; móvil -> mobile, trabajo/oficina -> work, casa/fijo -> home.\n"
            "Ruf Anna auf dem Handy an -> mobile Anna\nRuf Tom an -> any Tom\nCall Sue at work -> work Sue\n"
            "Appelle Luc -> any Luc\nLlama a Ana al móvil -> mobile Ana\nWähl null eins zwei drei vier -> any 01234",
    "email": "Recipient, a short subject and the text of the email in the user's language and style, written as the "
             "user would send it. Output: recipient | subject | text.\nExamples:\nSchreib Tom eine Mail, dass das Treffen "
             "ausfällt -> Tom | Treffen fällt aus | Hallo Tom, das Treffen fällt aus. Viele Grüße\n"
             "Mail an Frau Weber: ich bin morgen krank -> Frau Weber | Krankmeldung | Sehr geehrte Frau Weber, ich bin "
             "morgen leider krank. Mit freundlichen Grüßen",
    "message": "Recipient and the text of the SMS, short, as the user would send it. Output: recipient | text.\n"
               "Examples:\nSchick Anna eine SMS: bin unterwegs -> Anna | Bin unterwegs.\n"
               "Schreib Paul, dass ich später komme -> Paul | Ich komme später.\n"
               "Mándale un SMS a Ana: llego en diez minutos -> Ana | Llego en diez minutos.",
    "calendar": "Calendar action, the time words copied exactly as the user said them, in the user's language (never translate), and the title. Output: action | when | title "
                "(- if missing).\nExamples:\nWas steht heute an? -> list | heute | -\nWann ist mein nächster Termin? -> next | - | -\n"
                "Trag morgen um 15 Uhr Zahnarzt ein -> add | morgen um 15 Uhr | Zahnarzt\n"
                "Verschieb den Zahnarzt auf Freitag -> move | Freitag | Zahnarzt\nLösch das Training am Montag -> delete | Montag | Training\n"
                "Apunta el dentista mañana a las diez -> add | mañana a las diez | dentista",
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
             "Welches Lied ist das? -> now_playing | -\nSchlaf-Timer 20 Minuten -> sleep | 20\nSpul 30 Sekunden vor -> seek | 30\n"
             "Pon algo de Rosalía -> play_any | Rosalía\nPon la emisora Cadena SER -> play_station | Cadena SER\n"
             "Pon la canción Despacito en YouTube -> play_youtube | Despacito",
}

QFORM = re.compile(r"^¿?(wie|was|wann|welche[rsn]?|wo|wer|warum|ist|sind|hab|habe|hast|hat|bin|gibt|how|what|when|which|who|where|is|are|do|does|did|have|has|"
                   r"combien|quel|quelle|qui|où|est-ce|pourquoi|"
                   r"qué|cuándo|cuál\w*|dónde|quién\w*|cómo|cuánt\w*|por qué|hay|tengo|tienes?|está|están)\b", re.I)
ALARM = re.compile(r"\b(weck\w*|aufweck\w*|wake\b|alarm\w*|réveil\w*|schlummer\w*|snooze|despiért\w*|despert\w*|"
                   r"pospón|pospon\w*)", re.I)  # not "awake"
SLEEP = re.compile(r"schlaf|sleep|sommeil|dormir", re.I)
DURATION = re.compile(r"minute|stunde|sekunde|hour|second|heure|\bmin\b|minuto|segundo|\bhoras?\b", re.I)
ACTIONS = {"setting", "timer", "call", "email", "message"}


NOW_PLAYING = re.compile(r"(was|welche[sr]?) (läuft|spielt|lied|song)|what('s| is) (playing|this song)|"
                         r"qu'est-ce qui (joue|passe)|quelle chanson|qué (está sonando|suena|canción)", re.I)


DATE_Q = re.compile(r"\b(datum|wochentag|welche[rn]? tag|was für (ein|einen) tag|date|what day|weekday|quel jour|"
                    r"quelle date|on est quel|fecha|qué día|a qué estamos|día de la semana)\b", re.I)
TILE = re.compile(r"\b(nfc|usb|dateifreigabe|file sharing|vnc|visitenkarte|vpn|bildschirmfoto|screenshot|hotspot|"
                  r"flugmodus|airplane|mobilfunk|mobile daten|koffein|streaming|compartir archivos|tarjeta de visita|"
                  r"captura de pantalla|modo avión|datos móviles|red móvil)\b", re.I)


SUBSCRIBED = re.compile(r"\b(youtube|podcasts?|abos?|abonnements?|subscriptions?|folgen|episoden?|episodes?|videos?|"
                        r"beitr[aä]ge?|uploads?|[ée]pisodes?|episodios?|vídeos?|suscripci\w+|pódcasts?)\b", re.I)
NEW = re.compile(r"\b(neu\w*|new\w*|nouve\w*|nuev\w*|novedad\w*)\b", re.I)
MEMO = re.compile(r"\b(memo|sprachnotiz\w*|sprachmemo\w*|nimm (\w+ ){0,2}auf|aufnahme (starten|beginnen)|starte? (\w+ )?aufnahme|"
                  r"voice (memo|note)|record (a )?(memo|note)|start recording|m[ée]mo vocal|enregistre\w*|nota de voz|"
                  r"grab\w*|grabación)\b", re.I)


def rules(text, intent):
    if SUBSCRIBED.search(text) and NEW.search(text) and not SENDING.search(text):
        return "music"  # new episodes or videos: Emilia's, before the phone's news ("Gibt's was Neues bei YouTube?")
    if update_request(text, intent):
        return "update"  # system updates and restarts: before the apps ("Starte das Telefon neu" is no app)
    if MEMO.search(text) and not QFORM.search(text):
        return "music"
    if re.search(r"visitenkarte|business card|carte de visite", text, re.I) and re.search(
            r"teil|share|partag|send|schick|empfang|receive|stopp|beend|aus\b", text, re.I) and not QFORM.search(text):
        return "setting"
    if TILE.search(text) and intent in ("other", "music", "message", "email") and not QFORM.search(text):
        return "setting"
    if intent not in ("timer", "call", "email", "message") and not TILE.search(text) and find_app(app_target(text)):
        return "app"  # "Öffne die Kamera", "Starte Firefox", an Android app too: launched, not asked about
    if PHOTO.search(text) and not QFORM.search(text) and intent not in ("email", "message"):
        return "photo"  # "Mach ein Foto", "Mach in 5 Sekunden ein Foto": Snapshot opens and takes it
    if maps_request(text) and intent not in ("call", "email", "message", "music"):
        return "maps"  # "Navigier zum Bahnhof", "Wo bin ich?": the maps app, not the model's guess
    if stats_kind(text) and not SENDING.search(text):
        return "stats"  # mobile data, screen time, battery per app: the phone's own figures, not the model's
    if MAIL_WORD.search(text) and MAIL_NEWS.search(text) and not SENDING.search(text):
        return "news"  # "Hab ich neue Mails?", "Lies meine Mails vor": the inbox, not writing one
    if SMS_ASK.search(text) and not SENDING.search(SMS_ASK.sub(" ", text)):
        return "news"  # "Von wem ist die SMS?", "Was hat Tom geschrieben?": read, not written
    if NEWS.search(text) and intent not in ("music", "setting", "timer", "email", "contact") \
            and not SENDING.search(text) and not re.match(r"\s*(ruf|call|appelle)", text, re.I):
        return "news"  # no category of the model: rules alone, like the date
    if NOW_PLAYING.search(text):
        return "music"
    if DATE_Q.search(text) and intent in ("time", "question", "other"):
        return "date"  # the model mixes up date and time, and must never make a weekday up
    if TRANSLATE.search(text) and intent not in ("call", "email", "message"):
        return "translate"  # the local model translates; the translation is spoken in its own language
    if (FIND_FILE.search(text) or SHOW_PHOTOS.search(text)) and intent not in ("call", "email", "message", "music"):
        return "files"  # by name in the own folders, or the photos of a day
    if WEATHER.search(text) and intent not in ("music", "call", "email", "message", "calendar", "setting") \
            and not SENDING.search(text):
        return "weather"  # the forecast from Open-Meteo, never the model's guess
    if ALARM.search(text) and not re.search(r"timer|minuteur|countdown|temporizador|cuenta atrás", text, re.I) and \
            intent not in ("music", "call", "email", "message", "calendar"):
        return "alarm"  # Clocks' alarms: set, named, switched off, deleted, stopped and snoozed while ringing
    if re.search(r"timer|minuteur|countdown|temporizador|cuenta atrás", text, re.I) and (CANCEL.search(text) or REMAIN.search(text)):
        return "timer"
    if intent == "timer" and SLEEP.search(text):
        return "music"
    if intent == "timer" and not DURATION.search(text) and not re.search(r"halbe|viertel|half|quart", text, re.I):
        return "question"
    if intent in ("contact", "other", "question") and EVENT_CHANGE.search(text) and not CONTACT_WORD.search(text):
        return "calendar"  # "Lösch den Zahnarzt" is no contact: contacts are never deleted or moved here
    if intent in ("time", "question", "other") and schedule_question(text):
        return "calendar"  # "Was ist am Freitag um 14 Uhr?" came as time, "Habe ich morgen Zeit?" as a question
    if intent in ACTIONS and QFORM.search(text):
        return "question"
    return intent


WHEN_DO_I = re.compile(r"^\W*(und\s+|and\s+)?(wann (hab|habe|hast) (ich|du)|when do i have|quand (ai-je|est-ce que j'ai)|"
                       r"cuándo tengo)\b", re.I)
WHEN_EVENT = re.compile(r"^\W*(und\s+|and\s+)?(wann|when|quand|cuándo)\b.*(termin|appointment|meeting|rendez-vous|cita)",
                        re.I)  # "Wann ist der nächste Zahnarzttermin?"
WHAT_AT = re.compile(r"^\W*(und\s+|and\s+)?(was (ist|steht|hab|habe|hast)|what('s| is| do i have)|is there anything|"
                     r"qu'est-ce (qu'il y a|que j'ai)|qué (hay|tengo))\b", re.I)


def schedule_question(text):
    """A question about the own day that the model takes for another: "Wann habe ich wieder Hausarzt?", "Habe ich
    morgen um 10 Uhr Zeit?", "Was ist am Freitag um 14 Uhr?"."""
    if WHEN_DO_I.search(text) or WHEN_EVENT.search(text):
        return True
    today = datetime.date.today()
    me = re.search(r"\b(ich|i|je|j'|tengo|estoy)\b", text, re.I)  # "Hast du heute Zeit für mich?" is no schedule
    return bool(parse_day(text, today)) and (bool(FREE.search(text) and me) or bool(WHAT_AT.search(text) and parse_clock(text)))


EVENT_CHANGE = re.compile(r"\b(lösch\w*|verschieb\w*|verleg\w*|streich\w*|absag\w*|sag\w* .*\bab\b|delete|reschedule|"
                          r"move|cancel|supprim\w*|annul\w*|déplac\w*|report(e|er|ez)|borr\w*|bórr\w*|elimin\w*|elimín\w*|"
                          r"mueve|mover|muév\w*|cancela\w*)\b", re.I)
CONTACT_WORD = re.compile(r"\b(kontakt\w*|nummer|adresse|contacts?|numbers?|address|numéro|contacto|número|dirección)\b", re.I)



ANSWER = ("You are the voice assistant of a phone; your reply is read aloud. Reply in {lang} only, in one or two "
          "short sentences, no lists, no emojis. {style} If you are not sure, say so.")
STYLE = {"formal": "Be polite and formal.", "casual": "Be casual, very short, everyday words."}
LANGNAME = {"de": "German", "en": "English", "fr": "French", "es": "Spanish", "it": "Italian",
            "nl": "Dutch", "pl": "Polish", "pt": "Portuguese", "ru": "Russian"}

DAYS = {"de": ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"],
        "en": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"],
        "fr": ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"],
        "es": ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]}
MONTHS = {"de": ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober",
                 "November", "Dezember"],
          "en": ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
                 "November", "December"],
          "fr": ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre",
                 "novembre", "décembre"],
                 "es": ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
                 "noviembre", "diciembre"]}

# --- style, language, rules ---------------------------------------------------------------------------------
FORMAL = re.compile(r"(?<!^)\b(Sie|Ihnen|Ihr|Ihre[nmrs]?)\b|\bvous\b|\bvotre\b|\bplease\b|\b(could|would) you\b|"
                    r"\b[Uu]sted(es)?\b|\bpor favor\b|\b[Pp]odría\b")
CASUAL = re.compile(r"\b(du|dich|dir|dein\w*|tu|toi|te|ton|ta|tes|tú|ti|tus|contigo)\b", re.I)
LAST_STYLE = "casual"
SHORT_PLAYER = re.compile(r"^(weiter|pause|stopp?|nächst\w*|zurück|skip|next|resume|continue|suivant|reprends|pausa|"
                          r"siguiente|sigue|continúa|anterior)\b", re.I)
# The conversation is over: a reply made only of thanks or goodbye words ends it (thanks get a short "gladly"),
# never "can't do that yet" followed by another open microphone. "Stopp", "Halt" and "Ende" only while nothing
# plays: then they mean the music. "Okay", "gut" and the like only when the last answer left nothing to ask
# about: then they may answer it.
THANKS = {"danke", "dankeschön", "dank", "thanks", "thank", "merci", "gracias"}
CLOSING = THANKS | {"tschüss", "tschüs", "tschau", "ciao", "bye", "goodbye", "passt", "nichts", "nothing", "rien",
                    "tout", "revoir", "ende", "stopp", "stop", "schluss", "fertig", "halt", "war's", "wars", "war",
                    "that's", "thats", "all", "adiós", "adios", "chao", "nada", "listo", "basta", "para", "eso", "todo",
                    "hasta", "luego"} | {"ok", "okay", "gut", "super", "prima", "klar", "alright", "vale", "perfecto", "genial"}
CLOSING_SOFT = {"ok", "okay", "gut", "super", "prima", "klar", "alright", "vale", "perfecto", "genial"}
CLOSING_TOO = {"ja", "jo", "das", "dir", "ihnen", "sehr", "schön", "vielen", "you", "very", "much", "it", "mehr",
               "schon", "no", "nein", "au", "c'est", "so", "beaucoup", "is", "then", "alles", "yeah", "ah", "oh", "na",
               "nee", "muchas", "mil", "sí", "pues", "bueno", "es", "ya", "nada"}
MUSIC_STOP = {"stopp", "stop", "halt", "ende", "schluss", "para", "basta"}


def style_of(text):
    global LAST_STYLE
    if FORMAL.search(text):
        LAST_STYLE = "formal"
    elif CASUAL.search(text) or not QFORM.search(text):
        LAST_STYLE = "casual"
    return LAST_STYLE


def P(lang, f, **t):
    """Pick a template: t[lang] is (formal, casual) or one string for both."""
    v = t.get(lang) or t.get("en") or t["de"]
    return (v[0] if f else v[1]) if isinstance(v, tuple) else v


# --- small helpers ------------------------------------------------------------------------------------------
def call(bus, name, path, iface, method, args=None, rtype=None, timeout=5000):
    r = bus.call_sync(name, path, iface, method, args, rtype, 0, timeout, None)
    return r.unpack() if r is not None else None


OWNERS = {}  # a well-known bus name -> the unique name that owned it when last asked
DBUS = ("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus")
# Where the apps of an account run; what runs elsewhere (Phosh, the keyboard, a login shell) is the phone's own
APP_SLICE = re.compile(r"/user\.slice/user-\d+\.slice/user@\d+\.service/app\.slice/")
ASSIST = "/usr/bin/plinius-assist"  # the assistant button's program: an app (XDG autostart)


def name_owner(name):
    """The unique bus name that owns the well-known name now, None if nobody does."""
    try:
        return call(SESSION, *DBUS, "GetNameOwner", GLib.Variant("(s)", (name,)), timeout=1000)[0]
    except (GLib.Error, TypeError):
        return None


def from_owner(name, sender):
    """Whether a signal from the unique bus name sender comes from the owner of the well-known name: another
    program on the session bus must not speak for plinius-dictate or plinius-speech (a "ja" that confirms a
    call). The owner is asked again only when a signal comes from someone else (a service started anew)."""
    if sender and OWNERS.get(name) == sender:
        return True
    OWNERS[name] = name_owner(name)
    return bool(sender) and OWNERS[name] == sender


def peer(sender):
    """The process behind the unique bus name sender: (its cgroup, its program), None if it cannot be told.
    The program is "" when it cannot be read."""
    try:
        pid = int(call(SESSION, *DBUS, "GetConnectionUnixProcessID", GLib.Variant("(s)", (sender,)),
                       timeout=1000)[0])
        with open(f"/proc/{pid}/cgroup") as fh:
            cgroup = fh.readline().strip().partition("::")[2]
    except (GLib.Error, TypeError, OSError, ValueError):
        return None
    try:
        exe = os.readlink(f"/proc/{pid}/exe").removesuffix(" (deleted)")  # deleted: updated while it runs
    except OSError:
        exe = ""
    return cgroup, exe


def from_unit(sender, units):
    """Whether the process behind the unique bus name sender runs as one of the account's user service units
    (a signal of a program without a bus name of its own, as WirePlumber's)."""
    p = peer(sender) if sender else None
    if p is None:
        return False
    parts = p[0].split("/")
    return f"user@{os.getuid()}.service" in parts and parts[-1] in units


def from_button(sender):
    """Whether a caller of Press or Stop is the assistant button (plinius-assist) or a part of the phone outside
    the apps: no app may open the microphone through the assistant."""
    p = peer(sender) if sender else None
    return p is not None and (p[1] == ASSIST or not APP_SLICE.match(p[0]))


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
# GNOME Settings > Assistant > Access to Your Data (data-access): the areas whose data the assistant may read and in which
# it may act. A request into an area switched off reads nothing of it and says where it is switched off.
AREAS = ("contacts", "calls", "messages", "email", "calendar", "notifications", "media", "files")
SOURCES = ("weather",)  # GNOME Settings > Assistant > Online Sources (online-sources): services on the internet, off by default
PREFS = {"follow-up-listening": True, "address": "auto", "language": "auto", "lock-screen": True, "history-days": 30,
         "data-access": list(AREAS), "online-sources": []}
ACCESS = set(AREAS)  # the areas of this request, from data-access at every press
ONLINE = set()  # the online sources of this request, from online-sources at every press
INTENT_AREA = {"contact": "contacts", "call": "calls", "email": "email", "message": "messages", "calendar": "calendar",
               "files": "files"}
CONTEXT_AREA = {"events": "calendar", "draft": "calendar", "contacts": "contacts", "numbers": "contacts",
                "files": "files"}  # what a follow-up refers to
AREA_NAMES = {"de": {"contacts": "Kontakte", "calls": "Anrufe", "messages": "Nachrichten", "email": "E-Mails",
                     "calendar": "den Kalender", "notifications": "Benachrichtigungen", "media": "Musik und Podcasts",
                     "files": "Dateien und Fotos"},
              "en": {"contacts": "contacts", "calls": "calls", "messages": "messages", "email": "email",
                     "calendar": "the calendar", "notifications": "notifications", "media": "music and podcasts",
                     "files": "files and photos"},
              "fr": {"contacts": "aux contacts", "calls": "aux appels", "messages": "aux messages", "email": "aux e-mails",
                     "calendar": "au calendrier", "notifications": "aux notifications",
                     "media": "à la musique et aux podcasts", "files": "aux fichiers et aux photos"},
                     "es": {"contacts": "a los contactos", "calls": "a las llamadas", "messages": "a los mensajes", "email": "al correo",
                     "calendar": "al calendario", "notifications": "a las notificaciones",
                     "media": "a la música y los pódcasts", "files": "a los archivos y las fotos"}}


def prefs():
    """GNOME Settings > Assistant (org.plinius.ai), read at every press; the defaults without the schema."""
    source = Gio.SettingsSchemaSource.get_default()
    if source is None or source.lookup(AI_SCHEMA, True) is None:
        return dict(PREFS)
    s = Gio.Settings.new(AI_SCHEMA)
    return {"follow-up-listening": s.get_boolean("follow-up-listening"), "address": s.get_string("address"),
            "language": s.get_string("language"), "lock-screen": s.get_boolean("lock-screen"),
            "history-days": s.get_uint("history-days"),
            "data-access": [a for a in s.get_strv("data-access") if a in AREAS],
            "online-sources": [o for o in s.get_strv("online-sources") if o in SOURCES]}


def no_access(area, f, lang):
    """The reply to a request into an area switched off in GNOME Settings > Assistant."""
    what = AREA_NAMES.get(lang, AREA_NAMES["en"])[area]
    return P(lang, f, de=f"Kein Zugriff auf {what} erlaubt.", en=f"No access to {what} allowed.",
             fr=f"Accès {what} non autorisé.", es=f"No tengo permitido el acceso {what}.")


def home_lang():
    """The system's language when the assistant speaks it, else English: never German words in another voice."""
    return SYSLANG if SYSLANG in LANGS else "en"


def apply_prefs(p, f, lang):
    """A form of address or a language set in Settings wins over the one heard."""
    if p["address"] != "auto":
        f = p["address"] == "formal"
    if p["language"] in LANGS:
        lang = p["language"]
    return f, lang


def locked():
    """Whether the lock screen is up. Without an answer (Phosh restarting or hanging, the bus timing out) the
    phone counts as locked: nothing personal is read out or done on a phone that may be locked."""
    try:
        return bool(call(SESSION, "org.gnome.ScreenSaver", "/org/gnome/ScreenSaver", "org.gnome.ScreenSaver",
                         "GetActive")[0])
    except (GLib.Error, TypeError):
        return True


class Cancelled(BaseException):
    """The button came while the model was thinking. Not an Exception: no "that didn't work" catches it."""


WORK = []  # the model's answers being waited for; the button cancels them


def llm_connection(timeout=60):
    """An HTTP connection to llama-server through its Unix socket LLM_SOCKET."""
    conn = http.client.HTTPConnection("localhost", timeout=timeout)

    def connect():
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(timeout)
        try:
            s.connect(LLM_SOCKET)
        except OSError:
            s.close()
            raise
        conn.sock = s
    conn.connect = connect
    return conn


def llm(system, text, grammar=None, n=16, temp=0.0):
    """Ask the model. The answer is awaited in a thread while the main loop keeps running, so the button
    still works: it raises Cancelled here and drops the connection, which ends the model's work on it."""
    body = {"model": "x", "temperature": temp, "max_tokens": n,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": text}],
            "chat_template_kwargs": {"enable_thinking": False}}
    if grammar:
        body["grammar"] = grammar
    job = {"conn": llm_connection(), "done": False, "cancelled": False, "result": None, "error": None}
    ctx = GLib.MainContext.default()

    def ask():
        try:
            job["conn"].request("POST", LLM, json.dumps(body).encode(), {"Content-Type": "application/json"})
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


# The fixed prompts read once after a start: llama-server keeps what it read in its prompt cache, so the first
# request reads only its own words (measured: the first step 5.2 s cold, 0.6 s warm; the calendar's 1.7 s, 0.8 s).
WARM_WAIT = 300  # seconds llama-server may take to load the model after a start
WARM_POLL = 2    # seconds between two looks at /health while it loads


def warm_prompts(sleep=time.sleep):
    """Each fixed prompt once, for one token. In a thread of its own after the start; it stops once a request is
    under way (that one needs the model itself) and when the model is not there. Logged from the main loop."""
    start, warmed, why = time.monotonic(), 0, None

    def ask(method, path, body=None):
        conn = llm_connection()
        try:
            conn.request(method, path, body and json.dumps(body).encode(), {"Content-Type": "application/json"})
            r = conn.getresponse()
            r.read()
            return r.status
        finally:
            conn.close()

    while True:
        try:
            if ask("GET", "/health") == 200:
                break
        except OSError:
            pass  # not listening yet
        if time.monotonic() - start > WARM_WAIT:
            why = "no model"
            break
        sleep(WARM_POLL)
    for system in ([] if why else [S1, *S2.values()]):
        if CURRENT is not None:
            why = "request"
            break
        try:
            if ask("POST", LLM, {"model": "x", "temperature": 0.0, "max_tokens": 1,
                                 "messages": [{"role": "system", "content": system}, {"role": "user", "content": "."}],
                                 "chat_template_kwargs": {"enable_thinking": False}}) != 200:
                raise OSError("HTTP")
        except OSError:
            why = "error"
            break
        warmed += 1
    entry = {"warm": warmed, "of": 1 + len(S2), "t": round(time.monotonic() - start, 1)}
    if why:
        entry["stopped"] = why
    GLib.idle_add(log, entry)


def cancel_work():
    for job in WORK:
        job["cancelled"] = True
        if job.get("stop") is not None:
            job["stop"]()  # a program waited for (in_thread)
        sock = job["conn"].sock if job.get("conn") is not None else None
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


def upper_first(s):
    """The first letter up, the rest as it is ("am Montag, 4. Januar" -> "Am Montag, 4. Januar"; capitalize() would
    lower the rest)."""
    return s[:1].upper() + s[1:]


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
    if lang == "es":
        return f"{h}:{m:02d}"
    return f"{h}:{m:02d} Uhr" if m else f"{h} Uhr"


def at_clock(h, m, lang):
    """A time with its preposition: "um 7 Uhr", "at 7 am", "à 7 h", "a las 7:00" ("a la 1:00")."""
    at = {"de": "um ", "en": "at ", "fr": "à ", "es": "a la " if h in (1, 13) else "a las "}[lang]
    return at + say_clock(h, m, lang)


def say_day(d, lang, today):
    delta = (d - today).days
    rel = {"de": {0: "heute", 1: "morgen", 2: "übermorgen"}, "en": {0: "today", 1: "tomorrow"},
           "fr": {0: "aujourd'hui", 1: "demain", 2: "après-demain"},
           "es": {0: "hoy", 1: "mañana", 2: "pasado mañana"}}[lang]
    if delta in rel:
        return rel[delta]
    if lang == "en":
        return f"on {DAYS['en'][d.weekday()]}, {MONTHS['en'][d.month - 1]} {d.day}"
    if lang == "fr":
        return f"le {DAYS['fr'][d.weekday()]} {d.day} {MONTHS['fr'][d.month - 1]}"
    if lang == "es":
        return f"el {DAYS['es'][d.weekday()]} {d.day} de {MONTHS['es'][d.month - 1]}"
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
                 fr=(f"Il est {now.hour} heures {now.minute:02d}.", f"{now.hour} h {now.minute:02d}."),
                 es=(f"Son las {now:%H:%M}.", f"Las {now:%H:%M}."))
    if intent == "date":
        d, m = now.weekday(), now.month - 1
        return P(lang, f, de=(f"Heute ist {DAYS['de'][d]}, der {now.day}. {MONTHS['de'][m]} {now.year}.",
                              f"{DAYS['de'][d]}, der {now.day}. {MONTHS['de'][m]}."),
                 en=(f"Today is {DAYS['en'][d]}, {MONTHS['en'][m]} {now.day}, {now.year}.",
                     f"{DAYS['en'][d]}, {MONTHS['en'][m]} {now.day}."),
                 fr=(f"Nous sommes le {DAYS['fr'][d]} {now.day} {MONTHS['fr'][m]} {now.year}.",
                     f"{DAYS['fr'][d].capitalize()} {now.day} {MONTHS['fr'][m]}."),
                     es=(f"Hoy es {DAYS['es'][d]}, {now.day} de {MONTHS['es'][m]} de {now.year}.",
                     f"{DAYS['es'][d].capitalize()}, {now.day} de {MONTHS['es'][m]}."))
    if intent == "battery":
        p, ch = battery()
        return P(lang, f, de=(f"Der Akku ist zu {p} Prozent geladen" + (" und lädt gerade." if ch else "."),
                              f"{p} Prozent" + (", lädt grad." if ch else ".")),
                 en=(f"The battery is at {p} percent" + (" and charging." if ch else "."),
                     f"{p} percent" + (", charging." if ch else ".")),
                 fr=(f"La batterie est à {p} pour cent" + (" et en charge." if ch else "."),
                     f"{p} pour cent" + (", en charge." if ch else ".")),
                     es=(f"La batería está al {p} por ciento" + (" y cargando." if ch else "."),
                     f"{p} por ciento" + (", cargando." if ch else ".")))
    return P(lang, f, de=("Das kann ich leider noch nicht.", "Kann ich noch nicht."),
             en=("I'm afraid I can't do that yet.", "Can't do that yet."),
             fr=("Je ne sais pas encore faire cela.", "Je sais pas encore faire ça."),
             es=("Lo siento, eso todavía no lo sé hacer.", "Eso aún no lo sé hacer."))


# --- timer --------------------------------------------------------------------------------------------------
TIMERS = []  # [source id, end monotonic, minutes, lang]
CANCEL = re.compile(r"abbrech|beend|stopp|stop\b|lösch|aus\b|cancel|annule|arrête|detén|deten\w*|borra|quita|apaga", re.I)
REMAIN = re.compile(r"wie lange|noch\b|übrig|remaining|how long|left|combien de temps|reste|queda|falta", re.I)


def do_timer(text, minutes, f, lang, rnd):
    if CANCEL.search(text):
        n = len(TIMERS)
        for t in TIMERS:
            GLib.source_remove(t[0])
        TIMERS.clear()
        if not n:
            return P(lang, f, de="Es läuft kein Timer.", en="No timer is running.", fr="Aucun minuteur en cours.",
                                                                                    es="No hay ningún temporizador en marcha.")
        rnd.silent = True
        return P(lang, f, de=("Der Timer ist beendet.", "Timer ist aus."), en="Timer cancelled.", fr="Minuteur annulé.",
                                                                                                  es="Temporizador cancelado.")
    if REMAIN.search(text) or not minutes:
        if not TIMERS:
            return P(lang, f, de="Es läuft kein Timer.", en="No timer is running.", fr="Aucun minuteur en cours.",
                                                                                    es="No hay ningún temporizador en marcha.")
        left = max(0, TIMERS[0][1] - time.monotonic())
        mm, ss = int(left // 60), int(left % 60)
        return P(lang, f, de=f"Noch {mm} Minuten und {ss} Sekunden." if mm else f"Noch {ss} Sekunden.",
                 en=f"{mm} minutes and {ss} seconds left." if mm else f"{ss} seconds left.",
                 fr=f"Encore {mm} minutes et {ss} secondes." if mm else f"Encore {ss} secondes.",
                 es=f"Quedan {mm} minutos y {ss} segundos." if mm else f"Quedan {ss} segundos.")
    entry = [0, time.monotonic() + minutes * 60, minutes, lang]
    entry[0] = GLib.timeout_add_seconds(int(minutes * 60), timer_done, entry)
    TIMERS.append(entry)
    rnd.silent = True
    unit = {"de": "Minute" if minutes == 1 else "Minuten", "en": "minute" if minutes == 1 else "minutes",
            "fr": "minute" if minutes == 1 else "minutes",
            "es": "minuto" if minutes == 1 else "minutos"}.get(lang, "minutes" if minutes != 1 else "minute")
    return P(lang, f, de=(f"Gerne, der Timer läuft {minutes} {unit}.", f"Okay, {minutes} {unit}."),
             en=(f"Certainly, the timer is set for {minutes} {unit}.", f"Okay, {minutes} {unit}."),
             fr=(f"Bien sûr, le minuteur de {minutes} {unit} est lancé.", f"Ok, {minutes} {unit}."),
             es=(f"Claro, el temporizador de {minutes} {unit} está en marcha.", f"Vale, {minutes} {unit}."))


def timer_done(entry):
    if entry in TIMERS:
        TIMERS.remove(entry)
    m, lang = entry[2], entry[3]
    feedback("alarm-clock-elapsed")
    said = P(lang, False, de=f"Die {m} Minuten sind um.", en=f"Your {m} minutes are up.",
             fr=f"Les {m} minutes sont écoulées.", es=f"Han pasado los {m} minutos.")
    record("a", said)
    speak(said, lang)
    return False


# --- alarms: GNOME Clocks' (org.gnome.clocks alarms), rung from suspend through gnome-clocks-plinius ----------
# gnome-clocks-plinius takes over what is written here while Clocks runs (its patch 0002); its plinius-alarm-wake
# starts Clocks hidden while an alarm is set and tells plinius-suspend when to wake the phone. An alarm is on while
# it has a ring time; a one-time alarm rings once at it, one with days on the next of these days.
CLOCKS_SCHEMA = "org.gnome.clocks"
ALARM_WAKE = "/usr/lib/plinius-alarm-wake"  # gnome-clocks-plinius: without it an alarm would not wake the phone
ALARM_OFF = re.compile(r"\b(aus|ausschalt\w*|ausmach\w*|abstell\w*|abschalt\w*|stell\w*\b.*\bab|deaktivier\w*|stopp\w*|"
                       r"off|turn off|disable|stop|désactiv\w*|arrête\w*|éteins|apag\w*|apág\w*|desactiv\w*|quit\w*|detén|"
                       r"deten\w*)\b", re.I)
ALARM_DELETE = re.compile(r"\b(lösch\w*|entfern\w*|delete|remove|supprim\w*|efface\w*|borr\w*|bórr\w*|elimin\w*|elimín\w*)\b",
                          re.I)
ALARM_SNOOZE = re.compile(r"\b(schlummer\w*|snooze|später|noch (ein paar|fünf|zehn|\d+) minuten|plus tard|répétition|"
                          r"pospón|pospon\w*|más tarde|(unos|cinco|diez|\d+) minutos más)\b", re.I)
ALARM_ALL = re.compile(r"\b(alle|all|tous|toutes|todas|todos)\b", re.I)
ALARM_IN = re.compile(r"\b(?:in|dans|en|dentro de)\s+(?:(\w+)\s+)?(halbe[nr]? stunde|half an hour|demi-heure|media hora|"
                      r"minuten?|stunden?|minutes?|hours?|heures?|minutos?|horas?)\b",
                      re.I)
EVERY = re.compile(r"\b(jede[nrs]?|every|chaque|tous les|toutes les|cada|todos los|todas las)\b", re.I)
DAILY = re.compile(r"\b(täglich|jeden tag|every ?day|daily|tous les jours|chaque jour|todos los días|cada día|a diario)\b", re.I)
WORKDAYS = re.compile(r"\b(werktags|wochentags|unter der woche|(on )?weekdays|en semaine|entre semana|días laborables|"
                      r"de lunes a viernes)\b", re.I)
WEEKENDS = re.compile(r"\b(am wochenende|wochenends|(at|on) (the )?weekends?|le week-end|los fines de semana|el fin de semana)\b",
                      re.I)
PLURAL_DAY = re.compile(r"\b(montags|dienstags|mittwochs|donnerstags|freitags|samstags|sonntags|"
                        r"los (lunes|martes|miércoles|jueves|viernes|sábados|domingos))\b", re.I)
ALARM_NAME = {"de": "Wecker", "en": "Alarm", "fr": "Réveil", "es": "Alarma"}


def clock_now():
    return datetime.datetime.now().astimezone()


def clocks_ready():
    """GNOME Clocks with its alarms, as gnome-clocks-plinius: the one that rings from suspend."""
    source = Gio.SettingsSchemaSource.get_default()
    return source is not None and source.lookup(CLOCKS_SCHEMA, True) is not None and os.path.exists(ALARM_WAKE)


def read_alarms():
    """Clocks' alarms as dicts of key -> GLib.Variant, so that what is written back keeps every key and type."""
    v = Gio.Settings.new(CLOCKS_SCHEMA).get_value("alarms")
    out = []
    for i in range(v.n_children()):
        item = v.get_child_value(i)
        entries = (item.get_child_value(k) for k in range(item.n_children()))
        out.append({e.get_child_value(0).get_string(): e.get_child_value(1).get_variant() for e in entries})
    return out


def write_alarms(alarms):
    gset(CLOCKS_SCHEMA, "alarms", GLib.Variant("aa{sv}", alarms))


def alarm_ring(a):
    """When the alarm rings next (aware datetime), None while it is off."""
    v = a.get("ring_time")
    try:
        return datetime.datetime.fromisoformat(v.get_string()).astimezone() if v is not None else None
    except ValueError:
        return None


def alarm_ringing(a, now):
    ring = alarm_ring(a)
    minutes = a["ring_minutes"].get_int32() if "ring_minutes" in a else 5
    return ring is not None and ring <= now <= ring + datetime.timedelta(minutes=minutes or 5)


def alarm_days(text):
    """The days an alarm repeats on (ISO, Monday 1), [] for one that rings once."""
    if DAILY.search(text):
        return list(range(1, 8))
    if WORKDAYS.search(text):
        return [1, 2, 3, 4, 5]
    if WEEKENDS.search(text):
        return [6, 7]
    if EVERY.search(text) or PLURAL_DAY.search(text):
        return [i + 1 for i, rx in enumerate(WEEKDAYS) if re.search(rx, text, re.I)]
    return []


def next_ring(hour, minute, days, now):
    """The next ring time as Clocks works it out: today or the next day, or the next of the days."""
    dt = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if not days:
        return dt if dt > now else dt + datetime.timedelta(days=1)
    while dt <= now or dt.isoweekday() not in days:
        dt += datetime.timedelta(days=1)
    return dt


def alarm_clock(text):
    """(hour, minute) of a wake-up time: a bare 1 to 6 is in the morning, not as for appointments."""
    t = re.sub(r"\b(auf|für|for|pour)\s+(?=\d|halb|viertel|[a-zäöü]+ uhr)", "um ", text, flags=re.I)
    t = re.sub(r"\bpara (?=las? )", "a ", t, flags=re.I)  # "para las siete": the time it rings at
    return parse_clock(t + " früh")


def alarm_in(text, now):
    """The ring time of "in zwanzig Minuten" / "in einer Stunde" on the next full minute, or None."""
    m = ALARM_IN.search(text)
    if not m:
        return None
    unit = m.group(2).lower()
    if re.match(r"halbe|half|demi|media", unit) or (m.group(1) or "").lower() == "media":  # "en media hora"
        minutes = 30
    else:
        n = num(m.group(1)) if m.group(1) else None
        if n is None and (m.group(1) or "").lower() in ("einer", "einem", "an", "a", "one", "une", "un", "una"):
            n = 1
        if n is None:
            return None
        minutes = n * 60 if re.match(r"stunde|hour|heure|hora", unit) else n
    at = now + datetime.timedelta(minutes=minutes)
    return at.replace(second=0, microsecond=0) + (datetime.timedelta(minutes=1) if at.second or at.microsecond else
                                                  datetime.timedelta())


def say_days(days, lang):
    if days == list(range(1, 8)):
        return {"de": "täglich", "en": "every day", "fr": "tous les jours", "es": "todos los días"}[lang]
    if days == [1, 2, 3, 4, 5]:
        return {"de": "werktags", "en": "on weekdays", "fr": "en semaine", "es": "entre semana"}[lang]
    names = [DAYS[lang][d - 1] for d in days]
    if lang == "de":
        return join_names([n.lower() + "s" for n in names], lang)
    if lang == "fr":
        return "le " + join_names(names, lang)
    if lang == "es":
        return "los " + join_names([n if n.endswith("s") else n + "s" for n in names], lang)
    return "on " + join_names([n + "s" for n in names], lang)


def say_alarm(a, lang, today):
    ring = alarm_ring(a)
    return f"{say_day(ring.date(), lang, today)} {at_clock(ring.hour, ring.minute, lang)}"


def new_alarm(hour, minute, days, ring, lang, sound):
    a = {"name": GLib.Variant("s", ALARM_NAME.get(lang, "Alarm")), "id": GLib.Variant("s", Gio.dbus_generate_guid()),
         "hour": GLib.Variant("i", hour), "minute": GLib.Variant("i", minute), "days": GLib.Variant("ai", days),
         "ring_time": GLib.Variant("s", ring.isoformat(timespec="seconds")),
         "snooze_minutes": GLib.Variant("i", 10), "ring_minutes": GLib.Variant("i", 5)}
    if sound is not None:
        a["sound_uri"] = sound  # the sound of the alarms set in Clocks
    return a


def do_alarm(text, f, lang, rnd):
    if not clocks_ready():
        return P(lang, f, de=("Für Wecker installieren Sie bitte die App Uhr aus Software.",
                              "Für Wecker brauchst du die App Uhr aus Software."),
                 en="For alarms, please install the Clocks app from Software.",
                 fr="Pour les réveils, installez l'application Horloges depuis Logithèque.",
                 es=("Para las alarmas, instale la aplicación Relojes desde Software.",
                     "Para las alarmas, instala la aplicación Relojes desde Software."))
    now = clock_now()
    today = now.date()
    alarms = read_alarms()
    ringing = [a for a in alarms if alarm_ringing(a, now)]
    if ringing and ALARM_SNOOZE.search(text):
        for a in ringing:
            snooze = a["snooze_minutes"].get_int32() if "snooze_minutes" in a else 10
            a["ring_time"] = GLib.Variant("s", (now + datetime.timedelta(minutes=snooze or 10))
                                          .replace(microsecond=0).isoformat())
        write_alarms(alarms)
        rnd.silent = True
        return P(lang, f, de=("Ich wecke Sie gleich noch einmal.", "Okay, gleich nochmal."), en="Snoozed.", fr="Je vous réveille plus tard.",
                                                                                                            es=("Le despierto de nuevo en un momento.", "Vale, en un rato otra vez."))
    if ALARM_SNOOZE.search(text) and not ringing and not alarm_clock(text) and not alarm_in(text, now):
        return P(lang, f, de="Gerade klingelt kein Wecker.", en="No alarm is ringing.", fr="Aucun réveil ne sonne.",
                                                                                        es="No está sonando ninguna alarma.")
    if ringing and (ALARM_OFF.search(text) or ALARM_DELETE.search(text)) and not alarm_clock(text):
        for a in ringing:  # as Clocks' stop: a one-time alarm goes off, one with days moves on to the next day
            days = list(a["days"].unpack()) if "days" in a else []
            if days:
                a["ring_time"] = GLib.Variant("s", next_ring(a["hour"].get_int32(), a["minute"].get_int32(), days, now)
                                              .isoformat(timespec="seconds"))
            else:
                a.pop("ring_time", None)
        write_alarms(alarms)
        rnd.silent = True
        return P(lang, f, de="Wecker aus.", en="Alarm off.", fr="Réveil arrêté.", es="Alarma apagada.")
    if ALARM_OFF.search(text) or ALARM_DELETE.search(text):
        return alarm_change(text, alarms, "delete" if ALARM_DELETE.search(text) else "off", f, lang, rnd, now)
    clock = alarm_clock(text)
    at = alarm_in(text, now)
    asks = QFORM.search(text) or re.match(r"\s*(quel\w*|est-ce|y a|ai-je|combien)\b", text, re.I)
    if asks and not at and not (clock and re.search(r"\b(stell|setz|mach|weck|set|wake|mets|réveille)", text, re.I)):
        return list_alarms(alarms, f, lang, now)
    days = alarm_days(text)
    if at is not None:
        hour, minute, days, ring = at.hour, at.minute, [], at
    elif clock is not None:
        hour, minute = clock
        day = parse_day(text, today)
        if day and not days:
            ring = datetime.datetime(day[0].year, day[0].month, day[0].day, hour, minute).astimezone()
            if ring <= now:
                return P(lang, f, de=f"{upper_first(say_day(day[0], 'de', today))} um {say_clock(hour, minute, 'de')} ist schon vorbei.",
                         en=f"{say_clock(hour, minute, 'en')} {say_day(day[0], 'en', today)} has passed already.",
                         fr=f"{say_clock(hour, minute, 'fr')} {say_day(day[0], 'fr', today)}, c'est déjà passé.",
                         es=f"{upper_first(say_day(day[0], 'es', today))} {at_clock(hour, minute, 'es')} ya ha pasado.")
        else:
            ring = next_ring(hour, minute, days, now)
    else:
        return P(lang, f, de=("Für wann soll ich den Wecker stellen?", "Wann soll der Wecker klingeln?"),
                 en="When should the alarm ring?", fr="Pour quelle heure ?",
                                                   es=("¿Para qué hora pongo la alarma?", "¿A qué hora suena la alarma?")) if not alarms or not asks \
            else list_alarms(alarms, f, lang, now)
    same = [a for a in alarms if a["hour"].get_int32() == hour and a["minute"].get_int32() == minute
            and sorted(a["days"].unpack() if "days" in a else []) == days]
    if same and at is None and not parse_day(text, today):
        a = same[0]
        if alarm_ring(a) is None:
            a["ring_time"] = GLib.Variant("s", ring.isoformat(timespec="seconds"))
            write_alarms(alarms)
        target = a
    else:
        sounds = [a["sound_uri"] for a in alarms if "sound_uri" in a]
        target = new_alarm(hour, minute, days, ring, lang, sounds[-1] if sounds else None)
        write_alarms(alarms + [target])
    rnd.silent = True
    when = say_alarm(target, lang, today)
    if days:
        rep = say_days(days, lang)
        return P(lang, f, de=(f"Der Wecker klingelt {rep} um {say_clock(hour, minute, 'de')}, zuerst {when}.",
                              f"Wecker {rep} um {say_clock(hour, minute, 'de')}, zuerst {when}."),
                 en=f"The alarm rings {rep} at {say_clock(hour, minute, 'en')}, first {when}.",
                 fr=f"Le réveil sonne {rep} à {say_clock(hour, minute, 'fr')}, d'abord {when}.",
                 es=(f"La alarma suena {rep} {at_clock(hour, minute, 'es')}, primero {when}.",
                     f"Alarma {rep} {at_clock(hour, minute, 'es')}, primero {when}."))
    return P(lang, f, de=(f"Der Wecker klingelt {when}.", f"Wecker {when} ist gestellt."),
             en=f"The alarm rings {when}.", fr=f"Le réveil sonnera {when}.",
                                            es=(f"La alarma sonará {when}.", f"Alarma puesta {when}."))


def list_alarms(alarms, f, lang, now):
    today = now.date()
    on = sorted((a for a in alarms if alarm_ring(a) is not None), key=alarm_ring)
    if not on:
        return P(lang, f, de="Es ist kein Wecker gestellt.", en="No alarm is set.", fr="Aucun réveil n'est réglé.",
                                                                                    es="No hay ninguna alarma puesta.")
    parts = join_names([say_alarm(a, lang, today) for a in on[:4]], lang)
    if len(on) == 1:
        return P(lang, f, de=f"Der Wecker klingelt {parts}.", en=f"The alarm rings {parts}.", fr=f"Le réveil sonnera {parts}.",
                                                                                              es=f"La alarma sonará {parts}.")
    return P(lang, f, de=f"{len(on)} Wecker sind gestellt: {parts}.", en=f"{len(on)} alarms are set: {parts}.",
             fr=f"{len(on)} réveils sont réglés : {parts}.", es=f"Hay {len(on)} alarmas puestas: {parts}.")


def alarm_change(text, alarms, action, f, lang, rnd, now):
    """Switch off or delete the alarm(s) the text names, after a yes."""
    today = now.date()
    pool = [a for a in alarms if action == "delete" or alarm_ring(a) is not None]
    clock = alarm_clock(text)
    day = parse_day(text, today)
    if clock:
        pool = [a for a in pool if (a["hour"].get_int32(), a["minute"].get_int32()) == clock]
    if day and pool:
        pool = [a for a in pool if alarm_ring(a) is not None and alarm_ring(a).date() == day[0]] or \
            [a for a in pool if alarm_ring(a) is None]
    if not pool:
        return P(lang, f, de="Da ist kein Wecker gestellt." if clock or day else "Es ist kein Wecker gestellt.",
                 en="There is no such alarm." if clock or day else "No alarm is set.",
                 fr="Il n'y a pas ce réveil." if clock or day else "Aucun réveil n'est réglé.",
                 es="No existe esa alarma." if clock or day else "No hay ninguna alarma puesta.")
    if len(pool) > 1 and not ALARM_ALL.search(text):
        names = [say_clock(a["hour"].get_int32(), a["minute"].get_int32(), lang) for a in pool[:4]]
        lst = join_names(names, lang, {"de": " oder ", "en": " or ", "fr": " ou ", "es": " o "})
        if locked():  # a follow-up is not kept on the lock screen: the time has to come with the request
            return P(lang, f, de=(f"Es sind {len(pool)} Wecker gestellt: {lst}. Sagen Sie bitte die Uhrzeit dazu.",
                                  f"Da sind {len(pool)} Wecker: {lst}. Sag die Uhrzeit dazu."),
                     en=f"There are {len(pool)} alarms: {lst}. Please say which time.",
                     fr=f"Il y a {len(pool)} réveils : {lst}. Dites l'heure, s'il vous plaît.",
                     es=(f"Hay {len(pool)} alarmas puestas: {lst}. Dígame la hora, por favor.",
                     f"Hay {len(pool)} alarmas: {lst}. Dime la hora."))
        remember(rnd, "alarms", pool[:4], lang, listen=FOLLOW_ASK,
                 resume=lambda a, r: alarm_confirm([a], action, f, lang, r))
        return P(lang, f, de=(f"Welchen Wecker: {lst}?", f"Welchen: {lst}?"), en=f"Which alarm: {lst}?",
                 fr=f"Quel réveil : {lst} ?", es=(f"¿Qué alarma: {lst}?", f"¿Cuál: {lst}?"))
    return alarm_confirm(pool, action, f, lang, rnd)


def alarm_confirm(pool, action, f, lang, rnd):
    today = clock_now().date()
    ids = {a["id"].get_string() for a in pool if "id" in a}
    if len(pool) == 1:
        a = pool[0]
        what = say_alarm(a, lang, today) if alarm_ring(a) is not None else \
            at_clock(a["hour"].get_int32(), a["minute"].get_int32(), lang)
        q = P(lang, f, de=f"Den Wecker {what} {'löschen' if action == 'delete' else 'ausschalten'}?",
              en=f"{'Delete' if action == 'delete' else 'Switch off'} the alarm {what}?",
              fr=f"{'Supprimer' if action == 'delete' else 'Désactiver'} le réveil {what} ?",
              es=f"¿{'Borro' if action == 'delete' else 'Apago'} la alarma {what}?")
    else:
        q = P(lang, f, de=f"Alle {len(pool)} Wecker {'löschen' if action == 'delete' else 'ausschalten'}?",
              en=f"{'Delete' if action == 'delete' else 'Switch off'} all {len(pool)} alarms?",
              fr=f"{'Supprimer' if action == 'delete' else 'Désactiver'} les {len(pool)} réveils ?",
              es=f"¿{'Borro' if action == 'delete' else 'Apago'} las {len(pool)} alarmas?")

    def go():
        alarms = read_alarms()  # as they are now: Clocks may have moved a ring time meanwhile
        if action == "delete":
            alarms = [a for a in alarms if a.get("id") is None or a["id"].get_string() not in ids]
        else:
            for a in alarms:
                if "id" in a and a["id"].get_string() in ids:
                    a.pop("ring_time", None)
        write_alarms(alarms)
        return P(lang, f, de="Erledigt.", en="Done.", fr="C'est fait.", es="Hecho.")
    return Confirm(q, go)


def follow_alarms(ctx, text, f, lang, rnd):
    """The answer to "Welchen Wecker?": by count or by its time."""
    n = len(ctx.items)
    i = ordinal(text, n)
    if i is None:
        clock = alarm_clock(text)
        hits = [k for k, a in enumerate(ctx.items) if clock and (a["hour"].get_int32(), a["minute"].get_int32()) == clock]
        i = hits[0] if len(hits) == 1 else None
    if i is None:
        if NOBODY.search(text):
            forget()
            return P(lang, f, de="Abgebrochen.", en="Cancelled.", fr="Annulé.", es="Cancelado.")
        if len(text.split()) > 4:
            return None
        rnd.listen = FOLLOW_ASK
        lst = join_names([say_clock(a["hour"].get_int32(), a["minute"].get_int32(), lang) for a in ctx.items], lang,
                         {"de": " oder ", "en": " or ", "fr": " ou ", "es": " o "})
        return P(lang, f, de=(f"Welchen Wecker: {lst}?", f"Welchen: {lst}?"), en=f"Which alarm: {lst}?",
                 fr=f"Quel réveil : {lst} ?", es=(f"¿Qué alarma: {lst}?", f"¿Cuál: {lst}?"))
    if i >= n:
        rnd.listen = FOLLOW_ASK
        return only_n(n, f, lang)
    forget()
    return ctx.resume(ctx.items[i], rnd)


# --- the weather: Open-Meteo, only when switched on in GNOME Settings > Assistant > Online Sources -----------------------
# Nothing leaves the phone otherwise. Asked with the place named (Open-Meteo's geocoding) or with the phone's location
# from GeoClue rounded to two decimal places (about a kilometer); no key, no account.
WEATHER = re.compile(r"\b(wetter\w*|regnet|regen\w*|schnee\w*|schneit|gewitter\w*|sonnig|wie (warm|kalt|heiß)|temperatur\w*|"
                     r"grad (draußen|heute|morgen)|regenschirm|weather|forecast|rain\w*|snow\w*|sunny|how (warm|cold|hot)|"
                     r"temperature|umbrella|météo|pleu\w*|pluie|neige\w*|orage\w*|température|parapluie|"
                     r"fait-il (chaud|froid|beau)|tiempo hace|qué tiempo|el tiempo|llov\w*|llueve|lluvia|nieve|nieva|"
                     r"tormenta\w*|soleado|(hace|hará) (calor|frío|sol)|temperatura\w*|paraguas|previsión)\b", re.I)
FORECAST = "https://api.open-meteo.com/v1/forecast"
GEOCODING = "https://geocoding-api.open-meteo.com/v1/search"
GEOCLUE = "org.freedesktop.GeoClue2"
WEATHER_DAYS = 7
PLACE = re.compile(r"\b(?:in|für|bei|at|for|near|à|au|en|pour|para|cerca de)\s+((?:[\w'\-]+\s?){1,3})", re.I)
NOT_PLACE = re.compile(r"^(der|die|das|den|dem|einer?|the|a|la|le|les|l'|une?|nächste\w*|next|el|los|las|una?|"
                       r"próxim\w*|este|esta|\d)", re.I)
PLACE_END = re.compile(r"\s+(heute|morgen|übermorgen|am|um|diese|nächste|today|tomorrow|this|next|on|aujourd'hui|demain|"
                       r"cette|ce|le|la|samstag|sonntag|montag|dienstag|mittwoch|donnerstag|freitag|weekend|"
                       r"wochenende|hoy|mañana|pasado|este|esta|el|lunes|martes|miércoles|jueves|viernes|sábado|domingo|"
                       r"fin de semana)\b.*$", re.I)
# WMO weather codes, as Open-Meteo gives them
SKY = [((0,), ("klar", "clear", "dégagé", "despejado")), ((1, 2), ("heiter", "partly cloudy", "peu nuageux", "poco nuboso")),
       ((3,), ("bewölkt", "cloudy", "couvert", "nublado")), ((45, 48), ("Nebel", "fog", "brouillard", "niebla")),
       ((51, 53, 55, 56, 57), ("Nieselregen", "drizzle", "bruine", "llovizna")),
       ((61, 63, 65, 66, 67), ("Regen", "rain", "pluie", "lluvia")), ((71, 73, 75, 77), ("Schnee", "snow", "neige", "nieve")),
       ((80, 81, 82), ("Regenschauer", "showers", "averses", "chubascos")),
       ((85, 86), ("Schneeschauer", "snow showers", "averses de neige", "chubascos de nieve")),
       ((95, 96, 99), ("Gewitter", "thunderstorms", "orages", "tormentas"))]


class Unreachable(Exception):
    pass


def sky(code, lang):
    i = {"de": 0, "en": 1, "fr": 2, "es": 3}.get(lang, 1)
    return next((words[i] for codes, words in SKY if code in codes), ("wechselhaft", "changeable", "variable", "variable")[i])


def http_json(url, params):
    req = urllib.request.Request(f"{url}?{urllib.parse.urlencode(params)}", headers={"User-Agent": "plinius-ai"})
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            return json.load(r)
    except (OSError, ValueError, http.client.HTTPException) as e:
        raise Unreachable(str(e)) from e


def weather_place(text):
    """The place the text names ("Wetter in Bad Homburg morgen" -> "Bad Homburg"), or None."""
    m = PLACE.search(text)
    if not m:
        return None
    place = PLACE_END.sub("", m.group(1).strip()).strip(" ?.!,")
    return None if not place or NOT_PLACE.match(place) else place


def geocode(place, lang):
    res = http_json(GEOCODING, {"name": place, "count": 1, "language": lang, "format": "json"}).get("results") or []
    return (res[0]["latitude"], res[0]["longitude"], res[0].get("name") or place) if res else None


def here(timeout=10):
    """The phone's location from GeoClue, rounded to two decimal places; None when it does not come in time (the
    first time Phosh asks whether the assistant may know it)."""
    bus = Gio.bus_get_sync(Gio.BusType.SYSTEM)
    client = call(bus, GEOCLUE, "/org/freedesktop/GeoClue2/Manager", GEOCLUE + ".Manager", "GetClient")[0]
    prop_set(bus, GEOCLUE, client, GEOCLUE + ".Client", "DesktopId", GLib.Variant("s", "org.plinius.Assistant"))
    prop_set(bus, GEOCLUE, client, GEOCLUE + ".Client", "RequestedAccuracyLevel", GLib.Variant("u", 4))  # city
    call(bus, GEOCLUE, client, GEOCLUE + ".Client", "Start")
    try:
        end = time.monotonic() + timeout
        while True:
            loc = prop_get(bus, GEOCLUE, client, GEOCLUE + ".Client", "Location")
            if loc and loc != "/":
                lat = prop_get(bus, GEOCLUE, loc, GEOCLUE + ".Location", "Latitude")
                lon = prop_get(bus, GEOCLUE, loc, GEOCLUE + ".Location", "Longitude")
                return round(lat, 2), round(lon, 2)
            if time.monotonic() >= end:
                return None
            time.sleep(0.25)
    finally:
        with contextlib.suppress(GLib.Error):
            call(bus, GEOCLUE, client, GEOCLUE + ".Client", "Stop")


def degrees(t, lang):
    n = round(t)
    return {"de": f"{n} Grad", "en": f"{n} degrees", "fr": f"{n} degrés", "es": f"{n} grados"}.get(lang, f"{n} degrees")


def do_weather(text, f, lang, rnd):
    if "weather" not in ONLINE:
        return P(lang, f, de=("Das Wetter ist aus. Sie schalten es unter Einstellungen, Assistent, Online-Quellen ein.",
                              "Das Wetter ist aus. Du schaltest es unter Einstellungen, Assistent, Online-Quellen ein."),
                 en="The weather is off. Switch it on in Settings, Assistant, Online Sources.",
                 fr="La météo est désactivée. Activez-la dans Paramètres, Assistant, Sources en ligne.",
                 es=("El tiempo está desactivado. Actívelo en Ajustes, Asistente, Fuentes en línea.",
                     "El tiempo está desactivado. Actívalo en Ajustes, Asistente, Fuentes en línea."))
    today = clock_now().date()
    day = parse_day(text, today)
    offset = (day[0] - today).days if day else 0
    if not 0 <= offset < WEATHER_DAYS:
        return P(lang, f, de="So weit reicht die Vorhersage nicht.", en="The forecast doesn't reach that far.",
                 fr="Les prévisions ne vont pas si loin.", es="La previsión no llega tan lejos.")
    place = weather_place(text)
    try:
        if place:
            found = geocode(place, lang)
            if found is None:
                return P(lang, f, de=f"Den Ort {place} finde ich nicht.", en=f"I can't find {place}.",
                         fr=f"Je ne trouve pas {place}.", es=f"No encuentro {place}.")
            lat, lon, name = found
        else:
            pos = here()
            if pos is None:
                return P(lang, f, de=("Ich weiß gerade nicht, wo Sie sind. Nennen Sie bitte den Ort dazu.",
                                      "Ich weiß gerade nicht, wo du bist. Sag den Ort dazu."),
                         en="I don't know where you are right now. Please name the place.",
                         fr="Je ne sais pas où vous êtes. Dites-moi le lieu, s'il vous plaît.",
                         es=("Ahora mismo no sé dónde está. Dígame el lugar, por favor.",
                     "Ahora mismo no sé dónde estás. Dime el lugar."))
            (lat, lon), name = pos, None
        w = http_json(FORECAST, {"latitude": lat, "longitude": lon, "timezone": "auto", "forecast_days": WEATHER_DAYS,
                                 "current": "temperature_2m,weather_code",
                                 "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max"})
    except Unreachable as e:
        log({"weather": str(e)})
        return P(lang, f, de="Der Wetterdienst ist gerade nicht erreichbar.", en="The weather service can't be reached.",
                 fr="Le service météo est injoignable.", es="No se puede contactar con el servicio del tiempo.")
    d = w["daily"]
    hi, lo, code = d["temperature_2m_max"][offset], d["temperature_2m_min"][offset], d["weather_code"][offset]
    rain = (d.get("precipitation_probability_max") or [None] * WEATHER_DAYS)[offset]
    when = say_day(today + datetime.timedelta(offset), lang, today)
    where = f" {({'fr': 'à', 'es': 'en'}).get(lang, 'in')} {name}" if name else ""
    head = when[0].upper() + when[1:] + where
    rain_part = "" if rain is None or rain < 20 else {
        "de": f", Regen zu {rain} Prozent", "en": f", {rain} percent chance of rain", "fr": f", pluie à {rain} pour cent",
                                                                                      "es": f", {rain} por ciento de probabilidad de lluvia"}[lang]
    if offset == 0 and w.get("current"):
        now = w["current"]
        return P(lang, f, de=f"{head}: jetzt {degrees(now['temperature_2m'], 'de')}, {sky(now['weather_code'], 'de')}, "
                             f"höchstens {degrees(hi, 'de')}{rain_part}.",
                 en=f"{head}: now {degrees(now['temperature_2m'], 'en')}, {sky(now['weather_code'], 'en')}, "
                    f"up to {degrees(hi, 'en')}{rain_part}.",
                 fr=f"{head} : actuellement {degrees(now['temperature_2m'], 'fr')}, {sky(now['weather_code'], 'fr')}, "
                    f"jusqu'à {degrees(hi, 'fr')}{rain_part}.",
                    es=f"{head}: ahora {degrees(now['temperature_2m'], 'es')}, {sky(now['weather_code'], 'es')}, "
                    f"hasta {degrees(hi, 'es')}{rain_part}.")
    return P(lang, f, de=f"{head}: {sky(code, 'de')}, {round(lo)} bis {degrees(hi, 'de')}{rain_part}.",
             en=f"{head}: {sky(code, 'en')}, {round(lo)} to {degrees(hi, 'en')}{rain_part}.",
             fr=f"{head} : {sky(code, 'fr')}, de {round(lo)} à {degrees(hi, 'fr')}{rain_part}.",
             es=f"{head}: {sky(code, 'es')}, de {round(lo)} a {degrees(hi, 'es')}{rain_part}.")


# --- translating: the local language model, the translation spoken with the voice of its language ----------------
TRANSLATE = re.compile(r"\b(übersetz\w*|was heißt|wie sagt man|was bedeutet|translate|how do you say|what does \w+ mean|"
                       r"traduis\w*|tradu\w*|comment dit-on|que veut dire|tradúce\w*|cómo se dice|qué significa|"
                       r"qué quiere decir)\b", re.I)
LANG_SAID = {"de": r"deutsch\w*|german|allemand|alemán", "en": r"englisch\w*|english|anglais|inglés",
             "fr": r"französisch\w*|french|français|francés", "es": r"spanisch\w*|spanish|espagnol|español|castellano",
             "it": r"italienisch\w*|italian|italien|italiano", "nl": r"niederländisch\w*|holländisch\w*|dutch|néerlandais|"
             r"neerlandés|holandés", "pl": r"polnisch\w*|polish|polonais|polaco", "pt": r"portugiesisch\w*|portuguese|"
             r"portugais|portugués", "ru": r"russisch\w*|russian|russe|ruso"}
LANG_NAMES = {"de": {"de": "Deutsch", "en": "Englisch", "fr": "Französisch", "es": "Spanisch", "it": "Italienisch",
                     "nl": "Niederländisch", "pl": "Polnisch", "pt": "Portugiesisch", "ru": "Russisch"},
              "en": {"de": "German", "en": "English", "fr": "French", "es": "Spanish", "it": "Italian", "nl": "Dutch",
                     "pl": "Polish", "pt": "Portuguese", "ru": "Russian"},
              "fr": {"de": "allemand", "en": "anglais", "fr": "français", "es": "espagnol", "it": "italien",
                     "nl": "néerlandais", "pl": "polonais", "pt": "portugais", "ru": "russe"},
              "es": {"de": "alemán", "en": "inglés", "fr": "francés", "es": "español", "it": "italiano",
                     "nl": "neerlandés", "pl": "polaco", "pt": "portugués", "ru": "ruso"}}
TRANSLATOR = ("You translate for a voice assistant. The user asks for a word or phrase in {target}. Output only that "
              "word or phrase in {target}, nothing else, no quotes, no explanation.")


def target_language(text, lang):
    """The language the text asks for ("auf Polnisch" -> "pl"); the user's own when it names none."""
    hits = [(m.start(), code) for code, rx in LANG_SAID.items() for m in re.finditer(r"\b(" + rx + r")\b", text, re.I)]
    return max(hits)[1] if hits else lang  # the last one named: "Was heißt Danke auf Deutsch auf Polnisch?"


def do_translate(text, f, lang, rnd):
    target = target_language(text, lang)
    said = llm(TRANSLATOR.format(target=LANGNAME[target]), text, None, 60, 0.0).strip().strip('"„“«»').strip()
    rnd.raw2 = said
    if not said:
        return P(lang, f, de="Das kann ich nicht übersetzen.", en="I can't translate that.", fr="Je ne sais pas traduire cela.",
                                                                                             es="No sé traducir eso.")
    name = LANG_NAMES.get(lang, LANG_NAMES["en"])[target]
    intro = P(lang, f, de=f"Auf {name}:", en=f"In {name}:", fr=f"En {name} :", es=f"En {name}:")
    if target == lang or target not in voices():  # one voice for both: the reader of the user's language
        return f"{intro} {said}"
    record("a", f"{intro} {said}")
    return SpeakThen(intro, lambda: speak(said, target))


# --- files and photos: by name in the own folders, opened with their app; no indexer runs ------------------------
FIND_FILE = re.compile(r"\b(such\w*|find\w*|wo ist|wo sind|where is|cherche\w*|trouve\w*|öffne\w*|open|busca\w*|búsca\w*|"
                       r"encuentra\w*|dónde está|abre)\b.*?\b(datei\w*|dokument\w*|pdf|file|document|fichier|archivo\w*|"
                       r"documento\w*)\b", re.I)
SHOW_PHOTOS = re.compile(r"\b(zeig\w*|show|montre\w*|öffne\w*|open|muestra\w*|muéstra\w*|enseña\w*|enséña\w*|abre)\b.*"
                         r"\b(fotos?|bilder?|photos?|pictures?|images?|imágenes|imagen)\b", re.I)
FILE_FILLER = re.compile(r"^(namens|mit dem namen|called|named|nommée?|appelée?|die|das|den|the|le|la|les|mit|with|"
                         r"avec|von|of|de|llamad[oa]|el|los|con|del)\s+", re.I)
PHOTO_TYPES = (".jpg", ".jpeg", ".png", ".heic", ".webp")
FILE_DIRS = ("DOCUMENTS", "DOWNLOAD", "PICTURES", "MUSIC", "VIDEOS", "DESKTOP")
FILE_DEPTH, FILE_MAX = 4, 20000


def own_dirs(kinds=FILE_DIRS):
    out = []
    for k in kinds:
        d = GLib.get_user_special_dir(getattr(GLib.UserDirectory, f"DIRECTORY_{k}"))
        if d and os.path.isdir(d) and os.path.realpath(d) != os.path.realpath(os.path.expanduser("~")) and d not in out:
            out.append(d)
    return out


def own_files(dirs):
    """(path, mtime) of the files below the folders, without hidden ones, FILE_DEPTH deep, at most FILE_MAX."""
    seen = 0
    for top in dirs:
        base = top.rstrip(os.sep).count(os.sep)
        for root, subdirs, files in os.walk(top):
            subdirs[:] = [d for d in subdirs if not d.startswith(".")] if root.count(os.sep) - base < FILE_DEPTH else []
            for name in files:
                if name.startswith("."):
                    continue
                seen += 1
                if seen > FILE_MAX:
                    return
                path = os.path.join(root, name)
                with contextlib.suppress(OSError):
                    yield path, os.stat(path).st_mtime


def file_query(text):
    m = FIND_FILE.search(text)
    rest = text[m.end():] if m else ""
    q = re.split(r"[?!.]", rest)[0].strip(" „“\"'")
    while FILE_FILLER.match(q):
        q = FILE_FILLER.sub("", q, count=1)
    return q.strip(" „“\"'")


def open_file(path):
    if not DRY:
        Gio.AppInfo.launch_default_for_uri(GLib.filename_to_uri(path, None), None)


def do_files(text, f, lang, rnd):
    if SHOW_PHOTOS.search(text) and not FIND_FILE.search(text):
        return show_photos(text, f, lang, rnd)
    q = file_query(text)
    if not q:
        return P(lang, f, de=("Wie heißt die Datei?", "Wie heißt die Datei?"), en="What is the file called?",
                 fr="Comment s'appelle le fichier ?", es="¿Cómo se llama el archivo?")
    words = [w for w in fold(q).split() if w]
    hits = sorted(((p, t) for p, t in own_files(own_dirs()) if all(w in fold(os.path.basename(p)) for w in words)),
                  key=lambda h: -h[1])
    if not hits:
        return P(lang, f, de=f"Keine Datei mit „{q}“ gefunden.", en=f"No file with “{q}” found.",
                 fr=f"Aucun fichier « {q} » trouvé.", es=f"No he encontrado ningún archivo con «{q}».")
    items = [(os.path.basename(p), p) for p, _ in hits[:4]]
    if len(items) == 1:
        name, path = items[0]
        folder = os.path.basename(os.path.dirname(path))
        return Confirm(P(lang, f, de=f"{name} in {folder}. Öffnen?", en=f"{name} in {folder}. Open it?",
                         fr=f"{name} dans {folder}. L'ouvrir ?",
                         es=f"{name} en {folder}. ¿Lo abro?"), lambda: open_file(path))
    remember(rnd, "files", items, lang, listen=FOLLOW_ASK, resume=lambda item, r: open_file(item[1]))
    lst = join_names([n for n, _ in items], lang)
    more = len(hits) - len(items)
    return P(lang, f, de=(f"{len(hits)} Dateien: {lst}{f' und {more} weitere' if more else ''}. Welche soll ich öffnen?",
                          f"{len(hits)} Dateien: {lst}{f' und {more} weitere' if more else ''}. Welche?"),
             en=f"{len(hits)} files: {lst}{f' and {more} more' if more else ''}. Which one should I open?",
             fr=f"{len(hits)} fichiers : {lst}{f' et {more} autres' if more else ''}. Lequel ouvrir ?",
             es=(f"{len(hits)} archivos: {lst}{f' y {more} más' if more else ''}. ¿Cuál abro?",
                     f"{len(hits)} archivos: {lst}{f' y {more} más' if more else ''}. ¿Cuál?"))


def show_photos(text, f, lang, rnd):
    """The newest photo of the day named (or the newest of all), opened with the app for pictures."""
    today = clock_now().date()
    # Photos lie in the past: parse_day looks ahead, so a weekday or date still to come means the last one
    back = re.search(r"\b(vorgestern|avant-hier)\b", text, re.I) and 2 or \
        re.search(r"\b(gestern|yesterday|hier)\b", text, re.I) and 1
    day = (today - datetime.timedelta(back), 1) if back else parse_day(text, today)
    if day and day[0] > today and not re.search(r"morgen|tomorrow|demain", text, re.I):
        first = day[0]
        day = (first - datetime.timedelta(7) if first - today < datetime.timedelta(7)
               else first.replace(year=first.year - 1), day[1])
    photos = [(p, t) for p, t in own_files(own_dirs(("PICTURES",))) if p.lower().endswith(PHOTO_TYPES)]
    if day:
        first, n = day
        photos = [(p, t) for p, t in photos if first <= datetime.date.fromtimestamp(t) < first + datetime.timedelta(n)]
    if not photos:
        return P(lang, f, de="Dazu finde ich keine Fotos.", en="I can't find any photos for that.",
                 fr="Je ne trouve pas de photos.", es="No encuentro fotos de eso.")
    photos.sort(key=lambda h: -h[1])
    open_file(photos[0][0])
    rnd.silent = len(photos) == 1
    return P(lang, f, de=f"{len(photos)} Fotos, das neueste ist offen.", en=f"{len(photos)} photos, the newest is open.",
             fr=f"{len(photos)} photos, la plus récente est ouverte.",
             es=f"{len(photos)} fotos, la más reciente está abierta.")


def follow_files(ctx, text, f, lang, rnd):
    """The answer to "Welche soll ich öffnen?": by count or by a word of its name."""
    n = len(ctx.items)
    i = ordinal(text, n)
    if i is None:
        said = words_of(text) - STOPWORDS
        hits = [k for k, (name, _) in enumerate(ctx.items) if words_of(name) & said]
        i = hits[0] if len(hits) == 1 else None
    if i is None:
        if NOBODY.search(text):
            forget()
            return P(lang, f, de="Abgebrochen.", en="Cancelled.", fr="Annulé.", es="Cancelado.")
        if len(text.split()) > 4:
            return None
        rnd.listen = FOLLOW_ASK
        return P(lang, f, de="Welche: die erste, zweite …?", en="Which one: the first, the second …?",
                 fr="Lequel : le premier, le deuxième … ?", es="¿Cuál: el primero, el segundo …?")
    if i >= n:
        rnd.listen = FOLLOW_ASK
        return only_n(n, f, lang)
    forget()
    ctx.resume(ctx.items[i], rnd)
    rnd.silent = True
    return P(lang, f, de="Ist offen.", en="Opened.", fr="Ouvert.", es="Abierto.")


# --- the phone's own figures: mobile data, screen time, battery use per app -------------------------------------
STATS = {"data": re.compile(r"\b(daten ?verbrauch|datenvolumen|(mobile[n]? )?daten (verbraucht|übrig|noch)|"
                            r"verbraucht\w* (\w+ )?daten|(wie ?viel\w*|how much) (mobile[n]? )?(daten|data)\b.*\b(verbraucht|übrig|"
                            r"used|left)|data (usage|used|left|plan)|how much (mobile )?data|"
                            r"consommation de données|données (mobiles )?(consommées|restantes)|consumo de datos|"
                            r"datos (móviles )?(gastados|consumidos|restantes|que me quedan)|cuántos datos)\b", re.I),
         "screen": re.compile(r"\b(bildschirmzeit|screen ?time|temps d'écran|wie lange (war|bin) ich\b.*\b(handy|telefon|smartphone|"
                              r"am)\b|how long\b.*\bon (my|the) phone|combien de temps\b.*\btéléphone|tiempo de pantalla|"
                              r"cuánto tiempo\b.*\b(móvil|teléfono))", re.I),
         "energy": re.compile(r"\b(was|welche \w+|which \w+|what|quelle \w*|qu'est-ce qui|qué|cuál\w*)\b.*\b(verbraucht|frisst|"
                              r"zieht|braucht|uses?|drains?|eats?|consomme|vide|gasta|consume|chupa)\b.*\b(akku|strom|energie|"
                              r"battery|power|batterie|batería|energía)\b", re.I)}
MM = ("org.freedesktop.ModemManager1", "/org/freedesktop/ModemManager1")
DATA_USAGE = ("org.plinius.DataUsage", "/org/plinius/DataUsage", "org.plinius.DataUsage")
SCREEN_HISTORY = os.path.join(GLib.get_user_data_dir(), "gnome-shell", "session-active-history.json")
ENERGY_FILE = "/run/plinius-energy/usage"


def stats_kind(text):
    return next((k for k, rx in STATS.items() if rx.search(text)), None)


def say_bytes(n, lang):
    """Bytes for the voice: "3,2 Gigabyte", "850 Megabyte"."""
    if n >= 10 ** 9:
        s = f"{n / 10 ** 9:.1f}".replace(".", "," if lang != "en" else ".").replace(",0", "").replace(".0", "")
        return s + {"de": " Gigabyte", "en": " gigabytes", "fr": " gigaoctets", "es": " gigabytes"}[lang]
    return f"{round(n / 10 ** 6)}" + {"de": " Megabyte", "en": " megabytes", "fr": " mégaoctets", "es": " megabytes"}[lang]


def say_duration(secs, lang):
    h, m = int(secs // 3600), int(secs % 3600 // 60)
    words = {"de": ("Stunde", "Stunden", "Minute", "Minuten", " und "), "en": ("hour", "hours", "minute", "minutes", " and "),
             "fr": ("heure", "heures", "minute", "minutes", " et "),
             "es": ("hora", "horas", "minuto", "minutos", " y ")}[lang]
    parts = ([f"{h} {words[0] if h == 1 else words[1]}"] if h else []) + \
        ([f"{m} {words[2] if m == 1 else words[3]}"] if m or not h else [])
    return words[4].join(parts)


def data_usage():
    """The usage dict of plinius-datausage for the SIM that carries data (else the first SIM); None without."""
    sysb = Gio.bus_get_sync(Gio.BusType.SYSTEM)
    objs = call(sysb, *MM, "org.freedesktop.DBus.ObjectManager", "GetManagedObjects")[0]
    found = []
    for path in sorted(objs):
        sim = objs[path].get("org.freedesktop.ModemManager1.Sim")
        if sim and sim.get("SimIdentifier"):
            u = call(sysb, *DATA_USAGE, "GetUsage", GLib.Variant("(s)", (sim["SimIdentifier"],)))[0]
            if u.get("active"):
                return u
            found.append(u)
    return found[0] if found else None


def screen_time(day):
    """Seconds the phone was in use (display on, unlocked) on that day, from the history plinius-screentime
    writes for the Wellbeing page; None without it."""
    try:
        with open(SCREEN_HISTORY) as fh:
            history = json.load(fh)
    except (OSError, ValueError):
        return None
    start = datetime.datetime(day.year, day.month, day.day).astimezone().timestamp()
    end = min(start + 86400, time.time())
    total, since = 0.0, None
    for e in history if isinstance(history, list) else []:
        if not isinstance(e, dict):
            continue
        t = e.get("wallTimeSecs", 0)
        if e.get("newState") == 1 and since is None:
            since = t
        elif e.get("newState") != 1 and since is not None:
            total += max(0.0, min(t, end) - max(since, start))
            since = None
    if since is not None:
        total += max(0.0, end - max(since, start))
    return total


def energy_by_app(hours=24):
    """[(app name, share of the energy in percent)] over the last hours, the most first: apps by their name,
    Android's processes together, the rest as the system; None when the file is not readable."""
    try:
        with open(ENERGY_FILE) as fh:
            lines = fh.read().splitlines()
    except OSError:
        return None
    now_hour = int(time.time() // 3600)
    use, names, apps = collections.Counter(), {}, None
    for line in lines:
        p = line.split("\t")
        if line.startswith("#") or len(p) < 7 or not p[0].lstrip("-").isdigit() or int(p[0]) <= now_hour - hours:
            continue
        try:
            mj = float(p[2]) + float(p[3])
        except ValueError:
            continue
        key = p[1]
        if key.startswith("app/") and key not in names:
            apps = apps if apps is not None else {a.get_id(): a for a in Gio.AppInfo.get_all()}
            info = apps.get(key[4:] + ".desktop")
            names[key] = info.get_display_name() if info is not None and info.should_show() else None
        group = names.get(key) or ("Android" if key.startswith("android/") else None)
        use[group] += mj
    total = sum(use.values())
    if not total:
        return []
    return [(name, round(100 * mj / total)) for name, mj in use.most_common() if name]


def do_stats(text, f, lang, rnd):
    kind = stats_kind(text)
    rnd.raw2 = kind
    today = datetime.date.today()
    if kind == "data":
        try:
            u = data_usage()
        except GLib.Error:
            u = None
        if u is None:
            return P(lang, f, de="Zum Datenverbrauch habe ich gerade keine Zahlen.", en="I have no data usage figures right now.",
                     fr="Je n'ai pas de chiffres de consommation de données.",
                     es="Ahora mismo no tengo datos de consumo.")
        used = say_bytes(u.get("received", 0) + u.get("sent", 0), lang)
        end = datetime.date.fromtimestamp(u["cycle-end"]) if u.get("cycle-end") else None
        limit = u.get("limit") or 0
        s = P(lang, f, de=f"Seit Beginn des Abrechnungszeitraums {used} mobile Daten", en=f"{used} of mobile data this billing period",
              fr=f"{used} de données mobiles sur cette période",
              es=f"{used} de datos móviles en este periodo de facturación")
        if limit:
            s += {"de": f", von {say_bytes(limit, lang)}", "en": f", of {say_bytes(limit, lang)}",
                  "fr": f", sur {say_bytes(limit, lang)}", "es": f", de {say_bytes(limit, lang)}"}[lang]
        if end:
            s += {"de": f". Er endet {say_day(end, lang, today)}", "en": f". It ends {say_day(end, lang, today)}",
                  "fr": f". Elle se termine {say_day(end, lang, today)}",
                  "es": f". Termina {say_day(end, lang, today)}"}[lang]
        s += "."
        if u.get("paused"):
            s += P(lang, f, de=" Mobile Daten sind wegen des Limits pausiert.", en=" Mobile data is paused for the limit.",
                   fr=" Les données mobiles sont suspendues à cause de la limite.",
                   es=" Los datos móviles están en pausa por el límite.")
        return s
    if kind == "screen":
        day = today - datetime.timedelta(1) if re.search(r"gestern|yesterday|\bhier\b", text, re.I) else today
        secs = screen_time(day)
        if secs is None:
            return P(lang, f, de="Die Bildschirmzeit wird nicht aufgezeichnet.", en="Screen time isn't being recorded.",
                     fr="Le temps d'écran n'est pas enregistré.", es="El tiempo de pantalla no se está registrando.")
        when = say_day(day, lang, today) if day == today else {"de": "gestern", "en": "yesterday", "fr": "hier",
                                                                                                   "es": "ayer"}[lang]
        return P(lang, f, de=f"{upper_first(when)} {say_duration(secs, lang)} am Telefon.",
                 en=f"{upper_first(when)} {say_duration(secs, lang)} on the phone.",
                 fr=f"{upper_first(when)}, {say_duration(secs, lang)} sur le téléphone.",
                 es=f"{upper_first(when)}, {say_duration(secs, lang)} con el teléfono.")
    top = energy_by_app()
    if top is None:
        return P(lang, f, de="Den Akkuverbrauch der Apps kann ich nicht lesen.", en="I can't read the battery use of the apps.",
                 fr="Je ne peux pas lire la consommation des applications.",
                 es="No puedo leer el consumo de batería de las aplicaciones.")
    if not top:
        return P(lang, f, de="Für die letzten 24 Stunden gibt es noch keine Zahlen.", en="No figures for the last 24 hours yet.",
                 fr="Pas encore de chiffres pour les dernières 24 heures.",
                 es="Todavía no hay datos de las últimas 24 horas.")
    pc = {"de": "Prozent", "en": "percent", "fr": "pour cent", "es": "por ciento"}[lang]
    lst = join_names([f"{name} {share} {pc}" for name, share in top[:3]], lang)
    return P(lang, f, de=f"In den letzten 24 Stunden brauchten am meisten: {lst}.",
             en=f"The most in the last 24 hours: {lst}.", fr=f"Le plus sur les dernières 24 heures : {lst}.",
                                                          es=f"Lo que más en las últimas 24 horas: {lst}.")


# --- settings -----------------------------------------------------------------------------------------------
NM = ("org.freedesktop.NetworkManager", "/org/freedesktop/NetworkManager", "org.freedesktop.NetworkManager")
BLUEZ = ("org.bluez", "/org/bluez/hci0", "org.bluez.Adapter1")
LABEL = {"torch": ("Taschenlampe", "torch", "lampe", "la linterna"),
         "silent": ("Lautlos", "silent mode", "mode silencieux", "el modo silencio"),
         "wifi": ("WLAN", "Wi-Fi", "le Wi-Fi", "el wifi"),
         "bluetooth": ("Bluetooth", "Bluetooth", "le Bluetooth", "el Bluetooth"),
         "mobile_data": ("Mobile Daten", "mobile data", "les données mobiles", "los datos móviles"),
         "airplane": ("Flugmodus", "airplane mode", "le mode avion", "el modo avión"),
         "location": ("Standort", "location", "la localisation", "la ubicación"),
         "hotspot": ("Hotspot", "hotspot", "le partage de connexion", "el punto de acceso"),
         "brightness": ("Helligkeit", "brightness", "la luminosité", "el brillo"),
         "volume": ("Lautstärke", "volume", "le volume", "el volumen"),
         "dnd": ("Nicht stören", "Do not disturb", "Ne pas déranger", "No molestar"),
         "dark_mode": ("Dunkles Design", "dark mode", "le mode sombre", "el modo oscuro"),
         "night_light": ("Nachtlicht", "night light", "l'éclairage nocturne", "la luz nocturna"),
         "rotation": ("Automatisch drehen", "auto-rotate", "la rotation automatique", "la rotación automática"),
         "alarm": ("Wecker", "alarm", "le réveil", "la alarma"),
         "nfc": ("NFC", "NFC", "le NFC", "el NFC"),
         "cellular": ("Mobilfunk", "cellular", "le réseau mobile", "la red móvil"),
         "usb_files": ("USB-Dateifreigabe", "USB file sharing", "le partage de fichiers USB", "el uso compartido de archivos por USB"),
         "usb_network": ("USB-Netzwerk", "USB networking", "le réseau USB", "la red USB"),
         "usb_internet": ("Internetfreigabe über USB", "USB internet sharing", "le partage Internet USB", "la conexión compartida por USB"),
         "usb": ("USB", "USB", "l'USB", "el USB"),
         "file_sharing": ("Dateifreigabe", "file sharing", "le partage de fichiers", "el uso compartido de archivos"),
         "vnc": ("VNC-Desktop", "VNC desktop", "le bureau VNC", "el escritorio VNC"),
         "cardshare": ("Visitenkarte", "business card", "la carte de visite", "la tarjeta de visita"),
         "cast": ("Streaming", "streaming", "le streaming", "el streaming"),
         "vpn": ("VPN", "VPN", "le VPN", "la VPN"),
         "caffeine": ("Bildschirm anlassen", "keep screen on", "l'écran toujours allumé", "la pantalla siempre encendida"),
         "screenshot": ("Bildschirmfoto", "screenshot", "la capture d'écran", "la captura de pantalla")}


def label(name, lang):
    return LABEL[name][{"de": 0, "en": 1, "fr": 2, "es": 3}.get(lang, 1)]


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
# The VNC desktop listens while its socket unit runs; it is never enabled (off after every reboot)
VNC_UNIT = "plinius-desktop.socket"
SYSTEMD = ("org.freedesktop.systemd1", "/org/freedesktop/systemd1", "org.freedesktop.systemd1.Manager")
USB_FN = {"usb_files": "mtp", "usb_network": "ncm", "usb_internet": "gateway"}
CAFFEINE = []  # cookie of our own idle/suspend inhibitor; it ends with this process


class Refuse(Exception):
    """A switch that cannot be done now, with what to tell the user: Refuse(de=..., en=..., fr=..., es=...)."""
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
                     fr="Aucun ordinateur n'est branché en USB.",
                         es="No hay ningún ordenador conectado por USB.")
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
        try:
            unit = call(SESSION, *SYSTEMD, "GetUnit", GLib.Variant("(s)", (VNC_UNIT,)))[0]
        except GLib.Error:  # not loaded: not running
            return False
        return prop_get(SESSION, SYSTEMD[0], unit, "org.freedesktop.systemd1.Unit", "ActiveState") == "active"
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
                         fr="Aucune connexion mobile n'est configurée.",
                             es="No hay ninguna conexión móvil configurada.")
        for c in (gsm[:1] if on else [c for c in gsm if c["active"]]):
            nmcli("connection", "modify", c["uuid"], "connection.autoconnect", "yes" if on else "no")
            nmcli("connection", "up" if on else "down", c["uuid"])
    elif name == "hotspot":
        if on:
            if not prop_get(sysb, *NM, "WirelessEnabled"):
                raise Refuse(de="Dafür muss das WLAN an sein.", en="Wi-Fi needs to be on for that.",
                             fr="Il faut d'abord activer le Wi-Fi.", es="Para eso el wifi tiene que estar activado.")
            c = hotspot_conn(False)
            if c is None:
                raise Refuse(de="Richte den Hotspot bitte einmal in den Einstellungen ein.",
                             en="Please set up the hotspot in Settings once.", fr="Configurez d'abord le partage de connexion.",
                             es="Configure primero el punto de acceso en Ajustes.")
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
                             en="What should USB do: files, network or internet?", fr="L'USB pour quoi : fichiers, réseau ou Internet ?",
                             es="¿Para qué el USB: archivos, red o internet?")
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
                             fr="Le partage ne marche que sur un Wi-Fi protégé.",
                             es="Compartir archivos solo funciona en un wifi protegido.")
            call(SESSION, *SHARING, "EnableService", GLib.Variant("(s)", (WEBDAV,)))
        else:
            call(SESSION, *SHARING, "DisableService",
                 GLib.Variant("(ss)", (WEBDAV, prop_get(SESSION, *SHARING, "CurrentNetwork"))))
    elif name == "vnc":
        if not os.path.exists("/usr/lib/plinius-desktop/plinius-desktop-set"):
            raise Refuse(de="Der VNC-Desktop ist nicht installiert.", en="The VNC desktop isn't installed.",
                         fr="Le bureau VNC n'est pas installé.", es="El escritorio VNC no está instalado.")
        subprocess.run(["systemctl", "--user", "start" if on else "stop", VNC_UNIT],
                       check=True, capture_output=True, timeout=20)
    elif name == "cardshare":
        call(SESSION, *CARD, "Share" if on else "Stop", timeout=20000)
    elif name == "cast":
        if on:
            raise Refuse(de="Wähl das Gerät bitte in der Streaming-Kachel.", en="Please pick the device in the streaming tile.",
                         fr="Choisissez l'appareil dans la tuile Streaming.",
                         es="Elija el dispositivo en el mosaico de streaming.")
        call(SESSION, *CAST, "Disconnect")
    elif name == "vpn":
        conns = vpn_conns()
        if not conns:
            raise Refuse(de="Es ist kein VPN eingerichtet.", en="No VPN is set up.", fr="Aucun VPN n'est configuré.", es="No hay ninguna VPN configurada.")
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
                 fr=("Le téléphone est en mode silencieux.", "Silence.") if on else ("Le son est réactivé.", "Son remis."),
                 es=("El teléfono está en silencio.", "Silenciado.") if on else ("El sonido vuelve a estar activado.", "Sonido activado."))
    if name == "torch":
        return P(lang, f, de=("Die Taschenlampe ist eingeschaltet.", "Licht ist an.") if on else ("Die Taschenlampe ist ausgeschaltet.", "Licht ist aus."),
                 en=("The torch is on.", "Light's on.") if on else ("The torch is off.", "Light's off."),
                 fr=("La lampe est allumée.", "Lampe allumée.") if on else ("La lampe est éteinte.", "Lampe éteinte."),
                 es=("La linterna está encendida.", "Luz encendida.") if on else ("La linterna está apagada.", "Luz apagada."))
    return P(lang, f, de=(f"{l} ist jetzt {'an' if on else 'aus'}.", f"{l} {'an' if on else 'aus'}."),
             en=(f"{l[0].upper() + l[1:]} is now {'on' if on else 'off'}.", f"{l[0].upper() + l[1:]} {'on' if on else 'off'}."),
             fr=(f"{l[0].upper() + l[1:]} est {'activé' if on else 'désactivé'}.", f"{l[0].upper() + l[1:]}: {'activé' if on else 'désactivé'}."),
             es=(f"He {'activado' if on else 'desactivado'} {l}.", f"{'Activado' if on else 'Desactivado'}: {l}."))


KEEP_ON = re.compile(r"(lass|halt)\w*\s+(den |das )?(bildschirm|display)\s+an\b|(bildschirm|display)\s+an\s?lassen|"
                     r"keep (the )?screen on|écran allumé|(deja|mantén|mantener)\w* (la )?pantalla encendida", re.I)


def do_setting(text, f, lang, rnd):
    raw = llm(S2["setting"], text, G2["setting"], 12)
    rnd.raw2 = raw
    name, _, value = raw.partition(" ")
    if KEEP_ON.search(text):  # the model hears "Bildschirm ... an" as brightness
        name, value = "caffeine", "on"
        rnd.raw2 = "caffeine on (rule)"
    if name == "other":
        return P(lang, f, de="Diese Einstellung kann ich noch nicht.", en="I can't change that setting yet.",
                 fr="Je ne sais pas encore régler cela.", es="Ese ajuste todavía no lo sé cambiar.")
    if name == "alarm":
        return do_alarm(text, f, lang, rnd)
    if locked() and name not in LOCKED_SETTINGS:
        return unlock_first(f, lang)
    if name in ("brightness", "volume"):
        if value == "off" and name == "brightness":
            return P(lang, f, de="Ganz dunkel geht nicht.", en="I can't turn the screen fully dark.", fr="Impossible d'éteindre l'écran.",
                                                                                                      es="No puedo apagar la pantalla del todo.")
        new = set_level(name, value)
        rnd.silent = True
        return P(lang, f, de=(f"{label(name, lang)} steht auf {new} Prozent.", f"{label(name, lang)}: {new} Prozent."),
                 en=f"{label(name, lang).capitalize()} is at {new} percent.", fr=f"{label(name, lang).capitalize()} : {new} pour cent.",
                                                                              es=f"{label(name, lang).capitalize()} al {new} por ciento.")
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
        return Confirm(P(lang, f, de=(q[0].format(l=a), q[1].format(l=label(name, "de"))), en=q[2].format(l=l), fr=q[3].format(l=l),
                         es=(q[4].format(l=l), q[5].format(l=l))), go)
    try:
        apply_setting(name, on)
    except Refuse as r:
        return P(lang, f, **r.t)
    rnd.silent = True
    return on_off_text(name, on, f, lang)


# switches that open the phone to others or cut it off ask first (de formal, de casual, en, fr, es formal, es casual)
_OFF = ("Soll ich {l} wirklich ausschalten?", "{l} echt aus?", "Really turn {l} off?", "Vraiment couper {l} ?",
        "¿Seguro que desactivo {l}?", "¿Desactivo {l} de verdad?")
_ON = ("Soll ich {l} wirklich einschalten?", "{l} echt an?", "Really turn {l} on?", "Vraiment activer {l} ?",
       "¿Seguro que activo {l}?", "¿Activo {l} de verdad?")
ART = {"wifi": "das WLAN", "cellular": "den Mobilfunk", "airplane": "den Flugmodus", "hotspot": "den Hotspot",
       "file_sharing": "die Dateifreigabe", "vnc": "den VNC-Desktop", "usb_files": "die USB-Dateifreigabe",
       "usb_network": "das USB-Netzwerk", "usb_internet": "die Internetfreigabe über USB"}
ASK = {("wifi", False): _OFF, ("cellular", False): _OFF, ("airplane", True): _ON, ("hotspot", True): _ON,
       ("file_sharing", True): _ON, ("vnc", True): _ON, ("usb_files", True): _ON, ("usb_network", True): _ON,
       ("usb_internet", True): _ON}


STATE_Q = [("wifi", r"wlan|wi-?fi"), ("bluetooth", r"bluetooth"),
           ("torch", r"licht|lampe|torch|flash ?light|lumière|linterna|\bluz\b(?! nocturna)"),
           ("silent", r"lautlos|stumm|silent|mute|silencieux|silencio"), ("brightness", r"hell|brightness|luminosit|brillo"),
           ("volume", r"lautstärke|\blaut\b|volume"), ("dnd", r"nicht stören|do not disturb|ne pas déranger|no molestar"),
           ("dark_mode", r"dunkl|dark|sombre|modo oscuro"), ("night_light", r"nachtlicht|night ?light|luz nocturna"),
           ("location", r"standort|location|localisation|ubicación|localización"), ("rotation", r"drehen|rotation|rotate|rotación"),
           ("nfc", r"\bnfc\b"), ("airplane", r"flugmodus|airplane|mode avion|modo avión"), ("hotspot", r"hotspot|punto de acceso"),
           ("mobile_data", r"mobile daten|mobile data|données mobiles|datos móviles"), ("vpn", r"\bvpn\b"),
           ("file_sharing", r"dateifreigabe|file sharing|compartir archivos|uso compartido"), ("vnc", r"\bvnc\b"),
           ("cast", r"streaming|stream")]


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
                         fr=f"{'Oui' if v else 'Non'}, {l} est {'activé' if v else 'désactivé'}.",
                         es=f"{'Sí' if v else 'No'}, {l}: {'activado' if v else 'desactivado'}.")
            return P(lang, f, de=f"{l} steht auf {v} Prozent.", en=f"{l.capitalize()} is at {v} percent.",
                     fr=f"{l.capitalize()} est à {v} pour cent.", es=f"{l.capitalize()} está al {v} por ciento.")
    return None


# --- contacts -----------------------------------------------------------------------------------------------
TITLE = re.compile(r"^(herrn?|frau|mr\.?|mrs\.?|ms\.?|dr\.?|madame|monsieur|mme|m\.|señora?|sra?\.|don|doña)\s+", re.I)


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


# What EDS holds already is what the assistant reads: it never waits for a CardDAV or CalDAV server to connect
# (up to five seconds each, measured: the first calendar request after a start took 25 to 33 s, the start 29 s
# with four of each). -1 as a guint32: opened offline at once; EDS brings its copy up to date on its own.
NO_WAIT = 0xFFFFFFFF


def client_for(src, kind):
    """EDS clients stay connected, opened on the copy EDS has without waiting for the server."""
    key = (src.get_uid(), kind)
    if key not in CLIENTS:
        CLIENTS[key] = EBook.BookClient.connect_sync(src, NO_WAIT, None) if kind == "book" else \
            ECal.Client.connect_sync(src, ECal.ClientSourceType.EVENTS, NO_WAIT, None)
    return CLIENTS[key]


def exact_contacts(name):
    """(name, contacts) whose name or nickname holds the spoken one ("Anna", also "Annas")."""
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
    best = max((h[0] for h in hits.values()), default=0)
    return name, [(fn, fields) for score, fn, fields in hits.values() if score == best]


def lookup_contacts(name):
    """(name, contacts, how): by spelling ("exact"), by a name the user confirmed for it before ("learned"), by
    sound ("near"), or a guess from the sound codes alone ("guess": asked about before it is used); "none"."""
    name, found = exact_contacts(name)
    if found or not name:
        return name, found, "exact" if found else "none"
    key = fold(name).strip()
    fn = learned_contacts().get(key)
    if fn:
        hits = [h for h in exact_contacts(fn)[1] if fold(h[0]) == fold(fn)]
        if hits:
            return name, hits[:1], "learned"
        unlearn_contact(key)  # the contact is gone or renamed
    cards = all_contacts()
    near = near_contacts(name, cards)
    if near:
        return name, near, "near"
    guess = guess_contacts(name, cards)
    return name, guess, "guess" if guess else "none"


def find_contacts(name):
    """(name, contacts) by spelling, a learned name or sound; a mere guess finds nobody here."""
    name, found, how = lookup_contacts(name)
    return name, [] if how == "guess" else found


def all_contacts():
    """(fn, fields) of every contact with a name, of all address books."""
    out = []
    for src in REG.list_enabled(EDataServer.SOURCE_EXTENSION_ADDRESS_BOOK):
        try:
            ok, contacts = client_for(src, "book").get_contacts_sync('(contains "x-evolution-any-field" "")', None)
        except GLib.Error:
            continue
        for c in contacts or []:
            fields = vcard_fields(c)
            fn = next((v for n, _, v in fields if n == "FN"), "")
            if fn:
                out.append((fn, fields))
    return out


def name_words(fn, fields):
    return re.findall(r"\w+", fn + " " + next((v for n, _, v in fields if n == "NICKNAME"), ""))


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


def likest(said, cards, likeness, least):
    """The cards every spoken word of which is at least least like a word of the name or nickname; the likest
    ones only."""
    found = {}
    for fn, fields in cards:
        words = name_words(fn, fields)
        if not words:
            continue
        score = min(max(likeness(w, n) for n in words) for w in said)
        key = fold(fn)
        if score >= least and (key not in found or len(fields) > len(found[key][2])):
            found[key] = (score, fn, fields)
    best = max((h[0] for h in found.values()), default=0)
    return [(fn, fields) for score, fn, fields in sorted(found.values(), key=lambda h: -h[0]) if score >= best - 0.05]


def near_contacts(name, cards=None):
    """The contacts whose name sounds or is written almost like the spoken one ("Catrin Meyer" for
    "Katrin Maier"): every spoken word like one word of the name or nickname; the likest ones only."""
    said = re.findall(r"\w+", name)
    if not said:
        return []
    return likest(said, all_contacts() if cards is None else cards, word_likeness, NEAR_CONTACT)


GUESS_CONTACT = 0.8  # each spoken word's sound code at least this like that of a word of the name: asked about


def sound_likeness(said, word):
    """0 to 1: how alike the sound codes of two words are ("Christoph" 47823, "Krzysztof" 478823: 0.91)."""
    a, b = cologne(said), cologne(word)
    return difflib.SequenceMatcher(None, a, b).ratio() if len(a) >= 3 and len(b) >= 3 else 0.0


def guess_contacts(name, cards=None):
    """The contacts the spoken name may mean though it is spelled and sounds only roughly like theirs (Parakeet
    writes a name it does not know as a word it knows): at most three, to be asked about."""
    said = re.findall(r"\w+", name)
    if not said:
        return []
    return likest(said, all_contacts() if cards is None else cards, sound_likeness, GUESS_CONTACT)[:3]


# --- names learned from the user's answers ------------------------------------------------------------------
LEARNED = os.path.join(DATA, "learned.json")
LEARN_MAX = 200  # learned names; the oldest goes first
LEARN = None  # (said, name) of a contact found by sound in this request: learned once its action is confirmed


def learned_contacts():
    try:
        with open(LEARNED, encoding="utf-8") as fh:
            names = json.load(fh).get("contacts")
    except (OSError, ValueError, AttributeError):
        return {}
    return names if isinstance(names, dict) else {}


def save_learned(names):
    os.makedirs(DATA, exist_ok=True)
    tmp = LEARNED + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump({"contacts": names}, fh, ensure_ascii=False)
    os.replace(tmp, LEARNED)


def learn_contact(said, fn):
    """The user confirmed that the name heard as said is the contact fn: next time it is found at once."""
    key = fold(said).strip()
    if not key or key == fold(fn):
        return
    names = learned_contacts()
    names.pop(key, None)
    names[key] = fn
    while len(names) > LEARN_MAX:
        names.pop(next(iter(names)))
    save_learned(names)
    log({"learned": "contact"})  # never the names


def unlearn_contact(key):
    names = learned_contacts()
    if names.pop(key, None) is not None:
        save_learned(names)


def phones(fields):
    out = []
    for n, types, v in fields:
        if n == "TEL":
            kind = "mobile" if "CELL" in types else "work" if "WORK" in types else "home" if "HOME" in types else "other"
            out.append((kind, re.sub(r"^tel:", "", v.strip(), flags=re.I)))
    return out


def join_names(names, lang, word=None):
    word = word or {"de": " und ", "en": " and ", "fr": " et ", "es": " y "}
    return ", ".join(names[:-1]) + word.get(lang, word["en"]) + names[-1] if len(names) > 1 else names[0]


def pick_contact(name, f, lang, rnd=None, resume=None):
    """(fn, fields) or a reply string when nothing or too much was found. With resume(contact, round), several
    hits end in "Wen meinen Sie?" and the answer ("den zweiten", "Schmidt") resumes the action. Without access to
    the contacts nothing is looked up."""
    global LEARN
    if "contacts" not in ACCESS:
        return no_access("contacts", f, lang)
    name, found, how = lookup_contacts(name)
    if how == "guess" and resume is None:
        found = []
    if not found:
        return P(lang, f, de=f"Ich finde keinen Kontakt „{name}“.", en=f"I can't find a contact called {name}.",
                 fr=f"Je ne trouve pas de contact « {name} ».", es=f"No encuentro ningún contacto llamado {name}.")
    if how == "guess":
        # "Meinst du Krzysztof Nowak?": a yes (or the name) resumes the action and teaches the name
        remember(rnd, "contacts", found, lang, resume=resume, listen=FOLLOW_ASK, learn=name)
        lst = join_names([fn for fn, _ in found], lang, {"de": " oder ", "en": " or ", "fr": " ou ", "es": " o "})
        return P(lang, f, de=(f"Meinen Sie {lst}?", f"Meinst du {lst}?"), en=f"Do you mean {lst}?",
                 fr=f"Vous voulez dire {lst} ?", es=(f"¿Se refiere a {lst}?", f"¿Te refieres a {lst}?"))
    if len(found) > 1:
        names = [fn for fn, _ in found][:3]
        lst = join_names(names, lang)
        if resume is not None:
            remember(rnd, "contacts", found[:3], lang, resume=resume, listen=FOLLOW_ASK,
                     learn=name if how == "near" else None)
            return P(lang, f, de=(f"Ich habe {len(found)} gefunden: {lst}. Wen meinen Sie?",
                                  f"Hab {len(found)} gefunden: {lst}. Wen meinst du?"),
                     en=f"I found {len(found)}: {lst}. Who do you mean?",
                     fr=f"J'en ai trouvé {len(found)} : {lst}. Qui voulez-vous dire ?",
                     es=(f"He encontrado {len(found)}: {lst}. ¿A quién se refiere?",
                     f"He encontrado {len(found)}: {lst}. ¿A quién te refieres?"))
        return P(lang, f, de=(f"Ich habe {len(found)} gefunden: {lst}. Bitte sagen Sie den ganzen Namen.",
                              f"Hab {len(found)} gefunden: {lst}. Sag mal den ganzen Namen."),
                 en=f"I found {len(found)}: {lst}. Please say the full name.",
                 fr=f"J'en ai trouvé {len(found)} : {lst}. Dites le nom complet.",
                 es=(f"He encontrado {len(found)}: {lst}. Dígame el nombre completo, por favor.",
                     f"He encontrado {len(found)}: {lst}. Dime el nombre completo."))
    if how == "near":
        LEARN = (name, found[0][0])
    return found[0]


def do_contact(text, f, lang, rnd):
    raw = llm(S2["contact"], text, G2["contact"], 24)
    field, _, name = raw.partition(" ")
    rnd.raw2 = field
    if field == "other":
        return P(lang, f, de="Dazu habe ich nur Nummer, Mail, Adresse und Geburtstag.",
                 en="I only have number, email, address and birthday.",
                 fr="Je n'ai que le numéro, l'e-mail, l'adresse et l'anniversaire.",
                 es="Solo tengo número, correo, dirección y cumpleaños.")
    c = pick_contact(name, f, lang, rnd, lambda c, r: contact_reply(c, field, f, lang, r))
    return c if isinstance(c, str) else contact_reply(c, field, f, lang, rnd)


def contact_reply(c, field, f, lang, rnd):
    fn, fields = c
    kinds = {"mobile": {"de": "Mobil", "en": "Mobile", "fr": "Portable",
                                                       "es": "Móvil"}, "home": {"de": "Privat", "en": "Home", "fr": "Domicile", "es": "Casa"},
             "work": {"de": "Arbeit", "en": "Work", "fr": "Travail",
                                                    "es": "Trabajo"}, "other": {"de": "Telefon", "en": "Phone", "fr": "Téléphone", "es": "Teléfono"}}
    lines = []
    if field in ("phone", "all"):
        lines += [f"{kinds[k].get(lang, kinds[k]['en'])}: {digits(v, lang)}" for k, v in phones(fields)]
    if field in ("email", "all"):
        lines += [f"E-Mail: {address(v, lang)}" for n, _, v in fields if n == "EMAIL"]
    if field in ("address", "all"):
        lines += [" ".join(p for p in v.split(";") if p.strip()) for n, _, v in fields if n == "ADR"]
    bday = next((v for n, _, v in fields if n == "BDAY"), None)
    if field == "birthday":
        m = re.match(r"(\d{4}|--)-?(\d\d)-?(\d\d)", bday or "")
        if not m:
            return P(lang, f, de=f"Bei {fn} ist kein Geburtstag eingetragen.", en=f"No birthday saved for {fn}.",
                     fr=f"Pas d'anniversaire enregistré pour {fn}.", es=f"No hay cumpleaños guardado para {fn}.")
        mo, d = int(m.group(2)), int(m.group(3))
        return P(lang, f, de=f"{fn} hat am {d}. {MONTHS['de'][mo - 1]} Geburtstag.",
                 en=f"{fn}'s birthday is {MONTHS['en'][mo - 1]} {d}.", fr=f"L'anniversaire de {fn} est le {d} {MONTHS['fr'][mo - 1]}.",
                                                                       es=f"El cumpleaños de {fn} es el {d} de {MONTHS['es'][mo - 1]}.")
    if not lines:
        return P(lang, f, de=f"Dazu ist bei {fn} nichts eingetragen.", en=f"Nothing saved for {fn}.",
                 fr=f"Rien d'enregistré pour {fn}.", es=f"No hay nada guardado para {fn}.")
    return f"{fn}, " + ". ".join(lines) + "."


def digits(number, lang):
    """A phone number read aloud digit by digit (a voice reads 7654321 as millions)."""
    return ("plus " if number.lstrip().startswith("+") else "") + " ".join(re.sub(r"\D", "", number))


def address(mail, lang):
    """An e-mail address read aloud: @ and dots as words."""
    at, dot = {"de": (" ät ", " Punkt "), "en": (" at ", " dot "), "fr": (" arobase ", " point "),
                                                                   "es": (" arroba ", " punto ")}.get(lang, (" at ", " dot "))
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


NUMBER_SAID = {"mobile": r"handy\w*|mobil\w*|cell\w*|portable|natel|móvil|celular",
               "home": r"privat\w*|zu ?hause|daheim|festnetz|home|personal|perso\w*|domicile|maison|casa|fijo",
               "work": r"geschäft\w*|arbeit\w*|büro|dienst\w*|firma|work|office|business|travail|pro|boulot|trabajo|oficina"}
NUMBER_NAMES = {"de": {"mobile": "Handy", ("mobile", "home"): "Handy privat", ("mobile", "work"): "Handy geschäftlich",
                       "home": "privat", "work": "geschäftlich", "other": "andere Nummer"},
                "en": {"mobile": "mobile", ("mobile", "home"): "personal mobile", ("mobile", "work"): "work mobile",
                       "home": "home", "work": "work", "other": "other number"},
                "fr": {"mobile": "portable", ("mobile", "home"): "portable perso", ("mobile", "work"): "portable pro",
                       "home": "domicile", "work": "travail", "other": "autre numéro"},
                "es": {"mobile": "móvil", ("mobile", "home"): "móvil personal", ("mobile", "work"): "móvil del trabajo",
                       "home": "casa", "work": "trabajo", "other": "otro número"}}
NUMBER_WHERE = {"de": {"mobile": " auf dem Handy", ("mobile", "home"): " auf dem privaten Handy",
                       ("mobile", "work"): " auf dem Geschäftshandy", "home": " zu Hause", "work": " bei der Arbeit"},
                "en": {"mobile": " on the mobile", ("mobile", "home"): " on the personal mobile",
                       ("mobile", "work"): " on the work mobile", "home": " at home", "work": " at work"},
                "fr": {"mobile": " sur le portable", ("mobile", "home"): " sur le portable perso",
                       ("mobile", "work"): " sur le portable pro", "home": " à la maison", "work": " au travail"},
                       "es": {"mobile": " al móvil", ("mobile", "home"): " al móvil personal",
                       ("mobile", "work"): " al móvil del trabajo", "home": " a casa", "work": " al trabajo"}}


def numbers_of(fields):
    """The contact's numbers as (kind, number), each once: kind 'mobile', 'home', 'work', 'other', or a pair
    ('mobile', 'home'|'work') for a mobile marked private or business."""
    out, seen = [], set()
    for n, types, v in fields:
        if n != "TEL":
            continue
        t = set(types.split(","))
        number = re.sub(r"^tel:", "", v.strip(), flags=re.I)
        key = re.sub(r"[^\d+]", "", number)
        if not key or key in seen:
            continue
        seen.add(key)
        place = "work" if "WORK" in t else "home" if "HOME" in t else None
        kind = ("mobile", place) if "CELL" in t and place else "mobile" if "CELL" in t else place or "other"
        out.append((kind, number))
    return out


def kind_parts(kind):
    return set(kind) if isinstance(kind, tuple) else {kind}


def name_numbers(nums, lang, word=None):
    return join_names([NUMBER_NAMES.get(lang, NUMBER_NAMES["en"])[k] for k, _ in nums], lang, word)


def call_confirm(c, kind, f, lang, rnd):
    """Ask before calling a contact (fn, fields) or a number given as digits. A contact with several numbers
    that the request does not tell apart is asked about first: "Handy, privat oder geschäftlich?"."""
    if isinstance(c, str):
        return confirm_number(c, " ".join(c), "any", f, lang)
    who, fields = c
    nums = numbers_of(fields)
    if not nums:
        return P(lang, f, de=f"Bei {who} ist keine Nummer eingetragen.", en=f"{who} has no number saved.",
                 fr=f"{who} n'a pas de numéro.", es=f"{who} no tiene ningún número guardado.")
    if kind != "any":
        nums = [n for n in nums if kind in kind_parts(n[0])]
        if not nums:
            return P(lang, f, de=f"Für {who} gibt es diese Nummer nicht.", en=f"{who} has no such number.",
                     fr=f"{who} n'a pas ce numéro.", es=f"{who} no tiene ese número.")
        exact = [n for n in nums if n[0] == kind]
        nums = exact if len(exact) == 1 else nums
    if len(nums) == 1:
        return confirm_number(nums[0][1], who, nums[0][0] if kind != "any" else "any", f, lang)
    remember(rnd, "numbers", nums, lang, listen=FOLLOW_ASK,
             resume=lambda n, r: confirm_number(n[1], who, n[0], f, lang))
    lst = name_numbers(nums, lang, {"de": " oder ", "en": " or ", "fr": " ou ", "es": " o "})
    return P(lang, f, de=f"{who} hat {len(nums)} Nummern. Welche: {lst}?",
             en=f"{who} has {len(nums)} numbers. Which one: {lst}?",
             fr=f"{who} a {len(nums)} numéros. Lequel : {lst} ?",
             es=f"{who} tiene {len(nums)} números. ¿Cuál: {lst}?")


def confirm_number(number, who, kind, f, lang):
    where = NUMBER_WHERE.get(lang, NUMBER_WHERE["en"]).get(kind, "")
    q = P(lang, f, de=(f"Soll ich {who}{where} anrufen?", f"{who}{where} anrufen?"),
          en=f"Call {who}{where}?", fr=f"J'appelle {who}{where} ?",
                                    es=(f"¿Llamo a {who}{where}?", f"¿Llamo a {who}{where}?"))
    def go():
        return None if DRY else dial(number, f, lang)
    return Confirm(q, go)


CALLS_DIAL = ("org.gnome.Calls", "/org/gnome/Calls", "org.plinius.Calls1")


def dial(number, f, lang):
    """Calls dials at once (gnome-calls-plinius 0006, org.plinius.Calls1.Dial, for this program's AppArmor profile
    only; a tel: URI only fills in its dial pad); started on the bus if it does not run. None once it dials."""
    try:
        call(SESSION, *CALLS_DIAL, "Dial", GLib.Variant("(s)", (number,)), timeout=15000)
    except GLib.Error as e:
        log({"error": "dial: " + (Gio.DBusError.get_remote_error(e) or "failed")})
        return P(lang, f, de="Der Anruf ging nicht raus.", en="The call didn't go through.",
                 fr="L'appel n'est pas parti.", es="La llamada no ha salido.")
    return None


def follow_numbers(ctx, text, f, lang, rnd):
    """The answer to "Welche Nummer?": by kind ("Handy", "das geschäftliche Handy", "privat") or by count."""
    n = len(ctx.items)
    i = ordinal(text, n)
    if i is not None and i >= n:
        rnd.listen = FOLLOW_ASK
        return only_n(n, f, lang)
    hits = [i] if i is not None else []
    if not hits:
        said = {k for k, rx in NUMBER_SAID.items() if re.search(r"\b(" + rx + r")\b", text, re.I)}
        if said:
            fits = [k for k, (kind, _) in enumerate(ctx.items) if said <= kind_parts(kind)]
            exact = [k for k in fits if kind_parts(ctx.items[k][0]) == said]
            hits = exact if len(exact) == 1 else fits
    if len(hits) == 1:
        forget()
        return ctx.resume(ctx.items[hits[0]], rnd)
    if NOBODY.search(text):
        forget()
        return P(lang, f, de="Abgebrochen.", en="Cancelled.", fr="Annulé.", es="Cancelado.")
    if not hits and len(text.split()) > 4:
        return None  # a new request
    rnd.listen = FOLLOW_ASK
    lst = name_numbers([ctx.items[k] for k in hits] or ctx.items, lang, {"de": " oder ", "en": " or ", "fr": " ou ",
                                                                                                       "es": " o "})
    return P(lang, f, de=(f"Welche Nummer: {lst}?", f"Welche: {lst}?"), en=f"Which number: {lst}?",
             fr=f"Quel numéro : {lst} ?", es=(f"¿Qué número: {lst}?", f"¿Cuál: {lst}?"))


# --- emergency calls: asked back, then dialled through Calls, locked too ---------------------------------------
EMERGENCY_CALLS = ("org.gnome.Calls", "/org/gnome/Calls", "org.gnome.Calls.EmergencyCalls")
NOTRUF = re.compile(r"\b(notruf\w*|notfall ?nummer|emergency( call| number| services)?|911|urgences?|appel d'urgence|"
                    r"emergencias?|número de emergencia|llamada de emergencia)\b", re.I)
SERVICES = {"police": r"polizei|police|polizia|politie|polic[ií]a|полици\w*",
            "ambulance": r"krankenwagen|rettungs\w*|notarzt|ambulan\w*|samu|скор\w*",
            "fire": r"feuerwehr|fire( brigade| department)?|pompiers?|bomber\w*|vigili del fuoco|brandweer|пожар\w*"}
SERVICE_NAMES = {"police": r"poli|поли", "ambulance": r"ambul|rettung|kranken|скор|medic",
                 "fire": r"fire|feuer|pompier|bomber|fuoco|brand|пожар"}
SUMMON = re.compile(r"\b(ruf\w*|anruf\w*|wähl\w*|hol\w*|verbind\w*|call|dial|phone|appel\w*|compos\w*|llam\w*|marca\w*)\b",
                    re.I)
ASKING = re.compile(r"^\W*(wie|was|wann|welche\w*|wo|wer|warum|how|what|when|which|who|where|why|quel\w*|combien|où|pourquoi|"
                    r"qué|cuál\w*|cuándo|dónde|quién\w*|cómo|cuánt\w*|por qué)\b", re.I)
ALWAYS_EMERGENCY = ("112", "911")  # dialled as emergency calls by every modem, with or without a SIM


def emergency_contacts():
    """[(number, name)] Calls offers for emergency calls where the phone is; [] without Calls."""
    try:
        return [(c[0], c[1]) for c in call(SESSION, *EMERGENCY_CALLS, "GetEmergencyContacts")[0]]
    except GLib.Error:
        return []


def emergency_request(text):
    """(number, lang) when the text asks for an emergency call, else None. A question about it ("Wie ist die
    Notrufnummer?") is none: the model answers that. "Hab einen Unfall, ruf den Notruf" is one."""
    if ASKING.search(text):
        return None
    t = re.sub(r"(?<=\d)[\s.-]+(?=\d)", "", text)
    numbers = re.findall(r"\b\d{2,4}\b", t)
    service = next((k for k, rx in SERVICES.items() if re.search(r"\b(" + rx + r")\b", t, re.I)), None)
    summon = SUMMON.search(t)
    listed = emergency_contacts() if NOTRUF.search(t) or summon and (service or numbers) else []
    said = next((n for n in numbers if n in ALWAYS_EMERGENCY or any(n == c for c, _ in listed)), None)
    if not (NOTRUF.search(t) or summon and (service or said)):
        return None
    if said is None and service:
        said = next((c for c, name in listed if re.search(SERVICE_NAMES[service], name, re.I)), None)
    if said is None:
        said = next((c for c, _ in listed if c == "112"), listed[0][0] if listed else "112")
    lang = "fr" if re.search(r"urgence|pompier|samu|appel", t, re.I) else \
        "es" if re.search(r"emergencia|bomberos|ambulancia|polic[ií]a|llam\w*|marca\w*", t, re.I) else \
        "en" if re.search(r"\b(emergency|call|dial|phone|get|ambulance|fire)\b", t, re.I) and SYSLANG != "fr" else \
        "de" if re.search(r"notruf|notfall|polizei|feuerwehr|krankenwagen|rettung|notarzt|ruf|wähl|hol", t, re.I) else \
        home_lang()
    return said, lang


def emergency_confirm(number, f, lang):
    """"Notruf 1 1 2 wählen?"; "ja" dials it as an emergency call, which goes through on the lock screen too."""
    sp = " ".join(number)
    q = P(lang, f, de=(f"Soll ich den Notruf {sp} wählen?", f"Notruf {sp} wählen?"),
          en=f"Call the emergency number {sp}?", fr=f"J'appelle le numéro d'urgence {sp} ?",
                                                 es=(f"¿Llamo al número de emergencia {sp}?", f"¿Llamo al {sp}?"))

    def go():
        if DRY:
            return None
        try:
            call(SESSION, *EMERGENCY_CALLS, "CallEmergencyContact", GLib.Variant("(s)", (number,)), timeout=15000)
        except GLib.Error:
            # Calls does not take it as an emergency number: an ordinary call still reaches it
            if dial(number, f, lang) is not None:
                return P(lang, f, de=(f"Der Notruf ging nicht raus. Bitte wählen Sie selbst die {sp}.",
                                      f"Der Notruf ging nicht raus. Wähl bitte selbst die {sp}."),
                         en=f"The emergency call failed. Please dial {sp} yourself.",
                         fr=f"L'appel d'urgence a échoué. Composez vous-même le {sp}.",
                         es=(f"La llamada de emergencia ha fallado. Marque usted mismo el {sp}, por favor.",
                     f"La llamada de emergencia ha fallado. Marca tú el {sp}."))
        return None
    return Confirm(q, go)


# --- the phone ringing: answered, declined, hushed or named by voice --------------------------------------------
CALLS_CALL = "org.gnome.Calls.Call"
CALL_INCOMING = 5  # CALLS_CALL_STATE_INCOMING
RING_REJECT = re.compile(r"\b(ablehn\w*|abweis\w*|wegdrück\w*|drück\w* (\w+ )?weg|leg\w* auf|auflegen|nicht (ran|annehmen|abheben)\w*|"
                         r"reject|decline|hang up|refuse\w*|rejette\w*|raccroch\w*|rechaz\w*|cuelga|colgar)\b", re.I)
RING_ACCEPT = re.compile(r"\b(annehm\w*|nimm\w*( \w+){0,2} an|abheb\w*|rangeh\w*|geh\w* ran|ran|accept\w*|answer\w*|pick (it )?up|"
                         r"take it|décroch\w*|répond\w*|contest\w*|cógelo|coge\w*|acept\w*)\b", re.I)
RING_HUSH = re.compile(r"\b(leise\w*|stumm\w*|ruhe|lautlos|silence|mute|quiet|tais-toi|silencieux|silencia\w*|silencio|"
                       r"cállate)\b", re.I)
RING_WHO = re.compile(r"\b(wer (ruft|ist (das|dran))|who('s| is) (calling|it|that)|qui (appelle|est-ce)|quién (llama|es))\b", re.I)


def incoming_call():
    """(object path, name or number) of the call ringing now in Calls; None without one, or without Calls running
    (it is not started for this)."""
    try:
        if call(SESSION, "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "NameHasOwner",
                GLib.Variant("(s)", ("org.gnome.Calls",)))[0] is not True:
            return None
        objs = call(SESSION, "org.gnome.Calls", "/org/gnome/Calls", "org.freedesktop.DBus.ObjectManager",
                    "GetManagedObjects")[0]
    except (GLib.Error, TypeError, IndexError):
        return None
    for path in sorted(objs):
        c = objs[path].get(CALLS_CALL)
        if c and c.get("Inbound") and c.get("State") == CALL_INCOMING:
            return path, (c.get("DisplayName") or "").strip() or c.get("Id") or ""
    return None


def hush_ringing():
    """The button while the phone rings: the ringtone stops (the call goes on ringing on the screen), so the
    microphone hears what to do with it."""
    ring = incoming_call()
    if ring is not None and not DRY:
        with contextlib.suppress(GLib.Error):
            call(SESSION, "org.gnome.Calls", ring[0], CALLS_CALL, "Silence")


def ringing_request(text):
    """(path, caller, what) when the text answers the ringing phone: accept, reject, hush or who; else None."""
    what = "reject" if RING_REJECT.search(text) else "accept" if RING_ACCEPT.search(text) else \
        "hush" if RING_HUSH.search(text) else "who" if RING_WHO.search(text) else None
    ring = incoming_call() if what else None
    return None if ring is None else (*ring, what)


def answer_ringing(ring, f, lang, rnd):
    """Accept, decline or hush the ringing call without a word, or name who is calling."""
    path, who, what = ring
    if what == "who":
        if "calls" not in ACCESS:
            return no_access("calls", f, lang)
        name = who if not re.fullmatch(r"[\d\s+()/-]+", who or "") else digits(who, lang)
        return P(lang, f, de=f"{name} ruft an." if name else "Eine unterdrückte Nummer.",
                 en=f"{name} is calling." if name else "A withheld number.",
                 fr=f"{name} vous appelle." if name else "Un numéro masqué.",
                 es=f"Te llama {name}." if name else "Un número oculto.")
    rnd.silent = True
    if not DRY:
        call(SESSION, "org.gnome.Calls", path, CALLS_CALL, {"accept": "Accept", "reject": "Hangup", "hush": "Silence"}[what])
    return P(lang, f, de={"accept": "Angenommen.", "reject": "Abgelehnt.", "hush": "Leise."}[what],
             en={"accept": "Answered.", "reject": "Declined.", "hush": "Silenced."}[what],
             fr={"accept": "Décroché.", "reject": "Refusé.", "hush": "Silence."}[what],
             es={"accept": "Contestada.", "reject": "Rechazada.", "hush": "Silenciada."}[what])


# --- mail and SMS: read out, confirmed, then sent ------------------------------------------------------------
GOA = ("org.gnome.OnlineAccounts", "/org/gnome/OnlineAccounts")
GOA_IF = "org.gnome.OnlineAccounts."
CHATTY = ("sm.puri.Chatty", "/sm/puri/Chatty")
SENT = re.compile(r"^(inbox[./])?(sent|sent items|sent messages|sent mail|gesendet|gesendete (objekte|elemente|nachrichten)|"
                  r"envoy[ée]s|[ée]l[ée]ments envoy[ée]s|messages envoy[ée]s|enviados|elementos enviados|mensajes enviados)$",
                  re.I)
MAIL_TIMEOUT = 20  # seconds for each step with the mail server
WHAT_SENT = {"email": {"de": "Mail", "en": "Email", "fr": "Mail",
                                                    "es": "Correo"}, "message": {"de": "SMS", "en": "Text", "fr": "SMS", "es": "SMS"}}


class NotSent(Exception):
    """A mail or SMS that did not go out; args[0] says why: account, login, refused, network, chatty, modem or sms."""


def mail_account(need="Smtp"):
    """The first online account that sends (need "Smtp") or receives ("Imap") mail, its Account and Mail
    properties in one dict with 'path' and 'oauth2' (it signs in with a token, not a password); None without."""
    objs = call(SESSION, *GOA, "org.freedesktop.DBus.ObjectManager", "GetManagedObjects")[0]
    for path in sorted(objs):
        ifaces = objs[path]
        acc, mail = ifaces.get(GOA_IF + "Account"), ifaces.get(GOA_IF + "Mail")
        if acc and mail and not acc.get("MailDisabled") and mail.get(need + "Supported") and mail.get("EmailAddress"):
            return {**acc, **mail, "path": path, "oauth2": GOA_IF + "OAuth2Based" in ifaces}
    return None


def mail_secret(acc, kind):
    """("xoauth2", token) or ("password", password) for kind 'smtp' or 'imap', from GNOME Online Accounts."""
    call(SESSION, GOA[0], acc["path"], GOA_IF + "Account", "EnsureCredentials", timeout=MAIL_TIMEOUT * 1000)
    if acc["oauth2"]:
        return "xoauth2", call(SESSION, GOA[0], acc["path"], GOA_IF + "OAuth2Based", "GetAccessToken")[0]
    return "password", call(SESSION, GOA[0], acc["path"], GOA_IF + "PasswordBased", "GetPassword",
                            GLib.Variant("(s)", (kind + "-password",)))[0]


def xoauth2(user, token):
    return f"user={user}\x01auth=Bearer {token}\x01\x01"


def host_port(host, use_ssl, use_tls, ports):
    """GOA's 'host' or 'host:port', the port by the kind of connection when it names none."""
    m = re.fullmatch(r"(.+?)(?::(\d+))?", host.strip())
    return m[1], int(m[2]) if m[2] else ports[0 if use_ssl else 1 if use_tls else 2]


def tls_context(accept_errors):
    ctx = ssl.create_default_context()
    if accept_errors:  # set so in the account, for a server with its own certificate
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return ctx


def mail_message(acc, to_name, to_addr, subject, body):
    msg = email.message.EmailMessage()
    msg["From"] = email.utils.formataddr((acc.get("Name") or "", acc["EmailAddress"]))
    msg["To"] = email.utils.formataddr((to_name, to_addr))
    msg["Subject"] = subject
    msg["Date"] = email.utils.formatdate(localtime=True)
    msg["Message-ID"] = email.utils.make_msgid(domain=acc["EmailAddress"].rpartition("@")[2] or None)
    msg.set_content(body)
    return msg


def smtp_send(acc, msg):
    host, port = host_port(acc["SmtpHost"], acc.get("SmtpUseSsl"), acc.get("SmtpUseTls"), (465, 587, 25))
    ctx = tls_context(acc.get("SmtpAcceptSslErrors"))
    s = smtplib.SMTP_SSL(host, port, context=ctx, timeout=MAIL_TIMEOUT) if acc.get("SmtpUseSsl") \
        else smtplib.SMTP(host, port, timeout=MAIL_TIMEOUT)
    with s:
        if acc.get("SmtpUseTls") and not acc.get("SmtpUseSsl"):
            s.starttls(context=ctx)
        if acc.get("SmtpUseAuth", True):
            kind, secret = mail_secret(acc, "smtp")
            user = acc.get("SmtpUserName") or acc["EmailAddress"]
            if kind == "xoauth2":
                s.auth("XOAUTH2", lambda challenge=None: xoauth2(user, secret))
            else:
                s.login(user, secret)
        s.send_message(msg)


def imap_quote(name):
    return '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'


def imap_open(acc):
    """A signed-in IMAP connection of the account, None when it has no IMAP."""
    if not acc.get("ImapSupported") or not acc.get("ImapHost"):
        return None
    host, port = host_port(acc["ImapHost"], acc.get("ImapUseSsl"), acc.get("ImapUseTls"), (993, 143, 143))
    ctx = tls_context(acc.get("ImapAcceptSslErrors"))
    m = imaplib.IMAP4_SSL(host, port, ssl_context=ctx, timeout=MAIL_TIMEOUT) if acc.get("ImapUseSsl") \
        else imaplib.IMAP4(host, port, timeout=MAIL_TIMEOUT)
    try:
        if acc.get("ImapUseTls") and not acc.get("ImapUseSsl"):
            m.starttls(ssl_context=ctx)
        kind, secret = mail_secret(acc, "imap")
        user = acc.get("ImapUserName") or acc["EmailAddress"]
        if kind == "xoauth2":
            m.authenticate("XOAUTH2", lambda _: xoauth2(user, secret).encode())
        else:
            m.login(user, secret)
    except BaseException:
        with contextlib.suppress(Exception):
            m.shutdown()
        raise
    return m


def imap_folders(m):
    """[(name, flags)] of the IMAP LIST answer; names with a literal are left out."""
    typ, data = m.list()
    out = []
    for line in (data or []) if typ == "OK" else []:
        mt = re.match(rb'\((?P<flags>[^)]*)\) (?:"[^"]*"|NIL) (?P<name>.+)$', line) if isinstance(line, bytes) else None
        if not mt:
            continue
        name = mt["name"].decode(errors="replace")
        if len(name) > 1 and name[0] == name[-1] == '"':
            name = re.sub(r'\\(.)', r"\1", name[1:-1])
        out.append((name, mt["flags"].decode(errors="replace")))
    return out


def sent_folder(m):
    """The folder marked \\Sent (RFC 6154), else the first with a usual name for it."""
    folders = imap_folders(m)
    marked = [n for n, flags in folders if re.search(r"\\Sent\b", flags, re.I)]
    return (marked or [n for n, _ in folders if SENT.match(n)] or [None])[0]


def imap_keep(acc, msg):
    """The sent mail into the Sent folder, as a mail program does, so that the mail app shows it. Gmail keeps
    it there itself, so do servers that file what they send: a mail already there is not added again."""
    if acc.get("ProviderType") == "google":
        return
    m = imap_open(acc)
    if m is None:
        return
    try:
        folder = sent_folder(m)
        if folder is None:
            return
        typ, _ = m.select(imap_quote(folder))
        if typ == "OK":
            typ, data = m.search(None, "HEADER", "Message-ID", imap_quote(msg["Message-ID"]))
            if typ == "OK" and data and data[0].split():
                return
        m.append(imap_quote(folder), "(\\Seen)", imaplib.Time2Internaldate(time.time()), msg.as_bytes())
    finally:
        with contextlib.suppress(Exception):
            m.logout()


MAIL_READ_MAX = 2 * 1024 * 1024  # bytes: a bigger mail (attachments) is named, not read
IMAP_ERROR = imaplib.IMAP4.error


def inbox_open():
    """A signed-in IMAP connection with the inbox selected read-only; NotSent("account") without an account
    that receives mail, NotSent("login"/"network") when it fails."""
    try:
        acc = mail_account("Imap")
    except GLib.Error as e:
        raise NotSent("account") from e
    if acc is None:
        raise NotSent("account")
    try:
        m = imap_open(acc)
    except (IMAP_ERROR, GLib.Error) as e:
        raise NotSent("login") from e
    except OSError as e:
        raise NotSent("network") from e
    if m.select("INBOX", readonly=True)[0] != "OK":
        with contextlib.suppress(Exception):
            m.logout()
        raise NotSent("network")
    return m


def unread_mail(limit=5):
    """(count, [(sender, subject, uid)]) of the unread mails in the inbox, the newest first. Read with PEEK
    and the inbox opened read-only: they stay unread."""
    m = inbox_open()
    try:
        typ, data = m.uid("SEARCH", None, "UNSEEN")
        uids = data[0].split() if typ == "OK" and data and data[0] else []
        out = []
        for uid in reversed(uids[-limit:]):
            typ, d = m.uid("FETCH", uid, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT)])")
            head = next((x[1] for x in d or [] if isinstance(x, tuple)), b"") if typ == "OK" else b""
            msg = email.message_from_bytes(head, policy=email.policy.default)
            name, addr = email.utils.parseaddr(str(msg["From"] or ""))
            out.append((name or addr or "?", str(msg["Subject"] or "").strip(), uid))
        return len(uids), out
    finally:
        with contextlib.suppress(Exception):
            m.logout()


def plain_text(msg):
    """The readable text of a mail: its plain part, else its HTML without tags; quoted lines and signatures
    left out, white space folded."""
    part = msg.get_body(preferencelist=("plain", "html"))
    if part is None:
        return ""
    try:
        text = part.get_content()
    except (LookupError, ValueError):
        return ""
    if part.get_content_subtype() == "html":
        text = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", text)
        text = html.unescape(re.sub(r"(?s)<br\s*/?>|</p>", "\n", text))
        text = re.sub(r"(?s)<[^>]+>", " ", text)
    text = re.split(r"\r?\n-- ?\r?\n", text)[0]
    lines = [ln for ln in text.splitlines() if not ln.lstrip().startswith(">")]
    return re.sub(r"\s+", " ", " ".join(lines)).strip()


def mail_texts(uids, chars=240):
    """{uid: the start of its text}, fetched with PEEK: the mails stay unread."""
    m = inbox_open()
    out = {}
    try:
        for uid in uids:
            typ, d = m.uid("FETCH", uid, "(RFC822.SIZE)")
            size = re.search(rb"RFC822\.SIZE (\d+)", d[0] if typ == "OK" and d and isinstance(d[0], bytes) else b"")
            if not size or int(size[1]) > MAIL_READ_MAX:
                continue
            typ, d = m.uid("FETCH", uid, "(BODY.PEEK[])")
            raw = next((x[1] for x in d or [] if isinstance(x, tuple)), None) if typ == "OK" else None
            if raw:
                text = plain_text(email.message_from_bytes(raw, policy=email.policy.default))
                out[uid] = text if len(text) <= chars else text[:chars].rsplit(" ", 1)[0] + " …"
        return out
    finally:
        with contextlib.suppress(Exception):
            m.logout()


def send_mail(to_name, to_addr, subject, body):
    try:
        acc = mail_account()
    except GLib.Error as e:
        raise NotSent("account") from e
    if acc is None:
        raise NotSent("account")
    msg = mail_message(acc, to_name, to_addr, subject, body)
    try:
        smtp_send(acc, msg)
    except (smtplib.SMTPAuthenticationError, GLib.Error) as e:
        raise NotSent("login") from e
    except (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused, smtplib.SMTPDataError) as e:
        raise NotSent("refused") from e
    except (OSError, smtplib.SMTPException) as e:
        raise NotSent("network") from e
    try:
        imap_keep(acc, msg)
    except Exception as e:  # sent is sent: only the copy in the Sent folder is missing
        log({"error": "sent folder: " + type(e).__name__})


# Chatty's answers that are its own: no modem to send with; not this program (its AppArmor profile is not
# plinius.ai) or not one number, which end as an SMS not sent
CHATTY_ERRORS = {"org.plinius.Chatty1.Error.NoModem": "modem", "org.plinius.Chatty1.Error.NotAllowed": "sms",
                 "org.freedesktop.DBus.Error.InvalidArgs": "sms"}


def send_sms(number, text):
    """Chatty (chatty-plinius 0003, org.plinius.Chatty1.SendSms, for this program's AppArmor profile only) sends it as
    one typed there, so it is in its history. Only a Chatty that runs: just started, it has no modem yet."""
    if not call(SESSION, "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "NameHasOwner",
                GLib.Variant("(s)", (CHATTY[0],)))[0]:
        raise NotSent("chatty")
    try:
        call(SESSION, *CHATTY, "org.plinius.Chatty1", "SendSms", GLib.Variant("(ss)", (number, text)))
    except GLib.Error as e:
        why = Gio.DBusError.get_remote_error(e)
        log({"error": "sms: " + (why or "failed")})
        raise NotSent(CHATTY_ERRORS.get(why, "chatty")) from e


def not_sent(why, cat, f, lang):
    w = WHAT_SENT[cat]
    return {
        "account": P(lang, f, de="Es ist kein Mail-Konto eingerichtet. Das geht in den Einstellungen unter Online-Konten.",
                     en="There is no mail account. You can add one in Settings under Online Accounts.",
                     fr="Aucun compte mail n'est configuré. Ajoutez-en un dans Paramètres, Comptes en ligne.",
                     es="No hay ninguna cuenta de correo. Puede añadir una en Ajustes, Cuentas en línea."),
        "login": P(lang, f, de="Das Mail-Konto lässt mich nicht rein. Die Mail ist nicht gesendet.",
                   en="The mail account won't let me sign in. The email was not sent.",
                   fr="Le compte mail refuse la connexion. Le mail n'est pas parti.",
                   es="La cuenta de correo no me deja iniciar sesión. El correo no se ha enviado."),
        "refused": P(lang, f, de="Der Mail-Server hat die Mail abgelehnt.", en="The mail server refused the email.",
                     fr="Le serveur a refusé le mail.", es="El servidor de correo ha rechazado el mensaje."),
        "network": P(lang, f, de="Der Mail-Server ist nicht erreichbar. Die Mail ist nicht gesendet.",
                     en="I can't reach the mail server. The email was not sent.",
                     fr="Le serveur mail est injoignable. Le mail n'est pas parti.",
                     es="No llego al servidor de correo. El correo no se ha enviado."),
        "chatty": P(lang, f, de="Die Nachrichten-App läuft nicht. Die SMS ist nicht gesendet.",
                    en="The Chats app isn't running. The text was not sent.",
                    fr="L'application Chats ne tourne pas. Le SMS n'est pas parti.",
                    es="La aplicación Chats no está abierta. El SMS no se ha enviado."),
        "modem": P(lang, f, de="Ohne Mobilfunk geht keine SMS raus. Die SMS ist nicht gesendet.",
                   en="There's no mobile network to send with. The text was not sent.",
                   fr="Pas de réseau mobile pour l'envoyer. Le SMS n'est pas parti.",
                   es="No hay red móvil para enviarlo. El SMS no se ha enviado."),
    }.get(why) or P(lang, f, de=f"Die {w['de']} ist nicht gesendet.", en=f"The {w['en'].lower()} was not sent.",
                    fr=f"Le {w['fr']} n'est pas parti.",
                    es=f"El {w['es'].lower() if w['es'] != 'SMS' else 'SMS'} no se ha enviado.")


def send_confirm(cat, who, to, subject, body, f, lang):
    """Read out what goes to whom; "ja" sends it."""
    w = WHAT_SENT[cat]
    if cat == "email":
        q = P(lang, f, de=(f"Mail an {who}, Betreff {subject}: „{body}“ Soll ich sie senden?",
                           f"Mail an {who}, Betreff {subject}: „{body}“ Senden?"),
              en=f"Email to {who}, subject {subject}: “{body}” Send it?",
              fr=f"Mail à {who}, objet {subject} : « {body} » Je l'envoie ?",
              es=(f"Correo a {who}, asunto {subject}: «{body}». ¿Lo envío?",
                     f"Correo a {who}, asunto {subject}: «{body}». ¿Enviar?"))
    else:
        q = P(lang, f, de=(f"SMS an {who}: „{body}“ Soll ich sie senden?", f"SMS an {who}: „{body}“ Senden?"),
              en=f"Text to {who}: “{body}” Send it?", fr=f"SMS à {who} : « {body} » Je l'envoie ?",
                                                      es=(f"SMS a {who}: «{body}». ¿Lo envío?", f"SMS a {who}: «{body}». ¿Enviar?"))

    def go():
        if DRY:
            return None
        try:
            if cat == "email":
                send_mail(who, to, subject, body)
            else:
                send_sms(to, body)
        except NotSent as e:
            return not_sent(e.args[0], cat, f, lang)
        if cat == "email":
            return P(lang, f, de=("Die Mail ist gesendet.", "Mail ist raus."), en="Email sent.", fr="Mail envoyé.",
                                                                                                 es=("El correo se ha enviado.", "Correo enviado."))
        return P(lang, f, de=("Die SMS ist unterwegs.", "SMS ist unterwegs."), en="Your text is on its way.",
                 fr="Le SMS est parti.", es=("El SMS está en camino.", "SMS enviado."))
    return Confirm(q, go)


def send_to(cat, c, subject, body, f, lang, rnd):
    """Mail: the contact's preferred (else first) address. SMS: a mobile number; several ask which."""
    who, fields = c
    if cat == "email":
        addrs = [(t, v.strip()) for n, t, v in fields if n == "EMAIL" and v.strip()]
        if not addrs:
            return P(lang, f, de=f"Bei {who} ist keine Mail-Adresse eingetragen.", en=f"{who} has no email address saved.",
                     fr=f"{who} n'a pas d'adresse mail.", es=f"{who} no tiene ninguna dirección de correo guardada.")
        pref = [v for t, v in addrs if "PREF" in t.split(",")]
        return send_confirm(cat, who, (pref or [addrs[0][1]])[0], subject, body, f, lang)
    nums = numbers_of(fields)
    nums = [n for n in nums if "mobile" in kind_parts(n[0])] or nums
    if not nums:
        return P(lang, f, de=f"Bei {who} ist keine Nummer eingetragen.", en=f"{who} has no number saved.",
                 fr=f"{who} n'a pas de numéro.", es=f"{who} no tiene ningún número guardado.")
    if len(nums) == 1:
        return send_confirm(cat, who, nums[0][1], subject, body, f, lang)
    remember(rnd, "numbers", nums, lang, listen=FOLLOW_ASK,
             resume=lambda n, r: send_confirm(cat, who, n[1], subject, body, f, lang))
    lst = name_numbers(nums, lang, {"de": " oder ", "en": " or ", "fr": " ou ", "es": " o "})
    return P(lang, f, de=f"{who} hat {len(nums)} Nummern. Welche: {lst}?",
             en=f"{who} has {len(nums)} numbers. Which one: {lst}?",
             fr=f"{who} a {len(nums)} numéros. Lequel : {lst} ?",
             es=f"{who} tiene {len(nums)} números. ¿Cuál: {lst}?")


def do_send(cat, text, f, lang, rnd):
    raw = llm(S2[cat], text, G2[cat], 160)
    parts = [p.strip() for p in raw.split(" | ")]
    if cat == "email":
        to, subject, body = (parts + ["", ""])[:2] + [" | ".join(parts[2:])]
    else:
        to, subject, body = parts[0], "", " | ".join(parts[1:])
    rnd.raw2 = cat
    if not body or not to:
        return P(lang, f, de=("An wen, und was soll drinstehen?", "An wen, und was soll drinstehen?"),
                 en="To whom, and what should it say?", fr="À qui, et que dois-je écrire ?",
                                                        es="¿A quién, y qué escribo?")
    number = re.sub(r"[^\d+]", "", to)
    if cat == "message" and len(number) >= 3 and len(number) >= len(re.sub(r"\s", "", to)) - 2:
        return send_confirm(cat, digits(number, lang), number, subject, body, f, lang)
    c = pick_contact(to, f, lang, rnd, lambda c, r: send_to(cat, c, subject, body, f, lang, r))
    return c if isinstance(c, str) else send_to(cat, c, subject, body, f, lang, rnd)


# --- calendar -----------------------------------------------------------------------------------------------
NUM = {"ein": 1, "eins": 1, "eine": 1, "zwei": 2, "drei": 3, "vier": 4, "fünf": 5, "sechs": 6, "sieben": 7, "acht": 8,
       "neun": 9, "zehn": 10, "elf": 11, "zwölf": 12, "dreizehn": 13, "vierzehn": 14, "fünfzehn": 15, "sechzehn": 16,
       "siebzehn": 17, "achtzehn": 18, "neunzehn": 19, "zwanzig": 20, "einundzwanzig": 21, "zweiundzwanzig": 22,
       "dreiundzwanzig": 23, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
       "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "noon": 12, "un": 1, "une": 1, "deux": 2, "trois": 3,
       "quatre": 4, "cinq": 5, "sept": 7, "huit": 8, "neuf": 9, "dix": 10, "onze": 11, "douze": 12, "midi": 12, "minuit": 0,
       "uno": 1, "una": 1, "dos": 2, "tres": 3, "cuatro": 4, "cinco": 5, "seis": 6, "siete": 7, "ocho": 8, "nueve": 9,
       "diez": 10, "once": 11, "doce": 12, "trece": 13, "catorce": 14, "quince": 15, "dieciséis": 16, "diecisiete": 17,
       "dieciocho": 18, "diecinueve": 19, "veinte": 20, "veintiuno": 21, "veintidós": 22, "veintitrés": 23,
       "veinticinco": 25, "treinta": 30, "cuarenta": 40, "cincuenta": 50, "mediodía": 12, "medianoche": 0}
WEEKDAYS = [r"montag|monday|lundi|lunes", r"dienstag|tuesday|mardi|martes", r"mittwoch|wednesday|mercredi|mi[ée]rcoles",
            r"donnerstag|thursday|jeudi|jueves", r"freitag|friday|vendredi|viernes", r"samstag|sonnabend|saturday|samedi|s[áa]bado",
            r"sonntag|sunday|dimanche|domingo"]


def num(w):
    return int(w) if w.isdigit() else NUM.get(w.lower())


# German numbers as Parakeet writes them out ("viertausendvier", "vierundzwanzigsten"), folded
DE_UNITS = {"null": 0, "ein": 1, "eins": 1, "eine": 1, "zwei": 2, "zwo": 2, "drei": 3, "vier": 4, "funf": 5, "sechs": 6,
            "sieben": 7, "acht": 8, "neun": 9, "zehn": 10, "elf": 11, "zwolf": 12, "dreizehn": 13, "vierzehn": 14,
            "funfzehn": 15, "sechzehn": 16, "siebzehn": 17, "achtzehn": 18, "neunzehn": 19}
DE_TENS = {"zwanzig": 20, "dreissig": 30, "vierzig": 40, "funfzig": 50, "sechzig": 60, "siebzig": 70, "achtzig": 80,
           "neunzig": 90}
DE_ORDINAL_STEM = {"er": 1, "ers": 1, "drit": 3, "sieb": 7, "ach": 8}  # "ersten", "dritten", "siebten", "achten"


def de_number(w):
    """A German cardinal written as one word, 0 to 999999 ("einundzwanzig", "viertausendvier"); None else."""
    w = fold(w.replace("ß", "ss"))
    if w in DE_UNITS:
        return DE_UNITS[w]
    if w in DE_TENS:
        return DE_TENS[w]
    for word, factor in (("tausend", 1000), ("hundert", 100)):
        head, sep, rest = w.partition(word)
        if sep:
            h = 1 if head in ("", "ein") else de_number(head)
            r = 0 if rest == "" else de_number(rest[3:] if rest.startswith("und") else rest)
            if h is None or r is None or h >= factor or r >= factor or (factor == 1000 and h >= 1000):
                return None
            return h * factor + r
    unit, sep, tens = w.partition("und")
    if sep and unit in DE_UNITS and 1 <= DE_UNITS[unit] <= 9 and tens in DE_TENS:
        return DE_UNITS[unit] + DE_TENS[tens]
    return None


def de_ordinal(w):
    """A German ordinal word ("ersten", "vierundzwanzigste", "dritten") as its number; None else."""
    w = fold(w.replace("ß", "ss"))
    for suffix in ("sten", "ster", "stem", "stes", "ste", "ten", "ter", "tem", "tes", "te"):
        if w.endswith(suffix) and len(w) > len(suffix):
            stem = w[:-len(suffix)]
            n = DE_ORDINAL_STEM.get(stem)
            if n is None and stem not in DE_ORDINAL_STEM:
                n = de_number(stem)
            if n is not None:
                return n
    return None


def spoken_digits(s):
    """German numbers written out, one word or several ("vier tausend vier"), as digits: "CT 4004" from
    "CT Viertausendvier"."""
    tokens = re.split(r"(\W+)", s)  # words at the even places, what is between them at the odd ones
    out, i = [], 0
    while i < len(tokens):
        hit = None
        if i % 2 == 0:
            for j in range(min(len(tokens) - 1, i + 8), i - 1, -2):  # the longest run of words that is one number
                if any(sep.strip() not in ("", "-") for sep in tokens[i + 1:j:2]):
                    continue
                joined = "".join(tokens[i:j + 1:2])
                n = None if not joined or joined.isdigit() else de_number(joined)
                if n is not None:
                    hit = j, n
                    break
        if hit:
            out.append(str(hit[1]))
            i = hit[0] + 1
        else:
            out.append(tokens[i])
            i += 1
    return "".join(out)


COUNT_WORD = {"einer": 1, "einem": 1, "a": 1, "one": 1, "une": 1, "una": 1, "un": 1}
MONTH_NUM = {fold(name): i + 1 for names in MONTHS.values() for i, name in enumerate(names)}
MONTH_RX = "|".join(sorted(MONTH_NUM, key=len, reverse=True))
DAY_RX = r"(\d{1,2})(?:\.|st|nd|rd|th|er|re|e|º)?|([a-z]+)"  # "24.", "24th", "1er", "vierundzwanzigsten"


def date_in_year(day, month, year, today):
    """The date, in the year said or the next time it comes; None when there is no such day."""
    try:
        d = datetime.date(year or today.year, month, day)
    except ValueError:
        return None
    if year is None and d < today:
        d = d.replace(year=today.year + 1)
    return d


def explicit_date(t, today):
    """A date said with its day: "24.12.", "24. Dezember", "am vierundzwanzigsten Dezember", "December 24th",
    "le 24 décembre", "el 24 de diciembre", or the day alone ("am 24.", "am dritten": this month or the next)."""
    ft = fold(t.replace("ß", "ss"))
    for m in re.finditer(r"\b(\d{1,2})\.\s?(\d{1,2})\.(\d{4}|\d{2}(?!\d))?|\b(\d{1,2})\.(\d{1,2})\b(?!\s*uhr)", ft):
        day, month = (int(m.group(1)), int(m.group(2))) if m.group(1) else (int(m.group(4)), int(m.group(5)))
        year = m.group(3) and int(m.group(3)) + (2000 if len(m.group(3)) == 2 else 0)
        d = date_in_year(day, month, year, today) if 1 <= month <= 12 else None  # "um 10.30" is no date
        if d:
            return d
    found = [(m.group(1), m.group(2), m.group(3), m.group(4)) for m in re.finditer(
        r"\b(?:" + DAY_RX + r")\s+(?:de\s+|of\s+)?(" + MONTH_RX + r")\b(?:\s+(?:de\s+)?(\d{4}))?", ft)]
    found += [(m.group(2), m.group(3), m.group(1), m.group(4)) for m in re.finditer(
        r"\b(" + MONTH_RX + r")\s+(?:the\s+)?(?:" + DAY_RX + r")\b(?:,?\s+(\d{4}))?", ft)]
    named = False
    for digits, word, month, year in found:
        day = int(digits) if digits else de_ordinal(word)
        named = named or bool(day)
        d = day and date_in_year(day, MONTH_NUM[month], int(year) if year else None, today)
        if d:
            return d
    if named:
        return None  # "am 30. Februar": no such day, and not the 30th of this month either
    for m in re.finditer(r"\b(?:am|on the|le|el)\s+(?:(\d{1,2})(?:\.|st|nd|rd|th|er)(?!\d)|([a-z]+)\b)|"
                         r"\b(?:le|el)\s+(\d{1,2})\b(?![.:h]\d)", ft):
        day = int(m.group(1) or m.group(3)) if m.group(1) or m.group(3) else de_ordinal(m.group(2))
        if not day or not 1 <= day <= 31:
            continue
        for k in range(3):  # this month, or the next one that has the day
            first = (today.replace(day=1) + datetime.timedelta(days=32 * k)).replace(day=1)
            d = date_in_year(day, first.month, first.year, today) if k or day >= today.day else None
            if d is not None and d >= today:
                return d
    return None


WEEK_AFTER_NEXT = re.compile(r"\bübernächste[nrs]?\s+woche\b|\bweek after next\b")
NEXT_WEEK = re.compile(r"\b(nächste[nrs]?|kommende[nrs]?|folgende[nrs]?)\s+woche\b|\bnext week\b|\b(the )?coming week\b|"
                       r"\bsemaine (prochaine|qui vient)\b|\bprochaine semaine\b|\bpróxima semana\b|"
                       r"\bsemana (que viene|próxima|siguiente)\b")
THIS_WEEK = re.compile(r"\b(diese[nrs]?|laufende[nrs]?)\s+woche\b|\bthis week\b|\bcette semaine\b|\besta semana\b")
NEXT_WEEKEND = re.compile(r"\b(nächste[ns]?|kommende[ns]?)\s+wochenende\b|\bnext weekend\b|\bweek-end prochain\b|"
                          r"\bprochain week-end\b|\bpróximo fin de semana\b|\bfin de semana que viene\b")
THIS_MONTH = re.compile(r"\b(diese[nrs]?|laufende[nrs]?)\s+monat\b|\bthis month\b|\bce mois(-ci)?\b|\beste mes\b")
NEXT_MONTH = re.compile(r"\b(nächste[nrs]?|kommende[nrs]?|folgende[nrs]?)\s+monat\b|\bnext month\b|\bmois prochain\b|"
                        r"\bpróximo mes\b|\bmes (que viene|próximo|siguiente)\b")
MONTH_AFTER_NEXT = re.compile(r"\bübernächste[nrs]?\s+monat\b|\bmonth after next\b")
# "die nächsten drei Tage", "in den kommenden zwei Wochen", "the next 5 days", "les 3 prochains jours"
NEXT_DAYS = re.compile(r"\b(?:nächsten|kommenden|next|coming|próximos|siguientes)\s+(\w+)\s+(tage?n?|days|jours|d[ií]as|"
                       r"wochen|weeks|semaines|semanas)\b|\bles\s+(\w+)\s+prochain(?:e?s)\s+(jours|semaines)\b")
UNTIL_DAY = re.compile(r"\b(?:bis(?:\s+(?:zum|zur|am|einschließlich))?|until|till|through|jusqu'(?:à|au)|hasta(?:\s+el)?)\s+(.+)$")
MONTH_END = re.compile(r"\b(monatsende|ende (des|dieses) monats|end of (the|this) month|fin du mois|fin de mes)\b")
WEEK_END = re.compile(r"\b(ende der woche|end of (the|this) week|fin de (la|cette) semaine)\b")


LOCALE_SCHEMA = "org.gnome.system.locale"
WEEK_FIRST = {}  # formats locale -> the day its weeks start on


def formats_locale():
    """The locale of Settings › Region › Formats (empty there: the language's), as the session's LC_TIME."""
    source = Gio.SettingsSchemaSource.get_default()
    region = gset(LOCALE_SCHEMA, "region") if source is not None and source.lookup(LOCALE_SCHEMA, True) else ""
    return region or os.environ.get("LC_ALL") or os.environ.get("LC_TIME") or os.environ.get("LANG") or "C"


def locale_week(name):
    """glibc's first_weekday and week-1stday of a locale ("2", "19971130"); None when it is not installed."""
    try:
        out = subprocess.run(["locale", "-k", "first_weekday", "week-1stday"], capture_output=True, text=True,
                             timeout=5, env=dict(os.environ, LC_ALL=name))
    except (OSError, subprocess.SubprocessError):
        return None
    values = dict(re.findall(r"^([\w-]+)=(\S+)$", out.stdout, re.M))
    if out.returncode or out.stderr.strip() or not {"first_weekday", "week-1stday"} <= values.keys():
        return None
    return values["first_weekday"], values["week-1stday"]


def first_weekday():
    """The day a week starts on, 0 Monday to 6 Sunday, by the Formats (de_DE Monday, en_US Sunday): GNOME's
    calendars count so. Monday when the locale gives none (C, not installed)."""
    name = formats_locale()
    if name not in WEEK_FIRST:
        week = locale_week(name) if name.split(".")[0] not in ("C", "POSIX") else None
        try:
            base = datetime.datetime.strptime(week[1], "%Y%m%d").date()
            WEEK_FIRST[name] = (base.weekday() + int(week[0]) - 1) % 7
        except (TypeError, ValueError):
            WEEK_FIRST[name] = 0
    return WEEK_FIRST[name]


def week_start(today, k=0):
    """The first day of this week (k 0), the next (1), the one after (2), the week starting on first_weekday()
    (Monday to Sunday in Germany, Sunday to Saturday in the US)."""
    back = (today.weekday() - first_weekday()) % 7
    return today - datetime.timedelta(back) + datetime.timedelta(7 * k)


def week_rest(today):
    """What is left of this week, today included."""
    return today, (week_start(today, 1) - today).days


def month_span(year, month, today):
    """(first day, days) of a month; of the running one only what is left of it."""
    first = max(datetime.date(year, month, 1), today)
    return first, (datetime.date(year + month // 12, month % 12 + 1, 1) - first).days


def month_ahead(today, k):
    m = today.month - 1 + k
    return month_span(today.year + m // 12, m % 12 + 1, today)


def parse_span(t, today):
    """A span of several days: weeks (first_weekday() on), months, "die nächsten drei Tage"; a weekday with its
    week ("Montag nächste Woche") is that one day. None else."""
    week = 2 if WEEK_AFTER_NEXT.search(t) else 1 if NEXT_WEEK.search(t) else 0 if THIS_WEEK.search(t) else None
    if week is not None:
        for i, rx in enumerate(WEEKDAYS):
            if re.search(rx, t):
                return week_start(today, week) + datetime.timedelta((i - first_weekday()) % 7), 1
        return week_rest(today) if week == 0 else (week_start(today, week), 7)
    sat = today + datetime.timedelta((5 - today.weekday()) % 7)
    if NEXT_WEEKEND.search(t):  # on a weekday the coming one, on a weekend the one after
        return (sat + datetime.timedelta(7) if today.weekday() >= 5 else sat), 2
    if re.search(r"wochenende|weekend|week-end|fin de semana", t):
        return (today, 7 - today.weekday()) if today.weekday() >= 5 else (sat, 2)
    for k, rx in ((2, MONTH_AFTER_NEXT), (1, NEXT_MONTH), (0, THIS_MONTH)):
        if rx.search(t):
            return month_ahead(today, k)
    m = NEXT_DAYS.search(t)
    if m:
        word, unit = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
        n = COUNT_WORD.get(word) or num(word) or de_number(word)
        if n and n <= 366:
            return today, n * (7 if unit[0] in "ws" else 1)
    m = re.search(r"\b(?:im|in|en|for|during|au mois de)\s+(" + MONTH_RX + r")\b", fold(t.replace("ß", "ss")))
    if m:  # "im Januar", "in March", "en janvier": the whole month, the next time it comes
        month = MONTH_NUM[m.group(1)]
        return month_span(today.year + (month < today.month), month, today)
    return None


def parse_day(s, today):
    """(first day, days) for a spoken time span; None if no day words."""
    t = s.lower()
    m = UNTIL_DAY.search(t)
    if m:  # "bis Freitag", "von Montag bis Mittwoch", "bis Ende des Monats"
        rest, before = m.group(1), t[:m.start()]
        end = month_ahead(today, 0) if MONTH_END.search(rest) else \
            week_rest(today) if WEEK_END.search(rest) else \
            parse_day(rest, today) or parse_day("am " + rest, today)  # "bis zum 20."
        start = parse_day(before, today) if before.strip() else None
        first = start[0] if start else today
        if end and end[0] + datetime.timedelta(end[1] - 1) >= first:
            return first, (end[0] - first).days + end[1]
    span = parse_span(t, today)
    if span:
        return span
    if re.search(r"übermorgen|day after tomorrow|après-demain|pasado mañana", t):
        return today + datetime.timedelta(2), 1
    if re.search(r"heute|today|tonight|aujourd'hui|ce soir|\bhoy\b|esta (mañana|tarde|noche)", t):
        return today, 1
    if re.search(r"\bmorgen\b|tomorrow|demain", t) and not re.search(r"heute morgen|this morning", t) or \
            re.search(r"\bmañana\b", re.sub(r"(de|por) la mañana", "", t)):
        return today + datetime.timedelta(1), 1
    d = explicit_date(t, today)
    if d is not None:
        return d, 1
    m = re.search(r"\b(?:in|dans|dentro de|en)\s+(\w+)\s+(tag|tagen|woche|wochen|days?|weeks?|jours?|semaines?|"
                  r"d[ií]as?|semanas?)\b", t)
    if m:  # "in drei Tagen", "in einer Woche", "dans 2 semaines", "dentro de tres días"
        n = COUNT_WORD.get(m.group(1)) or num(m.group(1)) or de_number(m.group(1))
        if n:
            return today + datetime.timedelta(n * (7 if re.match(r"w|s", m.group(2)) else 1)), 1
    for i, rx in enumerate(WEEKDAYS):
        if re.search(rx, t):
            delta = (i - today.weekday()) % 7
            if delta == 0 and re.search(r"nächst|next|prochain|próximo|que viene", t):
                delta = 7
            if re.search(r"übernächst", t):  # "übernächsten Freitag": the one after the coming one
                delta += 7
            return today + datetime.timedelta(delta), 1
    return None


def parse_clock(s):
    t = s.lower()
    hw = r"(\d{1,2}|[a-zäöüéáíóúñ]+)"
    m = re.search(r"halb " + hw, t)
    es = re.search(r"\b(?:las?|sobre las?|hacia las?)\s+" + hw + r"\s+(y media|y cuarto|menos cuarto|y (\d{1,2}|[a-záéíóúñ]+))\b", t)
    if m and num(m.group(1)) is not None:
        h, mi = (num(m.group(1)) - 1) % 24, 30
    elif es and num(es.group(1)) is not None and (es.group(3) is None or num(es.group(3)) is not None):
        h = num(es.group(1))  # "a las siete y media", "a las ocho menos cuarto", "a las nueve y diez"
        h, mi = ((h - 1) % 24, 45) if es.group(2) == "menos cuarto" else \
            (h, {"y media": 30, "y cuarto": 15}.get(es.group(2)) or min(num(es.group(3) or "0"), 59))
    else:
        m = re.search(r"viertel (nach|vor) " + hw, t)
        if m and num(m.group(2)) is not None:
            h, mi = (num(m.group(2)) if m.group(1) == "nach" else num(m.group(2)) - 1) % 24, 15 if m.group(1) == "nach" else 45
        else:
            m = (re.search(r"\b(\d{1,2})[:h](\d\d)\b", t) or
                 re.search(r"\b(?:um|at|à|gegen|ab|a las?|sobre las?|hacia las?)\s+" + hw + r"(?:\s*(?:uhr|h|heures?|o'clock))?(?:\s+(\d{1,2}|[a-z]+))?", t) or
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
    if re.search(r"\bpm\b|nachmittag|abend|evening|afternoon|soir|de la tarde|por la tarde", t) and h < 12 or \
            re.search(r"(de|por) la noche", t) and 7 <= h < 12:
        h += 12
    elif 1 <= h <= 6 and not re.search(r"\bam\b|früh|morgens|morning|matin|nacht|night|(de|por) la mañana|madrugada|"
                                       r"(de|por) la noche", t):
        h += 12
    return h % 24, mi


def calendars():
    for src in REG.list_enabled(EDataServer.SOURCE_EXTENSION_CALENDAR):
        try:
            yield src, client_for(src, "cal")
        except GLib.Error:
            continue


# comp: the event's iCal component (of the one instance for a series, with its RECURRENCE-ID), client: its calendar
Event = collections.namedtuple("Event", "start allday summary end location note comp client",
                               defaults=(None, None, None, None, None))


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
        def cb(icomp, istart, iend, *rest, client=client):
            fin = local_time(iend, local, utc) if iend is not None and not iend.is_null_time() else None
            out.append(Event(local_time(istart, local, utc), istart.is_date(), icomp.get_summary() or "?", fin,
                             (icomp.get_location() or "").strip() or None, (icomp.get_description() or "").strip() or None,
                             icomp.clone(), client))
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
        when = {"de": "ganztägig", "en": "all day", "fr": "toute la journée",
                                                    "es": "todo el día"}[lang] if allday else \
            at_clock(st.hour, st.minute, lang)
        parts.append(f"{when} {summ}")
    more = len(evs) - len(parts)
    joiner = {"de": " und ", "en": " and ", "fr": " et ", "es": " y "}[lang]
    s = ", ".join(parts[:-1]) + (joiner if len(parts) > 1 else "") + parts[-1]
    if more > 0:
        s += {"de": f", und {more} weitere", "en": f", and {more} more", "fr": f", et {more} autres",
                                                                         "es": f", y {more} más"}[lang]
    return s


def say_times(evs, lang):
    """When the events are, without their titles: "um 10 Uhr und um 17 Uhr", "ganztägig und um 9 Uhr"."""
    parts = [{"de": "ganztägig", "en": "all day", "fr": "toute la journée", "es": "todo el día"}[lang] if e[1] else
             at_clock(e[0].hour, e[0].minute, lang) for e in evs[:4]]
    joiner = {"de": " und ", "en": " and ", "fr": " et ", "es": " y "}[lang]
    s = ", ".join(parts[:-1]) + (joiner if len(parts) > 1 else "") + parts[-1]
    more = len(evs) - len(parts)
    if more > 0:
        s += {"de": f", und {more} weitere", "en": f", and {more} more", "fr": f", et {more} autres",
                                                                         "es": f", y {more} más"}[lang]
    return s


def vevent(title, start, minutes=60, allday=False):
    def z(d):
        return d.astimezone(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    esc = title.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
    span = ("DTSTART;VALUE=DATE:" + start.strftime("%Y%m%d") + "\r\nDTEND;VALUE=DATE:" +
            (start + datetime.timedelta(days=1)).strftime("%Y%m%d")) if allday else \
        "DTSTART:" + z(start) + "\r\nDTEND:" + z(start + datetime.timedelta(minutes=minutes))
    return ICalGLib.Component.new_from_string(
        "BEGIN:VEVENT\r\nUID:" + str(uuid.uuid4()) + "\r\nDTSTAMP:" + z(datetime.datetime.now().astimezone()) +
        "\r\n" + span + "\r\nSUMMARY:" + esc + "\r\nEND:VEVENT\r\n")


TARGET = re.compile(r"\b(auf|to|à|au|al|para)\s+(?P<to>.+)$", re.I)  # where a move goes: "auf Freitag", "to 3 pm", "al viernes"
DELETE = re.compile(r"\b(lösch\w*|entfern\w*|streich\w*|absag\w*|sag\w* .*\bab|delete|remove|cancel|supprim\w*|"
                    r"annul\w*|borr\w*|bórr\w*|elimin\w*|elimín\w*|cancel\w*|quit\w*)\b", re.I)


def title_fits(title, summary):
    """A word of the spoken title is a word of the event's, or one holds the other ("Zahnarzttermin", "Zahnarzt")."""
    said = {re.sub(r"termine?$", "", w) for w in words_of(title) - STOPWORDS}  # "Arzttermin" -> "arzt"
    said = {w for w in said if len(w) >= 3}
    have = {w for w in words_of(summary) if len(w) >= 3}
    return bool(said & have) or any(len(h) >= 4 and (h in w or w in h) for w in said for h in have if len(w) >= 4)


def find_event(title, day, clock, now):
    """The event a change means, by title and/or start time, on the day said or in the next 60 days; the soonest
    of several. None when nothing fits or nothing was said to tell it."""
    title = "" if title in ("-", None) else title
    if not title and not clock:
        return None
    first = day[0] if day else now.date()
    start = datetime.datetime(first.year, first.month, first.day).astimezone()
    hits = [e for e in events(start, start + datetime.timedelta(days=day[1] if day else 60))
            if (not title or title_fits(title, e.summary)) and
            (not clock or (not e.allday and (e.start.hour, e.start.minute) == clock))]
    return hits[0] if hits else None


def when_words(start, allday, lang, today, bare=False):
    """"morgen um 15 Uhr"; bare drops the article of a named day ("Freitag, 11. Dezember um 10 Uhr")."""
    day = say_day(start.date(), lang, today)
    if bare:
        day = re.sub(r"^(am|on|le|el) ", "", day)
    return day if allday else day + " " + at_clock(start.hour, start.minute, lang)


def moved_start(e, target, today, asked=None):
    """The new start of an event from what was said: a day keeps the time, a time keeps the day; "auf den Tag"
    is the day asked about last (asked)."""
    day, clock = parse_day(target, today), parse_clock(target)
    if not day and asked and DAY_REF.search(target):
        day = asked, 1
    if not day and not clock:
        return None
    d = day[0] if day else e.start.date()
    h, m = (0, 0) if e.allday else clock or (e.start.hour, e.start.minute)
    return datetime.datetime(d.year, d.month, d.day, h, m).astimezone()


def event_apply(e, new_start):
    """Delete (new_start None) or move one event; of a series only this one."""
    comp = e.comp.clone()
    rid = comp.get_recurrenceid()
    rid = rid.as_ical_string() if rid is not None and not rid.is_null_time() else None
    mod = ECal.ObjModType.THIS if rid else ECal.ObjModType.ALL
    if new_start is None:
        e.client.remove_object_sync(comp.get_uid(), rid, mod, ECal.OperationFlags.NONE, None)
        return
    shift = new_start - e.start

    def ical(dt):
        return ICalGLib.Time.new_from_string(
            dt.strftime("%Y%m%d") if e.allday else dt.astimezone(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
    comp.set_dtstart(ical(new_start))
    if e.end is not None and comp.get_first_property(ICalGLib.PropertyKind.DTEND_PROPERTY) is not None:
        comp.set_dtend(ical(e.end + shift))
    e.client.modify_object_sync(comp, mod, ECal.OperationFlags.NONE, None)


def change_event(e, action, target, f, lang, asked=None):
    """Ask before deleting or moving an event ("Zahnarzt morgen um 10 Uhr löschen?"); "ja" does it."""
    today = datetime.date.today()
    s = e.summary
    if action == "delete":
        old = when_words(e.start, e.allday, lang, today)
        q = P(lang, f, de=(f"Soll ich {s} {old} löschen?", f"{s} {old} löschen?"), en=f"Delete {s} {old}?",
              fr=f"Je supprime {s} {old} ?", es=(f"¿Borro {s} {old}?", f"¿Borrar {s} {old}?"))
        new = None
    else:
        new = moved_start(e, target or "", today, asked)
        if new is None:
            return P(lang, f, de=(f"Auf wann soll ich {s} verschieben? Sagen Sie zum Beispiel: auf Freitag um 10 Uhr.",
                                  f"Auf wann soll {s}? Sag zum Beispiel: auf Freitag um 10 Uhr."),
                     en=f"When should {s} move to? Say for example: to Friday at 10 am.",
                     fr=f"À quand dois-je déplacer {s} ? Dites par exemple : à vendredi à 10 h.",
                     es=(f"¿A cuándo muevo {s}? Diga por ejemplo: al viernes a las 10.",
                     f"¿A cuándo muevo {s}? Di por ejemplo: al viernes a las 10."))
        if new == e.start:
            return P(lang, f, de=f"{s} ist schon dann.", en=f"{s} is at that time already.", fr=f"{s} est déjà à ce moment-là.",
                                                                                             es=f"{s} ya es a esa hora.")
        old, to = (when_words(t, e.allday, lang, today, bare=True) for t in (e.start, new))
        q = P(lang, f, de=(f"Soll ich {s} von {old} auf {to} verschieben?", f"{s} von {old} auf {to} verschieben?"),
              en=f"Move {s} from {old} to {to}?", fr=f"Je déplace {s} de {old} à {to} ?",
                                                  es=(f"¿Muevo {s} de {old} a {to}?", f"¿Mover {s} de {old} a {to}?"))

    def go():
        if DRY:
            return None
        try:
            if e.comp is None or e.client is None:
                raise RuntimeError("no calendar entry")
            event_apply(e, new)
        except (GLib.Error, RuntimeError):
            return P(lang, f, de="Das lässt der Kalender nicht zu.", en="The calendar didn't allow that.",
                     fr="Le calendrier ne l'a pas permis.", es="El calendario no lo ha permitido.")
        return None
    return Confirm(q, go)


def do_calendar(text, f, lang, rnd):
    lang = lang if lang in LANGS else home_lang()
    raw = llm(S2["calendar"], text, G2["calendar"], 40)
    p = [x.strip() for x in raw.split("|")] + ["-", "-"]
    action, when, title = p[0], p[1], p[2]
    if action == "add" and (YES_NO.search(text) or QFORM.search(text)) and not ADD.search(text):
        action = "list"  # measured: "habe ich am 4. Januar einen Termin." (no "?") and "Wann ist mein erster
        # Termin morgen?" came as "add"
    if action in ("list", "next"):  # "Wann ist mein nächster Termin?", "Was ist mein erster Termin morgen?"
        action = "next" if NEXT_ONE.search(text) and not HOW_MANY.search(text) else "list"
    rnd.raw2 = action
    now = datetime.datetime.now().astimezone()
    today = now.date()
    asked = asked_day()
    if action in ("move", "delete"):
        m = TARGET.search(text) if action == "move" else None
        before = text[:m.start()] if m else text  # "Verschieb den Zahnarzt morgen | auf 16 Uhr"
        day = parse_day(before, today) if action == "move" else parse_day(when, today) or parse_day(text, today)
        clock = parse_clock(before) if m or action == "delete" else None
        title = "-" if no_title(title) else title  # "Lösch den Termin um 14 Uhr": by its time alone
        # no day said: the one asked about last first ("Was ist am Freitag?" - "Lösch den Zahnarzt")
        e = find_event(title, day, clock, now) if day or not asked else \
            find_event(title, (asked, 1), clock, now) or find_event(title, None, clock, now)
        if e is None:
            return P(lang, f, de=("Ich finde keinen passenden Termin.", "Find keinen passenden Termin."),
                     en="I can't find that appointment.", fr="Je ne trouve pas ce rendez-vous.",
                                                          es="No encuentro esa cita.")
        ref = DAY_REF.search(text) if not m and when == "-" else None  # "Verschieb den Zahnarzt dahin"
        return change_event(e, action, m["to"] if m else ref.group(0) if ref else when, f, lang, asked)
    if action == "add":
        day = parse_day(when, today) or parse_day(text, today)
        clock = parse_clock(when) or parse_clock(text)
        draft = {"title": None if no_title(title) else title, "day": day[0] if day else asked, "clock": clock,
                 "allday": not clock and bool(ALLDAY.search(text))}
        return add_event(draft, f, lang, rnd)
    # the title only when it was said: the model makes one of "Termine" or of nothing
    title = None if no_title(title) or not any(w in fold(text) for w in words_of(title) - NOT_A_TITLE) else title
    # the wider of the model's time words and the sentence's: "Habe ich bis Freitag noch was?" came as "Freitag"
    day = max((d for d in (parse_day(when, today), parse_day(text, today)) if d), key=lambda d: d[1], default=None)
    if action == "next" and day:  # the first (or last) of a span: "Wann fängt morgen mein erster Termin an?"
        return one_of_span(day, title, LAST_ONE.search(text) is not None, f, lang, rnd, now)
    if action == "next" or day is None and title:  # "Wann ist der nächste Zahnarzt?", "Wann ist das Konzert?"
        return next_event(title, f, lang, rnd, now)
    if day is None and PERIOD.search(text):  # a span not understood is asked for, never taken for today
        rnd.listen = FOLLOW_ASK
        month = MONTHS[lang][today.month % 12]
        return P(lang, f, de=(f"Welchen Zeitraum meinen Sie? Zum Beispiel diese Woche, nächste Woche oder im {month}.",
                              f"Welchen Zeitraum meinst du? Zum Beispiel diese Woche, nächste Woche oder im {month}."),
                 en=f"Which period do you mean? For example this week, next week or in {month}.",
                 fr=f"Quelle période ? Par exemple cette semaine, la semaine prochaine ou en {month}.",
                 es=f"¿Qué periodo? Por ejemplo esta semana, la semana que viene o en {month}.")
    return span_answer(text, day or (today, 1), f, lang, rnd, title, when)


def next_event(title, f, lang, rnd, now):
    """The next event (in 30 days), or the next of a title (in a year)."""
    days = 366 if title else 30
    evs = [e for e in events(now, now + datetime.timedelta(days=days)) if (e.start >= now or e.allday) and
           (not title or title_fits(title, e.summary))]
    if not evs and title:
        return P(lang, f, de=(f"In den nächsten zwölf Monaten finde ich nichts zu {title}.",
                              f"In den nächsten zwölf Monaten find ich nichts zu {title}."),
                 en=f"Nothing about {title} in the next twelve months.",
                 fr=f"Rien pour {title} dans les douze prochains mois.",
                 es=f"No encuentro nada de {title} en los próximos doce meses.")
    if not evs:
        return P(lang, f, de="In den nächsten 30 Tagen steht nichts an.", en="Nothing in the next 30 days.",
                 fr="Rien dans les 30 prochains jours.", es="Nada en los próximos 30 días.")
    remember(rnd, "events", evs, lang, said=1)
    return say_one(evs[0], lang)


def say_one(e, lang):
    """"Am Freitag, 18. Dezember um 13:50 Uhr Hausarzt."; "Morgen ganztägig Urlaub."."""
    today = datetime.date.today()
    return f"{upper_first(say_day(e.start.date(), lang, today))} {say_events([e], lang, today)}."


def one_of_span(day, title, last, f, lang, rnd, now):
    """The first (or last) event of a span still to come."""
    start = datetime.datetime(day[0].year, day[0].month, day[0].day).astimezone()
    evs = [e for e in events(start, start + datetime.timedelta(days=day[1])) if (e.start >= now or e.allday) and
           (not title or title_fits(title, e.summary))]
    if not evs:
        return calendar_list(day, f, lang, rnd, keep=lambda e: False, about=title)
    k = len(evs) - 1 if last else 0
    remember(rnd, "events", evs, lang, said=k + 1, day=day)
    LAST.focus = k  # "Und danach?", "Und davor?"
    return say_one(evs[k], lang)


# "Habe ich am Freitag einen Termin?", "ob ich dort was vorhabe": answered "Ja, um 10 Uhr ..." or "Nein, ..."
YES_NO = re.compile(r"^\W*(?:und|also|sag mal|and|so|et|y)?\W*(hab|habe|hast|hat|haben|gibt'?s|gibt|ist|sind|"
                    r"do|does|have|has|got|is|are|any|ai-je|avez-vous|as-tu|est-ce|y a-t-il|j'ai|tengo|tienes|tiene|"
                    r"hay)\b|\b(ob|whether|si)\s+(ich|i|je|j'|tengo|hay)\b", re.I)


ALLDAY = re.compile(r"\b(ganzt[äa]gig\w*|den ganzen tag|all[- ]day|the whole day|toute la journ[ée]e|todo el d[ií]a)\b", re.I)
HOW_MANY = re.compile(r"\b(wie ?viele?|anzahl|how many|combien|cu[áa]nt[oa]s)\b", re.I)
# one event, not a list: "Wann ist mein nächster Termin?", "der erste Termin morgen", "das nächste Mal Training"
NEXT_ONE = re.compile(r"\b(nächste[rnms]?\s+(\w*termin\w*|mal|eintrag)|(erste[rnm]?|letzte[rnm]?)\s+\w*termin\w*|"
                      r"als nächstes|next (meeting|appointment|event|one|time)|what'?s next|"
                      r"(first|last) (meeting|appointment|event)|(prochain|premier|dernier) rendez|prochaine fois|"
                      r"(próxima|siguiente|primera|última) (cita|vez))\b", re.I)
# a span the words name but parse_day does not know: asked for, never taken for today
PERIOD = re.compile(r"\b(woche|wochen|monat|monate|monats|jahr|jahres|week|weeks|month|months|year|semaine|semaines|"
                    r"mois|année|semana|semanas|mes|meses|año)\b", re.I)
FREE = re.compile(r"\b(zeit|frei|free|available|have time|libre|disponible|du temps|tiempo)\b", re.I)  # "Habe ich morgen Zeit?"
REST = re.compile(r"\b(noch|still|left|encore|todavía|aún|quedan?)\b", re.I)  # "Was steht heute noch an?"
_WD = r"(?:montag|dienstag|mittwoch|donnerstag|freitag|samstag|sonntag)?"  # "Freitagabend"
DAY_PARTS = [((5, 12), re.compile(r"\b(" + _WD + r"vormittags?|morgens|heute morgen|morgen früh|this morning|"
                                  r"in the morning|ce matin|le matin|du matin|por la mañana|esta mañana)\b", re.I)),
             ((11, 14), re.compile(r"\b(" + _WD + r"mittags?|at noon|lunchtime|à midi|ce midi|a mediodía|al mediodía)\b",
                                   re.I)),
             ((12, 18), re.compile(r"\b(" + _WD + r"nachmittags?|afternoon|après-midi|por la tarde|esta tarde)\b", re.I)),
             ((17, 24), re.compile(r"\b(" + _WD + r"abends?|heute nacht|tonight|in the evening|this evening|ce soir|"
                                   r"le soir|du soir|por la noche|esta noche)\b", re.I))]
# the day asked about last, in a move's target or a new event: "auf den Tag", "dahin", "that day"
DAY_REF = re.compile(r"\b(an dem tag|an diesem tag|am (selben|gleichen) tag|den tag|diesen tag|dahin|dorthin|da|"
                     r"that day|the same day|then|there|ce jour(-là)?|le même jour|ese día|el mismo día|ahí|allí)\b", re.I)
ADD = re.compile(r"\b(trag\w*|eintrag\w*|einzutragen|notier\w*|anleg\w*|leg\w*|vormerk\w*|add|schedule|put|book|"
                 r"ajout\w*|inscri\w*|notez|cré\w*|planifi\w*|apunt\w*|añad\w*|agend\w*|anot\w*|crea\w*)\b", re.I)


NOT_A_TITLE = {"termin", "eintrag", "etwas", "was", "neuen", "neue", "neuer", "einen", "ein", "eine", "appointment", "event",
               "meeting", "entry", "something", "new", "an", "a", "rendez", "vous", "un", "une", "nouveau", "nouvel",
               "quelque", "chose", "cita", "evento", "una", "nueva", "nuevo", "algo", "-", "termine", "eintrage",
               "appointments", "events", "meetings", "entries", "citas", "eventos", "sachen", "zeit", "frei", "free",
               "time", "plans", "plane", "vor", "nichts", "anything", "rien", "nada", "libre", "mein", "meine", "my",
               "mon", "mes", "mi", "mis", "der", "die", "das", "den", "the", "le", "la", "el", "anzahl", "wieviele",
               "viele", "welche", "alle", "erste", "erster", "ersten", "letzte", "letzter", "letzten", "nachste",
               "nachster", "nachsten", "number", "first", "last", "next", "premier", "dernier", "prochain",
               "primera", "ultima", "proxima", "cuantas"}  # folded: the words of a question, not of a title


def no_title(title):
    """The model's title is only the word for an event ("Trag einen Termin ein" -> "Termin"): none was said."""
    return not (words_of(title or "") - NOT_A_TITLE)


def asked_day():
    """The one day the last calendar answer was about ("Was ist am Freitag?"), while it can be asked about."""
    ctx = context()
    return ctx.day[0] if ctx is not None and ctx.kind == "events" and ctx.day and ctx.day[1] == 1 else None


def add_event(draft, f, lang, rnd):
    """A new event: what is missing of title, day and time is asked for, one at a time (a draft the next words
    answer); then it goes into the local calendar at once and is said back ("Zahnarzt am Freitag um 15 Uhr
    eingetragen."), its day remembered: "Lösch den wieder" or "... den um 15 Uhr" take it back."""
    title, day, clock, allday = draft["title"], draft["day"], draft["clock"], draft["allday"]
    missing = "title" if not title else "day" if not day else "time" if not clock and not allday else None
    if missing:
        remember(rnd, "draft", [draft], lang, listen=FOLLOW_ASK)
        return {"title": P(lang, f, de="Was soll ich eintragen?", en="What should I add?", fr="Qu'est-ce que je note ?",
                           es="¿Qué apunto?"),
                "day": P(lang, f, de="An welchem Tag?", en="On which day?", fr="Quel jour ?", es="¿Qué día?"),
                "time": P(lang, f, de="Um wie viel Uhr? Oder ganztägig?", en="At what time? Or all day?",
                          fr="À quelle heure ? Ou toute la journée ?", es="¿A qué hora? ¿O todo el día?")}[missing]
    today = datetime.date.today()
    h, m = clock or (0, 0)
    start = datetime.datetime(day.year, day.month, day.day, h, m).astimezone()
    ev = vevent(title, start, allday=allday)
    target = REG.ref_source("system-calendar")
    if ev is None or target is None:
        raise RuntimeError("no event or no local calendar")
    if not DRY:
        try:
            client_for(target, "cal").create_object_sync(ev, ECal.OperationFlags.NONE, None)
        except GLib.Error:
            return P(lang, f, de="Das lässt der Kalender nicht zu.", en="The calendar didn't allow that.",
                     fr="Le calendrier ne l'a pas permis.", es="El calendario no lo ha permitido.")
    first = datetime.datetime(day.year, day.month, day.day).astimezone()
    evs = events(first, first + datetime.timedelta(days=1))
    remember(rnd, "events", evs, lang, said=len(evs), day=(day, 1))
    LAST.focus = next((k for k, e in enumerate(evs) if e.summary == title and e.allday == allday and
                       (allday or (e.start.hour, e.start.minute) == (h, m))), None)  # "Lösch den wieder"
    dayw = say_day(day, lang, today)
    if allday:
        return P(lang, f, de=f"{title} {dayw} ganztägig eingetragen.", en=f"Added {title} {dayw}, all day.",
                 fr=f"{title} noté {dayw}, toute la journée.", es=f"{title} apuntado {dayw}, todo el día.")
    return P(lang, f, de=f"{title} {dayw} {at_clock(h, m, 'de')} eingetragen.",
             en=f"Added {title} {dayw} {at_clock(h, m, 'en')}.", fr=f"{title} noté {dayw} {at_clock(h, m, 'fr')}.",
             es=f"{title} apuntado {dayw} {at_clock(h, m, 'es')}.")


EVENT_WORD = re.compile(r"\b(termin\w*|was vor\w*|vorhab\w*|frei|appointments?|events?|meetings?|plans?|free|"
                        r"rendez-vous|rdv|libre|citas?|planes?)\b", re.I)
BARE_CLOCK = re.compile(r"\s*(?:um\s+|at\s+|à\s+|a las?\s+)?(\d{1,2})(?:[:.h](\d\d))?\s*[.!?]?\s*$", re.I)


def follow_draft(ctx, text, f, lang, rnd):
    """The answer to "An welchem Tag?", "Um wie viel Uhr?" or "Was soll ich eintragen?"; None (and the draft
    gone) when the words are another request."""
    forget()  # a draft is answered by the next words only
    d = dict(ctx.items[0])
    if NOBODY.search(text) or re.fullmatch(r"\W*(nein|nee|no|non)\W*", text, re.I):
        return P(lang, f, de="Abgebrochen.", en="Cancelled.", fr="Annulé.", es="Cancelado.")
    today = datetime.date.today()
    if YES_NO.search(text) and EVENT_WORD.search(text):  # "ob ich dort einen Termin habe": asked, not a title
        day = parse_day(text, today) or ((d["day"], 1) if d["day"] else None)
        return calendar_list(day, f, lang, rnd, yes_no=True) if day else None
    if not d["title"]:  # asked for: the words are the title
        if FOREIGN.search(text) or TILE.search(text) or QFORM.search(text) or len(text.split()) > 8:
            return None
        d["title"] = text.strip(" .!?„“\"'")
        return None if no_title(d["title"]) else add_event(d, f, lang, rnd)
    if not d["day"]:
        day = parse_day(text, today)
        if not day:
            return None
        d["day"] = day[0]
        d["clock"] = d["clock"] or parse_clock(text)  # "Freitag um zehn"
        d["allday"] = not d["clock"] and bool(ALLDAY.search(text))
        return add_event(d, f, lang, rnd)
    clock = parse_clock(text)
    bare = BARE_CLOCK.fullmatch(text)
    if clock is None and bare and int(bare.group(1)) < 24:
        clock = int(bare.group(1)), int(bare.group(2) or 0)
    if clock:
        d["clock"] = clock
    elif ALLDAY.search(text):
        d["allday"] = True
    else:
        return None
    return add_event(d, f, lang, rnd)


def say_span(day, lang, today):
    """A span as said back: "morgen", "nächste Woche", "am Wochenende", "im Januar", "bis Freitag, 18. Dezember"."""
    first, n = day
    if n == 1:
        return say_day(first, lang, today)
    last = first + datetime.timedelta(n - 1)
    words = None
    if first.weekday() == 5 and n == 2:
        words = {"de": "am Wochenende", "en": "this weekend", "fr": "ce week-end", "es": "este fin de semana"} \
            if (first - today).days < 7 else \
            {"de": "nächstes Wochenende", "en": "next weekend", "fr": "le week-end prochain", "es": "el próximo fin de semana"}
    elif n == 7 and first == week_start(today, 1):
        words = {"de": "nächste Woche", "en": "next week", "fr": "la semaine prochaine", "es": "la semana que viene"}
    elif n == 7 and first == week_start(today, 2):
        words = {"de": "übernächste Woche", "en": "the week after next", "fr": "dans deux semaines",
                 "es": "dentro de dos semanas"}
    elif first == today and last == week_start(today, 1) - datetime.timedelta(1):
        words = {"de": "diese Woche", "en": "this week", "fr": "cette semaine", "es": "esta semana"}
    elif (first.day == 1 or first == today) and first.month == last.month and (last + datetime.timedelta(1)).day == 1:
        month = MONTHS[lang][first.month - 1]
        words = {"de": f"im {month}", "en": f"in {month}", "fr": f"en {month}", "es": f"en {month}"}
    if words:
        return words[lang]
    a, b = say_day(first, lang, today), say_day(last, lang, today)

    def bare(d):  # "am Freitag, 18. Dezember" -> "Freitag, 18. Dezember"
        return re.sub(r"^(am|on|le|el) ", "", d)
    if lang == "de":
        return f"bis {bare(b)}" if first == today else f"von {bare(a)} bis {bare(b)}"
    if lang == "en":
        return f"until {bare(b)}" if first == today else f"from {bare(a)} to {bare(b)}"
    if lang == "fr":  # "jusqu'au vendredi 18 décembre", "du lundi 14 décembre au vendredi 18 décembre"
        to = f"au {bare(b)}" if b.startswith("le ") else f"à {b}"
        return f"jusqu'{to}" if first == today else (f"du {bare(a)}" if a.startswith("le ") else f"de {a}") + " " + to
    if first == today:  # "hasta el viernes 18 de diciembre", "del lunes 14 de diciembre al viernes 18 de diciembre"
        return f"hasta {b}"
    if a.startswith("el ") and b.startswith("el "):
        return f"del {bare(a)} al {bare(b)}"
    return f"desde {a} hasta {b}"


PART_WORDS = {"de": ["Vormittag", "Mittag", "Nachmittag", "Abend"], "en": ["morning", "noon", "afternoon", "evening"],
              "fr": ["matin", "midi", "après-midi", "soir"], "es": ["por la mañana", "a mediodía", "por la tarde", "por la noche"]}


def say_part(d, k, lang, today):
    """A part of a day: "heute Abend", "morgen Vormittag", "am Freitagabend, 18. Dezember", "tomorrow evening"."""
    delta, word = (d - today).days, PART_WORDS[lang][k]
    if lang == "de":
        if delta in (0, 1, 2):
            return f"{say_day(d, lang, today)} {word}"
        return f"am {DAYS['de'][d.weekday()]}{word.lower()}, {d.day}. {MONTHS['de'][d.month - 1]}"
    if lang == "en":
        if delta == 0:
            return ["this morning", "today at noon", "this afternoon", "this evening"][k]
        return f"{say_day(d, lang, today)} {word}" if delta == 1 and k != 1 else \
            f"{say_day(d, lang, today)} {['in the morning', 'at noon', 'in the afternoon', 'in the evening'][k]}"
    if lang == "fr":
        if delta == 0:
            return ["ce matin", "ce midi", "cet après-midi", "ce soir"][k]
        return f"demain {word}" if delta == 1 else \
            f"{say_day(d, lang, today)} {['au matin', 'à midi', 'dans l’après-midi', 'au soir'][k]}"
    if delta == 0:
        return ["esta mañana", "hoy a mediodía", "esta tarde", "esta noche"][k]
    return f"{say_day(d, lang, today)} {word}"


def count_words(n, lang):
    return {"de": "einen Termin" if n == 1 else f"{n} Termine", "en": "one event" if n == 1 else f"{n} events",
            "fr": "un rendez-vous" if n == 1 else f"{n} rendez-vous", "es": "una cita" if n == 1 else f"{n} citas"}[lang]


def lead(word, body, lang):
    """"Ja, " / "Nein, " before an answer, or the answer alone with its first letter up."""
    if word is None:
        return upper_first(body)
    return {"yes": {"de": "Ja", "en": "Yes", "fr": "Oui", "es": "Sí"},
            "no": {"de": "Nein", "en": "No", "fr": "Non", "es": "No"}}[word][lang] + ", " + body


def span_answer(text, day, f, lang, rnd, title=None, when=""):
    """The events of a span as the words ask for them: at a time ("Was ist Montag um 15 Uhr?"), in a part of the
    day ("heute Abend"), only those still to come ("noch"), of one title; counted, yes or no, or whether it is free
    ("Habe ich morgen Zeit?")."""
    count, free = bool(HOW_MANY.search(text)), bool(FREE.search(text))
    yes_no = not count and not free and bool(YES_NO.search(text))
    today = datetime.date.today()
    keeps, label = [], None
    if day[1] == 1:
        clock = parse_clock(when) or parse_clock(text)
        if clock:
            return calendar_at(day[0], clock, f, lang, rnd, yes_no, free)
        for k, (hours, rx) in enumerate(DAY_PARTS):
            if rx.search(text):
                midnight = datetime.datetime(day[0].year, day[0].month, day[0].day).astimezone()
                a, b = (midnight + datetime.timedelta(hours=h) for h in hours)
                keeps.append(lambda e, a=a, b=b: not e.allday and e.start < b and max(e.end or e.start, e.start) >= a)
                label = say_part(day[0], k, lang, today)
                break
    if REST.search(text):
        now = clock_now()
        keeps.append(lambda e: e.allday or (e.end or e.start) > now)
    if title:
        keeps.append(lambda e: title_fits(title, e.summary))
    return calendar_list(day, f, lang, rnd, count=count, yes_no=yes_no, free=free,
                         keep=(lambda e: all(k(e) for k in keeps)) if keeps else None, label=label, about=title)


def calendar_at(d, clock, f, lang, rnd, yes_no=False, free=False):
    """What is on in the hour from a time ("Was ist Montag um 15 Uhr?"); "Habe ich morgen um 10 Zeit?" is yes
    when nothing is."""
    today = datetime.date.today()
    midnight = datetime.datetime(d.year, d.month, d.day).astimezone()
    t0 = midnight.replace(hour=clock[0], minute=clock[1])
    evs = [e for e in events(midnight, midnight + datetime.timedelta(days=1)) if not e.allday and
           e.start < t0 + datetime.timedelta(hours=1) and max(e.end or e.start, e.start + datetime.timedelta(minutes=1)) > t0]
    remember(rnd, "events", evs, lang, said=len(evs), day=(d, 1))
    when = f"{say_day(d, lang, today)} {at_clock(clock[0], clock[1], lang)}"
    if not evs:
        body = P(lang, f, de=(f"{when} haben Sie nichts eingetragen.", f"{when} hast du nichts vor."),
                 en=f"nothing {when}.", fr=f"rien {when}.", es=(f"{when} no tiene nada.", f"{when} no tienes nada."))
        return lead("yes" if free else "no" if yes_no else None, body, lang)
    return lead("no" if free else "yes" if yes_no else None,
                f"{say_day(d, lang, today)} {say_events(evs, lang, today)}.", lang)


def calendar_list(day, f, lang, rnd, count=False, yes_no=False, free=False, keep=None, label=None, about=None):
    """The events of a span (first day, days); remembered for follow-up questions. count: the number first, as
    asked ("Wie viele Termine habe ich morgen?"); yes_no: "Ja, um 10 Uhr und um 17 Uhr." or "Nein, ..." to
    "Habe ich morgen einen Termin?", the titles on asking ("Welche sind das?"); free: "Ja, ..." when nothing is.
    keep: the events that count; label: the span as said when it is narrower than its days ("heute Abend");
    about: the title asked for, named when nothing fits. Over several days each event comes with its day."""
    today = datetime.date.today()
    start = datetime.datetime(day[0].year, day[0].month, day[0].day).astimezone()
    evs = [e for e in events(start, start + datetime.timedelta(days=day[1])) if keep is None or keep(e)]
    span = label or say_span(day, lang, today)
    multi = day[1] > 1
    remember(rnd, "events", evs, lang, said=min(3 if multi else 4, len(evs)), day=day,
             listen=FOLLOW_LISTEN if evs or day[1] == 1 else 0)  # an empty day can still get an event
    if not evs:
        if about:
            body = P(lang, f, de=(f"{span} finde ich nichts zu {about}.", f"{span} find ich nichts zu {about}."),
                     en=f"nothing about {about} {span}.", fr=f"rien pour {about} {span}.",
                     es=f"{span} no encuentro nada de {about}.")
        else:
            body = P(lang, f, de=(f"{span} haben Sie keine Termine.", f"{span} hast du nichts vor."),
                     en=f"nothing {span}.", fr=f"rien {span}.", es=(f"{span} no tiene citas.", f"{span} no tienes nada."))
        return lead("yes" if free else "no" if yes_no else None, body, lang)
    n = len(evs)
    if multi:
        items = say_dated(evs[:3], lang, today)
        if n > 3:
            items += {"de": f", und {n - 3} weitere", "en": f", and {n - 3} more", "fr": f", et {n - 3} autres",
                      "es": f", y {n - 3} más"}[lang]
        cw = count_words(n, lang)
        body = P(lang, f, de=(f"{span} haben Sie {cw}: {items}.", f"{span} hast du {cw}: {items}."),
                 en=f"{span} you have {cw}: {items}.", fr=f"{span}, vous avez {cw} : {items}.",
                 es=(f"{span} tiene {cw}: {items}.", f"{span} tienes {cw}: {items}."))
        return lead("yes" if yes_no else None, body, lang)
    if yes_no:
        return lead("yes", f"{say_times(evs, lang)}.", lang)
    if count:
        return P(lang, f, de=(f"{upper_first(span)} haben Sie {n} Termin{'e' if n > 1 else ''}: {say_events(evs, lang, today)}.",
                              f"{upper_first(span)} hast du {n} Termin{'e' if n > 1 else ''}: {say_events(evs, lang, today)}."),
                 en=f"{n} event{'s' if n > 1 else ''} {span}: {say_events(evs, lang, today)}.",
                 fr=f"{n} rendez-vous {span} : {say_events(evs, lang, today)}.",
                 es=(f"{upper_first(span)} tiene {n} cita{'s' if n > 1 else ''}: {say_events(evs, lang, today)}.",
                     f"{upper_first(span)} tienes {n} cita{'s' if n > 1 else ''}: {say_events(evs, lang, today)}."))
    return P(lang, f, de=(f"{upper_first(span)} haben Sie {n} Termin{'e' if n > 1 else ''}: {say_events(evs, lang, today)}.",
                          f"{upper_first(span)}: {say_events(evs, lang, today)}."),
             en=f"{upper_first(span)}: {say_events(evs, lang, today)}.", fr=f"{upper_first(span)} : {say_events(evs, lang, today)}.",
                                                                         es=f"{upper_first(span)}: {say_events(evs, lang, today)}.")


# --- what is new: missed calls, unread messages, notifications, the rest of today --------------------------
CALLS_DB = os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), "calls", "records.db")
CHATTY_DB = os.path.expanduser("~/.purple/chatty/db/chatty-history.db")
MISSED_SPAN = 86400  # seconds a missed call counts as new, unless a later call with the number dealt with it
COUNTED = {"org.gnome.Calls.desktop", "sm.puri.Chatty.desktop", APP_ID + ".desktop"}  # said as calls and messages
NEWS = re.compile(r"\b(neuigkeit\w*|(was|etwas|irgendwas|nichts) neues|(gibt'?s|gibt es) neues|verpasst\w*|"
                  r"neue\w* (nachricht|sms)\w*|wer hat (mich )?angerufen|news|what'?s new|anything new|"
                  r"did i miss|have i missed|missed|who called|quoi de neuf|du nouveau|rien de nouveau|"
                  r"j'ai (raté|manqué)|manqués?|nouveaux? messages?|qui (m'a )?appelé|novedad\w*|qué hay de nuevo|"
                  r"algo nuevo|(me )?he perdido|perdidas?|mensajes? nuevos?|quién me ha llamado)\b", re.I)
SENDING = re.compile(r"\b(schreib\w*|schick\w*|send\w*|write|écri\w*|envoie\w*|escrib\w*|escríbe\w*|envía\w*|envia\w*|"
                     r"mand\w*|mánda\w*)\b", re.I)
ONLY_CALLS = re.compile(r"\b(anruf\w*|angerufen|calls?|called|appels?|appelé|llamadas?|llamado)\b", re.I)
ONLY_MESSAGES = re.compile(r"\b(nachricht\w*|sms|messages?|texts?|textos?|mensajes?)\b", re.I)
MAIL_WORD = re.compile(r"\b(e-?mails?|mails?|posteingang|inbox|courriels?|correos?|bandeja de entrada)\b", re.I)
MAIL_NEWS = re.compile(r"\b(neu\w*|ungelesen\w*|new|unread|nouveaux?|nouvelles?|non lus?|lies\w*|vorlesen|read|lis|"
                       r"lisez|hab\w*|gibt|have|got|any|ai-je|j'ai|nuevos?|sin leer|lee\w*|lée\w*|tengo|hay)\b", re.I)
CHATTY_UNREAD = ("SELECT t.id, t.name, t.alias, COUNT(m.id), MAX(m.id) FROM threads t "
                 "JOIN messages m ON m.thread_id = t.id AND m.id >= t.last_read_id "  # Chatty counts the same way
                 "WHERE t.last_read_id IS NOT NULL AND t.visibility = 0 AND m.direction = 1 "
                 "GROUP BY t.id ORDER BY MAX(m.time) DESC")
CHATTY_TEXTS = ("SELECT m.id, m.time, m.body, m.body_type FROM messages m JOIN threads t ON t.id = m.thread_id "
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
    """[(thread id, address, alias, count, newest id)] of the chats with unread incoming messages, newest first; archived
    and blocked chats stay out."""
    return read_db(path or CHATTY_DB, CHATTY_UNREAD)


def message_texts(thread_id, lang, path=None):
    """The unread incoming messages of a chat as text; a picture or a file only by name."""
    out = []
    for _, _, body, kind in read_db(path or CHATTY_DB, CHATTY_TEXTS, (thread_id,)):
        if kind in (3, 4):  # HTML
            body = html.unescape(re.sub(r"<[^>]+>", " ", body))
        elif kind == 2:  # HTML-escaped text
            body = html.unescape(body)
        elif kind not in (0, 1):  # a link, a place, a file, a picture
            body = {"de": "ein Anhang", "en": "an attachment", "fr": "une pièce jointe",
                                                               "es": "un archivo adjunto"}[lang]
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


def mail_app(app):
    """The notification's app is a mail app (Email among its desktop file's categories)."""
    try:
        info = Gio.DesktopAppInfo.new(app) if app else None
    except (TypeError, GLib.Error):
        return False
    return info is not None and "Email" in (info.get_categories() or "").split(";")


def senders(names, unknown, lang):
    """The names after "from", the unknown numbers taken together."""
    known = [n for n in names if n]
    u = len(names) - len(known)
    if u == 1:
        known.append(unknown)
    elif u > 1:
        known.append({"de": f"{u} unbekannten Nummern", "en": f"{u} unknown numbers", "fr": f"{u} numéros inconnus",
                                                                                      "es": f"{u} números desconocidos"}[lang])
    return join_names(known, lang)


def do_news(text, f, lang, rnd):
    """"Gibt's was Neues?": missed calls, unread messages, the other notifications and what is left of today.
    Asked about calls or messages alone, only those. The callers and chats it names stay for "Ruf zurück" and
    "Lies sie vor". Only the areas open in data-access are read: without the contacts no names (and no "from"
    unless a chat has a name of its own), without email the notifications of mail apps stay out too."""
    if MAIL_WORD.search(text):
        return do_mail(text, f, lang, rnd)
    if SMS_ASK.search(text):  # "Von wem ist die SMS?", "Lies die neue Nachricht vor", "Was hat Tom geschrieben?"
        return sms_entry(text, f, lang, rnd) if "messages" in ACCESS else no_access("messages", f, lang)
    calls_only = bool(ONLY_CALLS.search(text)) and not ONLY_MESSAGES.search(text)
    messages_only = bool(ONLY_MESSAGES.search(text)) and not calls_only
    if calls_only and "calls" not in ACCESS:
        return no_access("calls", f, lang)
    if messages_only and "messages" not in ACCESS:
        return no_access("messages", f, lang)
    if not ACCESS & {"calls", "messages", "notifications", "calendar"}:
        return P(lang, f, de="Kein Zugriff für Neuigkeiten erlaubt.", en="No access allowed for news.",
                 fr="Aucun accès autorisé pour les nouveautés.", es="No tengo permitido el acceso a las novedades.")
    book = contacts_by_number() if "contacts" in ACCESS else {}
    unknown = {"de": "einer unbekannten Nummer", "en": "an unknown number", "fr": "un numéro inconnu",
                                                                            "es": "un número desconocido"}[lang]
    parts, items = [], []

    def by(word, names, comma=False):
        if "contacts" not in ACCESS and not any(names):
            return ""  # known or not, the contacts were not asked
        return f"{',' if comma else ''} {word} {senders(names, unknown, lang)}"

    missed = [] if messages_only or "calls" not in ACCESS else missed_calls()
    if missed:
        names = [book[tail(n)][0] if tail(n) in book else None for n, _ in missed]
        items += [("call", book.get(tail(n)) or (digits(n, lang), [("TEL", "CELL", n)])) for n, _ in missed]
        total = sum(t for _, t in missed)
        parts.append(P(lang, f, de=f"Ein verpasster Anruf{by('von', names)}." if total == 1 else
                       f"{total} verpasste Anrufe{by('von', names, True)}.",
                       en=f"A missed call{by('from', names)}." if total == 1 else f"{total} missed calls{by('from', names, True)}.",
                       fr=f"Un appel manqué{by('de', names)}." if total == 1 else f"{total} appels manqués{by('de', names, True)}.",
                       es=f"Una llamada perdida{by('de', names)}." if total == 1 else f"{total} llamadas perdidas{by('de', names, True)}."))
    chats = [] if calls_only or "messages" not in ACCESS else \
        [c for c in unread_messages() if c[4] > SMS_SEEN.get(c[0], 0)]  # all of a chat read out: not new any more
    if chats:
        names = []
        for tid, address, alias, count, _ in chats:
            chat = chat_of(tid, address, alias, book, count)
            names.append(chat.name)
            items.append(("chat", chat))
        total = sum(c[3] for c in chats)
        parts.append(P(lang, f, de=f"Eine neue Nachricht{by('von', names)}." if total == 1 else
                       f"{total} neue Nachrichten{by('von', names, True)}.",
                       en=f"A new message{by('from', names)}." if total == 1 else f"{total} new messages{by('from', names, True)}.",
                       fr=f"Un nouveau message{by('de', names)}." if total == 1 else
                       f"{total} nouveaux messages{by('de', names, True)}.",
                       es=f"Un mensaje nuevo{by('de', names)}." if total == 1 else f"{total} mensajes nuevos{by('de', names, True)}."))
    if messages_only and items:  # "Vorlesen?": the conversation goes on message by message
        sms_context(rnd, [c for _, c in items], lang, "read")
        return Ask(" ".join(parts) + " " + P(lang, f, de=("Soll ich vorlesen?", "Vorlesen?"), en="Read them?",
                                             fr="Je les lis ?", es=("¿Los leo?", "¿Los leo?")))
    if calls_only or messages_only:
        if items:
            remember(rnd, "news", items, lang)
            return " ".join(parts)
        return P(lang, f, de=("Sie haben keine verpassten Anrufe.", "Keine verpassten Anrufe.") if calls_only else
                 ("Sie haben keine neuen Nachrichten.", "Keine neuen Nachrichten."),
                 en="No missed calls." if calls_only else "No new messages.",
                 fr="Aucun appel manqué." if calls_only else "Aucun nouveau message.",
                 es=("No tiene llamadas perdidas.", "No hay llamadas perdidas.") if calls_only else
                 ("No tiene mensajes nuevos.", "No hay mensajes nuevos."))
    notes = [n for n in notifications() if "email" in ACCESS or not mail_app(n[0])] \
        if "notifications" in ACCESS else []
    if notes:
        said = [f"{name or app}, {summary}" if summary else name for app, name, summary in notes[:3]]
        more = len(notes) - len(said)
        head = P(lang, f, de="Eine Benachrichtigung: " if len(notes) == 1 else f"{len(notes)} Benachrichtigungen: ",
                 en="One notification: " if len(notes) == 1 else f"{len(notes)} notifications: ",
                 fr="Une notification : " if len(notes) == 1 else f"{len(notes)} notifications : ",
                 es="Una notificación: " if len(notes) == 1 else f"{len(notes)} notificaciones: ")
        tail_ = {"de": f", und {more} weitere", "en": f", and {more} more", "fr": f", et {more} autres",
                                                                            "es": f", y {more} más"}[lang] if more else ""
        parts.append(head + ". ".join(s.rstrip(".") for s in said) + tail_ + ".")
    now = datetime.datetime.now().astimezone()
    midnight = datetime.datetime.combine(now.date() + datetime.timedelta(1), datetime.time()).astimezone()
    today = [e for e in events(now, midnight) if e.allday or e.start >= now] if "calendar" in ACCESS else []
    if not parts:
        if not today:
            return P(lang, f, de=("Es gibt nichts Neues.", "Nix Neues."), en="Nothing new.", fr="Rien de nouveau.",
                                                                                             es=("No hay nada nuevo.", "Nada nuevo."))
        parts.append(P(lang, f, de=("Sie haben nichts verpasst.", "Nix verpasst."), en="Nothing missed.",
                       fr="Rien de manqué.", es=("No se ha perdido nada.", "No te has perdido nada.")))
    if today:
        s = say_events(today, lang, now.date())
        parts.append(P(lang, f, de=f"Heute noch: {s}.", en=f"Still today: {s}.", fr=f"Encore aujourd'hui : {s}.",
                                                                                 es=f"Todavía hoy: {s}."))
    if items:
        remember(rnd, "news", items, lang)
    return " ".join(parts)


def do_mail(text, f, lang, rnd):
    """"Hab ich neue Mails?": how many unread in the inbox and from whom; "Lies sie vor" (or asked so at once)
    reads sender, subject and the start of the newest three."""
    if "email" not in ACCESS:
        return no_access("email", f, lang)
    try:
        count, mails = unread_mail()
    except NotSent as e:
        return mail_unreachable(e.args[0], f, lang)
    if not count:
        return P(lang, f, de=("Sie haben keine ungelesenen Mails.", "Keine ungelesenen Mails."), en="No unread emails.",
                 fr="Aucun mail non lu.", es=("No tiene correos sin leer.", "No hay correos sin leer."))
    remember(rnd, "news", [("mail", m) for m in mails], lang)
    if READ.search(text):
        return read_mails(mails, f, lang, rnd)
    who = join_names(list(dict.fromkeys(s for s, _, _ in mails))[:3], lang)
    more = "" if count <= len(mails) else {"de": " und weiteren", "en": " and others", "fr": " et d'autres",
                                                                                       "es": " y otros"}[lang]
    return P(lang, f, de=f"Eine ungelesene Mail von {who}." if count == 1 else f"{count} ungelesene Mails, von {who}{more}.",
             en=f"One unread email from {who}." if count == 1 else f"{count} unread emails, from {who}{more}.",
             fr=f"Un mail non lu de {who}." if count == 1 else f"{count} mails non lus, de {who}{more}.",
             es=f"Un correo sin leer de {who}." if count == 1 else f"{count} correos sin leer, de {who}{more}.")


def mail_unreachable(why, f, lang):
    if why == "account":
        return P(lang, f, de="Es ist kein Mail-Konto zum Empfangen eingerichtet.", en="There is no mail account to receive with.",
                 fr="Aucun compte mail de réception n'est configuré.",
                 es="No hay ninguna cuenta de correo para recibir.")
    return P(lang, f, de=("Ich komme gerade nicht an Ihren Posteingang.", "Komm grad nicht an deinen Posteingang."),
             en="I can't reach your inbox right now.", fr="Je n'arrive pas à joindre votre boîte de réception.",
                                                       es=("Ahora mismo no llego a su bandeja de entrada.", "Ahora mismo no llego a tu bandeja de entrada."))


def read_mails(mails, f, lang, rnd):
    """Sender, subject and the start of the text of up to three mails."""
    try:
        texts = mail_texts([uid for _, _, uid in mails[:3]])
    except NotSent as e:
        return mail_unreachable(e.args[0], f, lang)
    rnd.listen = FOLLOW_LISTEN
    lines = []
    for sender, subject, uid in mails[:3]:
        about = subject or {"de": "ohne Betreff", "en": "no subject", "fr": "sans objet", "es": "sin asunto"}[lang]
        body = texts.get(uid, "")
        body = body if not body or body.endswith((".", "!", "?", "…")) else body + "."
        lines.append(f"{sender}: {about.rstrip('.')}." + (f" {body}" if body else ""))
    return " ".join(lines)


READ = re.compile(r"\b(lies\w*|vorlesen|was (schreibt|schrieb|steht|stand|will|wollte)|read|what does|lis|lisez|"
                  r"que dit|lee\w*|lée\w*|qué (dice|pone|escribe|quiere))\b", re.I)
BACK = re.compile(r"\b(zurück\w*|back|rappel\w*|devuélve\w*|devolver)\b", re.I)


def follow_news(ctx, text, f, lang, rnd):
    """"Ruf zurück" (or "Ruf Anna an", "den zweiten") calls a missed caller after asking; "Lies sie vor" reads the
    unread messages. Anything else is a new request."""
    if len(text.split()) > 10 or TILE.search(text):
        return None
    calls = [c for k, c in ctx.items if k == "call" and "calls" in ACCESS]
    chats = [c for k, c in ctx.items if k == "chat" and "messages" in ACCESS]
    if "calls" not in ACCESS and BACK.search(text) and any(k == "call" for k, _ in ctx.items):
        return no_access("calls", f, lang)  # switched off since the news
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
            lst = join_names([fn for fn, _ in calls[:3]], lang, {"de": " oder ", "en": " or ", "fr": " ou ",
                                                                                               "es": " o "})
            remember(rnd, "contacts", calls[:3], lang, resume=lambda c, r: call_confirm(c, "any", f, lang, r),
                     listen=FOLLOW_ASK)
            return P(lang, f, de=(f"Wen meinen Sie: {lst}?", f"Wen meinst du: {lst}?"), en=f"Who do you mean: {lst}?",
                     fr=f"Qui voulez-vous dire : {lst} ?",
                     es=(f"¿A quién se refiere: {lst}?", f"¿A quién te refieres: {lst}?"))
        forget()
        return call_confirm(calls[i or 0], "any", f, lang, rnd)
    mails = [c for k, c in ctx.items if k == "mail"]
    if READ.search(text) and mails and not chats:
        if "email" not in ACCESS:
            return no_access("email", f, lang)
        ctx.at = time.monotonic()
        return read_mails(mails, f, lang, rnd)
    if (READ.search(text) or WHO_WROTE.search(text) or REPLY.search(text)) and "messages" not in ACCESS:
        return no_access("messages", f, lang)
    if chats and (READ.search(text) or WHO_WROTE.search(text) or REPLY.search(text)):
        return follow_sms(sms_context(rnd, chats, lang), text, f, lang, rnd)  # message by message from here
    if READ.search(text):
        return P(lang, f, de=("Da ist nichts zum Vorlesen.", "Nix zum Vorlesen."), en="Nothing to read.",
                 fr="Rien à lire.", es=("No hay nada que leer.", "Nada que leer."))
    return None


# --- an SMS conversation: who wrote, read out, reply, the next one ---------------------------------------------
# "Hab ich neue SMS?" - "Eine neue Nachricht von Anna. Vorlesen?" - "Ja" - "Anna: Kommst du? Antworten?" - "Ja" -
# "Was soll ich antworten?" - "Bin gleich da" - "Soll ich „Bin gleich da“ an Anna senden?" - "Ja" - "SMS ist
# unterwegs. Noch eine neue Nachricht von Tom. Vorlesen?". Each step can also be said at once ("Von wem ist die
# SMS?", "Antworte ihr, dass ich später komme", "Die nächste", "Ruf sie zurück", "Was hat Tom geschrieben?").
# Chatty's history is only read: what was read out here is kept in memory, so "noch eine" is one not read out yet.
Chat = collections.namedtuple("Chat", "tid address name count", defaults=(1,))  # name None: an unknown number
SMS_SEEN = {}  # chat id -> the newest incoming message read out here
CHATTY_IN = ("SELECT m.id, m.time, m.body, m.body_type FROM messages m WHERE m.thread_id = ? AND m.direction = 1 "
             "ORDER BY m.id DESC LIMIT ?")
CHATTY_NEWEST = ("SELECT t.id, t.name, t.alias FROM threads t JOIN messages m ON m.thread_id = t.id "
                 "WHERE m.direction = 1 AND t.visibility = 0 GROUP BY t.id ORDER BY MAX(m.id) DESC LIMIT 1")
CHATTY_THREADS = "SELECT id, name, alias FROM threads WHERE visibility = 0"
WHO_WROTE = re.compile(r"\b(von wem|wer (hat|hatte) (mir )?(\w+ )?(geschrieben|geschickt|gesimst)|wer (war|ist) (das|es)|"
                       r"wer schreibt|who('s| is) it from|from whom|who (sent|wrote|texted)( me)?|who is it|de qui|"
                       r"qui (m'a |a )?(écrit|envoyé)|de quién|quién (me )?(ha )?(escrito|mandado|enviado)|quién es)\b", re.I)
REPLY = re.compile(r"\b(antwort(e|en|est|et)?|schreib\w* (ihr|ihm|ihnen)?\s*zurück|zurückschreiben|reply|answer|"
                   r"write back|text back|répond\w*|respond\w*|respónde\w*|contest\w*|contésta\w*)\b", re.I)
REPLY_HEAD = re.compile(r"^\W*(bitte\s+|please\s+|por favor,?\s+)?(antwort(en|est|et|e)?\b|schreib\w*(\s+(ihr|ihm|ihnen))?\s+"
                        r"zurück|zurückschreiben|reply|answer|write back|text back|répond\w*|respond\w*|respónde\w*|"
                        r"contest\w*|contésta\w*)(\s+(ihr|ihm|ihnen|darauf|him|her|them|to (him|her|them|it)|lui|leur|"
                        r"a (él|ella)))?(\s+(bitte|please|por favor))?\s*[:,.]?\s*", re.I)
NEXT_MSG = re.compile(r"\b(weiter\w*|nächste\w*|noch (eine|einer|welche|was|mehr)|andere\w*|next|another|any more|"
                      r"suivant\w*|autre\w*|siguiente\w*|otr[oa]s?)\b", re.I)
WHEN_SENT = re.compile(r"\b(wann|when|quand|cuándo)\b", re.I)
NEW_WORD = re.compile(r"\b(neu\w*|ungelesen\w*|new|unread|nouveaux?|nouvelles?|non lus?|nuevos?|sin leer)\b", re.I)
SMS_ASK = re.compile(
    r"\bvon wem (ist|war|kam|kommt|sind) (die |das |diese |meine )?(letzte |neue |neueste )?(sms|nachricht)|"
    r"\bwer hat (mir )?(zuletzt |gerade |eben |vorhin )?(geschrieben|gesimst|eine (sms|nachricht) geschickt)|"
    r"\b(lies|vorlesen)\b.*\b(sms|nachricht\w*)\b|\b(sms|nachricht\w*)\b.*\bvor(lesen)?\b|"
    r"\bwas (hat|schreibt|schrieb) (mir )?\w+( \w+)? (geschrieben|geschickt|gesimst)|\bletzten? (sms|nachricht)|"
    r"\bread (me )?(my |the )?(new |last |latest )?(texts?|messages?|sms)\b|\bwho (texted|messaged|wrote to) me|"
    r"\bwhat did \w+( \w+)? (write|text|send)|\b(last|latest) (text|message|sms)\b|"
    r"\blis(-moi)? (mes|les|le|mon) (nouveaux? |derniers? )?(sms|messages?)|\bqui m'a (écrit|envoyé)|"
    r"\b(dernier|dernière) (sms|message)|\blée(me)? (mis|los|el) (nuevos? |últimos? )?(sms|mensajes?)|"
    r"\blee(me)? (mis|los|el) (nuevos? |últimos? )?(sms|mensajes?)|\bquién me ha (escrito|mandado)|"
    r"\búltimo (sms|mensaje)", re.I)
FROM_NAME = re.compile(r"\b(?:von|from|de)\s+(?!wem\b|quién\b|qui\b|whom\b)(.+?)\s*(?:\bvor(?:lesen)?)?\W*$|"
                       r"\bwas (?:hat|schreibt|schrieb)\s+(?:mir\s+)?(.+?)\s+(?:geschrieben|geschickt|gesimst)|"
                       r"\bwhat did\s+(.+?)\s+(?:write|text|send)|"
                       r"\bqué (?:me )?(?:ha escrito|escribió|ha mandado)\s+(.+?)\W*$", re.I)


class Ask(str):
    """A reply that asks back: the microphone opens for the answer, after a confirmed action too."""


def chat_of(tid, address, alias, book, count=1):
    c = book.get(tail(address or ""))
    name = c[0] if c else alias if alias and not re.fullmatch(r"[\d\s+()/-]+", alias) else None
    return Chat(tid, address, name, count)


def from_whom(chat, lang):
    """After "von", "from": the name, or the number read out."""
    if chat.name:
        return chat.name
    return {"de": "einer unbekannten Nummer, ", "en": "an unknown number, ", "fr": "un numéro inconnu, ",
            "es": "un número desconocido, "}[lang] + digits(chat.address, lang)


def chat_label(chat, lang):
    return chat.name or {"de": "Unbekannte Nummer", "en": "Unknown number", "fr": "Numéro inconnu",
                         "es": "Número desconocido"}[lang]


def to_whom(chat, lang):
    """The recipient with its preposition: "an Anna", "an die Nummer …", "au numéro …"."""
    if chat.name:
        return {"de": "an ", "en": "to ", "fr": "à ", "es": "a "}[lang] + chat.name
    return {"de": "an die Nummer ", "en": "to the number ", "fr": "au numéro ", "es": "al número "}[lang] + \
        digits(chat.address, lang)


def chat_rows(tid, lang, n=None):
    """[(id, time, text)] of a chat's incoming messages, oldest first: the unread ones, or (n) the newest n."""
    rows = read_db(CHATTY_DB, CHATTY_IN, (tid, n)) if n else read_db(CHATTY_DB, CHATTY_TEXTS, (tid,))
    out = []
    for mid, at, body, kind in sorted(rows):
        text = message_body(body, kind, lang)
        if text:
            out.append((mid, at, text if len(text) <= 200 else text[:200].rsplit(" ", 1)[0] + " …"))
    return out


def new_chats(book, skip=()):
    """The chats with unread messages not read out here yet, newest first."""
    return [chat_of(tid, address, alias, book, count) for tid, address, alias, count, last in unread_messages()
            if last > SMS_SEEN.get(tid, 0) and tid not in skip]


def sent_when(at, lang):
    """"heute um 14:05 Uhr" for a message's time."""
    t, today = datetime.datetime.fromtimestamp(at), datetime.date.today()
    day = {"de": "gestern", "en": "yesterday", "fr": "hier", "es": "ayer"}[lang] \
        if t.date() == today - datetime.timedelta(days=1) else say_day(t.date(), lang, today)
    return f"{day} {at_clock(t.hour, t.minute, lang)}"


def offer_read(chats, f, lang, again=False):
    """"Eine neue Nachricht von Anna. Vorlesen?", "Neue Nachrichten von Tom und Anna. Vorlesen?" (again: "Noch …");
    the first named is read on a yes."""
    n = chats[0].count
    if len(chats) > 1:
        more = len(chats) - 3
        who = join_names([from_whom(c, lang) for c in chats[:3]] + ([{
            "de": f"{more} weiteren", "en": f"{more} more", "fr": f"{more} autres", "es": f"{more} más"}[lang]]
            if more > 0 else []), lang)
        head = P(lang, f, de=f"{'Noch neue' if again else 'Neue'} Nachrichten von {who}.",
                 en=f"{'More new' if again else 'New'} messages from {who}.",
                 fr=f"{'Encore de nouveaux' if again else 'De nouveaux'} messages de {who}.",
                 es=f"{'Más mensajes nuevos' if again else 'Mensajes nuevos'} de {who}.")
    else:
        who = from_whom(chats[0], lang)
        head = P(lang, f, de=(("Noch eine" if again else "Eine") + f" neue Nachricht von {who}." if n == 1 else
                              ("Noch " if again else "") + f"{n} neue Nachrichten von {who}."),
                 en=(("Another" if again else "A") + f" new message from {who}." if n == 1 else
                     f"{n} {'more ' if again else ''}new messages from {who}."),
                 fr=(("Encore un" if again else "Un") + f" nouveau message de {who}." if n == 1 else
                     f"{'Encore ' if again else ''}{n} nouveaux messages de {who}."),
                 es=(("Otro" if again else "Un") + f" mensaje nuevo de {who}." if n == 1 else
                     f"{'Otros ' if again else ''}{n} mensajes nuevos de {who}."))
    return Ask(head + " " + P(lang, f, de=("Soll ich vorlesen?", "Vorlesen?"), en="Read it?", fr="Je lis ?",
                              es="¿Lo leo?"))


def sms_context(rnd, chats, lang, asks=None, focus=0):
    remember(rnd, "sms", chats, lang, listen=FOLLOW_ASK)
    LAST.focus, LAST.asks = focus, asks
    return LAST


def sms_read(ctx, k, f, lang, rnd):
    """The messages of one chat not read out yet (or its newest, with its time), then "Antworten?"."""
    c = ctx.items[k]
    rows = [r for r in chat_rows(c.tid, lang) if r[0] > SMS_SEEN.get(c.tid, 0)][:4]
    label = chat_label(c, lang)
    if not rows:
        rows = chat_rows(c.tid, lang, 1)
        if rows:
            label += f", {sent_when(rows[-1][1], lang)}"
    if not rows:
        ctx.asks = None
        return P(lang, f, de=("Da ist nichts zum Vorlesen.", "Nix zum Vorlesen."), en="Nothing to read.",
                 fr="Rien à lire.", es=("No hay nada que leer.", "Nada que leer."))
    SMS_SEEN[c.tid] = max(SMS_SEEN.get(c.tid, 0), rows[-1][0])
    ctx.focus, ctx.asks, ctx.at = k, "reply", time.monotonic()
    rnd.listen = FOLLOW_ASK
    texts = " ".join(t if t.endswith((".", "!", "?", "…")) else t + "." for _, _, t in rows)
    return Ask(f"{label}: {texts} " + P(lang, f, de=("Möchten Sie antworten?", "Antworten?"), en="Reply?",
                                        fr="Vous répondez ?", es=("¿Quiere responder?", "¿Respondes?")))


def sms_next(ctx, f, lang, rnd, read=False):
    """The next chat with messages not read out yet: offered, or (read) read out at once."""
    others = new_chats(contacts_by_number() if "contacts" in ACCESS else {}, ctx.skip)
    if not others:
        ctx.asks = None
        rnd.listen = FOLLOW_LISTEN
        return P(lang, f, de="Keine weiteren neuen Nachrichten.", en="No more new messages.",
                 fr="Plus de nouveaux messages.", es="No hay más mensajes nuevos.")
    skip = ctx.skip
    ctx = sms_context(rnd, others, lang, "read")
    ctx.skip = skip
    return sms_read(ctx, 0, f, lang, rnd) if read else offer_read(others, f, lang, again=True)


def reply_body(text):
    """What to send of "Antworte: bin gleich da" ("Bin gleich da"); "Antworte ihr, dass ich später komme" goes
    through the model ("Ich komme später."). Empty when nothing was said after the word."""
    m = REPLY_HEAD.match(text)
    rest = text[m.end():].strip() if m else text.strip()
    if not rest or not re.search(r"\w", rest):
        return ""
    if not m or re.match(r"(dass|that|que|qu')\b", rest, re.I):
        raw = llm(S2["message"], text, G2["message"], 160)
        body = " | ".join(p.strip() for p in raw.split(" | ")[1:]).strip()
        if body:
            return body
    rest = rest.strip(" \"'„“”«»")
    return rest[:1].upper() + rest[1:]


def sms_reply(ctx, k, body, f, lang):
    """Read out what goes to whom; "ja" sends it and offers the next new message."""
    c = ctx.items[k]
    to = to_whom(c, lang)
    q = P(lang, f, de=(f"Soll ich „{body}“ {to} senden?", f"„{body}“ {to} senden?"), en=f"Send “{body}” {to}?",
          fr=f"J'envoie « {body} » {to} ?", es=(f"¿Envío «{body}» {to}?", f"¿Mando «{body}» {to}?"))
    skip = set(ctx.skip) | {c.tid}

    def go():
        if DRY:
            return None
        try:
            send_sms(re.sub(r"[^\d+]", "", c.address), body)
        except NotSent as e:
            return not_sent(e.args[0], "message", f, lang)
        sent = P(lang, f, de=("Die SMS ist unterwegs.", "SMS ist unterwegs."), en="Your text is on its way.",
                 fr="Le SMS est parti.", es=("El SMS está en camino.", "SMS enviado."))
        others = new_chats(contacts_by_number() if "contacts" in ACCESS else {}, skip)
        if others:
            sms_context(None, others, lang, "read").skip = skip
            return Ask(sent + " " + offer_read(others, f, lang, again=True))
        sms_context(None, [c], lang).skip = skip  # "Gibt es noch eine?" can still follow
        return sent
    return Confirm(q, go)


def pick_chat(ctx, text):
    """The chat the words name (a word of its name, or counted), else None."""
    i = ordinal(text, len(ctx.items))
    if i is not None and i < len(ctx.items):
        return i
    said = words_of(text) - STOPWORDS
    hits = [k for k, c in enumerate(ctx.items) if c.name and {w for w in words_of(c.name) if len(w) >= 3} & said]
    return hits[0] if len(hits) == 1 else None


def follow_sms(ctx, text, f, lang, rnd):
    """The next step of an SMS conversation, or None when the words are another request."""
    if TILE.search(text):
        return None
    asks, ctx.asks = ctx.asks, None
    k = ctx.focus if ctx.focus is not None and ctx.focus < len(ctx.items) else 0
    if asks == "body":  # the words are the answer to send
        if re.fullmatch(r"\W*(nein|nee|no|non|abbrechen|cancel|annule[rz]?|cancela)\W*", text, re.I) or \
                NOBODY.search(text) and len(text.split()) <= 3:
            return P(lang, f, de="Abgebrochen.", en="Cancelled.", fr="Annulé.", es="Cancelado.")
        body = text.strip(" \"'„“”«»")
        return sms_reply(ctx, k, body[:1].upper() + body[1:], f, lang)
    ctx.at = time.monotonic()
    if NEXT_MSG.search(text) and not REPLY.search(text) and pick_chat(ctx, text) is None:
        return sms_next(ctx, f, lang, rnd, read=bool(READ.search(text)))
    if not ctx.items:
        return None
    picked = pick_chat(ctx, text)
    k = k if picked is None else picked
    c = ctx.items[k]
    if REPLY.search(text):
        body = reply_body(text)
        if not body:
            ctx.focus, ctx.asks = k, "body"
            rnd.listen = FOLLOW_ASK
            return Ask(P(lang, f, de="Was soll ich antworten?", en="What should I reply?",
                         fr="Que dois-je répondre ?", es="¿Qué respondo?"))
        return sms_reply(ctx, k, body, f, lang)
    short = len(text.split()) <= 3
    if asks == "reply" and is_yes(text):
        ctx.focus, ctx.asks = k, "body"
        rnd.listen = FOLLOW_ASK
        return Ask(P(lang, f, de="Was soll ich antworten?", en="What should I reply?", fr="Que dois-je répondre ?",
                     es="¿Qué respondo?"))
    if asks == "read" and is_yes(text):
        return sms_read(ctx, k, f, lang, rnd)
    if asks in ("read", "reply") and short and NO.search(text):
        ctx.skip.add(c.tid)
        return sms_next(ctx, f, lang, rnd)
    if (CALLING.search(text) or BACK.search(text)) and len(text.split()) <= 6:
        forget()
        if c.name and "contacts" in ACCESS:
            return call_confirm((c.name, [("TEL", "CELL", c.address)]), "any", f, lang, rnd)
        return call_confirm(re.sub(r"[^\d+]", "", c.address), "any", f, lang, rnd)
    if READ.search(text):
        return sms_read(ctx, k, f, lang, rnd)
    if WHO_WROTE.search(text):
        read = asks == "reply"  # asked of the chat just read out: that one, and a reply is offered again
        ctx.focus, ctx.asks = k, "reply" if read else "read"
        rnd.listen = FOLLOW_ASK
        who = join_names([from_whom(x, lang) for x in ctx.items[:3]], lang) if picked is None and not read \
            else from_whom(c, lang)
        then = P(lang, f, de=("Möchten Sie antworten?", "Antworten?"), en="Reply?", fr="Vous répondez ?",
                 es=("¿Quiere responder?", "¿Respondes?")) if read else \
            P(lang, f, de=("Soll ich vorlesen?", "Vorlesen?"), en="Read it?", fr="Je lis ?", es="¿Lo leo?")
        return Ask(P(lang, f, de=f"Von {who}.", en=f"From {who}.", fr=f"De {who}.", es=f"De {who}.") + " " + then)
    if WHEN_SENT.search(text) and len(text.split()) <= 6:
        rows = chat_rows(c.tid, lang, 1)
        if rows:
            ctx.focus = k
            rnd.listen = FOLLOW_LISTEN
            return upper_first(sent_when(rows[-1][1], lang)) + "."
    return None


def sender_named(text):
    m = FROM_NAME.search(text)
    name = next((g for g in m.groups() if g), None) if m else None
    if not name:
        return None
    name = re.sub(r"^(mir|me|der|dem|den|die)\s+", "", name.strip(), flags=re.I)
    name = re.sub(r"\s+(vor|bitte|please|por favor)$", "", name, flags=re.I).strip(" ?.!")
    return name if name and not re.fullmatch(r"(heute|gestern|today|yesterday|hoy|ayer|aujourd'hui|hier)", name, re.I) \
        else None


def sms_from_contact(c, f, lang, rnd):
    """The chat with a contact: its unread messages, else its newest, read out."""
    who, fields = c
    tails = {tail(n) for _, n in phones(fields) if tail(n)}
    threads = [(tid, name, alias) for tid, name, alias in read_db(CHATTY_DB, CHATTY_THREADS) if tail(name) in tails]
    rows = [(chat_rows(tid, lang, 1) or [(0, 0, "")])[-1][0] for tid, _, _ in threads]
    if not threads or not max(rows):
        return P(lang, f, de=f"Von {who} finde ich keine Nachricht.", en=f"I can't find a message from {who}.",
                 fr=f"Je ne trouve pas de message de {who}.", es=f"No encuentro ningún mensaje de {who}.")
    tid, address, _ = threads[rows.index(max(rows))]
    ctx = sms_context(rnd, [Chat(tid, address, who)], lang)
    return sms_read(ctx, 0, f, lang, rnd)


def sms_entry(text, f, lang, rnd):
    """"Von wem ist die SMS?", "Lies die neue Nachricht vor", "Was hat Tom geschrieben?", "Wer hat mir zuletzt
    geschrieben?": the unread first, else the newest message."""
    name = sender_named(text)
    if name:
        if "contacts" not in ACCESS:
            return no_access("contacts", f, lang)
        c = pick_contact(name, f, lang, rnd, lambda c, r: sms_from_contact(c, f, lang, r))
        return c if isinstance(c, str) else sms_from_contact(c, f, lang, rnd)
    book = contacts_by_number() if "contacts" in ACCESS else {}
    chats = new_chats(book)
    if not chats:
        if NEW_WORD.search(text):
            return P(lang, f, de=("Sie haben keine neuen Nachrichten.", "Keine neuen Nachrichten."),
                     en="No new messages.", fr="Aucun nouveau message.",
                     es=("No tiene mensajes nuevos.", "No hay mensajes nuevos."))
        newest = read_db(CHATTY_DB, CHATTY_NEWEST)
        if not newest:
            return P(lang, f, de="Da ist keine Nachricht.", en="There are no messages.", fr="Aucun message.",
                     es="No hay ningún mensaje.")
        chat = chat_of(*newest[0], book)
        ctx = sms_context(rnd, [chat], lang)
        if WHO_WROTE.search(text) and not READ.search(text):
            rows = chat_rows(chat.tid, lang, 1)
            ctx.asks = "read"
            rnd.listen = FOLLOW_ASK
            when = sent_when(rows[-1][1], lang) if rows else ""
            return Ask(P(lang, f, de=f"Die letzte Nachricht kam {when} von {from_whom(chat, lang)}.",
                         en=f"The last message came {when} from {from_whom(chat, lang)}.",
                         fr=f"Le dernier message est arrivé {when}, de {from_whom(chat, lang)}.",
                         es=f"El último mensaje llegó {when}, de {from_whom(chat, lang)}.").replace("  ", " ") + " " +
                       P(lang, f, de=("Soll ich vorlesen?", "Vorlesen?"), en="Read it?", fr="Je lis ?", es="¿Lo leo?"))
        return sms_read(ctx, 0, f, lang, rnd)
    ctx = sms_context(rnd, chats, lang, "read")
    if READ.search(text):
        return sms_read(ctx, 0, f, lang, rnd)
    return offer_read(chats, f, lang)


# --- system updates: found and installed by plinius-software ----------------------------------------------------
# "Gibt es Updates?" asks plinius-software as Settings' Updates page does (--updates-json: checkupdates on a copy of
# the databases, nothing changes; measured 3 s); "Welche?" names them; "Bitte installieren" runs its plinius-pkg
# upgrade through pkexec, so Phosh asks for the PIN as in Settings. Once that is done the result is said, with the
# restart it needs (plinius-restart: the apps, Phosh or the phone), done after a spoken yes. Checking also works on
# the locked phone (package names are nobody's data); installing and restarting only on the unlocked one.
SOFTWARE = "/usr/bin/plinius-software"
PKG_HELPER = "/usr/lib/plinius-software/plinius-pkg"
RESTARTER = "/usr/lib/plinius-software/plinius-restart"
RESTART_RESULT = "/run/plinius-pkg/restart.json"  # what plinius-pkg upgrade found needs a restart
UPDATE_CHECK_TIMEOUT = 180  # seconds for the check; the button ends it earlier
UPDATE_NAMES = 6  # updates named at most; more are counted
PKEXEC_CANCELLED = (126, 127)  # the PIN was not given
UPDATE = {"running": False, "level": None, "apps": []}  # an installation under way; the restart the last one needs
UPDATE_WORDS = re.compile(r"\b((system|software)[- ]?)?updates?\b|\baktualisierung\w*|\baktualisier(e|en)?\b|"
                          r"\bmises? à jour\b|\bmet(s|tre)? à jour\b|\bactualizaci\w+|\bactualiz(a|ar|o|ad|ame)\b|"
                          r"\bactualíz\w+", re.I)
PLAY_IN = re.compile(r"\bspiel\w* (sie|die|das|es|alle)\b.*\bein\b", re.I)  # "Spiel sie ein": installed, not played
INSTALL = re.compile(r"\b(instal\w*|instál\w*|einspiel\w*|spiel\w* (sie|die|das|es|alle)\b.*\bein\b|aktualisier(e|en)?\b|"
                     r"mach\w* (sie|die|das|es|alle)\b|leg\w* los|go ahead|update (it|them|the phone|the system|everything|now)\b|"
                     r"met(s|tre)? à jour|fais(-les| les)\b|actualiza\b|actualízal\w*|actualizar\b|actualice\b|hazlo)|"
                     r"^\W*(please\s+)?update\b", re.I)
DONE = re.compile(r"\b(installiert|installed|aktualisiert|updated|installé(e|s|es)?|instalad[oa]s?|actualizad[oa]s?|"
                  r"wurden|worden)\b", re.I)  # asked whether they are installed: answered, never installed
LIST = re.compile(r"\b(welche\w*|was für|zähl\w* (sie |die )?auf|nenn\w*|lies\w*|vorlesen|which|what are they|list|"
                  r"name them|read them|lesquel\w*|quels?|quelles?|lis-les|cuál\w*|qué son|dime|léel\w*)\b", re.I)
RESTART_ASK = re.compile(r"\b(neu ?start\w*|start\w*\s+(\S+\s+){0,3}neu\b|neu (booten|hochfahren)|reboot\w*|restart\w*|"
                         r"redémarr\w*|reinici\w*)", re.I)
DEVICE = re.compile(r"\b(telefon|handy|smartphone|gerät|system|phone|device|téléphone|portable|appareil|système|"
                    r"teléfono|móvil|sistema|dispositivo)\b", re.I)
SHELL_WORD = re.compile(r"\b(phosh|oberfläche|benutzeroberfläche|interface|shell|interfaz)\b", re.I)
APPS_WORD = re.compile(r"\b(apps|anwendungen|programme|applications|aplicaciones)\b", re.I)
NEED = re.compile(r"\b(muss|müssen|musst|brauch\w*|nötig|need\w*|must|have to|faut|dois|doit|hay que|tengo que|"
                  r"tiene que|necesit\w*)\b", re.I)
PKGNAME = re.compile(r"^[a-z0-9@_+][a-z0-9@._+-]*$")


def update_request(text, intent):
    """Whether the text asks about updates or for a restart of the phone (not "Starte das Lied neu")."""
    if intent in ("call", "email", "message", "calendar", "contact") or SENDING.search(text):
        return False
    if RESTART_ASK.search(text):
        return bool(DEVICE.search(text) or SHELL_WORD.search(text) or APPS_WORD.search(text)
                    or len(text.split()) <= 3) and not FOREIGN.search(text)
    return bool(UPDATE_WORDS.search(text)) and not WEATHER.search(text)


def in_thread(work, stop=None):
    """work() in a thread while the main loop keeps running, as the model's answers are awaited: the button raises
    Cancelled here, and stop() ends the work."""
    job = {"conn": None, "stop": stop, "done": False, "cancelled": False, "result": None, "error": None}
    ctx = GLib.MainContext.default()

    def run():
        try:
            job["result"] = work()
        except Exception as e:
            job["error"] = e
        finally:
            job["done"] = True
            ctx.wakeup()

    WORK.append(job)
    try:
        threading.Thread(target=run, daemon=True).start()
        while not job["done"] and not job["cancelled"]:
            ctx.iteration(True)
    finally:
        WORK.remove(job)
    if job["cancelled"]:
        raise Cancelled()
    if job["error"] is not None:
        raise job["error"]
    return job["result"]


def update_check(timeout=UPDATE_CHECK_TIMEOUT):
    """plinius-software's check (a dict: code, packages as [name, old, new], flatpaks as [id, version, remote],
    held), None when there was none (offline, no plinius-software)."""
    proc = {}

    def check():
        p = proc["p"] = subprocess.Popen([SOFTWARE, "--updates-json"], stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL, text=True)
        try:
            out, _ = p.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            p.kill()
            p.communicate()
            raise
        return json.loads(out)

    def stop():
        if proc.get("p") is not None:
            proc["p"].terminate()

    try:
        found = in_thread(check, stop)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    return found if isinstance(found, dict) and found.get("code") in (0, 2) else None


def app_name(desktop_ids):
    """The name of the first of these apps the app grid shows, None for none."""
    for d in desktop_ids:
        try:
            info = Gio.DesktopAppInfo.new(d)
        except (TypeError, GLib.Error):
            info = None
        if info is not None and info.should_show():
            return info.get_name()
    return None


def spoken_package(pkg):
    """A package's name as said: "gnome-control-center-plinius" as "gnome control center". Android's image comes
    with a name of its own ("Android 16 (LineageOS 23.2)")."""
    if not PKGNAME.match(pkg):
        return pkg
    return re.sub(r"-plinius$", "", pkg).replace("-", " ").replace("_", " ")


def update_names(found):
    """What to say for the updates: the app's name for a package that brings an app, else the package's name; Flatpak
    apps by their names. Apps first, each name once."""
    pkgs = [p[0] for p in found.get("packages") or []]
    real = [p for p in pkgs if PKGNAME.match(p)]
    desktops = {}
    if real:
        try:
            out = subprocess.run(["pacman", "-Ql", "--", *real], capture_output=True, text=True, timeout=20).stdout
        except (OSError, subprocess.TimeoutExpired):
            out = ""
        for line in out.splitlines():
            pkg, _, path = line.partition(" ")
            if path.startswith("/usr/share/applications/") and path.endswith(".desktop"):
                desktops.setdefault(pkg, []).append(os.path.basename(path))
    apps, others = [], []
    for p in pkgs:
        name = app_name(desktops.get(p, []))
        (apps if name else others).append(name or spoken_package(p))
    for app_id, *_ in found.get("flatpaks") or []:
        apps.append(app_name([app_id + ".desktop"]) or app_id.rsplit(".", 1)[-1])
    names, seen = [], set()
    for n in apps + others:
        if n.casefold() not in seen:
            seen.add(n.casefold())
            names.append(n)
    return names


def say_updates(names, lang):
    if len(names) <= UPDATE_NAMES:
        return join_names(names, lang) + "."
    more = len(names) - (UPDATE_NAMES - 1)
    return ", ".join(names[:UPDATE_NAMES - 1]) + {"de": f" und {more} weitere.", "en": f" and {more} more.",
                                                  "fr": f" et {more} autres.", "es": f" y {more} más."}.get(
        lang, f" and {more} more.")


def round_locked(rnd):
    return rnd.locked if getattr(rnd, "locked", None) is not None else locked()


def still_installing(f, lang):
    return P(lang, f, de=("Die Updates werden gerade installiert.", "Die Updates laufen noch."),
             en="The updates are being installed.", fr="Les mises à jour sont en cours d'installation.",
             es="Las actualizaciones se están instalando.")


def held_text(f, lang):
    return P(lang, f, de=("Ein Systemupdate wird noch getestet und kommt von selbst.",
                          "Ein Systemupdate wird noch getestet, das kommt von selbst."),
             en="A system update is still being tested and will come by itself.",
             fr="Une mise à jour du système est encore en test et arrivera d'elle-même.",
             es="Una actualización del sistema aún se está probando y llegará sola.")


def do_update(text, f, lang, rnd):
    """"Gibt es Updates?", "Welche Updates gibt es?", "Installier die Updates", "Starte das Telefon neu"."""
    if RESTART_ASK.search(text):
        return restart_request(text, f, lang, rnd)
    if UPDATE["running"]:
        return still_installing(f, lang)
    install = bool(INSTALL.search(text)) and not QFORM.search(text) and not DONE.search(text)
    if install and round_locked(rnd):
        return unlock_first(f, lang)
    found = update_check()
    if found is None:
        return P(lang, f, de=("Ich konnte nicht nach Updates schauen. Ist das Telefon online?",
                              "Ich konnte nicht nachschauen. Bist du online?"),
                 en="I couldn't check for updates. Is the phone online?",
                 fr="Je n'ai pas pu chercher de mises à jour. Le téléphone est-il en ligne ?",
                 es=("No he podido buscar actualizaciones. ¿Está el teléfono conectado?",
                     "No he podido buscar actualizaciones. ¿Tienes conexión?"))
    n = len(found.get("packages") or []) + len(found.get("flatpaks") or [])
    if not n:
        reply = P(lang, f, de=("Nein, das System ist auf dem neuesten Stand.", "Nein, alles aktuell."),
                  en="No, everything is up to date.", fr="Non, tout est à jour.",
                  es=("No, todo está al día.", "No, todo al día."))
        return reply + " " + held_text(f, lang) if found.get("held") else reply
    if install:
        return start_install(f, lang)
    names = update_names(found)
    remember(rnd, "updates", names, lang)
    if LIST.search(text):
        return say_updates(names, lang)
    return P(lang, f, de=("Ja, es gibt ein Update.", "Ja, eins.") if n == 1 else
             (f"Ja, es gibt {n} Updates.", f"Ja, {n} Stück."),
             en="Yes, one update." if n == 1 else f"Yes, {n} updates.",
             fr="Oui, une mise à jour." if n == 1 else f"Oui, {n} mises à jour.",
             es="Sí, una actualización." if n == 1 else f"Sí, {n} actualizaciones.")


def follow_updates(ctx, text, f, lang, rnd):
    """"Welche?" names the updates found, "Bitte installieren" installs them. Anything else is a new request."""
    if len(text.split()) > 10 or (FOREIGN.search(text) and not PLAY_IN.search(text)) or TILE.search(text) \
            or RESTART_ASK.search(text):
        return None
    if INSTALL.search(text) and not QFORM.search(text) and not DONE.search(text):
        forget()
        if UPDATE["running"]:
            return still_installing(f, lang)
        if round_locked(rnd):
            return unlock_first(f, lang)
        return start_install(f, lang)
    if LIST.search(text) or MORE.search(text):
        ctx.at = time.monotonic()
        rnd.listen = FOLLOW_LISTEN
        return say_updates(ctx.items, lang)
    return None


def start_install(f, lang):
    """Said first, then installed: the PIN dialog comes after the words, and the button during them stops it all."""
    return SpeakThen(P(lang, f, de="Die Updates werden installiert.", en="Installing the updates.",
                       fr="J'installe les mises à jour.", es="Instalo las actualizaciones."),
                     lambda: run_upgrade(f, lang))


def run_upgrade(f, lang):
    """plinius-pkg upgrade through pkexec, without waiting: the assistant stays free meanwhile, and the result is said
    once it is there (upgrade_done). plinius-pkg runs as a unit of its own and goes on if the assistant ends."""
    UPDATE.update(running=True, level=None, apps=[])
    log({"update": "started"})
    try:
        proc = Gio.Subprocess.new(["pkexec", PKG_HELPER, "upgrade"],
                                  Gio.SubprocessFlags.STDOUT_SILENCE | Gio.SubprocessFlags.STDERR_SILENCE)
    except GLib.Error:
        upgrade_done(1, f, lang)
        return

    def done(p, res):
        try:
            p.wait_finish(res)
            code = p.get_exit_status() if p.get_if_exited() else 1
        except GLib.Error:
            code = 1
        upgrade_done(code, f, lang)

    proc.wait_async(None, done)


def upgrade_done(code, f, lang):
    UPDATE["running"] = False
    log({"update": "done", "code": code})
    if code in (0, 7, 13):  # system packages, only Flatpak apps, only Android's image
        return installed(f, lang)
    if code in PKEXEC_CANCELLED:
        text = P(lang, f, de="Abgebrochen, es wurde nichts installiert.", en="Cancelled, nothing was installed.",
                 fr="Annulé, rien n'a été installé.", es="Cancelado, no se ha instalado nada.")
    elif code == 6:
        text = P(lang, f, de=("Es gab nichts zu installieren.", "Da war nichts zu installieren."),
                 en="There was nothing to install.", fr="Il n'y avait rien à installer.", es="No había nada que instalar.")
    elif code == 9:
        text = P(lang, f, de=("Es läuft schon eine andere Installation.", "Da läuft schon eine Installation."),
                 en="Another installation is already running.", fr="Une autre installation est déjà en cours.",
                 es="Ya hay otra instalación en marcha.")
    elif code == 10:
        text = P(lang, f, de=("Der Akku ist zu schwach. Bitte schließen Sie das Ladegerät an.",
                              "Der Akku ist zu schwach, häng das Handy ans Ladegerät."),
                 en="The battery is too low. Please connect the charger.",
                 fr="La batterie est trop faible. Branchez le chargeur.",
                 es=("La batería está demasiado baja. Conecte el cargador.",
                     "La batería está demasiado baja. Conecta el cargador."))
    elif code == 12:
        text = P(lang, f, de="Die Updates ließen sich nicht überprüfen, es wurde nichts installiert.",
                 en="The updates could not be verified; nothing was installed.",
                 fr="Les mises à jour n'ont pas pu être vérifiées ; rien n'a été installé.",
                 es="No se pudieron verificar las actualizaciones; no se ha instalado nada.")
    else:
        text = P(lang, f, de=("Die Installation hat nicht geklappt. Versuchen Sie es in den Einstellungen unter Updates.",
                              "Die Installation hat nicht geklappt. Versuch es in den Einstellungen unter Updates."),
                 en="The installation failed. Try it in Settings, Updates.",
                 fr="L'installation a échoué. Essayez dans Paramètres, Mises à jour.",
                 es=("La instalación ha fallado. Inténtelo en Configuración, Actualizaciones.",
                     "La instalación ha fallado. Inténtalo en Configuración, Actualizaciones."))
    announce(text, f, lang)


def restart_apps(result):
    """The names of this user's apps a restart closes and opens again, as one list."""
    names = []
    for a in result.get("apps") or []:
        if a.get("uid") != os.getuid() or not a.get("id"):
            continue
        name = app_name([a["id"] + ".desktop"]) or a["id"]
        if name not in names:
            names.append(name)
    return names


def need_restart(level, apps, f, lang):
    """What has to restart for the new versions, said."""
    if level == "apps":
        many = len(apps) > 1
        who = join_names(apps, lang)
        return P(lang, f, de=f"Dafür {'müssen' if many else 'muss'} {who} neu starten.",
                 en=f"{who} must restart for them.",
                 fr=f"{who} {'doivent' if many else 'doit'} redémarrer pour cela.",
                 es=f"{who} {'tienen' if many else 'tiene'} que reiniciarse.")
    if level == "ui":
        return P(lang, f, de=("Dafür muss Phosh neu starten, das Telefon wird dabei gesperrt.",
                              "Phosh muss dafür neu starten, das Handy sperrt sich dabei."),
                 en="Phosh must restart for them; the phone locks.",
                 fr="Phosh doit redémarrer pour cela, le téléphone se verrouille.",
                 es=("Phosh tiene que reiniciarse y el teléfono se bloqueará.",
                     "Phosh tiene que reiniciarse y el móvil se bloqueará."))
    return P(lang, f, de=("Dafür muss das Telefon neu starten.", "Das Handy muss dafür neu starten."),
             en="The phone must restart for them.", fr="Le téléphone doit redémarrer pour cela.",
             es=("El teléfono tiene que reiniciarse.", "El móvil tiene que reiniciarse."))


def installed(f, lang):
    """The installation is done: said, with the restart it needs asked about (on the locked phone only named: a yes
    from whoever is near would restart it)."""
    try:
        with open(RESTART_RESULT) as fh:
            result = json.load(fh)
    except (OSError, ValueError):
        result = {}
    result = result if isinstance(result, dict) else {}
    level = result.get("level", "reboot")  # without an answer a reboot, as Settings offers
    apps = restart_apps(result)
    if level not in ("apps", "ui", "reboot") or (level == "apps" and not apps):
        level = None
    UPDATE.update(level=level, apps=apps)
    done = P(lang, f, de=("Die Updates sind installiert.", "Die Updates sind drauf."), en="The updates are installed.",
             fr="Les mises à jour sont installées.", es="Las actualizaciones están instaladas.")
    if level is None:
        return announce(done, f, lang)
    need = done + " " + need_restart(level, apps, f, lang)
    if locked():
        return announce(need, f, lang)
    question = need + " " + P(lang, f, de=("Jetzt neu starten?", "Jetzt?"), en="Restart now?",
                              fr="Redémarrer maintenant ?", es=("¿Reinicio ahora?", "¿Ahora?"))
    return announce(question, f, lang, Confirm(question, lambda: restart_now(level)))


def restart_request(text, f, lang, rnd):
    """"Starte das Telefon neu" (always), "Starte Phosh neu" and "Starte die Apps neu" (after an update that needs
    it), "Muss ich neu starten?"."""
    pending = UPDATE["level"]
    if UPDATE["running"]:
        return P(lang, f, de=("Erst wenn die Updates installiert sind.", "Erst wenn die Updates drauf sind."),
                 en="Once the updates are installed.", fr="Une fois les mises à jour installées.",
                 es="Cuando las actualizaciones estén instaladas.")
    if NEED.search(text) or QFORM.search(text):
        if pending is None:
            return P(lang, f, de=("Nein, ein Neustart ist nicht nötig.", "Nein, nicht nötig."),
                     en="No, no restart is needed.", fr="Non, pas besoin de redémarrer.",
                     es=("No, no hace falta reiniciar.", "No, no hace falta."))
        return need_restart(pending, UPDATE["apps"], f, lang)
    if round_locked(rnd):
        return unlock_first(f, lang)
    wants = "ui" if SHELL_WORD.search(text) else "apps" if APPS_WORD.search(text) else \
        "reboot" if DEVICE.search(text) or pending is None else pending
    if wants in ("ui", "apps") and pending in (None, "reboot"):
        if pending == "reboot":
            return need_restart("reboot", [], f, lang)
        return P(lang, f, de=("Das ist gerade nicht nötig.", "Ist gerade nicht nötig."), en="That isn't needed now.",
                 fr="Ce n'est pas nécessaire pour l'instant.", es="Ahora no hace falta.")
    if wants == "apps" and not UPDATE["apps"]:
        wants = "ui"  # the update needs Phosh, which brings the apps along
    if wants == "reboot":
        question = P(lang, f, de=("Soll ich das Telefon neu starten?", "Handy neu starten?"), en="Restart the phone?",
                     fr=("Voulez-vous redémarrer le téléphone ?", "Je redémarre le téléphone ?"),
                     es=("¿Reinicio el teléfono?", "¿Reinicio el móvil?"))
    elif wants == "ui":
        question = P(lang, f, de=("Soll ich Phosh neu starten? Das Telefon wird dabei gesperrt.",
                                  "Phosh neu starten? Das Handy sperrt sich dabei."),
                     en="Restart Phosh? The phone locks.", fr="Redémarrer Phosh ? Le téléphone se verrouille.",
                     es=("¿Reinicio Phosh? El teléfono se bloqueará.", "¿Reinicio Phosh? El móvil se bloqueará."))
    else:
        who = join_names(UPDATE["apps"], lang)
        question = P(lang, f, de=(f"Soll ich {who} neu starten?", f"{who} neu starten?"), en=f"Restart {who}?",
                     fr=f"Redémarrer {who} ?", es=f"¿Reinicio {who}?")
    return Confirm(question, lambda: restart_now(wants))


def restart_now(level):
    """After the yes: the phone through logind, or the apps or Phosh through plinius-restart in a scope of its own
    (it restarts this assistant too). Nothing said."""
    UPDATE.update(level=None, apps=[])
    log({"update": "restart", "level": level})
    if level == "reboot":
        call(Gio.bus_get_sync(Gio.BusType.SYSTEM), "org.freedesktop.login1", "/org/freedesktop/login1",
             "org.freedesktop.login1.Manager", "Reboot", GLib.Variant("(b)", (True,)), timeout=30000)
    else:
        Gio.Subprocess.new(["systemd-run", "--user", "--scope", "--collect", "--quiet", "--",
                            RESTARTER, "apply", level, RESTART_RESULT], Gio.SubprocessFlags.NONE)
    return None


def announce(text, f, lang, confirm=None):
    """Say what came later (an installation finished) once nothing else is under way; a question then waits for its
    answer like any other. Returns False: as a GLib source it runs once."""
    if CURRENT is not None or SPEAKING is not None or MEMO_STATE["on"]:
        GLib.timeout_add_seconds(2, announce, text, f, lang, confirm)
        return False
    record("a", text)
    log({"intent": "update", "text": text, "asks": confirm is not None})

    def listen():
        global CURRENT
        feedback("button-pressed")
        try:
            CURRENT = Round("confirm", confirm, lang, "formal" if f else "casual")
        except GLib.Error as e:
            log({"result": "dictate failed", "error": e.message})
            end_round()

    try:
        speak(text, lang, then=listen if confirm is not None else None)
    except GLib.Error:
        pass  # no voice: Settings' Updates page still has it
    return False


# --- new SMS read aloud as they come (with a headset or car kit, or always) --------------------------------------
CHATTY_LAST = "SELECT COALESCE(MAX(id), 0) FROM messages"
CHATTY_NEW = ("SELECT m.id, t.name, t.alias, m.body, m.body_type, t.id FROM messages m JOIN threads t ON t.id = m.thread_id "
              "WHERE m.id > ? AND m.direction = 1 AND t.visibility = 0 AND m.time >= ? ORDER BY m.id")
READ_EVERY = 5     # seconds between two looks at Chatty's history
READ_RECENT = 600  # seconds a message may be old and still be read aloud (one that came during a call)
READ_ALOUD = {"last": None}  # the newest message id seen


def read_messages_mode():
    """GNOME Settings > Assistant, "Read new messages aloud": off, headset (only with a Bluetooth headset or car kit as the
    output) or always; headset without the key."""
    source = Gio.SettingsSchemaSource.get_default()
    schema = source.lookup(AI_SCHEMA, True) if source is not None else None
    if schema is None or not schema.has_key("read-messages"):
        return "headset"
    return Gio.Settings.new(AI_SCHEMA).get_string("read-messages")


def calls_busy():
    """A call rings, is being dialled, held or talked on in Calls."""
    try:
        if call(SESSION, "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "NameHasOwner",
                GLib.Variant("(s)", ("org.gnome.Calls",)))[0] is not True:
            return False
        objs = call(SESSION, "org.gnome.Calls", "/org/gnome/Calls", "org.freedesktop.DBus.ObjectManager",
                    "GetManagedObjects")[0]
    except (GLib.Error, TypeError, IndexError):
        return False
    return any(1 <= (o.get(CALLS_CALL) or {}).get("State", 0) <= 5 for o in objs.values())


def message_body(body, kind, lang):
    if kind in (3, 4):  # HTML
        body = html.unescape(re.sub(r"<[^>]+>", " ", body or ""))
    elif kind == 2:  # HTML-escaped text
        body = html.unescape(body or "")
    elif kind not in (0, 1):  # a link, a place, a file, a picture
        return {"de": "ein Anhang", "en": "an attachment", "fr": "une pièce jointe", "es": "un archivo adjunto"}[lang]
    body = re.sub(r"\s+", " ", body or "").strip()
    return body if len(body) <= 300 else body[:300].rsplit(" ", 1)[0] + " …"


def watch_messages():
    """Every READ_EVERY seconds; a failure costs a log line, never the watch."""
    try:
        announce_messages()
    except Exception as e:
        log({"error": "read aloud: " + type(e).__name__})
    return True


def announce_messages():
    """New incoming SMS in Chatty's history are read aloud: not during a conversation or a call (they wait until
    it is over, up to READ_RECENT seconds), only with the setting, the messages area and, when locked, the
    assistant allowed on the lock screen. Who sent it is a contact's name only with the contacts area. On the
    locked phone the loudspeaker says only who wrote, never what (a one-time code would be read to the room):
    the text only into a headset."""
    rows = read_db(CHATTY_DB, CHATTY_LAST)
    last = rows[0][0] if rows else None
    if last is None or READ_ALOUD["last"] is None or last < READ_ALOUD["last"]:
        READ_ALOUD["last"] = last  # the first look, or a new database: what is there is old
        return
    if last == READ_ALOUD["last"] or CURRENT is not None or SPEAKING is not None or calls_busy():
        return
    since, READ_ALOUD["last"] = READ_ALOUD["last"], last
    p, mode = prefs(), read_messages_mode()
    if mode == "off" or "messages" not in p["data-access"]:
        return
    headset, held = default_sink().startswith(HEADSET_SINK), locked()
    if mode == "headset" and not headset or held and not p["lock-screen"]:
        return
    new = read_db(CHATTY_DB, CHATTY_NEW, (since, int(time.time()) - READ_RECENT))
    if not new:
        return
    lang = home_lang()
    book = contacts_by_number() if "contacts" in p["data-access"] else {}
    unknown = {"de": "einer unbekannten Nummer", "en": "an unknown number", "fr": "un numéro inconnu",
                                                                            "es": "un número desconocido"}[lang]
    lines, senders = [], []
    for _, address, alias, body, kind, _ in new[:3]:
        c = book.get(tail(address or ""))
        who = c[0] if c else alias if alias and not re.fullmatch(r"[\d\s+()/-]+", alias) else unknown
        text = message_body(body, kind, lang)
        lines.append(f"{who}: {text}" if text.endswith((".", "!", "?", "…")) else f"{who}: {text}.")
        if who not in senders:
            senders.append(who)
    more = len(new) - len(lines)
    if held and not headset:  # who wrote, not what: the room hears it (more than three: only how many)
        names = join_names(senders, lang) if not more else ""
        said = P(lang, False, de=f"Neue Nachricht von {names}." if len(new) == 1 else
                 f"{len(new)} neue Nachrichten" + (f", von {names}." if names else "."),
                 en=f"New message from {names}." if len(new) == 1 else
                 f"{len(new)} new messages" + (f", from {names}." if names else "."),
                 fr=f"Nouveau message de {names}." if len(new) == 1 else
                 f"{len(new)} nouveaux messages" + (f", de {names}." if names else "."),
                 es=f"Mensaje nuevo de {names}." if len(new) == 1 else
                 f"{len(new)} mensajes nuevos" + (f", de {names}." if names else "."))
        record("a", said)
        if not DRY:
            speak(said, lang)
        return
    head = P(lang, False, de="Neue Nachricht von " if len(new) == 1 else f"{len(new)} neue Nachrichten. ",
             en="New message from " if len(new) == 1 else f"{len(new)} new messages. ",
             fr="Nouveau message de " if len(new) == 1 else f"{len(new)} nouveaux messages. ",
             es="Mensaje nuevo de " if len(new) == 1 else f"{len(new)} mensajes nuevos. ")
    said = head + " ".join(lines) + ({"de": f" Und {more} weitere.", "en": f" And {more} more.",
                                      "fr": f" Et {more} autres.", "es": f" Y {more} más."}[lang] if more else "")
    chats = {}
    for mid, address, alias, _, _, tid in new[:3]:  # read out: "Antworte: …" goes to the last one
        SMS_SEEN[tid] = max(SMS_SEEN.get(tid, 0), mid)
        chats[tid] = chat_of(tid, address, alias, book)
    sms_context(None, list(chats.values()), lang, focus=len(chats) - 1)
    record("a", said)
    if not DRY:
        speak(said, lang)  # the speech turns the music down while it speaks


# --- follow-up questions -----------------------------------------------------------------------------------
FOLLOW_CONTEXT = 120  # seconds the last answer can be asked about
FOLLOW_LISTEN = 5     # seconds the microphone stays open after a spoken answer, for the next request
FOLLOW_ASK = 7        # ... after "Wen meinen Sie?"
LAST = None


class Context:
    """What the last answer named (kind "events", "contacts" or "numbers"). In memory only, never logged; gone after
    FOLLOW_CONTEXT seconds and when the phone locks."""

    def __init__(self, kind, items, lang, said=None, day=None, resume=None, learn=None):
        self.kind, self.items, self.lang, self.day, self.resume = kind, list(items), lang, day, resume
        self.learn = learn  # the name as heard: the contact picked is learned for it
        self.asks, self.skip = None, set()  # an SMS conversation: the question asked, the chats passed over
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


ORDINALS = [r"erste[nmrs]?|first|premi(?:er|ère)|nummer eins|number one|numéro un|primer[oa]?|(el|la) uno|número uno",
            r"zweite[nmrs]?|second|deuxième|seconde|nummer zwei|number two|numéro deux|segund[oa]|número dos",
            r"dritte[nmrs]?|third|troisième|nummer drei|number three|numéro trois|tercer[oa]?|número tres",
            r"vierte[nmrs]?|fourth|quatrième|nummer vier|number four|numéro quatre|cuart[oa]|número cuatro",
            r"fünfte[nmrs]?|fifth|cinquième|quint[oa]"]
LAST_ONE = re.compile(r"\b(letzte[nmrs]?|last( one)?|derni(er|ère)|últim[oa])\b", re.I)
# another request, not a question about the last answer
FOREIGN = re.compile(r"\b(spiel\w*|play|album|lied|song|radio|sender|podcast|playlist|joue|timer|wecker|minuteur|"
                     r"licht|lampe|taschenlampe|torch|wlan|wi-?fi|bluetooth|lautlos|lauter|leiser|helligkeit|"
                     r"mail|e-mail|sms|nachricht|schreib\w*|write|écris|uhr ist|spät|time is it|quelle heure|akku|battery|"
                     r"pon\b|ponme|reproduce|canción|emisora|temporizador|alarma|linterna|wifi|correo|mensaje|escribe|"
                     r"qué hora|batería)\b", re.I)
MORE = re.compile(r"\b(welche noch|was noch|sonst noch|die (anderen|restlichen|übrigen)|den rest|und weiter|weitere|"
                  r"(the )?others|what else|any more|the rest|les autres|quoi d'autre|et encore|(los|las) demás|"
                  r"qué más|algo más|el resto|(los|las) otr[oa]s)\b", re.I)
AFTER = re.compile(r"^(und )?(danach|dann)\b|\b(der|den|die) nächsten?\b(?!\s+(woche|monat|tag|termin))|what('s| is) (after|next)|"
                   r"\band then\b|\bafter that\b|\bet après\b|\bensuite\b|^(y )?(después|luego)\b|\by después\b|"
                   r"\b(el|la) siguiente\b|\bdanach\b|\banschlie(ß|ss)end\b|\bals nächstes\b|\bafterwards\b|"
                   r"\bthe one after\b|\bnext one\b|\b(le|la) suivante?\b|\bdespués de (ese|esa|eso)\b", re.I)
BEFORE = re.compile(r"\b(davor|vorher|(der|den) vorherige[nm]?|before (that|it)|the one before|previous one|"
                    r"avant (ça|celui-ci|cela)|(le|la) précédente?|antes de (ese|esa|eso)|(el|la) anterior)\b", re.I)
WHERE = re.compile(r"\b(wo|wohin|ort|adresse|where|location|place|où|lieu|adresse|dónde|lugar|dirección)\b", re.I)
UNTIL = re.compile(r"\b(bis wann|wie lange|endet|ende|aufhör\w*|how long|until when|when does it end|ends?|"
                   r"jusqu'à quand|combien de temps|fin(it)?|hasta cuándo|cuánto dura|termina)\b", re.I)
ABOUT = re.compile(r"\b(worum|notiz|notizen|beschreibung|details?|einzelheiten|about|notes?|description|"
                   r"de quoi|détails?|de qué (va|trata)|notas?|descripción|detalles?)\b", re.I)
WHEN = re.compile(r"\b(wann|uhrzeit|um wie viel|when|what time|quand|à quelle heure|cuándo|a qué hora)\b", re.I)
WHICH = re.compile(r"\b(welche[rsn]?|was für|was (ist|sind) (das|die|es)|which|what are (they|those)|what is it|"
                   r"lesquels|lesquelles|lequel|laquelle|quels?|quelles?|c'est quoi|cuál\w*|qué (citas|son|es))\b", re.I)
CALLING = re.compile(r"\b(ruf\w*|anruf\w*|call|appel\w*|wähl\w*|llam\w*)\b", re.I)
PRONOUN = re.compile(r"\b(der|die|das|den|dem|er|sie|es|ihn|dort|da|it|that|this|there|il|elle|ça|celui|celle|là|"
                     r"ese|esa|eso|ahí|allí|él|ella)\b", re.I)
CHANGE = re.compile(r"\b(lösch\w*|entfern\w*|streich\w*|absag\w*|sag\w* .*\bab|verschieb\w*|verleg\w*|delete|remove|cancel|"
                    r"move|supprim\w*|annul\w*|déplac\w*|borr\w*|bórr\w*|elimin\w*|cancel\w*|mueve|mover|muév\w*|"
                    r"cambi\w*)\b", re.I)
NOBODY = re.compile(r"\b(keine[nr]?|niemand\w*|none|neither|nobody|aucun\w*|personne|abbrech\w*|vergiss|egal|"
                    r"never ?mind|laisse tomber|ninguno|ninguna|nadie|olvídalo|déjalo|da igual|cancela\w*)\b", re.I)
STOPWORDS = {"termin", "termine", "heute", "morgen", "event", "meeting", "rendez", "vous", "danach", "noch", "cita", "citas",
             "hoy", "manana", "reunion"}  # folded, as words_of gives them


MONTH_ANY = "|".join(sorted({m.lower() for names in MONTHS.values() for m in names}, key=len, reverse=True))
# a day of the month said with an ordinal ("am zweiten", "zweiten Januar", "January second"): not one of the events
DATE_ORDINAL = re.compile(r"\b(?:am|on the)\s+\w+|\b\w+\s+(?:de\s+|of\s+)?(?:" + MONTH_ANY + r")\b|"
                          r"\b(?:" + MONTH_ANY + r")\s+(?:the\s+)?\w+", re.I)


def ordinal(text, n):
    """Index the text counts to ("der zweite" -> 1, "der letzte" -> n - 1), or None."""
    text = DATE_ORDINAL.sub(" ", text)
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
             fr=f"Il n'y en avait que {n}.", es=(f"Solo había {n}.", f"Solo eran {n}."))


def unclear(text):
    """Letters alone, one by one ("T S F" heard for "Und morgen?"): no request is made of them."""
    words = re.findall(r"\w+", text)
    return bool(words) and all(len(w) == 1 and not w.isdigit() for w in words)


def follow_up(ctx, text, f, lang, rnd):
    """Reply to a question about the last answer, or None when the text is a new request."""
    if ctx.kind == "updates":
        return follow_updates(ctx, text, f, lang, rnd)
    if ctx.kind == "news":  # "Lies die Nachrichten vor" names what FOREIGN takes for a new request
        return follow_news(ctx, text, f, lang, rnd)
    if ctx.kind == "alarms":  # "Den Wecker um sieben" names a Wecker, which FOREIGN takes for a new request
        return follow_alarms(ctx, text, f, lang, rnd)
    if ctx.kind == "files":  # a file's name can be any word
        return follow_files(ctx, text, f, lang, rnd)
    if ctx.kind == "draft":  # a title can be any word
        return follow_draft(ctx, text, f, lang, rnd)
    if ctx.kind == "sms":  # an answer to send can be any word
        return follow_sms(ctx, text, f, lang, rnd)
    if len(text.split()) > 10 or FOREIGN.search(text) or TILE.search(text):
        return None
    ctx.at = time.monotonic()  # a conversation keeps its context
    return {"contacts": follow_contacts, "numbers": follow_numbers}.get(ctx.kind, follow_events)(ctx, text, f, lang, rnd)


NO = re.compile(r"\b(nein|nee|nö|no|non|nicht|nine|falsch|wrong|faux|incorrecto)\b", re.I)


def follow_contacts(ctx, text, f, lang, rnd):
    n = len(ctx.items)
    i = ordinal(text, n)
    if i is None and n == 1 and ctx.learn is not None:  # the answer to "Meinst du …?"
        if NO.search(text):
            forget()
            rnd.listen = FOLLOW_ASK
            return P(lang, f, de=("Dann sagen Sie bitte den ganzen Namen.", "Dann sag bitte den ganzen Namen."),
                     en="Then please say the full name.", fr="Alors dites le nom complet.",
                                                          es=("Entonces dígame el nombre completo, por favor.", "Entonces dime el nombre completo."))
        if is_yes(text):
            i = 0
    if i is None:
        names = [words_of(fn) for fn, _ in ctx.items]
        common = set.intersection(*names) if n > 1 else set()  # one asked about: any word of it names it
        said = words_of(text)
        hits = [k for k, w in enumerate(names) if (w - common) & said]
        i = hits[0] if len(hits) == 1 else None
    if i is None:
        if NOBODY.search(text):
            forget()
            return P(lang, f, de="Abgebrochen.", en="Cancelled.", fr="Annulé.", es="Cancelado.")
        if len(text.split()) > 3:
            return None
        rnd.listen = FOLLOW_ASK
        lst = join_names([fn for fn, _ in ctx.items], lang, {"de": " oder ", "en": " or ", "fr": " ou ", "es": " o "})
        return P(lang, f, de=(f"Wen meinen Sie: {lst}?", f"Wen meinst du: {lst}?"), en=f"Who do you mean: {lst}?",
                 fr=f"Qui voulez-vous dire : {lst} ?",
                 es=(f"¿A quién se refiere: {lst}?", f"¿A quién te refieres: {lst}?"))
    if i >= n:
        rnd.listen = FOLLOW_ASK
        return only_n(n, f, lang)
    forget()
    if ctx.learn is not None:
        learn_contact(ctx.learn, ctx.items[i][0])
    return ctx.resume(ctx.items[i], rnd)


def day_in_ctx(ctx, text, today):
    """The day the text names; over a span listed before, a weekday is the one in it ("Was war das am Montag um
    15 Uhr?" after "übernächste Woche")."""
    day = parse_day(text, today)
    if day and day[1] == 1 and ctx.day and ctx.day[1] > 1 and not 0 <= (day[0] - ctx.day[0]).days < ctx.day[1] and \
            any(re.search(rx, text, re.I) for rx in WEEKDAYS):
        inside = [ctx.day[0] + datetime.timedelta(k) for k in range(min(ctx.day[1], 7))]
        same = [d for d in inside if d.weekday() == day[0].weekday()]
        if same:
            return same[0], 1
    return day


def pick_events(ctx, text, day=None):
    """Indexes of the events the text points at: by count, by start time or by a word of the title; of the one
    day named when the events were of several."""
    i = ordinal(text, len(ctx.items))
    if i is not None:
        return [i]
    on_day = day is not None and day[1] == 1 and ctx.day is not None and ctx.day[1] > 1

    def fits(e):
        return not on_day or e.start.date() == day[0]
    clock = parse_clock(text)
    if clock:
        hits = [k for k, e in enumerate(ctx.items)
                if fits(e) and not e.allday and (e.start.hour % 12, e.start.minute) == (clock[0] % 12, clock[1])]
        if hits:
            return hits
    said = words_of(text) - STOPWORDS
    hits = [k for k, e in enumerate(ctx.items) if fits(e) and said & {w for w in words_of(e.summary) if len(w) >= 4}]
    if not hits and on_day and not clock:  # "Was ist am Montag?" after a week: the events of that day
        hits = [k for k, e in enumerate(ctx.items) if fits(e)]
    return hits


FILLER = {"bitte", "mal", "doch", "noch", "einfach", "gleich", "please", "just", "plait", "favor", "termin", "termine",
          "event", "meeting", "appointment", "rendez", "cita", "reunion", "wieder", "again", "nouveau"}  # folded


def names_other(text):
    """A change names something (a title word, a day) that is none of the events just listed."""
    today = datetime.date.today()
    if parse_day(text, today):
        return True
    rest = {w for w in words_of(CHANGE.sub(" ", PRONOUN.sub(" ", text))) if len(w) >= 4} - FILLER - STOPWORDS
    return bool(rest)


def say_dated(evs, lang, today):
    return ", ".join(f"{say_day(e.start.date(), lang, today)} {say_events([e], lang, today)}" for e in evs)


SPAN_END = re.compile(r"week-?ends?|fin de semana|wochenende|monatsende|\b(ende|end|fin)\s+(der|dieser|des|dieses|"
                      r"of the|of this|de la|de cette|du|de)\s+\w+", re.I)


def follow_events(ctx, text, f, lang, rnd):
    today = datetime.date.today()
    if re.match(r"\s*(und|and|et|y)\b", text, re.I) and len(text.split()) <= 7:
        day = day_in_ctx(ctx, text, today) or \
            (ctx.day if ctx.day and ctx.day[1] == 1 and parse_clock(text) else None)  # "Und um 14 Uhr?": that day
        bare = SPAN_END.sub("", text)  # "Et ce week-end ?", "Und bis Ende der Woche?" ask for no end
        if day and not any(rx.search(bare) for rx in (WHERE, UNTIL, ABOUT, CHANGE)):
            return span_answer(text, day, f, lang, rnd)  # "Und morgen?", "Und nächsten Monat?", "Und am Montag um 3?"
    if not ctx.items or CALLING.search(text) or ADD.search(text) and not CHANGE.search(text):
        return None  # a new event goes to the calendar, on the day asked about
    day = day_in_ctx(ctx, text, today)
    if day and not CHANGE.search(text) and not (ctx.day and 0 <= (day[0] - ctx.day[0]).days < ctx.day[1]):
        return None  # "Habe ich am zweiten Januar einen Termin?" after the 4th: another day, asked anew
    n = len(ctx.items)
    dated = ctx.day is None or ctx.day[1] > 1
    if MORE.search(text):
        part = ctx.items[ctx.said:ctx.said + 4]
        if not part:
            return P(lang, f, de=("Das waren alle.", "Das war's."), en="That was all.", fr="C'est tout.",
                                                                                        es=("Eso era todo.", "Eso es todo."))
        ctx.said += len(part)
        ctx.focus = ctx.said - 1 if len(part) == 1 else None
        rnd.listen = FOLLOW_LISTEN
        s = say_dated(part, lang, today) if dated else say_events(part, lang, today)
        rest = n - ctx.said
        s += {"de": f", und {rest} weitere", "en": f", and {rest} more", "fr": f", et {rest} autres",
                                                                         "es": f", y {rest} más"}[lang] if rest else ""
        return s[0].upper() + s[1:] + "."
    if AFTER.search(text) and not CHANGE.search(text):
        k = (ctx.focus if ctx.focus is not None else ctx.said - 1) + 1
        if k >= n:  # past the list: the calendar's next one after its last
            last = ctx.items[-1]
            later = [e for e in events(last.start, last.start + datetime.timedelta(days=60))
                     if (e.start, e.summary) > (last.start, last.summary)]
            if not later:
                return P(lang, f, de=("Danach kommt nichts mehr.", "Danach nichts mehr."), en="Nothing after that.",
                         fr="Rien après.", es=("Después no hay nada más.", "Nada más después."))
            ctx.items.append(later[0])
            ctx.day, n = None, n + 1  # now of more than its span: each said with its day
        picked = [k]
        ctx.said = max(ctx.said, k + 1)
    elif BEFORE.search(text) and not CHANGE.search(text):
        k = (ctx.focus if ctx.focus is not None else 0) - 1
        if k < 0:
            return P(lang, f, de=("Davor kommt keiner.", "Davor nichts."), en="Nothing before that.",
                     fr="Rien avant.", es=("Antes no hay nada.", "Nada antes."))
        picked = [k]
    else:
        change = CHANGE.search(text)
        m = TARGET.search(text) if change and not DELETE.search(text) else None
        before = text[:m.start()] if m else text
        picked = pick_events(ctx, before, day)  # "auf 16 Uhr" is where it goes, not which
        said = parse_day(before, today) if change else None
        if change and (not picked and names_other(before) or said and ctx.day and said[0] != ctx.day[0]):
            return None  # "Verschieb das Training", "Verschieb den Zahnarzt vom Mittwoch": not one listed
        short = len(text.split()) <= (8 if change else 6) and any(rx.search(text) for rx in (WHEN, WHERE, UNTIL, ABOUT, CHANGE))
        which = WHICH.search(text) and len(text.split()) <= 6 and not parse_day(text, today) and \
            not any(rx.search(text) for rx in (WHEN, WHERE, UNTIL, ABOUT))
        if not change and (len(picked) > 1 or not picked and which):
            evs = [ctx.items[k] for k in picked] or ctx.items[:max(ctx.said, 1)]  # "Welche sind das?": their titles
            ctx.focus = None
            rnd.listen = FOLLOW_LISTEN
            s = say_dated(evs, lang, today) if dated else say_events(evs, lang, today)
            return s[0].upper() + s[1:] + "."
        if not picked and short and ctx.focus is not None:
            picked = [ctx.focus]
        elif not picked and short and PRONOUN.search(text):
            rnd.listen = FOLLOW_ASK
            names = join_names([e.summary for e in ctx.items[:min(ctx.said, 4)]], lang,
                               {"de": " oder ", "en": " or ", "fr": " ou ", "es": " o "})
            return P(lang, f, de=(f"Welchen Termin meinen Sie: {names}?", f"Welchen: {names}?"),
                     en=f"Which one: {names}?", fr=f"Lequel : {names} ?",
                                                es=(f"¿Qué cita: {names}?", f"¿Cuál: {names}?"))
    if not picked:
        return None
    if picked[0] >= n:
        return only_n(n, f, lang)
    ctx.focus = picked[0]
    rnd.listen = FOLLOW_LISTEN
    if CHANGE.search(text):
        action = "delete" if DELETE.search(text) else "move"
        m = TARGET.search(text)
        return change_event(ctx.items[picked[0]], action, m["to"] if m else "", f, lang)
    return event_detail(ctx.items[picked[0]], text, f, lang, rnd)


def event_detail(e, text, f, lang, rnd):
    """Where, until when, what about, or just when: one event, spoken."""
    today = datetime.date.today()
    day = say_day(e.start.date(), lang, today)
    if e.allday:
        span = {"de": "ganztägig", "en": "all day", "fr": "toute la journée", "es": "todo el día"}[lang]
    else:
        span = say_clock(e.start.hour, e.start.minute, lang)
        if e.end and e.end > e.start:
            to = say_clock(e.end.hour, e.end.minute, lang)
            if e.end.date() != e.start.date():
                to = f"{say_day(e.end.date(), lang, today)} {to}"
            span += {"de": " bis ", "en": " to ", "fr": " à ", "es": " a "}[lang] + to
    s = e.summary
    if WHERE.search(text):
        if not e.location:
            return P(lang, f, de=(f"Bei {s} ist kein Ort eingetragen.", f"Bei {s} steht kein Ort."),
                     en=f"No place saved for {s}.", fr=f"Pas de lieu pour {s}.",
                                                    es=(f"{s} no tiene ningún lugar guardado.", f"{s} no tiene lugar."))
        return f"{s}: {e.location}."
    if UNTIL.search(text):
        if e.allday:
            return P(lang, f, de=f"{s} geht den ganzen Tag.", en=f"{s} is all day.", fr=f"{s} dure toute la journée.",
                                                                                     es=f"{s} dura todo el día.")
        if not (e.end and e.end > e.start):
            return P(lang, f, de=f"Bei {s} ist kein Ende eingetragen.", en=f"No end saved for {s}.",
                     fr=f"Pas de fin pour {s}.", es=f"{s} no tiene hora de fin guardada.")
        return P(lang, f, de=f"{s}: {day}, {span}.", en=f"{s}: {day}, {span}.", fr=f"{s} : {day}, {span}.",
                                                                                es=f"{s}: {day}, {span}.")
    if ABOUT.search(text):
        if not e.note:
            return P(lang, f, de=(f"Zu {s} ist nichts notiert.", f"Zu {s} steht nichts."), en=f"No notes for {s}.",
                     fr=f"Pas de note pour {s}.", es=(f"{s} no tiene notas.", f"{s} no tiene notas."))
        note = e.note if len(e.note) <= 200 else e.note[:200].rsplit(" ", 1)[0] + " …"
        return f"{s}: {note}"
    where = f", {e.location}" if e.location else ""
    return f"{upper_first(day)} {say_events([e], lang, today)}{where}."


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
    except (GLib.Error, TypeError):  # no player, or one without an answer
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


OPEN_APP = re.compile(r"^\W*(bitte\s+)?(öffne\w*|starte?|open|launch|ouvre|lance|abre|ábreme|inicia|arranca|"
                      r"mach\s+(?P<mach>.+?)\s+auf\W*$)", re.I)
APP_FILLER = re.compile(r"\b(bitte|please|mal|mir|die|den|das|der|the|la|le|les|l|my|meine?n?|mon|ma|mes|apps?|"
                        r"anwendung|application|programm|s'il te plaît|s'il vous plaît|für mich|for me|por favor|el|los|"
                        r"las|mi|mis|aplicación|programa)\b", re.I)


def app_target(text):
    """The app's name in "Öffne die Kamera-App", "Mach die Uhr auf", "Launch Firefox"; None for anything else, or
    for more than three words (a timer, a station or a search, not a name)."""
    m = OPEN_APP.match(text)
    if not m:
        return None
    t = APP_FILLER.sub(" ", m["mach"] if m["mach"] else text[m.end():])
    t = re.sub(r"\s+", " ", re.sub(r"[^\w\s+]|_", " ", t)).strip()
    return t if t and len(t.split()) <= 3 and not re.search(r"\d", t) else None


def app_score(said, name, weight=1.0):
    """How far the spoken name is this name of an app: its words or its sound."""
    n = fold(name)
    if not n:
        return 0
    if said == n:
        return weight
    if set(said.split()) <= set(re.findall(r"\w+", n)):
        return 0.95 * weight  # "Firefox" for "Firefox Web Browser"
    return word_likeness(said, n) * weight


def find_app(name):
    """The installed app whose name (or generic name, or keyword, weighed less) is most like the spoken one;
    apps of the phone before Android apps (Waydroid) with the same name. None below 0.8."""
    if not name:
        return None
    said, best, score = fold(name), None, 0
    for info in Gio.AppInfo.get_all():
        if not info.should_show():
            continue
        s = max([app_score(said, info.get_display_name() or ""), app_score(said, info.get_name() or "")] +
                [app_score(said, getattr(info, "get_generic_name", lambda: "")() or "", 0.95)] +
                [app_score(said, k, 0.9) for k in (getattr(info, "get_keywords", lambda: [])() or [])])
        s -= 0.01 if (info.get_id() or "").startswith("waydroid.") else 0
        if s > score:
            best, score = info, s
    return best if score >= 0.8 else None


def do_app(text, f, lang, rnd):
    name = app_target(text) or ""
    info = find_app(name)
    if info is None:
        return P(lang, f, de=f"Ich finde keine App „{name}“.", en=f"I can't find an app called {name}.",
                 fr=f"Je ne trouve pas d'application « {name} ».",
                 es=f"No encuentro ninguna aplicación llamada {name}.")
    rnd.raw2 = info.get_id()
    launch_app(info.get_id())
    rnd.silent = True  # the app on the screen says it
    shown = info.get_display_name()
    return P(lang, f, de=f"{shown} startet.", en=f"Opening {shown}.", fr=f"J'ouvre {shown}.", es=f"Abriendo {shown}.")


SNAPSHOT = ("org.gnome.Snapshot", "/org/gnome/Snapshot/window")
PHOTO = re.compile(r"\b(mach\w*|nimm|knips\w*|schie(ß|ss)\w*|take|snap|prends|fais|haz\w*|saca\w*|sáca\w*|toma)\b.*"
                   r"\b(fotos?|photos?|pictures?|pics?)\b", re.I)
PHOTO_DELAY = re.compile(r"\b(\d{1,2})\s*(sekunden|sek|seconds?|secs?|secondes?|segundos?)\b", re.I)
CAMERA_READY = 2.5  # seconds from Snapshot's window to the shot: the camera needs them to start
CAMERA_WAIT = 10    # seconds for the window to come


def take_photo(delay):
    """Snapshot started (or brought up), and once its window is on the bus and the camera had CAMERA_READY
    seconds (plus the delay asked for), the shutter: win.take-picture over org.gtk.Actions."""
    launch_app(SNAPSHOT[0] + ".desktop")
    waited = [0]

    def look():
        waited[0] += 0.5
        try:
            xml = call(SESSION, *SNAPSHOT, "org.freedesktop.DBus.Introspectable", "Introspect")[0]
        except GLib.Error:
            xml = ""
        nodes = re.findall(r'<node name="(\d+)"', xml)
        if nodes:
            GLib.timeout_add(int((CAMERA_READY + delay) * 1000), shoot, SNAPSHOT[1] + "/" + nodes[-1])
            return False
        if waited[0] >= CAMERA_WAIT:
            log({"error": "photo: no camera window"})
            return False
        return True
    GLib.timeout_add(500, look)


def shoot(path):
    try:
        call(SESSION, SNAPSHOT[0], path, "org.gtk.Actions", "Activate", GLib.Variant("(sava{sv})", ("take-picture", [], {})))
    except GLib.Error as e:
        log({"error": "photo: " + type(e).__name__})
    return False


def do_photo(text, f, lang, rnd):
    m = PHOTO_DELAY.search(text)
    delay = min(int(m[1]), 30) if m else 0
    rnd.raw2 = f"photo {delay}"
    if not DRY:
        take_photo(delay)
    rnd.silent = not delay  # the shutter's sound says it
    return P(lang, f, de=f"Foto in {delay} Sekunden." if delay else "Foto.", en=f"Photo in {delay} seconds." if delay else "Photo.",
             fr=f"Photo dans {delay} secondes." if delay else "Photo.",
             es=f"Foto en {delay} segundos." if delay else "Foto.")


NAVIGATE = re.compile(r"^\W*(bitte\s+)?(navigier\w*|bring\w* mich|führ\w* mich|fahr\w* mich|zeig\w* (mir )?(den weg|die route)|"
                      r"wie komme? ich|route|navigate|take me|directions?|get me|how do i get|guide-moi|emmène-moi|"
                      r"itinéraire|comment aller|llév\w*|guía\w*|navega\w*|ruta|cómo (llego|voy)|indicaciones)\b.*?"
                      r"\b(nach|zu[mr]?|zu der|zu dem|in die|ins|to|à|au|aux|vers|chez|a|al|hasta|hacia)\s+"
                      r"(?P<dest>.+?)\W*$", re.I)
WHERE_AM_I = re.compile(r"\b(wo bin ich|mein(en)? standort|where am i|my location|où suis-je|ma position|dónde estoy|"
                        r"mi (ubicación|posición))\b", re.I)


def maps_request(text):
    """("dest", place) for "Navigier zum Hauptbahnhof", ("here", None) for "Wo bin ich?", else None."""
    m = NAVIGATE.match(text)
    if m:
        return "dest", re.sub(r"^(der|die|das|dem|den|the|la|le|l'|el|los|las)\s+", "", m["dest"], flags=re.I)
    return ("here", None) if WHERE_AM_I.search(text) else None


def contact_address(name):
    """The address of the contact the place names ("zu Anna"), with the contacts area; None for a place."""
    if "contacts" not in ACCESS:
        return None
    _, found = find_contacts(name)
    adrs = [", ".join(p.strip() for p in v.split(";") if p.strip()) for n, _, v in (found[0][1] if len(found) == 1 else [])
            if n == "ADR"]
    return (found[0][0], adrs[0]) if adrs and adrs[0] else None


def do_maps(text, f, lang, rnd):
    """The place in the maps app (maps:q=…, GNOME Maps and others): searched there, the route planned there.
    "Wo bin ich?" opens the map, which shows where the phone is. Nothing is looked up by the assistant itself."""
    kind, place = maps_request(text) or ("here", None)
    rnd.raw2 = kind
    shown = place
    if place:
        c = contact_address(place)
        if c:
            shown, place = c[0], c[1]
    uri = "maps:q=" + urllib.parse.quote(place) if place else "maps:"
    try:
        if not DRY:
            Gio.AppInfo.launch_default_for_uri(uri, None)
    except GLib.Error:
        return P(lang, f, de="Es ist keine Karten-App installiert.", en="There is no maps app installed.",
                 fr="Aucune application de cartes n'est installée.",
                 es="No hay ninguna aplicación de mapas instalada.")
    rnd.silent = kind == "here"
    if kind == "here":
        return P(lang, f, de="Die Karte zeigt, wo Sie sind.", en="The map shows where you are.", fr="La carte montre où vous êtes.",
                                                                                                 es=("El mapa muestra dónde está.", "El mapa muestra dónde estás."))
    return P(lang, f, de=f"Ich zeige {shown} in der Karte.", en=f"Showing {shown} on the map.", fr=f"J'affiche {shown} sur la carte.",
                                                                                                es=f"Mostrando {shown} en el mapa.")


NET_TCP = ("/proc/net/tcp", "/proc/net/tcp6")


def port_is_mine(port):
    """Whether every socket listening on TCP port (IPv4 and IPv6, the loopback address and any) belongs to this
    account: the MCP token goes only to Emilia's server, never to a program of another user that took her port
    while she was closed. Another program of this account could read the token itself anyway."""
    uids = set()
    for path in NET_TCP:
        try:
            with open(path) as fh:
                rows = fh.read().splitlines()[1:]
        except OSError:
            continue
        for row in rows:
            f = row.split()
            # sl local_address rem_address st … uid: LISTEN is 0A
            if len(f) > 7 and f[3] == "0A" and f[1].rpartition(":")[2].upper() == f"{port:04X}":
                uids.add(int(f[7]))
    return uids == {os.getuid()}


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
    if not port_is_mine(int(cfg["mcp_port"])):
        raise RuntimeError("Emilia's MCP port is held by another user")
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
         "trois": "3", "vier": "4", "four": "4", "quatre": "4", "fünf": "5", "funf": "5", "five": "5", "cinq": "5",
         "uno": "1", "dos": "2", "tres": "3", "cuatro": "4", "cinco": "5"}


def compact(s):
    """'eins live' / '1 Live' / '1LIVE' → '1live', 'CT Viertausendvier' → 'ct4004': how a spoken name compares
    with its spelling."""
    return "".join(DIGIT.get(w, w) for w in re.findall(r"[a-z0-9]+", fold(spoken_digits(s).replace("ß", "ss"))))


def near_station(query, stations):
    """A station whose name sounds like the query ('I'm live' for 1LIVE); None below a clear likeness."""
    q = compact(query)
    best = max(((difflib.SequenceMatcher(None, q, compact(st["name"])).ratio(), st) for st in stations),
               key=lambda x: x[0], default=(0, None))
    return best[1] if best[0] >= 0.72 and len(q) >= 4 else None


RADIO_WORDS = re.compile(r"\b(radio ?sender|sender|radio ?station|station|web ?radio|radio|emisora|cadena)\b", re.I)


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
    None when nothing matches, 'off' when her MCP is off. kind: any, album, playlist, station, podcast. A query
    naming an artist ('Greatest Hits von Abba') plays only what is theirs, or a name the whole query equals ('Queen
    of the Night'): never the title alone by someone else."""
    words = query.split()
    named = BY.search(query) is not None
    asked = {}  # Emilia's answers within this query: the lists do not change while words are dropped

    def ask(tool, args):
        key = (tool, json.dumps(args, sort_keys=True))
        if key not in asked:
            asked[key] = mcp_tool(tool, args)
        return asked[key]
    for n in range(len(words), 0, -1):  # speech recognition adds words ("Queen up"): drop them from the end
        q = " ".join(words[:n])
        title, artist = (BY.split(q, 1) + [""])[:2]
        if named and not artist:
            break  # the artist named is dropped: the title alone would play anyone's
        if n < len(words) and len(compact(title)) < 4:
            break  # a lone short word left over ("I'm") matches anything
        cands = []  # (score, order, kind, name, by, tool, args)
        stations = []
        # the title by the artist; with an artist, also the whole query as one name, matched in full only
        for t, a, whole in [(title, artist, False)] + ([(q, "", True)] if artist else []):
            ft, fa = fold(t), fold(a)
            def add(order, k, name, by, tool, args):
                fn = fold(name)
                word_in = lambda a, b: re.search(r"(?<!\w)" + re.escape(a) + r"(?!\w)", b) is not None
                s = 2 if fn == ft or compact(fn) == compact(ft) else 1 if ft and not whole and (
                    word_in(ft, fn) or (len(fn) > 3 and word_in(fn, ft))) else 0
                if s:
                    cands.append((s, -order, k, name, by, tool, args))
            if kind in ("any", "album"):
                res = ask("search_library", {"query": t, "limit": 40})
                if res is None:
                    return "off"
                for a_ in res.get("artists", []):
                    if kind == "any" and not fa:
                        add(5, "artist", a_, "", "play_artist", {"name": a_})
                for s_ in res.get("songs", []):
                    if kind == "any" and (not fa or fa in fold(s_.get("artist") or "")):
                        add(4, "song", s_.get("title") or "", s_.get("artist") or "", "play_track",
                            {"path": s_["path"]})
                for al in res.get("albums", []):
                    if not fa or fa in fold(al.get("artist") or ""):
                        add(3, "album", al.get("album") or "", al.get("artist") or "", "play_album",
                            {"artist": al.get("artist") or "", "album": al.get("album") or ""})
            if kind in ("any", "playlist"):
                res = ask("list_playlists", {})
                if res is None:
                    return "off"
                for p_ in res.get("playlists", []):
                    add(2, "playlist", p_["name"], "", "play_playlist", {"playlist_id": p_["id"]})
            if kind in ("any", "station"):
                res = ask("list_stations", {})
                if res is None:
                    return "off"
                stations = res.get("stations", [])
                for st in stations:
                    add(1, "station", st["name"], "", "play_station", {"station_id": st["id"]})
        if n == len(words) and stations and not any(c[0] == 2 for c in cands):
            st = near_station(query, stations)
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
NOT_GENRE = re.compile(r"\b(musik|music|musique|songs?|lieder|chansons?|sachen|zeug|bitte|please|mal|música|canciones|"
                       r"cosas|por favor|algo de)\b")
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


def starts_a_word(q, name):
    """The compacted query is the name from one of its words on ('ct4004' in "c't 4004 – der c't-3003-Podcast"):
    numbers said as words and spelled as digits, an apostrophe or a hyphen do not keep them apart."""
    if len(q) < 4:
        return False
    starts = [0] + [m.end() for m in re.finditer(r"[\s\-–—:|/(]+", name)]
    return any(compact(name[k:]).startswith(q) for k in starts)


def best_name(query, names):
    """Index of the name the query means: spelled alike, one holding the other as words, or sounding alike; None
    below a clear likeness."""
    q, fq = compact(query), fold(query)
    word_in = lambda a, b: re.search(r"(?<!\w)" + re.escape(a) + r"(?!\w)", b) is not None
    best, score = None, 0.0
    for i, name in enumerate(names):
        fn = fold(name)
        sc = 3.0 if compact(name) == q else 2.0 if fq.strip() and fn.strip() and (word_in(fn.strip(), fq) or word_in(
            fq.strip(), fn)) or starts_a_word(q, name) else difflib.SequenceMatcher(None, q, compact(name)).ratio()
        if sc > score:
            best, score = i, sc
    return best if score >= 0.75 and len(q) >= 3 else None


ORDINAL = [(re.compile(r"\b(vorvorletzt\w*|drittletzt\w*|drittneuest\w*|third[- ](to[- ]last|latest|newest)|"
                       r"antépénultième|antepenúltim\w*)\b", re.I), 3),
           (re.compile(r"\b(vorletzt\w*|zweitletzt\w*|zweitneuest\w*|second[- ](to[- ]last|latest|newest)|"
                       r"one before (the )?last|previous|avant[- ]derni\w*|penúltim\w*|anterior)\b", re.I), 2)]


def episode_number(text):
    """Which episode, counted from the newest: 'die vorletzte Folge' → 2; the newest without a word for it."""
    for pattern, n in ORDINAL:
        if pattern.search(text):
            return n
    return 1


# no show named: "Spiel den letzten Podcast", "Play the latest episode" (folded, the stage-2 argument)
ANY_PODCAST = re.compile(r"-?|((den|die|das|einen|eine|the|a|le|la|un|une|el|los|las|mein\w*|my|mon|ma|mes|mi|mis)\s+)?"
                         r"((letzte\w*|neueste\w*|aktuell\w*|latest|last|newest|dernier|derniere|nouvel\w*|ultim\w*|"
                         r"nuev\w*)\s+)?(podcast\w*|folgen?|episoden?|episodes?|podcast-folgen?|episodios?)?")


def newest_episode(shows, n=1):
    """The newest (or n-th newest) episode of all subscribed podcasts, by publication date: ('episode', title,
    show, n), None without any."""
    eps = []
    for show in shows:
        for ep in mcp_tool("list_episodes", {"podcast_id": show["id"], "limit": n}).get("episodes", []):
            d = published_at(ep.get("published"))
            eps.append((d or datetime.datetime.min.replace(tzinfo=datetime.timezone.utc), show["title"], ep))
    if len(eps) < n:
        return None
    _, show, ep = sorted(eps, key=lambda e: e[0], reverse=True)[n - 1]
    mcp_tool("play_episode", {"url": ep["url"], "title": ep["title"]})
    return "episode", ep["title"], show, n


def play_podcast(text, query):
    """The newest (or the second or third newest, as said) episode of a subscribed podcast. ('episode', title,
    show, n), ('short', show, count) when it has fewer episodes, None when no podcast matches, 'off'."""
    res = mcp_tool("list_podcasts", {})
    if res is None:
        return "off"
    shows = res.get("podcasts", [])
    if ANY_PODCAST.fullmatch(fold(query).strip(" .!?")):
        return newest_episode(shows, episode_number(text))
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
                        r"la chanson|le morceau|en youtube|la canción|el tema)\b", re.I)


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
    last = {"de": " und ", "en": " and ", "fr": " et ", "es": " y "}.get(lang, " and ")
    text = names[0] if len(names) == 1 else ", ".join(names[:-1]) + last + names[-1]
    return text + ({"de": " und anderen", "en": " and others", "fr": " et d'autres",
                                                               "es": " y otros"}.get(lang, " and others") if more else "")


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
                           f"{np_} nouveaux épisodes de podcast, chez {shows}."),
                           es=f"Un episodio nuevo de pódcast, de {shows}." if np_ == 1 else
                           f"{np_} episodios nuevos de pódcast, de {shows}."))
    if nv:
        who = names_list(chans, lang)
        parts.append(P(lang, f, de=(f"Ein neues YouTube-Video, von {who}." if nv == 1 else
                                    f"{nv} neue YouTube-Videos, von {who}."),
                       en=(f"One new YouTube video, from {who}." if nv == 1 else f"{nv} new YouTube videos, from {who}."),
                       fr=(f"Une nouvelle vidéo YouTube, de {who}." if nv == 1 else
                           f"{nv} nouvelles vidéos YouTube, de {who}."),
                           es=f"Un vídeo nuevo de YouTube, de {who}." if nv == 1 else f"{nv} vídeos nuevos de YouTube, de {who}."))
    return " ".join(parts) or P(lang, f, de=("Bei Ihren Abos gibt es nichts Neues.", "Bei deinen Abos gibt's nichts Neues."),
                                en="Nothing new in your subscriptions.",
                                fr=("Rien de nouveau dans vos abonnements.", "Rien de nouveau dans tes abonnements."),
                                es=("No hay nada nuevo en sus suscripciones.", "Nada nuevo en tus suscripciones."))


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
                fr="L'enregistrement n'a pas démarré.", es="La grabación no ha empezado."), lang)
        return
    MEMO_STATE.update(on=True, lang=lang, f=f)
    log({"memo": "recording"})


def duration_words(ms, lang):
    m, sec = divmod(int(round((ms or 0) / 1000)), 60)
    unit = {"de": (("Minute", "Minuten"), ("Sekunde", "Sekunden")), "en": (("minute", "minutes"), ("second", "seconds")),
            "fr": (("minute", "minutes"), ("seconde", "secondes")),
            "es": (("minuto", "minutos"), ("segundo", "segundos"))}.get(lang, (("minute", "minutes"), ("second", "seconds")))
    parts = ([f"{m} {unit[0][m != 1]}"] if m else []) + ([f"{sec} {unit[1][sec != 1]}"] if sec or not m else [])
    return {"de": " und ", "en": " and ", "fr": " et ", "es": " y "}.get(lang, " and ").join(parts)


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
                 fr="Le mémo n'a pas pu être enregistré.", es="No se ha podido guardar la nota de voz.")
    else:
        took = duration_words((r.get("memo") or {}).get("duration_ms"), lang)
        log({"memo": "saved", "ms": (r.get("memo") or {}).get("duration_ms")})
        text = P(lang, f, de=f"Memo gespeichert, {took}.", en=f"Memo saved, {took}.", fr=f"Mémo enregistré, {took}.",
                                                                                      es=f"Nota de voz guardada, {took}.")
    record("a", text)
    speak(text, lang)
    return True


def start_memo(f, lang, rnd):
    """'Starte ein Memo': said first, then recorded, so neither the voice nor the assistant's listening is in it."""
    try:
        status = mcp_tool("record_memo", {"action": "status"})
    except Exception as e:
        rnd.error = f"{type(e).__name__}: {e}"
        return P(lang, f, de="Emilia antwortet nicht.", en="Emilia isn't answering.", fr="Emilia ne répond pas.",
                                                                                      es="Emilia no responde.")
    if status is None:
        return P(lang, f, de="Dafür muss in Emilia die MCP-Schnittstelle an sein.",
                 en="That needs Emilia's MCP interface switched on.", fr="Il faut activer l'interface MCP d'Emilia.",
                                                                      es="Para eso hay que activar la interfaz MCP de Emilia.")
    stop_hint = P(lang, f, de=("Zum Beenden drücken Sie die Assistenz-Taste.", "Zum Beenden drück die Assistenz-Taste."),
                  en="Press the assistant button to stop.",
                  fr=("Appuyez sur le bouton de l'assistant pour arrêter.", "Appuie sur le bouton de l'assistant pour arrêter."),
                  es=("Para terminar, pulse el botón del asistente.", "Para terminar, pulsa el botón del asistente."))
    if status.get("recording"):
        MEMO_STATE.update(on=True, lang=lang, f=f)
        return SpeakThen(P(lang, f, de="Es läuft schon eine Aufnahme.", en="A recording is already running.",
                           fr="Un enregistrement est déjà en cours.",
                           es="Ya hay una grabación en marcha.") + " " + stop_hint, lambda: None)
    if DRY:
        return "[MCP record_memo start]"
    return SpeakThen(P(lang, f, de="Ich nehme auf.", en="Recording.", fr="J'enregistre.",
                                                                      es="Grabando.") + " " + stop_hint,
                     lambda: memo_started(lang, f))


def emilia_reply(hit, arg, f, lang):
    """The spoken words for what play_genre, play_podcast or play_youtube found (not 'off', not None)."""
    kind = hit[0]
    if kind == "genre":
        return P(lang, f, de=f"Ich spiele {hit[1]}.", en=f"Playing {hit[1]}.", fr=f"Je joue {hit[1]}.",
                                                                               es=f"Reproduciendo {hit[1]}.")
    if kind == "station":
        return P(lang, f, de=f"Ich spiele {hit[1]}.", en=f"Playing {hit[1]}.", fr=f"Je joue {hit[1]}.",
                                                                               es=f"Reproduciendo {hit[1]}.")
    if kind == "youtube":
        by = hit[2]
        return P(lang, f, de=f"Ich spiele {hit[1]}" + (f" von {by}." if by else "."),
                 en=f"Playing {hit[1]}" + (f" by {by}." if by else "."), fr=f"Je joue {hit[1]}" + (f" de {by}." if by else "."),
                                                                         es=f"Reproduciendo {hit[1]}" + (f" de {by}." if by else "."))
    if kind == "short":
        return P(lang, f, de=f"{hit[1]} hat nur {hit[2]} Folgen.", en=f"{hit[1]} has only {hit[2]} episodes.",
                 fr=f"{hit[1]} n'a que {hit[2]} épisodes.", es=f"{hit[1]} solo tiene {hit[2]} episodios.")
    _, title, show, n = hit
    which = {"de": {1: "die neueste Folge", 2: "die vorletzte Folge", 3: "die drittletzte Folge"},
             "en": {1: "the latest episode", 2: "the second latest episode", 3: "the third latest episode"},
             "fr": {1: "le dernier épisode", 2: "l'avant-dernier épisode", 3: "l'antépénultième épisode"},
             "es": {1: "el último episodio", 2: "el penúltimo episodio", 3: "el antepenúltimo episodio"}}
    w = which.get(lang, which["en"])[n]
    return P(lang, f, de=f"Ich spiele {w} von {show}: {title}.", en=f"Playing {w} of {show}: {title}.",
             fr=f"Je joue {w} de {show} : {title}.", es=f"Reproduciendo {w} de {show}: {title}.")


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
    if (tool.startswith("play_") or tool in ("subscriptions", "memo")) and "media" not in ACCESS:
        return no_access("media", f, lang)  # Emilia: library, stations, subscriptions, memos; the player stays
    if tool == "memo":
        return start_memo(f, lang, rnd)
    if tool == "subscriptions":
        if DRY:
            return "[MCP subscriptions]"
        try:
            found = new_in_subscriptions()
        except Exception as e:
            rnd.error = f"{type(e).__name__}: {e}"
            return P(lang, f, de="Emilia antwortet nicht.", en="Emilia isn't answering.", fr="Emilia ne répond pas.",
                                                                                          es="Emilia no responde.")
        if found is None:
            return P(lang, f, de="Dafür muss in Emilia die MCP-Schnittstelle an sein.",
                     en="That needs Emilia's MCP interface switched on.", fr="Il faut activer l'interface MCP d'Emilia.",
                                                                          es="Para eso hay que activar la interfaz MCP de Emilia.")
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
            return P(lang, f, de="Emilia antwortet nicht.", en="Emilia isn't answering.", fr="Emilia ne répond pas.",
                                                                                          es="Emilia no responde.")
        if hit == "off":
            return P(lang, f, de="Dafür muss in Emilia die MCP-Schnittstelle an sein.",
                     en="That needs Emilia's MCP interface switched on.", fr="Il faut activer l'interface MCP d'Emilia.",
                                                                          es="Para eso hay que activar la interfaz MCP de Emilia.")
        if hit == "disabled":
            return P(lang, f, de="Dafür muss in Emilia YouTube eingeschaltet sein.",
                     en="That needs YouTube switched on in Emilia.", fr="Il faut activer YouTube dans Emilia.",
                                                                     es="Para eso hay que activar YouTube en Emilia.")
        if hit is None:
            if tool == "play_youtube":
                return P(lang, f, de=f"Zu „{arg}“ habe ich bei YouTube nichts gefunden.", en=f"Nothing found for {arg} on YouTube.",
                         fr=f"Rien trouvé pour « {arg} » sur YouTube.",
                         es=f"No he encontrado nada para «{arg}» en YouTube.")
            if tool == "play_podcast":
                return P(lang, f, de=f"Einen Podcast „{arg}“ hast du in Emilia nicht abonniert.",
                         en=f"You haven't subscribed to a podcast called {arg} in Emilia.",
                         fr=f"Tu n'es pas abonné à un podcast « {arg} » dans Emilia.",
                         es=(f"No está suscrito a ningún pódcast llamado {arg} en Emilia.", f"No estás suscrito a ningún pódcast llamado {arg} en Emilia."))
            return P(lang, f, de=f"Zu „{arg}“ habe ich in Emilia nichts gefunden.", en=f"Nothing found for {arg} in Emilia.",
                     fr=f"Rien trouvé pour « {arg} » dans Emilia.",
                     es=f"No he encontrado nada para «{arg}» en Emilia.")
        if hit[0] in ("genre", "station", "youtube", "episode", "short"):
            # which show plays is said when none was named
            rnd.silent = hit[0] != "short" and not (tool == "play_podcast" and ANY_PODCAST.fullmatch(fold(arg).strip(" .!?")))
            return emilia_reply(hit, arg, f, lang)
        kind, name, by = hit
        what = {"de": {"artist": f"{name}", "song": f"{name}" + (f" von {by}" if by else ""),
                       "album": f"das Album {name}" + (f" von {by}" if by else ""), "playlist": f"die Playlist {name}",
                       "station": f"{name}"},
                "en": {"artist": name, "song": name + (f" by {by}" if by else ""), "album": f"the album {name}",
                       "playlist": f"the playlist {name}", "station": name},
                "fr": {"artist": name, "song": name + (f" de {by}" if by else ""), "album": f"l'album {name}",
                       "playlist": f"la playlist {name}", "station": name},
                       "es": {"artist": name, "song": name + (f" de {by}" if by else ""), "album": f"el álbum {name}",
                       "playlist": f"la lista {name}", "station": name}}
        w = what.get(lang, what["en"])[kind]
        rnd.silent = True
        return P(lang, f, de=f"Ich spiele {w}.", en=f"Playing {w}.", fr=f"Je joue {w}.", es=f"Reproduciendo {w}.")
    if tool == "favorite":
        return reply_basic("other", f, lang)
    if status is None:
        return P(lang, f, de="Gerade spielt nichts.", en="Nothing is playing.", fr="Rien en cours.",
                                                                                es="No está sonando nada.")
    if tool == "now_playing":
        md = prop_get(SESSION, *MPRIS, "Metadata")
        title, artist = md.get("xesam:title", "?"), ", ".join(md.get("xesam:artist", []) or [])
        return P(lang, f, de=f"Gerade läuft {title}" + (f" von {artist}." if artist else "."),
                 en=f"This is {title}" + (f" by {artist}." if artist else "."), fr=f"C'est {title}" + (f" de {artist}." if artist else "."),
                                                                                es=f"Es {title}" + (f" de {artist}." if artist else "."))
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
                 fr={"pause": "Pause.", "resume": "Reprise.", "next": "Suivant.", "previous": "Précédent."}[tool],
                 es={"pause": "En pausa.", "resume": "Sigo.", "next": "Siguiente.", "previous": "Anterior."}[tool])
    if tool in ("shuffle_on", "shuffle_off"):
        rnd.silent = True
        prop_set(SESSION, *MPRIS, "Shuffle", GLib.Variant("b", tool == "shuffle_on"))
        return P(lang, f, de="Zufall " + ("an." if tool == "shuffle_on" else "aus."), en="Shuffle " + ("on." if tool == "shuffle_on" else "off."),
                 fr="Aléatoire " + ("activé." if tool == "shuffle_on" else "désactivé."),
                 es="Aleatorio " + ("activado." if tool == "shuffle_on" else "desactivado."))
    if tool in ("repeat_on", "repeat_off"):
        rnd.silent = True
        prop_set(SESSION, *MPRIS, "LoopStatus", GLib.Variant("s", "Playlist" if tool == "repeat_on" else "None"))
        return P(lang, f, de="Wiederholen " + ("an." if tool == "repeat_on" else "aus."), en="Repeat " + ("on." if tool == "repeat_on" else "off."),
                 fr="Répétition " + ("activée." if tool == "repeat_on" else "désactivée."),
                 es="Repetición " + ("activada." if tool == "repeat_on" else "desactivada."))
    n = int(re.sub(r"\D", "", arg) or 0)
    if tool == "seek" and n:
        if not DRY:
            call(SESSION, *MPRIS, "Seek", GLib.Variant("(x)", (n * 1_000_000,)))
        rnd.silent = True
        return P(lang, f, de=f"{n} Sekunden vor.", en=f"Forward {n} seconds.", fr=f"{n} secondes en avant.",
                                                                               es=f"{n} segundos hacia delante.")
    if tool == "sleep" and n:
        GLib.timeout_add_seconds(n * 60, lambda: (DRY or call(SESSION, *MPRIS, "Pause"), False)[1])
        rnd.silent = True
        return P(lang, f, de=f"Musik geht in {n} Minuten aus.", en=f"Music stops in {n} minutes.",
                 fr=f"La musique s'arrête dans {n} minutes.", es=f"La música se para en {n} minutos.")
    return reply_basic("other", f, lang)


# --- dialog -------------------------------------------------------------------------------------------------
class Confirm:
    def __init__(self, question, action):
        self.question, self.action = question, action


# A yes is an answer of its own, a few words of nothing else: a "klar" or "ok" in a longer sentence (someone
# talking nearby, a song, the radio) confirms nothing. Every language's words count in every language: the
# recognizer takes a short German "Ja." for English "Yeah." now and then.
YES_WORDS = {"ja", "jo", "jap", "jawohl", "klar", "genau", "gerne", "gern", "mach", "okay", "ok", "yes", "yeah", "yep",
             "yup", "sure", "oui", "ouais", "d'accord", "vas-y", "sí", "si", "vale", "claro", "venga", "dale",
             "acuerdo", "adelante", "hazlo"}
YES_FILLER = {"bitte", "doch", "natürlich", "sicher", "das", "es", "mal", "schon", "please", "of", "course", "go",
              "ahead", "s'il", "te", "vous", "plaît", "plait", "por", "favor", "de", "merci", "danke", "thanks",
              "gracias"}
YES_MAX = 4  # words


def is_yes(text):
    """Whether text is a yes and nothing else: at most YES_MAX words, a yes among them, no other word."""
    words = re.findall(r"[\w'-]+", text.lower().replace("’", "'"))
    return 0 < len(words) <= YES_MAX and bool(YES_WORDS & set(words)) and set(words) <= YES_WORDS | YES_FILLER


def unlock_first(f, lang):
    return P(lang, f, de=("Bitte entsperren Sie zuerst das Telefon.", "Entsperr erst mal das Handy."),
             en="Please unlock the phone first.", fr="Déverrouillez d'abord le téléphone.",
                                                  es=("Desbloquee primero el teléfono, por favor.", "Desbloquea primero el móvil."))


SPEECH_VOICES = ("/usr/share/plinius-speech/voices", os.path.expanduser("~/.local/share/plinius-speech/voices"))


def chosen_voices():
    """The voice per language chosen in GNOME Settings (org.plinius.speech voices), {} without the schema."""
    source = Gio.SettingsSchemaSource.get_default()
    if source is None or source.lookup("org.plinius.speech", True) is None:
        return {}
    return dict(Gio.Settings.new("org.plinius.speech").get_value("voices").unpack())


def voices():
    """Voice id per language, as plinius-speech finds them: a voice.json per folder, with one voice (Piper) or a
    list of them (Phonon), other engines left out as the service does; the one chosen in Settings, else a default
    one, else the first."""
    out, defaults, installed = {}, set(), set()
    for fn in sorted(f for d in SPEECH_VOICES for f in glob.glob(os.path.join(d, "*", "voice.json"))):
        try:
            with open(fn) as f:
                v = json.load(f)
        except (OSError, ValueError):
            continue
        lang = v.get("language") if isinstance(v, dict) and v.get("engine", "piper") in ("piper", "phonon") else None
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
    if SPEAKER["on"]:
        opts["target"] = GLib.Variant("s", SPEAKER_SINK)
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
        if params is not None and not from_owner("org.plinius.Speech1", args[1]):
            return False
        if params is not None and params.unpack()[0] != st["id"]:
            return False  # an earlier, stopped utterance
        if not st["done"]:
            st["done"] = True
            SESSION.signal_unsubscribe(st["sub"])
            GLib.timeout_add(250, after)
        return False
    st["sub"] = SESSION.signal_subscribe("org.plinius.Speech1", "org.plinius.Speech1", "Finished", "/org/plinius/Speech1",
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
CONVERSATIONS = "org.plinius.Assistant"  # the Assistant app (plinius-ai-conversations): the only one told each Turn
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
    app = name_owner(CONVERSATIONS) if EXPORTED else None
    if app:  # to the Assistant app alone, not to everyone on the bus: what was said is personal
        SESSION.emit_signal(app, ASSISTANT_PATH, ASSISTANT_NAME, "Turn", GLib.Variant("(xssd)", (conv, kind, text, now)))


def on_get_property(conn, sender, path, iface, name):
    return GLib.Variant("s", PHASE) if name == "State" else None


def on_method_call(conn, sender, path, iface, method, params, invocation):
    """The assistant button through plinius-assist: Press as the button does, Stop only stops. Only from the
    button or a part of the phone: an app would hear what is said without the microphone's permission."""
    if not from_button(sender):
        invocation.return_dbus_error(ASSISTANT_NAME + ".Error.NotAllowed", "Only the assistant button may do this")
        return
    (press if method == "Press" else stop)()
    invocation.return_value(None)


def export_phase():
    global EXPORTED
    info = Gio.DBusNodeInfo.new_for_xml(ASSISTANT_XML)
    SESSION.register_object(ASSISTANT_PATH, info.interfaces[0], on_method_call, on_get_property, None)
    Gio.bus_own_name_on_connection(SESSION, ASSISTANT_NAME, Gio.BusNameOwnerFlags.NONE, None, None)
    EXPORTED = True


def start_dictation(language, headset=False, words=()):
    """Open the microphone (Dictate1). With a language set in Settings, plinius-dictate recognizes an utterance
    it took for another language once more in this one ("Ja." heard as "Yeah."); with headset, it records from
    the Bluetooth headset's microphone (plinius-dictate 0.4); words are the hotwords it prefers (0.5)."""
    opts = {}
    if language and language != "auto":
        opts["language"] = GLib.Variant("s", language)
    if headset:
        opts["microphone"] = GLib.Variant("s", "headset")
    if words:
        opts["hotwords"] = GLib.Variant("as", list(words))
    if opts:
        call(SESSION, "org.plinius.Dictate1", "/org/plinius/Dictate1", "org.plinius.Dictate1", "StartWith",
             GLib.Variant("(a{sv})", (opts,)))
    else:
        call(SESSION, "org.plinius.Dictate1", "/org/plinius/Dictate1", "org.plinius.Dictate1", "Start")


# --- the words the user is likely to say: hotwords for plinius-dictate ------------------------------------
# Parakeet prefers them a little: measured on the phone with 20 spoken requests, 11 heard right instead of 4.
# The command words are those of the requests ("Off the" was heard for "Öffne"), in the languages the assistant
# speaks; the effect is measured for German.
COMMAND_WORDS = {"de": ("Ruf", "Spiel", "Öffne", "Mach", "Stell", "Ja", "Nein", "Stopp", "Danke"),
                 "en": ("Call", "Play", "Open", "Turn", "Set", "Yes", "No", "Stop", "Thanks"),
                 "fr": ("Appelle", "Joue", "Ouvre", "Mets", "Allume", "Éteins", "Oui", "Non", "Stop", "Merci"),
                 "es": ("Llama", "Pon", "Abre", "Activa", "Desactiva", "Enciende", "Apaga", "Sí", "No", "Para", "Gracias")}
VOCAB_EVERY = 600    # seconds the names are kept before they are read anew (after a request, never during one)
VOCAB_MAX = 600      # phrases, as many as plinius-dictate takes
VOCAB_ARTISTS = 200  # Emilia's artists with the most tracks
VOCAB = {"at": None, "access": set(), "contacts": [], "media": [], "apps": []}


def contact_names():
    names = []
    for fn, fields in all_contacts():
        names.append(fn)
        names += [v.strip() for n, _, v in fields if n == "NICKNAME" and v.strip()]
    return names


TITLE_HEAD = re.compile(r"\s+[–—-]\s+|:\s+|\s+\|\s+")  # where a podcast's name ends and its tagline begins


def media_names():
    """Emilia's stations (web and FM), podcasts and the artists with the most tracks, read from her library:
    read only, Emilia is not started for it."""
    db = os.path.expanduser("~/.local/share/emilia/library.db")
    if not os.path.exists(db):
        return []
    names = []
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        for sql in ("select name from stream", "select name from fm_station", "select title from podcast",
                    "select artist from track where coalesce(artist, '') != '' group by artist "
                    f"order by count(*) desc limit {VOCAB_ARTISTS}"):
            try:
                rows = [r[0] for r in con.execute(sql) if r[0]]
            except sqlite3.Error:
                continue  # a table an older Emilia lacks
            for name in rows:
                names.append(name)
                head = TITLE_HEAD.split(name, 1)[0].strip()
                if sql.endswith("from podcast") and head and head != name:
                    names.append(head)  # "c't 4004" of "c't 4004 – der c't-3003-Podcast": what is said
    finally:
        con.close()
    return names


def app_names():
    return [a.get_display_name() for a in Gio.AppInfo.get_all() if a.should_show() and a.get_display_name()]


def refresh_vocab(force=False):
    """Read the names anew once they are older than VOCAB_EVERY (or the data areas changed); only of the areas
    open to the assistant. Runs from the main loop between requests."""
    access = set(prefs()["data-access"])
    if not force and VOCAB["at"] is not None and time.monotonic() - VOCAB["at"] < VOCAB_EVERY \
            and access == VOCAB["access"]:
        return False
    VOCAB["at"], VOCAB["access"] = time.monotonic(), access
    for key, area, read in (("contacts", "contacts", contact_names), ("media", "media", media_names),
                            ("apps", None, app_names)):
        try:
            VOCAB[key] = read() if area is None or area in access else []
        except Exception as e:
            VOCAB[key] = []
            log({"vocab": key, "error": type(e).__name__})
    return False


# The follow-up questions on the days of a calendar answer, as follow_events takes them ("Und morgen?" was heard
# as "T S F"); written as Parakeet writes them at the start of a sentence, its tokens tell case apart.
FOLLOW_DAYS = {"de": ("Und heute", "Und morgen", "Und übermorgen", "Und nächste Woche", "Und am Wochenende",
                      "Und nächsten Monat"),
               "en": ("And today", "And tomorrow", "And the day after tomorrow", "And next week", "And this weekend",
                      "And next month"),
               "fr": ("Et aujourd'hui", "Et demain", "Et après-demain", "Et la semaine prochaine", "Et ce week-end",
                      "Et le mois prochain"),
               "es": ("Y hoy", "Y mañana", "Y pasado mañana", "Y la próxima semana", "Y el fin de semana",
                      "Y el mes que viene")}
FOLLOW_ON = {"de": "Und am {}", "en": "And on {}", "fr": "Et {}", "es": "Y el {}"}


def follow_words(lang, access):
    """The follow-up questions on other days, while the events of a calendar answer can be asked about."""
    ctx = context()
    if ctx is None or ctx.kind != "events" or "calendar" not in access or lang not in FOLLOW_DAYS:
        return ()
    return FOLLOW_DAYS[lang] + tuple(FOLLOW_ON[lang].format(d) for d in DAYS[lang])


def hotwords(language, access):
    """The phrases of this request: the command words, the follow-up questions the last answer allows, then the
    names of the areas open to it, then the apps."""
    lang = language if language and language != "auto" else SYSLANG
    groups = [COMMAND_WORDS.get(lang, ()), follow_words(lang, access), VOCAB["contacts"] if "contacts" in access else (),
              VOCAB["media"] if "media" in access else (), VOCAB["apps"]]
    out, seen = [], set()
    for group in groups:
        for phrase in group:
            key = fold(phrase).strip()
            if key and key not in seen:
                seen.add(key)
                out.append(phrase)
    return out[:VOCAB_MAX]


# --- a Bluetooth headset: its microphone, the whole conversation in hands-free ------------------------------
HEADSET_SOURCE = "hal_headset_input"  # audio-hal-bridge's source of a headset's (or car kit's) microphone
HEADSET_SINK = "bluez_output."  # a Bluetooth headset's (or car kit's) output, as music or hands-free
HEADSET_WAIT = 8  # seconds for the voice link; plinius-dictate takes the phone's microphone after 4 itself
HOLD_AFTER = 1.5  # seconds hands-free stays after the last word spoken: the next turn needs no new link
HEADSET = {"on": False, "hold": None, "release": 0}  # this conversation uses the headset; its hold
# The headset's microphone gave no word to a request from the phone's button (an earbud left in its case, still
# connected): the request is asked once more through the phone's microphone, and this conversation answers
# through the phone's loudspeaker, whatever the default output is
SPEAKER = {"on": False}
SPEAKER_SINK = "hal_output"  # audio-hal-bridge's loudspeaker
PLAYER_PROPS = '{ application.name = "Assistant" node.description = "Assistant" }'


def default_node(which="SOURCE"):
    """node.name of the default audio source or SINK ('' if unknown)."""
    try:
        out = subprocess.run(["wpctl", "inspect", f"@DEFAULT_AUDIO_{which}@"], capture_output=True, text=True,
                             timeout=3).stdout
    except (OSError, subprocess.SubprocessError):
        return ""
    m = re.search(r'node\.name = "([^"]*)"', out)
    return m.group(1) if m else ""


def default_source():
    """The default source's node.name: the headset's when it is the input."""
    return default_node("SOURCE")


def default_sink():
    """The default sink's node.name: a Bluetooth headset's starts with HEADSET_SINK."""
    return default_node("SINK")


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


def drop_headset():
    """The headset's microphone gave no word: its voice link ends now, not HOLD_AFTER later, so that the phone's
    own microphone and loudspeaker take over at once (audio-hal-bridge sends everything to the headset while
    the link stands)."""
    if HEADSET["release"]:
        GLib.source_remove(HEADSET["release"])
        HEADSET["release"] = 0
    hold, HEADSET["hold"] = HEADSET["hold"], None
    HEADSET["on"] = False
    if hold is not None:
        playing = player() == "Playing"
        hold.send_signal(signal.SIGTERM)
        if playing:
            keep_playing()  # back to music: what it paused plays on, as after a conversation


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
RESUME_FOR = 6  # seconds after the headset went back to music
RESUME_STEADY = 3  # looks (250 ms apart) the headset must have been the output before the music goes on


def keep_playing():
    """The headset going back from hands-free to music drops its output for a moment (the loudspeaker is the
    default for a few hundred milliseconds), and Phosh pauses music that loses its headphones; Emilia may pause
    herself too. Music that played when the headset was let go plays on once the headset is the output again
    and stays it: started earlier it would go to the loudspeaker. Without the headset back within RESUME_FOR
    seconds (it went away) the music stays paused."""
    end = time.monotonic() + RESUME_FOR
    steady = [0]

    def check():
        if time.monotonic() >= end:
            RESUME["source"] = 0
            return False
        if player() != "Paused":
            return True
        steady[0] = steady[0] + 1 if default_sink().startswith(HEADSET_SINK) else 0
        if steady[0] < RESUME_STEADY:
            return True
        try:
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


RISING = ((880, 70), (1320, 90))  # ready: speak now
FALLING = ((1320, 70), (880, 110))  # nothing heard: the request is over


def tone(notes=RISING):
    """Two short notes, 16 kHz mono s16, with soft edges (no clicks)."""
    rate, out = 16000, []
    for freq, ms in notes:
        n = rate * ms // 1000
        out += [int(8000 * min(1.0, i / 80, (n - i) / 160) * math.sin(2 * math.pi * freq * i / rate))
                for i in range(n)]
    return struct.pack("<%dh" % len(out), *out)


def ready_tone():
    """In the headset: the voice link stands, the assistant listens now. The user cannot see the notch."""
    play_tone(tone())


def play_tone(data):
    """A tone of the assistant's own; through the loudspeaker while the conversation answers there."""
    if DRY:
        return
    argv = ["pw-play", "--raw", "--rate", "16000", "--channels", "1", "--format", "s16", "--media-role",
            "Notification", "-P", PLAYER_PROPS]
    if SPEAKER["on"]:
        argv += ["--target", SPEAKER_SINK]
    try:
        p = Gio.Subprocess.new(argv + ["-"], Gio.SubprocessFlags.STDIN_PIPE)
        p.communicate_async(GLib.Bytes.new(data), None, None, None)
    except GLib.Error as e:
        log({"headset": "tone failed", "error": e.message})


def nothing_heard():
    """A request ends without a word heard: felt (two short pulses) and heard (the ready tone falling), so that
    it is noticed with the screen off and the phone in a pocket too."""
    feedback("button-pressed")
    GLib.timeout_add(180, lambda: feedback("button-pressed") or False)
    play_tone(tone(FALLING))


class Round:
    """One listening turn. kind 'command' runs the pipeline, 'confirm' waits for yes/no, 'follow' (the microphone
    left open after an answer) takes the next request the same way: words must start within its seconds."""

    cancelled = False  # the button dropped it
    locked = None  # whether the phone was locked when the request was heard (None: not asked yet)
    quiet = 0  # the QUIET timeout of a request after the button, while no word comes
    restart = False  # ... while the model was thinking: a new round starts once this one has unwound

    def __init__(self, kind="command", confirm=None, lang=None, style=None, seconds=None, touch=False):
        self.kind, self.confirm, self.lang, self.style = kind, confirm, lang, style
        self.touch = touch  # the phone's button started it: the phone is at hand
        self.t = {"press": time.monotonic()}
        self.raw2, self.silent, self.listen, self.listening = None, False, 0, True
        self.prefs = dict(PREFS)
        self.connecting = HEADSET["on"]  # the headset's voice link is not there yet
        self.headset = HEADSET["on"]  # heard through the headset's microphone
        self.seconds = seconds or (12 if kind == "command" else 7)
        duck()  # music down while the microphone is open (a song's "ok" is no answer), up again once all is done
        self.sub = [SESSION.signal_subscribe("org.plinius.Dictate1", "org.plinius.Dictate1", sig, "/org/plinius/Dictate1",
                                             None, 0, self.on_signal, None) for sig in ("Text", "Activity", "Level")]
        set_phase("listening")
        try:
            p = prefs()
            start_dictation(p["language"], self.connecting, hotwords(p["language"], set(p["data-access"])))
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
            return False
        result = "no voice link" if self.connecting else "no follow-up" if self.kind == "follow" else "nothing heard"
        entry = {"result": result, "t": self.rel()}
        if result == "nothing heard" and self.headset and self.touch:
            entry["then"] = "phone"
            log(entry)
            ask_on_phone()
            return False
        log(entry)
        if result != "no follow-up":  # after an answer the microphone just closes
            nothing_heard()
        end_round()
        return False

    def rel(self):
        return {k: round(v - self.t["press"], 2) for k, v in self.t.items()}

    def on_signal(self, conn, sender, path, iface, signal, params, data):
        if not from_owner("org.plinius.Dictate1", sender):
            return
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
            lang = self.lang or home_lang()
            said = P(lang, self.style == "formal", de="Das hat nicht geklappt.", en="That didn't work.",
                     fr="Ça n'a pas marché.", es="Eso no ha funcionado.")
            record("a", said)
            try:
                speak(said, lang)
            except GLib.Error:
                pass  # no voice either: the light going out says it
            return False

    def finish_confirm(self, text):
        global CURRENT, LEARN
        yes = is_yes(text)
        if yes and LEARN is not None:  # a call or message to a contact found by sound: the name is learned
            learn_contact(*LEARN)
        LEARN = None
        try:
            # a confirmed action runs without a word; a plain "no" needs none either, silence does
            reply = self.confirm.action() if yes else None if text else P(
                self.lang, self.style == "formal", de="Abgebrochen.", en="Cancelled.", fr="Annulé.", es="Cancelado.")
        except Exception as e:
            reply = P(self.lang, self.style == "formal", de="Das hat nicht geklappt.", en="That didn't work.",
                      fr="Ça n'a pas marché.", es="Eso no ha funcionado.")
            log({"error": type(e).__name__})
        set_phase("idle")
        if text:
            record("u", text)
        if reply:
            record("a", reply)
            if isinstance(reply, Ask) and not locked():  # "SMS ist unterwegs. Noch eine … Vorlesen?"
                log({"confirm": yes, "t": self.rel(), "listen": FOLLOW_ASK})
                speak(reply, self.lang, then=lambda: listen_again(FOLLOW_ASK))
                return False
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
        stray = self.kind == "follow" and len(re.sub(r"\W", "", text)) <= 2 and not (
            is_yes(text) and context() is not None)  # "Ja" answers "Meinst du …?"
        if not (bye or stray):
            return False
        record("u", text)
        self.t["answer"] = time.monotonic()
        thanks = thanks and bye
        set_phase("idle")
        log({"result": "closed", "thanks": thanks, "t": self.rel()})
        if thanks and not DRY:
            lang = home_lang()
            said = P(lang, self.style == "formal", de="Gern.", en="You're welcome.", fr="Avec plaisir.",
                                                                                     es=("De nada.", "De nada."))
            record("a", said)
            speak(said, lang)
        end_round()
        return True

    def follow(self, text, is_locked):
        """(f, lang, reply) when the text asks about the last answer, else None."""
        if is_locked and (LAST is None or LAST.kind != "updates"):
            forget()  # what the last answer named is personal (updates are nobody's)
        ctx = context()
        if ctx is not None and ctx.kind in CONTEXT_AREA and CONTEXT_AREA[ctx.kind] not in ACCESS:
            forget()  # its area was switched off since
            ctx = None
        if ctx is None:
            return None
        f, lang = apply_prefs(self.prefs, style_of(text) == "formal", ctx.lang)
        try:
            reply = follow_up(ctx, text, f, lang, self)
        except Exception as e:
            self.error = f"{type(e).__name__}: {e}"
            reply = P(lang, f, de="Das hat nicht geklappt.", en="That didn't work.", fr="Ça n'a pas marché.",
                                                                                     es="Eso no ha funcionado.")
        return None if reply is None else (f, lang, reply)

    def handle(self, text):
        global CURRENT, ACCESS, ONLINE, LEARN
        self.prefs = prefs()
        ACCESS = set(self.prefs["data-access"])
        ONLINE = set(self.prefs["online-sources"])
        if self.closing(text):
            return False
        em = emergency_request(text)  # before the lock and the data areas: an emergency call is never refused
        if em is not None:
            forget()
            record("u", text)
            f, lang = apply_prefs(self.prefs, style_of(text) == "formal", em[1])
            self.t["answer"] = time.monotonic()
            return self.reply(text, "emergency", "-", f, lang, emergency_confirm(em[0], f, lang))
        ring = ringing_request(text)  # the ringing phone answered as by its buttons, the lock screen's too
        if ring is not None:
            forget()
            record("u", text)
            f, lang = apply_prefs(self.prefs, style_of(text) == "formal", home_lang())
            self.t["answer"] = time.monotonic()
            return self.reply(text, "call", "-", f, lang, answer_ringing(ring, f, lang, self))
        is_locked = self.locked = locked()
        if is_locked and not self.prefs["lock-screen"]:
            forget()
            f, lang = apply_prefs(self.prefs, style_of(text) == "formal", home_lang())
            self.t["answer"] = time.monotonic()
            record("u", text)
            return self.reply(text, "locked", "-", f, lang, unlock_first(f, lang))
        if unclear(text):  # heard wrong ("T S F" for "Und morgen?"): asked again, what the last answer named stays
            record("u", text)
            ctx = None if is_locked else context()
            if ctx is not None:
                ctx.at = time.monotonic()
            f, lang = apply_prefs(self.prefs, style_of(text) == "formal", ctx.lang if ctx else home_lang())
            self.t["answer"] = time.monotonic()
            self.listen = FOLLOW_ASK
            return self.reply(text, "unclear", "-", f, lang, P(lang, f, de="Wie bitte?", en="Sorry?",
                                                               fr="Pardon ?", es=("¿Perdone?", "¿Cómo?")))
        fu = self.follow(text, is_locked)
        record("u", text)
        if fu is None:
            LEARN = None  # a new request: what the last one found by sound is not confirmed by its answers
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
        lang = lang if lang in LANGS else home_lang()
        f, lang = apply_prefs(self.prefs, f, lang)
        try:
            if is_locked and intent not in LOCKED_OK | {"setting", "music"}:
                reply = unlock_first(f, lang)
            elif intent in INTENT_AREA and INTENT_AREA[intent] not in ACCESS:
                reply = no_access(INTENT_AREA[intent], f, lang)
            elif intent in ("time", "date", "battery"):
                reply = reply_basic(intent, f, lang)
            elif intent == "timer":
                reply = do_timer(text, minutes, f, lang, self)
            elif intent == "alarm":
                reply = do_alarm(text, f, lang, self)
            elif intent == "weather":
                reply = do_weather(text, f, lang, self)
            elif intent == "translate":
                reply = do_translate(text, f, lang, self)
            elif intent == "files":
                reply = do_files(text, f, lang, self)
            elif intent == "setting":
                reply = do_setting(text, f, lang, self)
            elif intent == "contact":
                reply = do_contact(text, f, lang, self)
            elif intent == "call":
                reply = do_call(text, f, lang, self)
            elif intent in ("email", "message"):
                reply = do_send(intent, text, f, lang, self)
            elif intent == "app":
                reply = do_app(text, f, lang, self)
            elif intent == "stats":
                reply = do_stats(text, f, lang, self)
            elif intent == "maps":
                reply = do_maps(text, f, lang, self)
            elif intent == "photo":
                reply = do_photo(text, f, lang, self)
            elif intent == "calendar":
                reply = do_calendar(text, f, lang, self)
            elif intent == "news":
                reply = do_news(text, f, lang, self)
            elif intent == "update":
                reply = do_update(text, f, lang, self)
            elif intent == "music":
                reply = do_music(text, f, lang, self)
            elif intent == "question":
                reply = state_answer(text, f, lang) or llm(
                    ANSWER.format(lang=LANGNAME.get(lang, "English"), style=STYLE["formal" if f else "casual"]),
                    text, None, 70, 0.3)
            else:
                reply = reply_basic("other", f, lang)
        except Exception as e:  # a broken action must never leave the button dead
            self.silent = False
            reply = P(lang, f, de="Das hat nicht geklappt.", en="That didn't work.", fr="Ça n'a pas marché.",
                                                                                     es="Eso no ha funcionado.")
            self.error = f"{type(e).__name__}: {e}"
        self.t["answer"] = time.monotonic()
        return self.reply(text, intent, model, f, lang, reply)

    def reply(self, text, intent, model, f, lang, reply):
        """Speak the reply, ask back, or keep the microphone open for a follow-up question (no notifications)."""
        global CURRENT
        set_phase("idle")  # worked out: the light goes while the answer is spoken
        personal = intent in PERSONAL
        held = self.locked if self.locked is not None else locked()
        quiet = intent not in LOGGED_TEXT or held
        entry = {"intent": intent, "model": model, "stage2": None if quiet else self.raw2,
                 "style": "formal" if f else "casual", "lang": lang, "t": self.rel(), "silent": self.silent}
        if not quiet:
            entry.update(text=text, reply=reply if isinstance(reply, str) else reply.question)
        if getattr(self, "error", None):
            entry["error"] = self.error if not quiet else self.error.split(":")[0]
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
            # a question ("Wen meinst du?") always waits for its answer, any other answer with the setting, never on
            # the locked phone: whoever is near it would be heard without a press of the button
            seconds = FOLLOW_ASK if self.listen == FOLLOW_ASK or isinstance(reply, Ask) else \
                FOLLOW_LISTEN if self.prefs["follow-up-listening"] \
                and not held else 0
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
    SPEAKER["on"] = False
    unduck()
    release_headset()
    GLib.timeout_add_seconds(2, refresh_vocab)  # names read anew while nothing listens, if they are old


def start_round(headset=None, touch=True):
    """A new request. headset: through the headset's microphone (its long press); None: so while a conversation
    holds the headset still, or the headset is the input. touch: the button, felt in the hand."""
    global CURRENT
    if headset is None:
        headset = HEADSET["hold"] is not None or default_source() == HEADSET_SOURCE
    HEADSET["on"] = headset
    if headset:
        SPEAKER["on"] = False
        hold_headset()
    if touch:
        feedback("button-pressed")
    hush_ringing()
    try:
        CURRENT = Round(touch=touch)
    except GLib.Error as e:
        log({"result": "dictate failed", "error": e.message})
        end_round()


def ask_on_phone():
    """A request from the phone's button heard nothing through the headset: the headset lets go, and the same
    request is listened for once more through the phone's microphone (felt as a new press), its answer
    through the loudspeaker."""
    global CURRENT
    CURRENT = None
    drop_headset()
    SPEAKER["on"] = True
    start_round(headset=False)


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
    """One entry into the log file in the user's state directory. Not to stdout, which is the journal as a
    service; only a dry run from the command line shows it there too."""
    entry["at"] = datetime.datetime.now().strftime("%H:%M:%S")
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    with open(LOG, "a") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    if DRY:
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


HANDSFREE_UNITS = ("wireplumber.service", "pipewire.service")  # where PipeWire's Bluetooth monitor runs


def on_voice_recognition(conn, sender, path, iface, name, params, data):
    """A headset's long press (AT+BVRA through pipewire-audio-plinius 0004). On: a request through its
    microphone, as the button starts one. Off (pressed again): listening ends, or what the assistant says or
    works on stops, and nothing new starts."""
    if not from_unit(sender, HANDSFREE_UNITS):
        return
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
    threading.Thread(target=warm_prompts, daemon=True).start()  # the model reads its prompts while the names load
    refresh_vocab(force=True)
    unduck()  # music a crash left turned down
    GLib.timeout_add_seconds(READ_EVERY, watch_messages)
    log({"started": True, "version": 2, "voices": voices(), "syslang": SYSLANG})
    GLib.MainLoop().run()

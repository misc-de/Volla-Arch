# plinius-ai with Emilia beyond names: a genre ("Spiel Reggae"), the newest or an earlier episode of a subscribed
# podcast, a song from YouTube, what is new in the subscriptions, and a voice memo that the assistant button ends.
# Emilia's MCP tools are faked by name (FakeEmilia); the session bus and speech are faked as in
# test_desktop_plinius_ai.py.

import datetime
import email.utils
import json

import pytest
from gi.repository import Gio

from conftest import PKG
from desktop_fakes import FakeGLib, Proxy, Stub, load_gui

DIR = PKG / "plinius-ai"
SCRIPT = DIR / "plinius-ai-assistant.py"
EVOLUTION = ("EDataServer", "EBook", "EBookContacts", "ECal", "ICalGLib")
NOW = datetime.datetime.now(datetime.timezone.utc)


def rfc(days_ago):
    """A podcast feed's date, days_ago days back: English names whatever locale an earlier test set"""
    return email.utils.format_datetime((NOW - datetime.timedelta(days=days_ago)).replace(tzinfo=datetime.timezone.utc))


def iso(days_ago):
    """A YouTube channel feed's date."""
    return (NOW - datetime.timedelta(days=days_ago)).isoformat(timespec="seconds")


@pytest.fixture
def ai(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    mod = load_gui(SCRIPT, "plinius_ai_assistant", fakes=EVOLUTION, Gio=Proxy(Gio, bus_get_sync=lambda *a: Stub()))
    mod.first_weekday = lambda: 0  # weeks from Monday, whatever this computer's formats
    mod.MEMO_STATE.update(on=False)
    return mod


class FakeEmilia:
    """Emilia's MCP: answers by tool name from `answers` (a value, a callable of the arguments, or an exception
    to raise), records every call; off: her MCP is switched off (mcp_tool gives None)."""

    def __init__(self, answers=None, off=False):
        self.answers, self.off, self.calls = dict(answers or {}), off, []

    def __call__(self, tool, args, timeout=10):
        self.calls.append((tool, args, timeout))
        if self.off:
            return None
        a = self.answers.get(tool, {"ok": True})
        if isinstance(a, Exception):
            raise a
        return a(args) if callable(a) else a

    def tools(self):
        return [c[0] for c in self.calls]


@pytest.fixture
def emilia(ai, monkeypatch):
    fake = FakeEmilia()
    monkeypatch.setattr(ai, "mcp_tool", fake)
    return fake


class Rnd:
    def __init__(self):
        self.raw2, self.silent, self.listen = None, False, 0


@pytest.fixture
def music(ai, emilia, monkeypatch):
    """do_music with stage 2 answering `out` (set it per test)."""
    stage2 = {"out": "play_any | -"}
    monkeypatch.setattr(ai, "llm", lambda *a, **k: stage2["out"])
    monkeypatch.setattr(ai, "locked", lambda: False)
    monkeypatch.setattr(ai, "player", lambda: None)

    def run(out, text="", f=False, lang="de"):
        stage2["out"] = out
        rnd = Rnd()
        return ai.do_music(text, f, lang, rnd), rnd
    return run


# --- what goes to the music category ------------------------------------------------------------------------
@pytest.mark.parametrize("text, model, intent", [
    ("Gibt es neue Folgen bei meinen Podcasts?", "question", "music"),
    ("Gibt's was Neues bei YouTube?", "question", "music"),       # not the phone's news
    ("Any new episodes in my subscriptions?", "question", "music"),
    ("Starte ein Memo", "other", "music"),
    ("Nimm das bitte auf", "other", "music"),
    ("Start recording a voice memo", "setting", "music"),
    ("Gibt's was Neues?", "question", "news"),                     # the phone's news stay
    ("Schick Anna das neue Video", "message", "message"),          # sending, not asking
    ("Was ist ein Memo?", "question", "question"),                 # a question about it
])
def test_rules(ai, text, model, intent):
    assert ai.rules(text, model) == intent


def test_stage_two_knows_the_new_tools(ai):
    grammar = ai.G2["music"]
    for tool in ("play_genre", "play_youtube", "play_podcast", "subscriptions", "memo"):
        assert f'"{tool}"' in grammar and tool in ai.S2["music"]
    assert "memo" in ai.LOCKED_MUSIC and "subscriptions" not in ai.LOCKED_MUSIC


# --- genres -------------------------------------------------------------------------------------------------
GENRES = ["Rock", "Hip-Hop/Rap", "Reggae", "Classical", "Electronic", "Pop"]


@pytest.mark.parametrize("query, hits", [
    ("Reggae", ["Reggae"]),
    ("reggae-Musik", ["Reggae"]),
    ("Hip Hop", ["Hip-Hop/Rap"]),
    ("Rap", ["Hip-Hop/Rap"]),
    ("Klassik", ["Classical"]),
    ("Elektro", ["Electronic"]),
    ("Regae", ["Reggae"]),     # written almost alike
    ("Jazz", []),
    ("Musik", []),             # no genre in it
    ("Pob", []),               # too short to guess
])
def test_matching_genres(ai, query, hits):
    assert ai.matching_genres(query, GENRES) == hits


def test_genre_plays_the_library_tracks(ai, emilia):
    emilia.answers.update(list_genres={"genres": [{"genre": g, "tracks": 3} for g in GENRES]},
                          play_genre={"ok": True, "tracks": 12, "shuffle": True})
    assert ai.play_genre("Reggae") == ("genre", "Reggae", 12)
    assert emilia.calls[-1][:2] == ("play_genre", {"genres": ["Reggae"]})


def test_genre_of_several_tags_is_named_as_said(ai, emilia):
    emilia.answers.update(list_genres={"genres": [{"genre": "Rap"}, {"genre": "Deutsch-Rap/Rap"}]})
    assert ai.play_genre("Rap")[1] == "Rap"
    assert emilia.calls[-1][1] == {"genres": ["Rap", "Deutsch-Rap/Rap"]}


def test_genre_without_tracks_takes_a_station_tagged_with_it(ai, emilia):
    emilia.answers.update(list_genres={"genres": [{"genre": "Rock"}]},
                          list_stations={"stations": [{"id": 3, "name": "Rock FM", "tags": "rock,classic rock"},
                                                      {"id": 7, "name": "Reggae Radio", "tags": "Roots, Reggae "},
                                                      {"id": 9, "name": "No tags", "tags": None}]})
    assert ai.play_genre("Reggae") == ("station", "Reggae Radio", "")
    assert emilia.calls[-1][:2] == ("play_station", {"station_id": 7})


def test_genre_nowhere(ai, emilia):
    emilia.answers.update(list_genres={"genres": []}, list_stations={"stations": []})
    assert ai.play_genre("Jazz") is None
    emilia.answers.update(list_stations=None)  # a station list that is not there
    assert ai.play_genre("Jazz") is None


def test_genre_with_emilia_off(ai, emilia):
    emilia.off = True
    assert ai.play_genre("Reggae") == "off"


# --- podcasts -----------------------------------------------------------------------------------------------
@pytest.mark.parametrize("text, n", [
    ("Spiel den neuesten Podcast von Lage der Nation", 1),
    ("Spiel das letzte Podcast von Lage der Nation", 1),
    ("Spiel die vorletzte Folge von Lage der Nation", 2),
    ("Spiel die zweitletzte Folge", 2),
    ("Spiel die vorvorletzte Folge", 3),
    ("Play the second to last episode", 2),
    ("Play the previous episode of it", 2),
    ("Joue l'avant-dernier épisode", 2),
    ("Joue le dernier épisode", 1),
])
def test_episode_number(ai, text, n):
    assert ai.episode_number(text) == n


@pytest.mark.parametrize("query, index", [
    ("Lage der Nation", 0),
    ("lage der nation podcast", 0),       # the show's name inside what was said
    ("Logbuch", 1),                        # a word of the name
    ("Logbuch Netz Politik", 1),           # sounding alike
    ("Fest und Flauschig", None),
    ("ab", None),
])
def test_best_name(ai, query, index):
    assert ai.best_name(query, ["Lage der Nation", "Logbuch:Netzpolitik", "Kurzgesagt"]) == index


@pytest.mark.parametrize("query, index", [
    ("CT Viertausendvier", 1),            # a number said as a word, the name spelled with digits
    ("c't 4004", 1),
    ("ct vier tausend vier", 1),
    ("Zwei wie Pech und Schwafel", 0),
    ("der c't 3003 Podcast", 1),          # a word of the name on
    ("Schwafel", 0),
])
def test_best_name_with_numbers_and_taglines(ai, query, index):
    assert ai.best_name(query, ["Zwei wie Pech & Schwafel", "c't 4004 – der c't-3003-Podcast", "Lage der Nation"]) == index


@pytest.mark.parametrize("text, said", [
    ("CT Viertausendvier", "CT 4004"), ("vier tausend vier", "4004"), ("vier-tausend-vier", "4004"),
    ("zwei drei", "2 3"), ("einundzwanzig Pilots", "21 Pilots"), ("1LIVE", "1LIVE"), ("Grundgesetz", "Grundgesetz"),
    ("zweitausendsechsundzwanzig", "2026"), ("einhundertundeins", "101"), ("neunhundertneunundneunzigtausend", "999000"),
    ("Dreißig", "30"), ("Hundertwasser", "Hundertwasser"), ("tausendmal", "tausendmal"), ("vier, tausend", "4, 1000"),
    ("", ""),
])
def test_spoken_digits(ai, text, said):
    assert ai.spoken_digits(text) == said


@pytest.mark.parametrize("word, n", [("tausend", 1000), ("hundert", 100), ("zwo", 2), ("zehnhundert", 1000),
                                     ("zehntausendtausend", None), ("tausendtausend", None), ("hundertzwanzigtausend", 120000),
                                     ("einsund", None), ("elfundzwanzig", None), ("hunderthundert", None)])
def test_de_number(ai, word, n):
    assert ai.de_number(word) == n


def test_compact_with_spoken_numbers(ai):
    assert ai.compact("CT Viertausendvier") == ai.compact("c't 4004") == "ct4004"
    assert ai.compact("eins live") == "1live" and ai.compact("Straße") == "strasse"


def episodes(n):
    return {"episodes": [{"title": f"LdN {400 - i}", "url": f"https://feed.example/{400 - i}.mp3"}
                         for i in range(n)]}


@pytest.fixture
def shows(emilia):
    emilia.answers.update(list_podcasts={"podcasts": [{"id": 4, "title": "Lage der Nation"},
                                                      {"id": 5, "title": "Logbuch:Netzpolitik"}]},
                          list_episodes=lambda args: episodes(args["limit"]))
    return emilia


def test_podcast_newest(ai, shows):
    assert ai.play_podcast("Spiel Lage der Nation", "Lage der Nation") == ("episode", "LdN 400", "Lage der Nation", 1)
    assert shows.calls[-2][:2] == ("list_episodes", {"podcast_id": 4, "limit": 1})
    assert shows.calls[-1][:2] == ("play_episode", {"url": "https://feed.example/400.mp3", "title": "LdN 400"})


def test_podcast_second_newest(ai, shows):
    hit = ai.play_podcast("Spiel die vorletzte Folge von Logbuch Netzpolitik", "Logbuch Netzpolitik")
    assert hit == ("episode", "LdN 399", "Logbuch:Netzpolitik", 2)


def test_podcast_with_fewer_episodes(ai, shows):
    shows.answers["list_episodes"] = episodes(1)
    assert ai.play_podcast("die vorvorletzte von Lage der Nation", "Lage der Nation") == ("short", "Lage der Nation", 1)
    assert "play_episode" not in shows.tools()


def test_podcast_not_subscribed_or_emilia_off(ai, shows):
    assert ai.play_podcast("Spiel Fest und Flauschig", "Fest und Flauschig") is None
    shows.off = True
    assert ai.play_podcast("Spiel Lage der Nation", "Lage der Nation") == "off"


def dated(show, ages):
    return {"episodes": [{"title": f"{show} {a}", "url": f"https://feed.example/{show}/{a}.mp3", "published": rfc(a)}
                         for a in ages]}


@pytest.fixture
def feeds(emilia):
    by_id = {4: dated("LdN", [3, 10]), 5: dated("Logbuch", [1, 8]), 6: {"episodes": [{"title": "Ohne Datum", "url": "u"}]}}
    emilia.answers.update(list_podcasts={"podcasts": [{"id": 4, "title": "Lage der Nation"},
                                                      {"id": 5, "title": "Logbuch:Netzpolitik"},
                                                      {"id": 6, "title": "Undatiert"}]},
                          list_episodes=lambda args: {"episodes": by_id[args["podcast_id"]]["episodes"][:args["limit"]]})
    return emilia


@pytest.mark.parametrize("query", ["-", "", "Podcast", "den letzten Podcast", "die neueste Folge", "the latest episode",
                                   "le dernier épisode", "el último episodio", "mein Podcast"])
def test_no_show_named_plays_the_newest_of_all(ai, feeds, query):
    assert ai.play_podcast("Spiel den letzten Podcast", query) == ("episode", "Logbuch 1", "Logbuch:Netzpolitik", 1)
    assert feeds.calls[-1][:2] == ("play_episode", {"url": "https://feed.example/Logbuch/1.mp3", "title": "Logbuch 1"})


def test_no_show_named_the_second_newest(ai, feeds):
    assert ai.play_podcast("Spiel die vorletzte Folge", "-") == ("episode", "LdN 3", "Lage der Nation", 2)


def test_no_show_named_without_episodes(ai, emilia):
    emilia.answers.update(list_podcasts={"podcasts": []})
    assert ai.play_podcast("Spiel den letzten Podcast", "-") is None
    assert "play_episode" not in emilia.tools()


def test_do_music_says_which_show_when_none_was_named(ai, feeds, music):
    reply, rnd = music("play_podcast | -", "Spiel den letzten Podcast")
    assert reply == "Ich spiele die neueste Folge von Logbuch:Netzpolitik: Logbuch 1." and not rnd.silent
    reply, rnd = music("play_podcast | CT Viertausendvier", "Spiel den Podcast CT Viertausendvier")
    assert reply == "Einen Podcast „CT Viertausendvier“ hast du in Emilia nicht abonniert." and not rnd.silent
    feeds.answers["list_podcasts"]["podcasts"].append({"id": 4, "title": "c't 4004 – der c't-3003-Podcast"})
    reply, rnd = music("play_podcast | CT Viertausendvier", "Spiel den letzten Podcast von CT Viertausendvier")
    assert reply == "Ich spiele die neueste Folge von c't 4004 – der c't-3003-Podcast: LdN 3." and rnd.silent


# --- YouTube ------------------------------------------------------------------------------------------------
def test_youtube_plays_the_first_hit(ai, emilia):
    emilia.answers.update(search_youtube={"results": [{"id": "", "title": "no id"},
                                                      {"id": "abc123", "title": "Wonderwall", "uploader": "Oasis"}]})
    assert ai.play_youtube("das Lied „Wonderwall“ bei YouTube") == ("youtube", "Wonderwall", "Oasis")
    (search, args, timeout), (play, pargs, ptimeout) = emilia.calls
    assert search == "search_youtube" and args == {"query": "Wonderwall", "kind": "video", "limit": 5}
    assert play == "play_youtube" and pargs == {"id": "abc123", "title": "Wonderwall"}
    assert timeout == ptimeout == 40  # yt-dlp takes its time


def test_youtube_hit_without_title_or_uploader(ai, emilia):
    emilia.answers.update(search_youtube={"results": [{"id": "x1"}]})
    assert ai.play_youtube("Song 2 on YouTube") == ("youtube", "Song 2", "")


def test_youtube_nothing_found_disabled_or_off(ai, emilia):
    emilia.answers.update(search_youtube={"results": []})
    assert ai.play_youtube("xyz") is None
    emilia.answers.update(search_youtube=RuntimeError("the YouTube integration is disabled in the app settings"))
    assert ai.play_youtube("xyz") == "disabled"
    emilia.answers.update(search_youtube=RuntimeError("yt-dlp failed"))
    with pytest.raises(RuntimeError, match="yt-dlp"):
        ai.play_youtube("xyz")
    emilia.off = True
    assert ai.play_youtube("xyz") == "off"


# --- new in the subscriptions -------------------------------------------------------------------------------
@pytest.mark.parametrize("text, fresh", [
    (rfc(1), True), (iso(2), True), (iso(0).replace("+00:00", "Z"), True),
    ((NOW - datetime.timedelta(days=1)).strftime("%Y%m%d"), True),
    (rfc(30), False), (iso(-5), False),   # long ago, or in the future
    ("2026-13-45", False), ("", False), (None, False), ("gestern", False),
])
def test_is_new(ai, text, fresh):
    assert ai.is_new(text, NOW) is fresh


def test_a_date_without_zone_counts_as_utc(ai):
    assert ai.published_at("2026-12-07T10:00:00").tzinfo == datetime.timezone.utc


@pytest.fixture
def subs(emilia):
    eps = {4: [{"title": "a", "published": rfc(1)}, {"title": "b", "published": rfc(2), "heard": True},
               {"title": "c", "published": rfc(3)}, {"title": "d", "published": rfc(40)}],
           5: [{"title": "e", "published": rfc(0)}],
           6: [{"title": "f", "published": rfc(20)}]}
    emilia.answers.update(
        list_podcasts={"podcasts": [{"id": 4, "title": "Lage der Nation"}, {"id": 5, "title": "Logbuch"},
                                    {"id": 6, "title": "Alt"}]},
        list_episodes=lambda args: {"episodes": eps[args["podcast_id"]]},
        list_youtube={"youtube": [{"id": "seen"}]},
        list_youtube_newest={"videos": [{"id": "v1", "channel": "Kanal A", "published": iso(1)},
                                        {"id": "seen", "channel": "Kanal A", "published": iso(1)},
                                        {"id": "v2", "channel": "Kanal B", "published": iso(2)},
                                        {"id": "v3", "channel": None, "published": iso(3)},
                                        {"id": "v4", "channel": "Kanal A", "published": iso(30)}]})
    return emilia


def test_new_in_subscriptions(ai, subs):
    pods, chans = ai.new_in_subscriptions()
    # Not started and from the last week; videos not played yet
    assert pods == {"Lage der Nation": 2, "Logbuch": 1}
    assert chans == {"Kanal A": 1, "Kanal B": 1, "?": 1}
    # Fetched anew afterwards, for the next time
    assert subs.tools()[-2:] == ["refresh_podcasts", "refresh_youtube_channels"]


def test_new_in_subscriptions_with_youtube_off_in_emilia(ai, subs):
    subs.answers["list_youtube"] = RuntimeError("the YouTube integration is disabled in the app settings")
    subs.answers["refresh_youtube_channels"] = RuntimeError("the YouTube integration is disabled in the app settings")
    pods, chans = ai.new_in_subscriptions()
    assert pods and chans == {}


def test_new_in_subscriptions_other_failures_and_off(ai, subs):
    subs.answers["list_youtube_newest"] = RuntimeError("database is locked")
    with pytest.raises(RuntimeError, match="locked"):
        ai.new_in_subscriptions()
    subs.off = True
    assert ai.new_in_subscriptions() is None


@pytest.mark.parametrize("found, lang, f, said", [
    (({"Lage der Nation": 2, "Logbuch": 1}, {"Kanal A": 1}), "de", False,
     "3 neue Podcast-Folgen, bei Lage der Nation und Logbuch. Ein neues YouTube-Video, von Kanal A."),
    (({"Lage der Nation": 1}, {}), "de", False, "Eine neue Podcast-Folge, bei Lage der Nation."),
    (({}, {"A": 2, "B": 1, "C": 1, "D": 1, "E": 1}), "de", False,
     "6 neue YouTube-Videos, von A, B, C und D und anderen."),
    (({}, {}), "de", False, "Bei deinen Abos gibt's nichts Neues."),
    (({}, {}), "de", True, "Bei Ihren Abos gibt es nichts Neues."),
    (({"P": 1}, {"K": 3}), "en", False, "One new podcast episode, from P. 3 new YouTube videos, from K."),
    (({"P": 2, "Q": 1}, {"K": 1}), "en", False,
     "3 new podcast episodes, from P and Q. One new YouTube video, from K."),
    (({"P": 1}, {"K": 1}), "fr", False, "Un nouvel épisode de podcast, chez P. Une nouvelle vidéo YouTube, de K."),
    (({"P": 2}, {"K": 2}), "fr", False, "2 nouveaux épisodes de podcast, chez P. 2 nouvelles vidéos YouTube, de K."),
    (({}, {}), "en", False, "Nothing new in your subscriptions."),
])
def test_subscriptions_reply(ai, found, lang, f, said):
    assert ai.subscriptions_reply(found, f, lang) == said


# --- do_music: the new tools --------------------------------------------------------------------------------
def test_do_music_genre_plays_silently(ai, emilia, music):
    emilia.answers.update(list_genres={"genres": [{"genre": "Reggae"}]}, play_genre={"tracks": 5})
    reply, rnd = music("play_genre | Reggae", "Spiel Reggae")
    assert rnd.silent and reply == "Ich spiele Reggae." and rnd.raw2 == "play_genre"


def test_do_music_genre_that_is_a_band_after_all(ai, emilia, music, monkeypatch):
    monkeypatch.setattr(ai, "play_by_name", lambda kind, q: ("artist", "Reggae Kings", ""))
    emilia.answers.update(list_genres={"genres": []}, list_stations={"stations": []})
    reply, rnd = music("play_genre | Reggae Kings")
    assert reply == "Ich spiele Reggae Kings." and rnd.silent


def test_do_music_any_name_that_is_a_genre(ai, emilia, music, monkeypatch):
    monkeypatch.setattr(ai, "play_by_name", lambda kind, q: None)
    emilia.answers.update(list_genres={"genres": [{"genre": "Hip-Hop"}]}, play_genre={"tracks": 9})
    reply, rnd = music("play_any | Hip Hop", lang="en")
    assert reply == "Playing Hip-Hop." and rnd.silent


def test_do_music_genre_station_youtube_episode_replies(ai, emilia, music):
    emilia.answers.update(list_genres={"genres": []},
                          list_stations={"stations": [{"id": 1, "name": "Jazz Radio", "tags": "jazz"}]})
    assert music("play_genre | Jazz", lang="fr")[0] == "Je joue Jazz Radio."
    emilia.answers.update(search_youtube={"results": [{"id": "i", "title": "Song", "uploader": "Band"}]})
    assert music("play_youtube | Song", lang="fr")[0] == "Je joue Song de Band."
    assert music("play_youtube | Song", lang="en")[0] == "Playing Song by Band."
    emilia.answers.update(search_youtube={"results": [{"id": "i", "title": "Song"}]})
    assert music("play_youtube | Song")[0] == "Ich spiele Song."
    emilia.answers.update(list_podcasts={"podcasts": [{"id": 4, "title": "Lage der Nation"}]},
                          list_episodes=lambda args: episodes(args["limit"]))
    reply, rnd = music("play_podcast | Lage der Nation", "Spiel die vorletzte Folge von Lage der Nation")
    assert reply == "Ich spiele die vorletzte Folge von Lage der Nation: LdN 399." and rnd.silent
    assert music("play_podcast | Lage der Nation", "the third latest", lang="en")[0] == \
        "Playing the third latest episode of Lage der Nation: LdN 398."
    assert music("play_podcast | Lage der Nation", "le dernier", lang="fr")[0] == \
        "Je joue le dernier épisode de Lage der Nation : LdN 400."


def test_do_music_podcast_with_too_few_episodes_is_said(ai, emilia, music):
    emilia.answers.update(list_podcasts={"podcasts": [{"id": 4, "title": "Neu"}]}, list_episodes=episodes(1))
    reply, rnd = music("play_podcast | Neu", "die vorletzte von Neu")
    assert reply == "Neu hat nur 1 Folgen." and not rnd.silent
    assert music("play_podcast | Neu", "the previous one", lang="en")[0] == "Neu has only 1 episodes."
    assert music("play_podcast | Neu", "l'avant-dernier", lang="fr")[0] == "Neu n'a que 1 épisodes."


@pytest.mark.parametrize("out, answers, said", [
    ("play_youtube | xyz", {"search_youtube": {"results": []}}, "Zu „xyz“ habe ich bei YouTube nichts gefunden."),
    ("play_youtube | xyz", {"search_youtube": RuntimeError("The YouTube integration is disabled")},
     "Dafür muss in Emilia YouTube eingeschaltet sein."),
    ("play_podcast | Fest", {"list_podcasts": {"podcasts": []}}, "Einen Podcast „Fest“ hast du in Emilia nicht abonniert."),
    ("play_genre | Jazz", {"list_genres": {"genres": []}, "list_stations": {"stations": []}},
     "Zu „Jazz“ habe ich in Emilia nichts gefunden."),
    ("play_genre | Jazz", {"list_genres": RuntimeError("unknown tool")}, "Emilia antwortet nicht."),
])
def test_do_music_failures(ai, emilia, music, monkeypatch, out, answers, said):
    monkeypatch.setattr(ai, "play_by_name", lambda kind, q: None)
    emilia.answers.update(answers)
    reply, rnd = music(out)
    assert reply == said and not rnd.silent


@pytest.mark.parametrize("lang, said", [("en", "Nothing found for xyz on YouTube."),
                                        ("fr", "Rien trouvé pour « xyz » sur YouTube.")])
def test_do_music_youtube_nothing_in_other_languages(ai, emilia, music, lang, said):
    emilia.answers.update(search_youtube={"results": []})
    assert music("play_youtube | xyz", lang=lang)[0] == said


def test_do_music_with_emilia_off(ai, emilia, music):
    emilia.off = True
    for out in ("play_genre | Rock", "play_youtube | x", "play_podcast | x", "subscriptions | -", "memo | -"):
        assert music(out)[0] == "Dafür muss in Emilia die MCP-Schnittstelle an sein."


def test_do_music_subscriptions(ai, subs, music):
    reply, rnd = music("subscriptions | -", "Gibt es neue Folgen?")
    assert reply.startswith("3 neue Podcast-Folgen") and not rnd.silent


def test_do_music_subscriptions_when_emilia_fails(ai, emilia, music):
    emilia.answers["list_podcasts"] = RuntimeError("boom")
    reply, rnd = music("subscriptions | -")
    assert reply == "Emilia antwortet nicht." and "boom" in rnd.error


def test_do_music_dry(ai, emilia, music, monkeypatch):
    monkeypatch.setattr(ai, "DRY", True)
    assert music("subscriptions | -")[0] == "[MCP subscriptions]"
    emilia.answers["record_memo"] = {"recording": False}
    assert music("memo | -")[0] == "[MCP record_memo start]"
    assert music("play_genre | Reggae")[0] == "[MCP play_genre Reggae]"


def test_a_memo_on_the_locked_phone_but_no_music_by_name(ai, emilia, music, monkeypatch):
    monkeypatch.setattr(ai, "locked", lambda: True)
    emilia.answers["record_memo"] = {"recording": False}
    assert isinstance(music("memo | -")[0], ai.SpeakThen)
    assert music("play_genre | Rock")[0] == "Entsperr erst mal das Handy."
    assert music("subscriptions | -")[0] == "Entsperr erst mal das Handy."


# --- voice memos --------------------------------------------------------------------------------------------
@pytest.fixture
def memo(ai, emilia, monkeypatch):
    said, logged, recorded = [], [], []
    monkeypatch.setattr(ai, "speak", lambda text, lang, then=None: said.append(text))
    monkeypatch.setattr(ai, "log", logged.append)
    monkeypatch.setattr(ai, "record", lambda kind, text="": recorded.append((kind, text)))
    emilia.answers["record_memo"] = lambda args: {
        "status": {"recording": False}, "start": {"ok": True, "recording": True},
        "stop": {"ok": True, "memo": {"duration_ms": 72_400}}}[args["action"]]
    return said, logged, recorded


def test_memo_is_announced_then_recorded(ai, emilia, memo):
    said, logged, _ = memo
    reply = ai.start_memo(False, "de", Rnd())
    assert isinstance(reply, ai.SpeakThen)
    assert reply == "Ich nehme auf. Zum Beenden drück die Assistenz-Taste."
    assert emilia.tools() == ["record_memo"] and not ai.MEMO_STATE["on"]  # only asked whether one runs
    reply.then()  # the announcement is spoken: now it records
    assert emilia.calls[-1][1] == {"action": "start"}
    assert ai.MEMO_STATE == {"on": True, "lang": "de", "f": False} and logged[-1] == {"memo": "recording"}


@pytest.mark.parametrize("lang, f, said", [
    ("de", True, "Ich nehme auf. Zum Beenden drücken Sie die Assistenz-Taste."),
    ("en", False, "Recording. Press the assistant button to stop."),
    ("fr", False, "J'enregistre. Appuie sur le bouton de l'assistant pour arrêter."),
])
def test_memo_announcement_languages(ai, memo, lang, f, said):
    assert ai.start_memo(f, lang, Rnd()) == said


def test_memo_already_running_is_ended_by_the_button_too(ai, emilia, memo):
    emilia.answers["record_memo"] = {"recording": True}
    reply = ai.start_memo(False, "en", Rnd())
    assert reply == "A recording is already running. Press the assistant button to stop."
    assert ai.MEMO_STATE["on"] and reply.then() is None


def test_memo_when_emilia_does_not_answer(ai, emilia, memo):
    emilia.answers["record_memo"] = RuntimeError("timed out")
    rnd = Rnd()
    assert ai.start_memo(False, "de", rnd) == "Emilia antwortet nicht." and "timed out" in rnd.error


def test_memo_that_does_not_start(ai, emilia, memo):
    said, logged, _ = memo
    emilia.answers["record_memo"] = RuntimeError("no microphone")
    ai.memo_started("de", False)
    assert said == ["Die Aufnahme ließ sich nicht starten."] and not ai.MEMO_STATE["on"]
    assert logged[-1]["memo"] == "start failed" and "no microphone" in logged[-1]["error"]


@pytest.mark.parametrize("ms, lang, words", [
    (72_400, "de", "1 Minute und 12 Sekunden"), (5_000, "de", "5 Sekunden"), (1_000, "de", "1 Sekunde"),
    (120_000, "en", "2 minutes"), (61_000, "fr", "1 minute et 1 seconde"), (None, "en", "0 seconds"),
    (3_000, "it", "3 seconds"), (61_000, "es", "1 minuto y 1 segundo"), (3_000, "es", "3 segundos"),
])
def test_duration_words(ai, ms, lang, words):
    assert ai.duration_words(ms, lang) == words


def test_button_ends_the_memo(ai, emilia, memo):
    said, logged, recorded = memo
    ai.MEMO_STATE.update(on=True, lang="de", f=False)
    assert ai.memo_stop() is True
    assert emilia.calls[-1] == ("record_memo", {"action": "stop"}, 20)
    assert said == ["Memo gespeichert, 1 Minute und 12 Sekunden."] and recorded == [("a", said[0])]
    assert logged[-1] == {"memo": "saved", "ms": 72_400} and not ai.MEMO_STATE["on"]
    assert ai.memo_stop() is False  # nothing records any more


def test_memo_ended_in_emilia_meanwhile(ai, emilia, memo):
    said, *_ = memo
    ai.MEMO_STATE.update(on=True)
    emilia.answers["record_memo"] = RuntimeError("no memo is being recorded")
    assert ai.memo_stop() is False and said == []
    ai.MEMO_STATE.update(on=True)
    emilia.off = True  # her MCP switched off meanwhile
    assert ai.memo_stop() is False and said == []


@pytest.mark.parametrize("error", [RuntimeError("encoder failed"), OSError("connection refused")])
def test_memo_that_cannot_be_saved(ai, emilia, memo, error):
    said, logged, _ = memo
    ai.MEMO_STATE.update(on=True, lang="en", f=False)
    emilia.answers["record_memo"] = error
    assert ai.memo_stop() is True
    assert said == ["The memo couldn't be saved."] and logged[-1]["memo"] == "stop failed"


def test_press_stop_and_headset_end_a_memo_first(ai, memo, monkeypatch):
    monkeypatch.setattr(ai, "start_round", lambda *a, **k: pytest.fail("no new request"))
    monkeypatch.setattr(ai, "interrupt", lambda: pytest.fail("nothing to interrupt"))
    monkeypatch.setattr(ai, "from_unit", lambda sender, units: True)  # WirePlumber's
    ai.CURRENT = None
    for end in (ai.press, ai.stop,
                lambda: ai.on_voice_recognition(None, None, None, None, None,
                                                ai.GLib.Variant("(sb)", ("00:11:22:33:44:55", True)), None)):
        ai.MEMO_STATE.update(on=True, lang="de", f=False)
        end()
        assert not ai.MEMO_STATE["on"]
    assert len(memo[0]) == 3


def test_reply_speaks_then_acts_without_listening(ai, monkeypatch):
    spoken, ended = [], []
    monkeypatch.setattr(ai, "GLib", FakeGLib())
    monkeypatch.setattr(ai, "speak", lambda text, lang, then=None: spoken.append((text, then)))
    monkeypatch.setattr(ai, "listen_again", lambda s: pytest.fail("the microphone stays closed"))
    monkeypatch.setattr(ai, "log", lambda e: None)
    monkeypatch.setattr(ai, "record", lambda *a: None)
    monkeypatch.setattr(ai, "end_round", lambda: ended.append(1))
    monkeypatch.setattr(ai, "set_phase", lambda p: None)
    r = ai.Round.__new__(ai.Round)
    r.t, r.raw2, r.silent, r.listen = {"press": 0.0}, None, False, 0
    r.prefs = dict(ai.PREFS)
    act = lambda: None
    r.reply("Starte ein Memo", "music", "music", False, "de", ai.SpeakThen("Ich nehme auf.", act))
    assert spoken == [("Ich nehme auf.", act)] and ended == [1]


def test_network_tools_get_their_time(ai, tmp_path, monkeypatch):
    got = []
    monkeypatch.setattr(ai, "emilia_mcp", lambda tool, args, timeout=10: got.append(timeout) or {
        "result": {"content": [{"text": json.dumps({"ok": True})}]}})
    assert ai.mcp_tool("search_youtube", {}, timeout=40) == {"ok": True}
    assert ai.mcp_tool("list_genres", {}) == {"ok": True}
    assert got == [40, 10]


# --- stations not saved: from the station directory ----------------------------------------------------------
DIRECTORY = {
    "1live": [{"name": "WDR 1Live Diggi", "url": "https://example.org/diggi"},
              {"name": "1LIVE", "url": "https://example.org/1live", "tags": "pop", "country": "Germany",
               "codec": "MP3", "bitrate": 128, "favicon": ""}],
    "bigfm": [{"name": "bigFM Deutsch Rap", "url": "https://example.org/rap"},
              {"name": "BigFM", "url": "https://example.org/bigfm"}],
    "radiobeispiel": [{"name": "Radio Beispiel Nord", "url": "https://example.org/nord"}],
    "live": [{"name": "Live Radio 24", "url": "https://example.org/24"}],
}


@pytest.fixture
def directory(emilia):
    emilia.answers.update(
        search_stations=lambda a: {"results": DIRECTORY.get(a["query"], [])},
        list_stations={"stations": []}, search_library={}, list_playlists={"playlists": []},
        list_genres={"genres": []}, add_station=lambda a: {"id": 7, "name": a.get("name"), "url": a["url"]})
    return emilia


@pytest.mark.parametrize("query, terms", [
    ("eins live", ["1live", "1 live"]),
    ("Big F M", ["bigfm", "Big F M"]),
    ("Radiosender Big FM", ["bigfm", "Big FM", "radiosenderbigfm", "Radiosender Big FM"]),
    ("Radio", ["radio"]),
    ("FM", []),
])
def test_how_a_spoken_station_may_be_written(ai, query, terms):
    assert ai.station_terms(query) == terms


def test_a_station_spelled_the_same_is_saved_and_played(ai, directory):
    assert ai.directory_station("eins live") == ("station", "1LIVE", "")
    added = [a for t, a, _ in directory.calls if t == "add_station"]
    assert added == [{"url": "https://example.org/1live", "name": "1LIVE", "tags": "pop", "country": "Germany",
                      "codec": "MP3", "bitrate": 128}]
    assert directory.calls[-1][:2] == ("play_station", {"station_id": 7})
    assert directory.calls[0] == ("search_stations", {"query": "1live", "limit": 50}, 30)


def test_the_same_spelling_beats_a_more_voted_programme(ai, directory):
    assert ai.directory_station("Big F M") == ("station", "BigFM", "")


def test_failing_that_the_most_voted_starting_so(ai, directory):
    assert ai.directory_station("Radio Beispiel") == ("station", "Radio Beispiel Nord", "")


def test_short_names_need_the_same_spelling(ai, directory):
    assert ai.directory_station("Live Radio") is None  # "live" too short for "Live Radio 24"
    assert "add_station" not in directory.tools()


def test_the_directory_with_emilia_off(ai, emilia):
    emilia.off = True
    assert ai.directory_station("eins live") == "off"


@pytest.mark.parametrize("out, text", [
    ("play_station | eins live", "Spiel den Radiosender eins live"),
    ("play_any | eins live", "Mach den Sender eins live an"),     # "Sender" said: a station after all
    ("play_any | Big F M", "Spiel Big F M"),                      # "FM": a station
])
def test_music_falls_back_to_the_directory(ai, directory, music, out, text):
    reply, rnd = music(out, text)
    assert "search_stations" in directory.tools() and "play_station" in directory.tools() and rnd.silent


def test_a_plain_name_does_not_ask_the_directory(ai, directory, music):
    reply, rnd = music("play_any | Unbekannt", "Spiel Unbekannt")
    assert "search_stations" not in directory.tools() and reply == "Zu „Unbekannt“ habe ich in Emilia nichts gefunden."

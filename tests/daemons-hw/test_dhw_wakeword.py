# plinius-wakeword: when the microphone is open (switch, assistant running and idle, no call, and
# screen on, charging or a car kit), the samples from pw-record through the voice activity
# detector, the short utterances through Canary, Press() when the text sounds like the phrase, the
# sleep inhibitor while listening, the pauses, and Canary loaded for listening and dropped a while
# after it. sherpa-onnx is fakes/sherpa-onnx/c-api/c-api.h in its cutting mode (a sample of 1.0 or
# more is speech; the harness gives each utterance a text by its sample value), the buses
# fakes/dhw_scripted_gdbus.h, pw-record a stub on PATH that writes the samples of a file.

import struct
import subprocess
import sys

import pytest

from dhw_harness import PKG, build_harness, run, sandboxed_source

SRC = PKG / "plinius-wakeword" / "plinius-wakeword.c"

SCHEMA = """<?xml version="1.0" encoding="UTF-8"?>
<schemalist>
  <schema id="org.plinius.wakeword" path="/org/plinius/wakeword/">
    <key name="enabled" type="b"><default>false</default></key>
    <key name="phrase" type="s"><default>'Hey Plinius'</default></key>
  </schema>
</schemalist>
"""

AI_SCHEMA = """<?xml version="1.0" encoding="UTF-8"?>
<schemalist>
  <schema id="org.plinius.ai" path="/org/plinius/ai/">
    <key name="language" type="s"><default>'auto'</default></key>
  </schema>
</schemalist>
"""

HARNESS = r"""
#define G_DISABLE_CAST_CHECKS
#include <gio/gio.h>
#include <gio/gunixfdlist.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>
#include "dhw_scripted_gdbus.h"

static void script_loop(GMainLoop *loop);
#define g_main_loop_run script_loop

/* The fake keeps no appeared handlers: kept here, by name */
static GHashTable *appeared;
static guint watch_with_appeared(GDBusConnection *bus, const char *name, GBusNameWatcherFlags flags,
				 GBusNameAppearedCallback cb, GBusNameVanishedCallback vanished, gpointer data,
				 GDestroyNotify destroy)
{
	if (!appeared)
		appeared = g_hash_table_new(g_str_hash, g_str_equal);
	g_hash_table_insert(appeared, (gpointer)name, cb);
	return sg_watch_name(bus, name, flags, cb, vanished, data, destroy);
}
#undef g_bus_watch_name_on_connection
#define g_bus_watch_name_on_connection watch_with_appeared

/* A reply scripted as "Method@destination" answers that destination only */
static void call_by_dest(GDBusConnection *bus, const char *dest, const char *path, const char *iface,
			 const char *method, GVariant *params, const GVariantType *type, GDBusCallFlags flags,
			 int timeout, GCancellable *cancel, GAsyncReadyCallback cb, gpointer data)
{
	g_autofree char *key = g_strdup_printf("%s@%s", method, dest);
	const char *text;
	sg_init();
	text = g_hash_table_lookup(sg.replies, key);
	if (text)
		sg_reply(method, text);
	sg_call(bus, dest, path, iface, method, params, type, flags, timeout, cancel, cb, data);
	if (text)  /* answered: for no other destination */
		sg_reply(method, NULL);
}
#undef g_dbus_connection_call
#define g_dbus_connection_call call_by_dest

/* logind's Inhibit: a pipe's end as the inhibitor, or an error */
static int inhibit_fails, inhibitor_peer = -1;
static GVariant *fake_inhibit(GDBusConnection *bus, const char *dest, const char *path, const char *iface,
			      const char *method, GVariant *params, const GVariantType *type, GDBusCallFlags flags,
			      int timeout, GUnixFDList *in, GUnixFDList **out, GCancellable *cancel, GError **error)
{
	g_autoptr(GVariant) p = g_variant_ref_sink(params);
	g_autofree char *text = g_variant_print(p, FALSE);
	int fds[2];
	printf("call-sync %s %s %s %s%s\n", dest, path, iface, method, text);
	if (inhibit_fails) {
		g_set_error(error, G_DBUS_ERROR, G_DBUS_ERROR_ACCESS_DENIED, "not allowed");
		return NULL;
	}
	g_assert(pipe(fds) == 0);
	inhibitor_peer = fds[0];
	*out = g_unix_fd_list_new_from_array(&fds[1], 1);
	return g_variant_ref_sink(g_variant_new("(h)", 0));
}
#define g_dbus_connection_call_with_unix_fd_list_sync fake_inhibit

#define main real_main
#include "plinius-wakeword.c"
#undef main
#undef g_main_loop_run

/* The fake's dictation part wants it; unused here */
static const char *fake_text_for(const float *samples, int32_t n)
{
	return "";
}

/* What Canary writes for an utterance: the text set for its sample value (command text:V=...);
 * none set: NULL, as a result without text */
static char *texts[16];
static const char *canary_writes(const float *samples, int32_t n)
{
	int v = (int)samples[0];
	return v >= 0 && v < 16 ? texts[v] : NULL;
}

static char **script;

static gboolean quit_loop(gpointer loop)
{
	g_main_loop_quit(loop);
	return G_SOURCE_REMOVE;
}

static void run_for(unsigned ms)
{
	GMainLoop *loop = g_main_loop_new(NULL, FALSE);
	g_timeout_add(ms, quit_loop, loop);
	g_main_loop_run(loop);
	g_main_loop_unref(loop);
}

/* Until pw-record has written all its samples or was stopped on hearing the word (a slow start
 * under load is no failure), then whatever is pending, then a little longer for what that starts */
static void drain(void)
{
	gint64 end = g_get_monotonic_time() + 20 * G_USEC_PER_SEC;
	while (st.recorder && !g_file_test(g_getenv("FAKE_PW_DONE"), G_FILE_TEST_EXISTS) &&
	       g_get_monotonic_time() < end)
		run_for(10);
	while (g_main_context_pending(NULL))
		g_main_context_iteration(NULL, FALSE);
	run_for(100);
}

/* Is the inhibitor still held? Its pipe's other end reads EOF once it is closed */
static int inhibited(void)
{
	char c;
	if (inhibitor_peer < 0)
		return 0;
	g_unix_set_fd_nonblocking(inhibitor_peer, TRUE, NULL);
	return read(inhibitor_peer, &c, 1) < 0;
}

static void command(const char *a)
{
	if (g_str_has_prefix(a, "reply:")) {
		g_auto(GStrv) kv = g_strsplit(a + 6, "=", 2);
		sg_reply(kv[0], kv[1]);
	} else if (g_str_has_prefix(a, "switch:")) {
		g_autoptr(GSettings) s = g_settings_new("org.plinius.wakeword");
		g_settings_set_boolean(s, "enabled", !strcmp(a + 7, "on"));
	} else if (g_str_has_prefix(a, "phrase:")) {
		g_autoptr(GSettings) s = g_settings_new("org.plinius.wakeword");
		g_settings_set_string(s, "phrase", a + 7);
	} else if (g_str_has_prefix(a, "language:")) {
		g_autoptr(GSettings) s = g_settings_new("org.plinius.ai");
		g_settings_set_string(s, "language", a + 9);
	} else if (g_str_has_prefix(a, "text:")) {
		g_auto(GStrv) kv = g_strsplit(a + 5, "=", 2);
		texts[atoi(kv[0])] = g_strdup(kv[1]);
	} else if (g_str_has_prefix(a, "words:")) {
		g_autofree char *w = phrase_words(a + 6);
		printf("words %s\n", w ? w : "(none)");
	} else if (g_str_has_prefix(a, "cologne:")) {
		g_autofree char *w = phrase_words(a + 8);
		g_autofree char *c = cologne(w ? w : "");
		printf("cologne %s\n", c);
	} else if (g_str_has_prefix(a, "like:")) {
		g_auto(GStrv) kv = g_strsplit(a + 5, "=", 2);
		g_autofree char *w = phrase_words(kv[0]);
		printf("like %d\n", sounds_like(kv[1], w));
	} else if (g_str_has_prefix(a, "similar:")) {
		g_auto(GStrv) kv = g_strsplit(a + 8, "=", 2);
		printf("similar %.2f\n", similarity(kv[0], kv[1]));
	} else if (!strcmp(a, "model")) {
		printf("model words=%s language=%s canary=%d\n", st.words ? st.words : "(none)",
		       st.language ? st.language : "(none)", st.canary != NULL);
	} else if (g_str_has_prefix(a, "deliver:")) {
		g_auto(GStrv) kv = g_strsplit(a + 8, "=", 2);
		sg_deliver(kv[0], kv[1]);
	} else if (g_str_has_prefix(a, "appear:")) {
		GBusNameAppearedCallback cb = g_hash_table_lookup(appeared, a + 7);
		cb(sg.bus, a + 7, ":1.50", NULL);
	} else if (g_str_has_prefix(a, "vanish:")) {
		sg_vanish(a + 7);
	} else if (g_str_has_prefix(a, "run:")) {
		run_for(atoi(a + 4));
	} else if (!strcmp(a, "drain")) {
		drain();
	} else if (!strcmp(a, "after-word-now")) {
		g_source_remove(st.after_word);
		on_after_word(NULL);
	} else if (!strcmp(a, "restart-now")) {
		g_source_remove(st.restart);
		on_restart(NULL);
	} else if (!strcmp(a, "keep-over-now")) {
		g_source_remove(st.keep);
		on_keep_over(NULL);
	} else if (!strcmp(a, "canary-fails")) {
		fake_canary_fails = 1;
	} else if (!strcmp(a, "canary-works")) {
		fake_canary_fails = 0;
	} else if (!strcmp(a, "vad-fails")) {
		fake_vad_fails = 1;
	} else if (!strcmp(a, "inhibit-fails")) {
		inhibit_fails = 1;
	} else if (!strcmp(a, "no-bus")) {
		sg.no_bus = TRUE;
	} else if (!strcmp(a, "state")) {
		printf("state listening=%d inhibited=%d loads=%d freed=%d decoded=%d accepted=%ld keep=%d\n",
		       st.recorder != NULL, inhibited(), fake_canary_loads, fake_canary_freed, fake_canary_decoded,
		       fake_vad_accepted, st.keep != 0);
	} else if (!strcmp(a, "term")) {
		on_term(NULL);
	} else {
		g_error("unknown command %s", a);
	}
	fflush(stdout);
}

static void script_loop(GMainLoop *loop)
{
	while (g_main_context_iteration(NULL, FALSE))
		;
	for (char **a = script; a && *a; a++)
		command(*a);
}

int main(int argc, char **argv)
{
	int n = 1;
	fake_vad_cut = 1;
	fake_canary_text_for = canary_writes;
	texts[7] = g_strdup("Hey Plinius .");
	g_autofree char *pid = g_strdup_printf("%d", getpid());
	g_setenv("FAKE_PW_PARENT", pid, TRUE);
	while (n < argc && strcmp(argv[n], "--"))
		n++;
	script = n < argc ? argv + n + 1 : NULL;
	while (script && *script && strcmp(*script, "start")) {
		command(*script);
		script++;
	}
	if (script && *script)
		script++;
	argv[n] = NULL;
	return real_main(n, argv);
}
"""

# pw-record: logs its arguments, writes the samples of $FAKE_PW_SAMPLES (in pieces of
# $FAKE_PW_PIECE bytes), marks that with the file $FAKE_PW_DONE, then ends ($FAKE_PW_END) or keeps
# the microphone open until it is stopped or the harness ends
PW_RECORD = """#!{python}
import os, sys, time
# The harness, not whoever adopts this when it ended before a slow start under load
parent = int(os.environ["FAKE_PW_PARENT"])
with open(os.environ["FAKE_PW_LOG"], "a") as log:
    log.write(" ".join(sys.argv[1:]) + "\\n")
data = open(os.environ["FAKE_PW_SAMPLES"], "rb").read()
piece = int(os.environ.get("FAKE_PW_PIECE", "0")) or len(data) or 1
for i in range(0, len(data), piece):
    sys.stdout.buffer.write(data[i:i + piece])
    sys.stdout.flush()
    if piece < len(data):
        time.sleep(0.005)
open(os.environ["FAKE_PW_DONE"], "w").close()
if os.environ.get("FAKE_PW_END"):
    sys.exit(0)
while os.getppid() == parent:
    time.sleep(0.05)
"""

# What the phone does, as the buses answer it at the start
DISPLAY = "reply:get_display_status=('{}',)"
BATTERY = "reply:Get@org.freedesktop.UPower=(<{}>,)"
IDLE = "reply:Get@org.plinius.Assistant1=(<'{}'>,)"
NO_DEVICES = "reply:GetManagedObjects@org.bluez=(@a{oa{sa{sv}}} {},)"
NO_CALLS = "reply:GetManagedObjects@org.gnome.Calls=(@a{oa{sa{sv}}} {},)"
PRESS = "reply:Press=()"
PRESS_CALL = "call org.plinius.Assistant1 /org/plinius/Assistant1 org.plinius.Assistant1 Press()"


def phone(display="on", battery="true", state="idle"):
    return [DISPLAY.format(display), BATTERY.format(battery), IDLE.format(state), NO_DEVICES, NO_CALLS, PRESS]


def quiet(ms=300):
    return struct.pack(f"<{16 * ms}f", *([0.1] * (16 * ms)))


def said(value=7, ms=800):
    """An utterance of ms milliseconds; Canary writes the text set for its value (7: "Hey Plinius .")."""
    return struct.pack(f"<{16 * ms}f", *([float(value)] * (16 * ms)))


def audio(*parts):
    return b"".join(parts)


THE_WORD = audio(quiet(), said(), quiet())


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    d = tmp_path_factory.mktemp("wakeword")
    sandboxed_source(SRC, d, [("/usr/share/plinius-dictate", d / "model")])
    (d / "schemas").mkdir()
    (d / "schemas/wakeword.gschema.xml").write_text(SCHEMA)
    (d / "schemas/ai.gschema.xml").write_text(AI_SCHEMA)
    subprocess.run(["glib-compile-schemas", str(d / "schemas")], check=True)
    (d / "bin").mkdir()
    (d / "bin/pw-record").write_text(PW_RECORD.format(python=sys.executable))
    (d / "bin/pw-record").chmod(0o755)
    exe = build_harness(d, "wakeword", HARNESS, pkgs=("gio-unix-2.0",))
    return d, exe


@pytest.fixture
def wake(built, tmp_path):
    d, exe = built
    env = {"GSETTINGS_BACKEND": "memory", "GSETTINGS_SCHEMA_DIR": str(d / "schemas"), "PATH": f"{d / 'bin'}:/usr/bin",
           "FAKE_PW_LOG": str(tmp_path / "pw.log"), "FAKE_PW_SAMPLES": str(tmp_path / "samples"),
           "FAKE_PW_DONE": str(tmp_path / "written"), "LANGUAGE": "de_DE"}

    def go(*script, audio=b"", end=False, piece=0, check=True, schemas=None, **more):
        (tmp_path / "samples").write_bytes(audio)
        e = dict(env, FAKE_PW_PIECE=str(piece), **more)
        if schemas:
            e["GSETTINGS_SCHEMA_DIR"] = str(schemas)
        if end:
            e["FAKE_PW_END"] = "1"
        r = run(exe, "--", *script, env=e, check=check)
        r.pw = (tmp_path / "pw.log").read_text().splitlines() if (tmp_path / "pw.log").exists() else []
        r.states = [line for line in r.stdout.splitlines() if line.startswith("state ")]
        r.models = [line for line in r.stdout.splitlines() if line.startswith("model ")]
        return r
    return go


def field(state, name):
    return next(x.split("=")[1] for x in state.split() if x.startswith(name + "="))


ON = "switch:on"
ASSISTANT = "appear:org.plinius.Assistant1"


def test_off_by_default(wake):
    r = wake(*phone(), "start", ASSISTANT, "run:50", "state")
    assert r.states == ["state listening=0 inhibited=0 loads=0 freed=0 decoded=0 accepted=0 keep=0"]
    assert "not listening: switched off" in r.stderr
    assert r.pw == []


def test_listens_with_the_screen_on_and_starts_the_assistant(wake):
    r = wake(ON, *phone(), "start", ASSISTANT, "drain", "state", "model", audio=THE_WORD)
    # The phone's microphone, 16 kHz mono float, never a headset's
    assert r.pw == ['--raw --rate 16000 --channels 1 --format f32 --latency 100ms --target hal_input -P '
                    '{ application.name = "Wake word" node.description = "Wake word" '
                    'node.dont-reconnect = true } -']
    assert "listening: the screen is on" in r.stderr
    assert "the wake word: HEY PLINIUS" in r.stderr and "Canary (de) loaded in" in r.stderr
    assert "heard the wake word" in r.stderr
    assert PRESS_CALL in r.stdout
    # The microphone closed after the word: the assistant has it now; Canary is kept a while
    assert r.states[0].startswith("state listening=0 inhibited=0 loads=1 freed=0 decoded=1 accepted=")
    assert r.states[0].endswith(" keep=1")
    # Fed in whole VAD windows up to the end of the word; what follows is not read any more
    accepted = int(field(r.states[0], "accepted"))
    assert accepted % 512 == 0 and 16 * 1100 <= accepted < 16 * 1400
    assert r.models == ["model words=HEY PLINIUS language=de canary=1"]
    assert "not listening: the assistant has the microphone" in r.stderr
    # Held while listening: logind's sleep inhibitor
    assert ("call-sync org.freedesktop.login1 /org/freedesktop/login1 org.freedesktop.login1.Manager "
            "Inhibit('sleep', 'Wake word', 'listens for the wake word', 'block')") in r.stdout
    # What was said is never logged
    assert "Hey Plinius ." not in r.stderr + r.stdout


def test_samples_split_between_reads(wake):
    # Pieces of 1001 bytes: samples split between reads are put together again (a sample put
    # together wrongly is no speech value)
    r = wake(ON, *phone(), "start", ASSISTANT, "drain", "state", audio=THE_WORD, piece=1001)
    assert "heard the wake word" in r.stderr
    assert r.states[0].startswith("state listening=0 inhibited=0 loads=1 freed=0 decoded=1")


def test_silence_costs_no_recognition(wake):
    r = wake(ON, *phone(), "start", ASSISTANT, "drain", "state", "term", "state", audio=quiet(1000))
    assert [field(s, "listening") for s in r.states] == ["1", "0"]
    assert field(r.states[0], "inhibited") == "1" and field(r.states[1], "inhibited") == "0"
    assert field(r.states[0], "decoded") == "0" and field(r.states[0], "accepted") == "15872"
    assert "Press" not in r.stdout


@pytest.mark.parametrize("ms", [250, 3100])
def test_only_short_utterances_are_recognized(wake, ms):
    # Shorter than SHORTEST_S or longer than LONGEST_S: never the word, never written down
    r = wake(ON, *phone(), "start", ASSISTANT, "drain", "state", audio=audio(quiet(), said(ms=ms), quiet()))
    assert field(r.states[0], "decoded") == "0" and field(r.states[0], "listening") == "1"


def test_other_words_keep_listening(wake):
    r = wake(ON, *phone(), "text:8=Spiel eins live", "text:9=Hey Lini", "start", ASSISTANT, "drain", "state",
             audio=audio(quiet(), said(8), quiet(), said(9), quiet(), said(10), quiet()))
    # Three utterances written down (the third without any text), none the word
    assert field(r.states[0], "decoded") == "3" and field(r.states[0], "listening") == "1"
    assert "Press" not in r.stdout


def test_the_word_after_other_words(wake):
    r = wake(ON, *phone(), "text:8=Spiel eins live", "text:9=E Plenius", "start", ASSISTANT, "drain", "state",
             audio=audio(quiet(), said(8), quiet(), said(9), quiet()))
    assert "heard the wake word" in r.stderr and field(r.states[0], "decoded") == "2"


def test_listens_again_once_the_assistant_is_idle(wake):
    changed = "deliver:PropertiesChanged=('org.plinius.Assistant1', {{'State': <'{}'>}}, @as [])"
    r = wake(ON, *phone(), "start", ASSISTANT, "drain", "state", changed.format("listening"),
             changed.format("idle"), "state", "after-word-now", "state", changed.format("working"), "state",
             audio=THE_WORD)
    # Idle again within AFTER_WORD_MS: not yet; after it: listening, until the assistant works
    assert [field(s, "listening") for s in r.states] == ["0", "0", "1", "0"]
    assert r.stderr.count("listening: the screen is on") - r.stderr.count("not listening: the screen") == 2
    # Canary stayed loaded in between: listening again loads nothing, stopping keeps it a while
    assert [field(s, "loads") for s in r.states] == ["1", "1", "1", "1"]
    assert [field(s, "keep") for s in r.states] == ["1", "1", "0", "1"]


def test_canary_is_dropped_a_while_after_listening(wake):
    r = wake(ON, *phone(), "start", ASSISTANT, "run:100", "deliver:display_status_ind=('off',)", "run:50", "state",
             "keep-over-now", "state", "model", "deliver:display_status_ind=('on',)", "run:50", "state", audio=quiet())
    assert [field(s, "listening") for s in r.states] == ["0", "0", "1"]
    assert [(field(s, "loads"), field(s, "freed")) for s in r.states] == [("1", "0"), ("1", "1"), ("2", "1")]
    assert "Canary dropped" in r.stderr and "model words=HEY PLINIUS language=de canary=0" in r.models


def test_the_word_turns_a_dark_screen_on(wake):
    # At the charger with the screen off: the screen comes on first (the light at the notch shows),
    # then the assistant starts
    r = wake(ON, *phone("off", "false"), "reply:SetActive=()", "start", ASSISTANT, "drain", "state",
             audio=THE_WORD)
    wake_call = "call org.gnome.ScreenSaver /org/gnome/ScreenSaver org.gnome.ScreenSaver SetActive(false,)"
    assert wake_call in r.stdout and r.stdout.index(wake_call) < r.stdout.index(PRESS_CALL)
    assert "turning the screen on" not in r.stderr


def test_the_screen_that_cannot_be_turned_on(wake):
    r = wake(ON, *phone("off", "false"), "start", ASSISTANT, "drain", audio=THE_WORD)
    assert "turning the screen on: fake bus: no reply for SetActive" in r.stderr
    assert "Press()" in r.stdout


def test_a_screen_already_on_is_left_alone(wake):
    r = wake(ON, *phone(), "start", ASSISTANT, "drain", audio=THE_WORD)
    assert "SetActive" not in r.stdout and "Press()" in r.stdout


def test_a_failed_press_frees_the_microphone(wake):
    r = wake(ON, *phone()[:-1], "reply:Press=!no such method", "start", ASSISTANT, "drain", "after-word-now",
             "state", audio=THE_WORD)
    assert "starting the assistant: no such method" in r.stderr
    assert r.states[0].startswith("state listening=1")


@pytest.mark.parametrize("display, battery, devices, listens", [
    ("off", "true", "{}", False),
    ("off", "false", "{}", True),     # at the charger
    ("dimmed", "true", "{}", True),
    # A car kit (class 0x200420: audio/video, car audio) connected
    ("off", "true", "{'/org/bluez/hci0/dev_1': {'org.bluez.Device1': {'Connected': <true>, 'Class': <uint32 2098208>}}}",
     True),
    ("off", "true", "{'/org/bluez/hci0/dev_1': {'org.bluez.Device1': {'Connected': <false>, 'Class': <uint32 2098208>}}}",
     False),
    # Headphones (audio/video, headphones) are no car
    ("off", "true", "{'/org/bluez/hci0/dev_1': {'org.bluez.Device1': {'Connected': <true>, 'Class': <uint32 2360344>}}}",
     False),
    ("off", "true", "{'/org/bluez/hci0': {'org.bluez.Adapter1': {'Powered': <true>}}}", False),
])
def test_only_while_the_phone_is_awake_anyway(wake, display, battery, devices, listens):
    r = wake(ON, *phone(display, battery), f"reply:GetManagedObjects@org.bluez=({devices},)", "start", ASSISTANT,
             "run:50", "state")
    assert r.states[0].startswith(f"state listening={int(listens)}")
    if not listens:
        assert "not listening: the phone may sleep" in r.stderr


def test_follows_display_charger_and_car(wake):
    car = "{'/org/bluez/hci0/dev_1': {'org.bluez.Device1': {'Connected': <true>, 'Class': <uint32 2098208>}}}"
    r = wake(ON, *phone("off"), "start", ASSISTANT, "run:50", "state",
             "deliver:display_status_ind=('on',)", "run:50", "state",
             "deliver:display_status_ind=('off',)", "run:50", "state",
             "deliver:PropertiesChanged=('org.freedesktop.UPower', {'OnBattery': <false>}, @as [])", "run:50", "state",
             "deliver:PropertiesChanged=('org.freedesktop.UPower', {'OnBattery': <true>}, @as [])", "run:50", "state",
             f"reply:GetManagedObjects@org.bluez=({car},)",
             "deliver:PropertiesChanged=('org.bluez.Device1', {'Connected': <true>}, @as [])", "run:50", "state",
             f"reply:GetManagedObjects@org.bluez=({{}},)",
             "deliver:InterfacesRemoved=(objectpath '/org/bluez/hci0/dev_1', ['org.bluez.Device1'])", "run:50", "state")
    assert [field(s, "listening") for s in r.states] == ["0", "1", "0", "1", "0", "1", "0"]
    assert "listening: charging" in r.stderr and "listening: a car kit is connected" in r.stderr
    # Within KEEP_MODEL_S Canary is loaded once and kept
    assert field(r.states[-1], "loads") == "1"


def test_pauses_during_a_call(wake):
    call = "{'/org/gnome/Calls/Call/1': {'org.gnome.Calls.Call': {'State': <uint32 1>}}}"
    r = wake(ON, *phone(), "start", ASSISTANT, "appear:org.gnome.Calls", "run:50", "state",
             f"reply:GetManagedObjects@org.gnome.Calls=({call},)",
             "deliver:InterfacesAdded=(objectpath '/org/gnome/Calls/Call/1', @a{sa{sv}} {})", "run:50", "state",
             "vanish:org.gnome.Calls", "run:50", "state",
             "appear:org.gnome.Calls", "run:50", "state",
             "reply:GetManagedObjects@org.gnome.Calls=(@a{oa{sa{sv}}} {},)",
             "deliver:InterfacesRemoved=(objectpath '/org/gnome/Calls/Call/1', ['org.gnome.Calls.Call'])", "run:50",
             "state")
    assert [field(s, "listening") for s in r.states] == ["1", "0", "1", "0", "1"]
    assert "not listening: a call" in r.stderr


def test_needs_the_assistant(wake):
    r = wake(ON, *phone(), "start", "run:50", "state", ASSISTANT, "run:50", "state",
             "vanish:org.plinius.Assistant1", "run:50", "state", "switch:off", "run:50", ASSISTANT, "run:50", "state")
    assert [field(s, "listening") for s in r.states] == ["0", "1", "0", "0"]
    assert "not listening: the assistant is not running" in r.stderr


def test_assistant_busy_at_start(wake):
    r = wake(ON, *phone(state="working"), "start", ASSISTANT, "run:50", "state")
    assert r.states[0].startswith("state listening=0")


def test_the_switch(wake):
    r = wake(*phone(), "start", ASSISTANT, "run:50", "state", "switch:on", "run:50", "state", "switch:off", "run:50", "state")
    assert [field(s, "listening") for s in r.states] == ["0", "1", "0"]


def test_without_canary(wake):
    r = wake(ON, "canary-fails", *phone(), "start", ASSISTANT, "run:50", "state")
    assert "the speech model in" in r.stderr and "did not load: not listening" in r.stderr
    assert "not listening: no model" in r.stderr
    assert r.states[0] == "state listening=0 inhibited=0 loads=0 freed=0 decoded=0 accepted=0 keep=0"
    assert r.pw == []


def test_without_the_voice_activity_model(wake):
    r = wake(ON, "vad-fails", *phone(), "start", ASSISTANT, "run:50", "state")
    assert "the voice activity model" in r.stderr and "not listening: no model" in r.stderr
    assert r.pw == []


@pytest.mark.parametrize("change", ["phrase:Hey Plini", "language:fr"])
def test_a_model_that_did_not_load_is_tried_again(wake, change):
    # New words or another language: loaded again (here with success)
    r = wake(ON, "canary-fails", *phone(), "start", ASSISTANT, "run:50", "state", "canary-works", change, "run:50",
             "state")
    assert r.stderr.count("did not load: not listening") == 1
    assert [field(s, "listening") for s in r.states] == ["0", "1"]


def test_the_microphone_ending_is_restarted(wake):
    r = wake(ON, *phone(), "start", ASSISTANT, "run:300", "state", "restart-now", "run:300", "state",
             audio=quiet(), end=True)
    assert "the microphone closed: listening again in 5 s" in r.stderr
    assert "not listening: waiting for the microphone" in r.stderr
    assert len(r.pw) == 2


def test_pw_record_missing(built):
    d, exe = built
    r = run(exe, "--", ON, *phone(), "start", ASSISTANT, "run:50", "restart-now", "run:50",
            env={"GSETTINGS_BACKEND": "memory", "GSETTINGS_SCHEMA_DIR": str(d / "schemas"), "PATH": "/nonexistent"})
    assert r.stderr.count("pw-record: Failed to execute child process") == 2
    assert "not listening: waiting for the microphone" in r.stderr


def test_no_sleep_inhibitor(wake):
    r = wake(ON, "inhibit-fails", *phone(), "start", ASSISTANT, "drain", "state", audio=quiet())
    assert "sleep inhibitor: not allowed" in r.stderr
    assert r.states[0].startswith("state listening=1 inhibited=0")


def test_unanswered_questions(wake):
    # No mce (taken as on), no UPower, no Bluetooth, no Calls; a state that is no string is skipped
    r = wake(ON, PRESS, "reply:Get@org.plinius.Assistant1=(<42>,)", "start", ASSISTANT, "appear:org.gnome.Calls",
             "run:50", "state")
    assert "display state: fake bus: no reply for get_display_status" in r.stderr
    assert "charging state: fake bus: no reply for Get" in r.stderr
    assert "assistant state" not in r.stderr
    assert r.states[0].startswith("state listening=1")


def test_unanswered_charger_and_state(wake):
    r = wake(ON, PRESS, "reply:get_display_status=('off',)", "start", ASSISTANT, "run:50", "state")
    assert "charging state: fake bus: no reply for Get" in r.stderr
    assert "assistant state: fake bus: no reply for Get" in r.stderr
    assert r.states[0].startswith("state listening=0")


def test_needs_the_setting(built, tmp_path):
    d, exe = built
    (tmp_path / "schemas").mkdir()
    (tmp_path / "schemas/a.gschema.xml").write_text(SCHEMA.replace('"org.plinius.wakeword"', '"org.example.other"'))
    subprocess.run(["glib-compile-schemas", str(tmp_path / "schemas")], check=True)
    r = run(exe, "--", "start", env={"GSETTINGS_BACKEND": "memory", "GSETTINGS_SCHEMA_DIR": str(tmp_path / "schemas"),
                                     "XDG_DATA_DIRS": str(tmp_path)}, check=False)
    assert r.returncode == 1
    assert "no org.plinius.wakeword schema: glib-compile-schemas has not run" in r.stderr


def test_needs_the_buses(wake):
    r = wake("no-bus", "start", check=False)
    assert r.returncode == 1
    assert "D-Bus: fake bus: no system bus" in r.stderr


# --- the language Canary hears -------------------------------------------------------------------

@pytest.mark.parametrize("set_to, system, language", [
    ("auto", "de_DE.UTF-8", "de"),
    ("auto", "fr_CH", "fr"),
    ("auto", "it_IT", "en"),     # a language Canary does not know
    ("auto", "C", "en"),
    ("es", "de_DE", "es"),       # the assistant's own language first
])
def test_the_language(wake, set_to, system, language):
    r = wake(ON, f"language:{set_to}", *phone(), "start", ASSISTANT, "run:50", "model", LANGUAGE=system)
    assert r.models == [f"model words=HEY PLINIUS language={language} canary=1"]


def test_without_plinius_ai_the_system_language(wake, built, tmp_path):
    d, _ = built
    (tmp_path / "schemas").mkdir()
    (tmp_path / "schemas/w.gschema.xml").write_text(SCHEMA)
    subprocess.run(["glib-compile-schemas", str(tmp_path / "schemas")], check=True)
    r = wake(ON, *phone(), "start", ASSISTANT, "run:50", "model", schemas=tmp_path / "schemas", LANGUAGE="fr_FR")
    assert r.models == ["model words=HEY PLINIUS language=fr canary=1"]


def test_another_language_loads_canary_anew(wake):
    r = wake(ON, *phone(), "start", ASSISTANT, "run:50", "language:en", "run:50", "state", "model", audio=quiet())
    assert field(r.states[0], "listening") == "1"
    assert (field(r.states[0], "loads"), field(r.states[0], "freed")) == ("2", "1")
    assert r.models == ["model words=HEY PLINIUS language=en canary=1"]


# --- the words set in Settings (phrase) -----------------------------------------------------------

@pytest.mark.parametrize("phrase, words", [
    ("Hey Plinius", "HEY PLINIUS"),
    ("  hallo-Plinius! ", "HALLO PLINIUS"),
    ("Grüß dich, Ömer", "GRUESS DICH OEMER"),
    ("ÄÜ ẞ", "AEUE SS"),
    ("Café olé", "CAFE OLE"),
    ("O'Neil's 'friend'", "O'NEIL'S FRIEND"),
    ("R2D2", "R D"),
    ("Hey Привет", "HEY"),
    ("Привет 42 !", None),
    ("", None),
])
def test_phrase_as_words(wake, phrase, words):
    r = wake("start", f"words:{phrase}", check=False)
    assert f"words {words or '(none)'}" in r.stdout.splitlines()


def test_words_of_its_own(wake):
    r = wake(ON, "phrase:Hey Plini", "text:8=Hey , Plini", *phone(), "start", ASSISTANT, "drain", "model",
             audio=audio(quiet(), said(7), quiet(), said(8), quiet()))
    assert r.models == ["model words=HEY PLINI language=de canary=1"]
    # "Hey Plinius" is not "Hey Plini": only the second utterance is the word
    assert "heard the wake word" in r.stderr and "the wake word: HEY PLINI" in r.stderr


def test_new_words_need_no_new_model(wake):
    r = wake(ON, *phone(), "start", ASSISTANT, "run:100", "phrase:Hallo Computer", "run:100", "state", "model",
             audio=quiet())
    assert field(r.states[0], "listening") == "1" and field(r.states[0], "loads") == "1"
    assert r.models == ["model words=HALLO COMPUTER language=de canary=1"]
    assert "the wake word: HALLO COMPUTER" in r.stderr
    assert len(r.pw) == 1


def test_new_words_while_switched_off(wake):
    r = wake(*phone(), "start", ASSISTANT, "run:50", "phrase:Computer", "run:50", "state", "model")
    assert field(r.states[0], "loads") == "0"
    assert r.models == ["model words=COMPUTER language=(none) canary=0"]
    assert "the wake word" not in r.stderr


def test_a_phrase_without_letters_falls_back(wake):
    r = wake(ON, "phrase:42 !", *phone(), "start", ASSISTANT, "run:50", "model")
    assert 'no words in "42 !": listening for "Hey Plinius"' in r.stderr
    assert r.models == ["model words=HEY PLINIUS language=de canary=1"]


# --- what sounds like the phrase -----------------------------------------------------------------

@pytest.mark.parametrize("text, code", [
    ("Müller-Lüdenscheidt", "65752682"),   # Wikipedia's example of Cologne phonetics
    ("Wikipedia", "3412"),
    ("Hey Plini", "0156"),
    ("E Plenius", "01568"),
    ("Christoph", "47823"),    # C before H at the start, PH as F
    ("Philipp", "351"),
    ("Xaver", "4837"),
    ("Buxtehude", "14822"),
    ("Sachs", "848"),
    ("Cäsar", "487"),          # CAESAR: C before A at the start
    ("Celle", "85"),
    ("Mac", "68"),
    ("Hatz", "08"),
    ("", ""),
])
def test_cologne_phonetics(wake, text, code):
    r = wake("start", f"cologne:{text}", check=False)
    assert f"cologne {code}" in r.stdout.splitlines()


@pytest.mark.parametrize("a, b, value", [
    ("PLINI", "PLINI", "1.00"), ("PLINI", "PLINY", "0.80"), ("HEYPLINIUS", "EPLENIUS", "0.70"),
    ("", "", "1.00"), ("A", "", "0.00"),
])
def test_similarity(wake, a, b, value):
    r = wake("start", f"similar:{a}={b}", check=False)
    assert f"similar {value}" in r.stdout.splitlines()


@pytest.mark.parametrize("phrase, text, alike", [
    # How Canary wrote "Hey Plini" and "Hey Plinius" on the phone (2026-12-08), in German and English
    ("Hey Plini", "Hey , Plini", True),
    ("Hey Plini", "Hey Plini .", True),
    ("Hey Plini", "Hey Pleenie.", True),
    ("Hey Plini", "Hey Pliny.", True),
    ("Hey Plinius", "Hey Plinius .", True),
    ("Hey Plinius", "E Plenius", True),
    ("Hey Plinius", "Hey, Plinyus.", True),
    ("Hey Plinius", "A Plinyus.", True),
    ("Hey Plinius", "Äh, hey Plinius", True),        # from the second word on
    ("Hey Plinius", "Hey Plinius, mach Licht", True),
    # Not the phrase
    ("Hey Plini", "Hey Plinius", False),
    ("Hey Plinius", "Hey Plini", False),
    ("Hey Plini", "Hoppla nie", False),               # the same code, letters too unlike
    ("Hey Plini", "Hey Lini", False),
    ("Hey Plini", "Hey Bini", False),
    ("Hey Plini", "Rufe Christoph an", False),
    ("Hey Plini", "Sag mal hey Plini", False),         # not from the third word on
    ("Hey Plini", "Ja, ja, hey, Plini", True),         # "ja hey Plini": J is a vowel to Cologne
    ("Hey Plini", ". . ?", False),
    ("Hey Plini", "", False),
])
def test_sounds_like(wake, phrase, text, alike):
    r = wake("start", f"like:{phrase}={text}", check=False)
    assert f"like {int(alike)}" in r.stdout.splitlines()


# --- packaging ----------------------------------------------------------------------------------

def test_the_package_uses_the_dictation_models():
    pkgbuild = (PKG / "plinius-wakeword" / "PKGBUILD").read_text()
    assert "plinius-dictate-models" in pkgbuild and "plinius-dictate-canary" in pkgbuild
    assert "kws" not in pkgbuild.lower()
    assert not (PKG / "plinius-wakeword" / "keywords.txt").exists()
    assert not (PKG / "plinius-wakeword" / "pieces.txt").exists()


@pytest.mark.parametrize("step, action", [("post_install", "restart"), ("post_upgrade", "restart"),
                                          ("pre_remove", "stop")])
def test_install_script_reaches_the_running_sessions(tmp_path, step, action):
    # loginctl names two users; systemctl fails for the second (no user manager): never an error
    (tmp_path / "loginctl").write_text("#!/bin/sh\necho ' 32011 plinius no active'\necho ' 1001 guest no closing'\n")
    (tmp_path / "systemctl").write_text(f"#!/bin/sh\necho \"$*\" >> {tmp_path}/calls\n"
                                        "case \"$*\" in *guest@*) exit 1;; esac\n")
    for f in ("loginctl", "systemctl"):
        (tmp_path / f).chmod(0o755)
    script = PKG / "plinius-wakeword" / "plinius-wakeword.install"
    r = subprocess.run(["bash", "-c", f"set -e; . '{script}'; {step}"], env={"PATH": f"{tmp_path}:/usr/bin:/bin"},
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "calls").read_text().splitlines() == [
        f"--user -M plinius@ {action} plinius-wakeword.service", f"--user -M guest@ {action} plinius-wakeword.service"]

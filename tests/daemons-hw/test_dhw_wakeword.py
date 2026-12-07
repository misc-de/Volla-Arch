# plinius-wakeword: when the microphone is open (switch, assistant running and idle, no call, and
# screen on, charging or a car kit), the samples from pw-record to the keyword spotter, Press() on
# the word, the sleep inhibitor while listening, and the pauses. sherpa-onnx is
# fakes/sherpa-onnx/c-api/c-api.h (a 100 ms chunk holding the value 7.0 is the word), the buses
# fakes/dhw_scripted_gdbus.h, pw-record a stub on PATH that writes the samples of a file. The words
# set in Settings (phrase) are split with the packaged pieces.txt, as tools/kws-tokens.py does.

import functools
import shutil
import struct
import subprocess
import sys

import pytest

from dhw_harness import PKG, build_harness, run, sandboxed_source

SRC = PKG / "plinius-wakeword" / "plinius-wakeword.c"
PIECES_TXT = PKG / "plinius-wakeword" / "pieces.txt"

SCHEMA = """<?xml version="1.0" encoding="UTF-8"?>
<schemalist>
  <schema id="org.plinius.wakeword" path="/org/plinius/wakeword/">
    <key name="enabled" type="b"><default>false</default></key>
    <key name="phrase" type="s"><default>'Hey Plinius'</default></key>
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

/* Where the pieces are read from: the packaged pieces.txt, or another file (command pieces:) */
static const char *pieces_file = PIECES_FILE;

#define main real_main
#include "plinius-wakeword.c"
#undef main
#undef g_main_loop_run

/* The fake's dictation part wants it; unused here */
static const char *fake_text_for(const float *samples, int32_t n)
{
	return "";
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
	} else if (g_str_has_prefix(a, "pieces:")) {
		pieces_file = a + 7;
	} else if (g_str_has_prefix(a, "words:")) {
		g_autofree char *w = phrase_words(a + 6);
		printf("words %s\n", w ? w : "(none)");
	} else if (g_str_has_prefix(a, "line:")) {
		g_autofree char *line = keywords_line(a + 5, pieces_file);
		printf("line %s", line ? line : "(none)\n");
	} else if (!strcmp(a, "spotter")) {
		printf("spotter %s loaded=%d words=%s\n", fake_spotter.keywords, fake_kws_spotters,
		       st.words ? st.words : "(none)");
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
	} else if (!strcmp(a, "after-word-now")) {
		g_source_remove(st.after_word);
		on_after_word(NULL);
	} else if (!strcmp(a, "restart-now")) {
		g_source_remove(st.restart);
		on_restart(NULL);
	} else if (!strcmp(a, "kws-fails")) {
		fake_kws_fails = 1;
	} else if (!strcmp(a, "inhibit-fails")) {
		inhibit_fails = 1;
	} else if (!strcmp(a, "no-bus")) {
		sg.no_bus = TRUE;
	} else if (!strcmp(a, "state")) {
		printf("state listening=%d inhibited=%d streams=%d loads=%d resets=%d accepted=%ld\n", st.recorder != NULL,
		       inhibited(), fake_kws_streams, fake_kws_loads, fake_kws_resets, fake_kws_accepted);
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
# $FAKE_PW_PIECE bytes), then ends ($FAKE_PW_END) or keeps the microphone open until it is stopped
# or the harness ends
PW_RECORD = """#!{python}
import os, sys, time
parent = os.getppid()
with open(os.environ["FAKE_PW_LOG"], "a") as log:
    log.write(" ".join(sys.argv[1:]) + "\\n")
data = open(os.environ["FAKE_PW_SAMPLES"], "rb").read()
piece = int(os.environ.get("FAKE_PW_PIECE", "0")) or len(data) or 1
for i in range(0, len(data), piece):
    sys.stdout.buffer.write(data[i:i + piece])
    sys.stdout.flush()
    if piece < len(data):
        time.sleep(0.005)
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


def phone(display="on", battery="true", state="idle"):
    return [DISPLAY.format(display), BATTERY.format(battery), IDLE.format(state), NO_DEVICES, NO_CALLS, PRESS]


def samples(*chunks):
    """f32 samples: each chunk 100 ms (1600 samples), True for one holding the word."""
    return b"".join(struct.pack("<1600f", *([7.0 if word else 0.1] * 1600)) for word in chunks)


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    d = tmp_path_factory.mktemp("wakeword")
    sandboxed_source(SRC, d, [("/usr/share/plinius-wakeword", d / "model"),
                              ('keywords_line(words, MODEL_DIR "/pieces.txt")', "keywords_line(words, pieces_file)")])
    (d / "model").mkdir()
    shutil.copy(PIECES_TXT, d / "model/pieces.txt")
    (d / "schemas").mkdir()
    (d / "schemas/ai.gschema.xml").write_text(SCHEMA)
    subprocess.run(["glib-compile-schemas", str(d / "schemas")], check=True)
    (d / "bin").mkdir()
    (d / "bin/pw-record").write_text(PW_RECORD.format(python=sys.executable))
    (d / "bin/pw-record").chmod(0o755)
    exe = build_harness(d, "wakeword", HARNESS.replace("PIECES_FILE", f'"{d / "model/pieces.txt"}"'),
                        pkgs=("gio-unix-2.0",))
    return d, exe


@pytest.fixture
def wake(built, tmp_path):
    d, exe = built
    env = {"GSETTINGS_BACKEND": "memory", "GSETTINGS_SCHEMA_DIR": str(d / "schemas"), "PATH": f"{d / 'bin'}:/usr/bin",
           "FAKE_PW_LOG": str(tmp_path / "pw.log"), "FAKE_PW_SAMPLES": str(tmp_path / "samples")}

    def go(*script, audio=b"", end=False, piece=0, check=True):
        (tmp_path / "samples").write_bytes(audio)
        e = dict(env, FAKE_PW_PIECE=str(piece))
        if end:
            e["FAKE_PW_END"] = "1"
        r = run(exe, "--", *script, env=e, check=check)
        r.pw = (tmp_path / "pw.log").read_text().splitlines() if (tmp_path / "pw.log").exists() else []
        r.states = [line for line in r.stdout.splitlines() if line.startswith("state ")]
        return r
    return go


ON = "switch:on"
ASSISTANT = "appear:org.plinius.Assistant1"


def test_off_by_default(wake):
    r = wake(*phone(), "start", ASSISTANT, "run:50", "state")
    assert r.states == ["state listening=0 inhibited=0 streams=0 loads=0 resets=0 accepted=0"]
    assert "not listening: switched off" in r.stderr
    assert r.pw == []


def test_listens_with_the_screen_on_and_starts_the_assistant(wake, built):
    d, _ = built
    r = wake(ON, *phone(), "start", ASSISTANT, "run:300", "state", audio=samples(False, False, True, False))
    # The phone's microphone, 16 kHz mono float, never a headset's
    assert r.pw == ['--raw --rate 16000 --channels 1 --format f32 --latency 100ms --target hal_input -P '
                    '{ application.name = "Wake word" node.description = "Wake word" } -']
    assert "listening: the screen is on" in r.stderr
    assert "heard the wake word" in r.stderr
    assert "call org.plinius.Assistant1 /org/plinius/Assistant1 org.plinius.Assistant1 Press()" in r.stdout
    # The microphone closed after the word: the assistant has it now
    assert r.states == ["state listening=0 inhibited=0 streams=0 loads=1 resets=1 accepted=4800"]
    assert "not listening: the assistant has the microphone" in r.stderr
    # Held while listening: logind's sleep inhibitor
    assert ("call-sync org.freedesktop.login1 /org/freedesktop/login1 org.freedesktop.login1.Manager "
            "Inhibit('sleep', 'Wake word', 'listens for the wake word', 'block')") in r.stdout


def test_samples_split_between_reads(wake):
    # Pieces of 1001 bytes: samples split between reads are put together again (a sample put
    # together wrongly is never exactly the 7.0 of the word)
    r = wake(ON, *phone(), "start", ASSISTANT, "run:500", "state", audio=samples(False, True), piece=1001)
    assert "heard the wake word" in r.stderr
    assert r.states[0].startswith("state listening=0 inhibited=0 streams=0 loads=1 resets=1")


def test_nothing_heard_keeps_listening(wake):
    r = wake(ON, *phone(), "start", ASSISTANT, "run:300", "state", "term", "state", audio=samples(False, False))
    assert r.states == ["state listening=1 inhibited=1 streams=1 loads=1 resets=0 accepted=3200",
                        "state listening=0 inhibited=0 streams=0 loads=1 resets=0 accepted=3200"]
    assert "Press" not in r.stdout


def test_listens_again_once_the_assistant_is_idle(wake):
    changed = "deliver:PropertiesChanged=('org.plinius.Assistant1', {{'State': <'{}'>}}, @as [])"
    r = wake(ON, *phone(), "start", ASSISTANT, "run:300", "state", changed.format("listening"),
             changed.format("idle"), "state", "after-word-now", "state", changed.format("working"), "state",
             audio=samples(True))
    # Idle again within AFTER_WORD_MS: not yet; after it: listening, until the assistant works
    assert [s.split()[1] for s in r.states] == ["listening=0", "listening=0", "listening=1", "listening=0"]
    assert r.stderr.count("listening: the screen is on") - r.stderr.count("not listening: the screen") == 2


def test_the_word_turns_a_dark_screen_on(wake):
    # At the charger with the screen off: the screen comes on first (the light at the notch shows),
    # then the assistant starts
    r = wake(ON, *phone("off", "false"), "reply:SetActive=()", "start", ASSISTANT, "run:300", "state",
             audio=samples(False, True))
    wake_call = "call org.gnome.ScreenSaver /org/gnome/ScreenSaver org.gnome.ScreenSaver SetActive(false,)"
    press = "call org.plinius.Assistant1 /org/plinius/Assistant1 org.plinius.Assistant1 Press()"
    assert wake_call in r.stdout and r.stdout.index(wake_call) < r.stdout.index(press)
    assert "turning the screen on" not in r.stderr


def test_the_screen_that_cannot_be_turned_on(wake):
    r = wake(ON, *phone("off", "false"), "start", ASSISTANT, "run:300", audio=samples(True))
    assert "turning the screen on: fake bus: no reply for SetActive" in r.stderr
    assert "Press()" in r.stdout


def test_a_screen_already_on_is_left_alone(wake):
    r = wake(ON, *phone(), "start", ASSISTANT, "run:300", audio=samples(True))
    assert "SetActive" not in r.stdout and "Press()" in r.stdout


def test_a_failed_press_frees_the_microphone(wake):
    r = wake(ON, *phone()[:-1], "reply:Press=!no such method", "start", ASSISTANT, "run:300", "after-word-now",
             "state", audio=samples(True))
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
    assert [s.split()[1] for s in r.states] == ["listening=0", "listening=1", "listening=0", "listening=1",
                                                "listening=0", "listening=1", "listening=0"]
    assert "listening: charging" in r.stderr and "listening: a car kit is connected" in r.stderr
    # The model is loaded once and kept
    assert r.states[-1].split()[4] == "loads=1"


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
    assert [s.split()[1] for s in r.states] == ["listening=1", "listening=0", "listening=1", "listening=0",
                                                "listening=1"]
    assert "not listening: a call" in r.stderr


def test_needs_the_assistant(wake):
    r = wake(ON, *phone(), "start", "run:50", "state", ASSISTANT, "run:50", "state",
             "vanish:org.plinius.Assistant1", "run:50", "state", "switch:off", "run:50", ASSISTANT, "run:50", "state")
    assert [s.split()[1] for s in r.states] == ["listening=0", "listening=1", "listening=0", "listening=0"]
    assert "not listening: the assistant is not running" in r.stderr


def test_assistant_busy_at_start(wake):
    r = wake(ON, *phone(state="working"), "start", ASSISTANT, "run:50", "state")
    assert r.states[0].startswith("state listening=0")


def test_the_switch(wake):
    r = wake(*phone(), "start", ASSISTANT, "run:50", "state", "switch:on", "run:50", "state", "switch:off", "run:50", "state")
    assert [s.split()[1] for s in r.states] == ["listening=0", "listening=1", "listening=0"]


def test_without_the_model(wake):
    r = wake(ON, "kws-fails", *phone(), "start", ASSISTANT, "run:50", "state")
    assert "the keyword model in" in r.stderr and "did not load: not listening" in r.stderr
    assert "not listening: no model" in r.stderr
    assert r.states[0] == "state listening=0 inhibited=0 streams=0 loads=0 resets=0 accepted=0"
    assert r.pw == []


def test_the_microphone_ending_is_restarted(wake):
    r = wake(ON, *phone(), "start", ASSISTANT, "run:300", "state", "restart-now", "run:300", "state",
             audio=samples(False), end=True)
    assert "the microphone closed: listening again in 5 s" in r.stderr
    assert "not listening: waiting for the microphone" in r.stderr
    assert len(r.pw) == 2


def test_pw_record_missing(wake, built):
    d, exe = built
    r = run(exe, "--", ON, *phone(), "start", ASSISTANT, "run:50", "restart-now", "run:50",
            env={"GSETTINGS_BACKEND": "memory", "GSETTINGS_SCHEMA_DIR": str(d / "schemas"), "PATH": "/nonexistent"})
    assert r.stderr.count("pw-record: Failed to execute child process") == 2
    assert "not listening: waiting for the microphone" in r.stderr


def test_no_sleep_inhibitor(wake):
    r = wake(ON, "inhibit-fails", *phone(), "start", ASSISTANT, "run:300", "state", audio=samples(False))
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
def test_phrase_as_the_models_words(wake, phrase, words):
    r = wake("start", f"words:{phrase}", check=False)
    assert f"words {words or '(none)'}" in r.stdout.splitlines()


def pieces_table():
    return {p: float(s) for p, s in (line.split("\t") for line in PIECES_TXT.read_text().splitlines())}


@pytest.mark.parametrize("words", ["HEY PLINIUS", "HEY PLENIUS", "COMPUTER", "HALLO PLINIUS", "O'NEIL QUIZ JAX"])
def test_words_split_as_kws_tokens_does(wake, words):
    # The packaged pieces, split here as tools/kws-tokens.py splits them: the same pieces
    r = wake("start", f"line:{words}", check=False)
    line = [x for x in r.stdout.splitlines() if x.startswith("line ")][0]
    expected = " ".join(kws.tokens(words, pieces_table()))
    assert line == f"line {expected} :1.5 #0.12 @{'_'.join(words.split())}"


def test_the_packaged_pieces_make_the_packaged_keywords(wake):
    lines = (PKG / "plinius-wakeword" / "keywords.txt").read_text().splitlines()
    for words, keywords in zip(["HEY PLINIUS", "HEY PLENIUS"], lines):
        r = wake("start", f"line:{words}", check=False)
        assert f"line {keywords.split(' :')[0]} :1.5" in r.stdout


def test_words_the_pieces_cannot_make(wake, tmp_path):
    # No "Q" and no "▁Q": "QUIZ" cannot be split; lines without a tab or a piece are skipped
    (tmp_path / "pieces.txt").write_text("▁\t-3.0\nU\t-4.0\nI\t-4.0\nZ\t-5.0\nno tab here\n\t-1.0\n")
    r = wake("start", f"pieces:{tmp_path / 'pieces.txt'}", "line:QUIZ", "line:ZU", check=False)
    assert '"QUIZ" cannot be made of the model\'s pieces' in r.stderr
    assert [x for x in r.stdout.splitlines() if x.startswith("line ")] == ["line (none)", "line ▁ Z U :1.5 #0.12 @ZU"]


def test_without_the_pieces(wake, tmp_path):
    r = wake("start", f"pieces:{tmp_path / 'missing.txt'}", "line:HEY", check=False)
    assert "missing.txt" in r.stderr and "line (none)" in r.stdout


def test_listens_for_the_packaged_words_by_default(wake, built):
    d, _ = built
    r = wake(ON, *phone(), "start", ASSISTANT, "run:100", "spotter")
    assert f"spotter {d / 'model'}/keywords.txt loaded=1 words=HEY PLINIUS" in r.stdout
    assert "the wake word: HEY PLINIUS" in r.stderr
    # Written in other ways, the same words: still the tuned keywords
    r = wake(ON, "phrase:hey, plinius!", *phone(), "start", ASSISTANT, "run:100", "spotter")
    assert f"spotter {d / 'model'}/keywords.txt loaded=1" in r.stdout


def test_listens_for_words_of_its_own(wake):
    computer = " ".join(kws.tokens("COMPUTER", pieces_table()))
    r = wake(ON, "phrase:Computer", *phone(), "start", ASSISTANT, "run:300", "spotter", "state",
             audio=samples(False, True))
    assert f"spotter buf:{computer} :1.5 #0.12 @COMPUTER\n loaded=1 words=COMPUTER" in r.stdout
    assert "heard the wake word" in r.stderr


def test_new_words_load_the_spotter_anew_and_listening_goes_on(wake):
    r = wake(ON, *phone(), "start", ASSISTANT, "run:100", "state", "phrase:Hallo Plinius", "run:100", "state",
             "spotter", audio=samples(False))
    assert [s.split()[1:4] for s in r.states] == [["listening=1", "inhibited=1", "streams=1"],
                                                  ["listening=1", "inhibited=1", "streams=1"]]
    assert " loads=2 " in r.states[1]
    assert "loaded=1 words=HALLO PLINIUS" in r.stdout
    assert len(r.pw) == 2


def test_new_words_while_switched_off_wait_for_the_switch(wake):
    r = wake(*phone(), "start", ASSISTANT, "run:50", "phrase:Computer", "run:50", "state", "spotter")
    assert r.states == ["state listening=0 inhibited=0 streams=0 loads=0 resets=0 accepted=0"]
    assert "loaded=0 words=(none)" in r.stdout


@pytest.mark.parametrize("phrase, warning", [
    ("42 !", 'no words in "42 !": listening for "Hey Plinius"'),
    ("Quiz", 'listening for "Hey Plinius" instead of "Quiz"'),
])
def test_words_it_cannot_use_fall_back(wake, built, tmp_path, phrase, warning):
    d, _ = built
    (tmp_path / "pieces.txt").write_text("▁\t-3.0\nU\t-4.0\n")
    r = wake(ON, f"phrase:{phrase}", f"pieces:{tmp_path / 'pieces.txt'}", *phone(), "start", ASSISTANT, "run:100",
             "spotter")
    assert warning in r.stderr
    assert f"spotter {d / 'model'}/keywords.txt loaded=1 words=HEY PLINIUS" in r.stdout


def test_a_model_that_did_not_load_is_tried_again_with_new_words(wake):
    r = wake(ON, "kws-fails", *phone(), "start", ASSISTANT, "run:50", "state", "phrase:Computer", "run:50", "state")
    assert r.stderr.count("did not load: not listening") == 2
    assert "not listening: no model" in r.stderr


# --- tools/kws-tokens.py: the wake word as the model's pieces -----------------------------------
import importlib.util  # noqa: E402
import io  # noqa: E402

from conftest import REPO as ROOT  # noqa: E402

_spec = importlib.util.spec_from_file_location("kws_tokens", ROOT / "tools" / "kws-tokens.py")
kws = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(kws)


def pb_varint(n):
    out = b""
    while True:
        byte, n = n & 0x7F, n >> 7
        out += bytes([byte | (0x80 if n else 0)])
        if not n:
            return out


def pb_field(number, kind, value):
    key = pb_varint(number << 3 | kind)
    if kind == 0:
        return key + pb_varint(value)
    if kind == 2:
        return key + pb_varint(len(value)) + value
    return key + value                                   # 1 and 5: fixed width


def sp_model(pieces, model_type=1):
    """A sentencepiece ModelProto: pieces (piece, log probability[, type]) and the trainer's model type."""
    out = b""
    for p in pieces:
        piece, score, kind = (*p, 1)[:3]
        body = pb_field(1, 2, piece.encode()) + pb_field(2, 5, struct.pack("<f", score))
        if kind != 1:
            body += pb_field(3, 0, kind)
        out += pb_field(1, 2, body)
    spec = pb_field(3, 0, model_type) + pb_field(4, 0, 500) + pb_field(9, 1, b"\0" * 8)
    return out + pb_field(2, 2, spec)


PIECES = [("<unk>", 0.0, 2), ("▁", -3.0), ("H", -4.0), ("E", -4.0), ("Y", -3.0), ("P", -4.0), ("L", -4.0),
          ("I", -3.0), ("N", -3.0), ("U", -4.0), ("S", -4.0), ("▁HE", -5.0), ("▁HEY", -12.0), ("▁P", -5.0),
          ("LI", -5.0), ("US", -5.0), ("▁PL", -8.0), ("INI", -9.5)]


def test_kws_tokens_most_probable_split():
    pieces = kws.load(sp_model(PIECES))
    assert "<unk>" not in pieces
    # "▁HEY" alone is less probable than "▁HE" + "Y"; "▁P LI" beats "▁PL I", "N I" beats "INI"
    assert kws.tokens("HEY PLINIUS", pieces) == ["▁HE", "Y", "▁P", "LI", "N", "I", "US"]


def test_kws_tokens_main(tmp_path):
    (tmp_path / "bpe.model").write_bytes(sp_model(PIECES))
    out = io.StringIO()
    assert kws.main(["kws-tokens.py", str(tmp_path / "bpe.model")], io.StringIO("HEY  PLINIUS\n\nHI\n"), out) == 0
    assert out.getvalue() == "▁HE Y ▁P LI N I US @HEY_PLINIUS\n▁ H I @HI\n"


def test_kws_tokens_errors(tmp_path, capsys):
    pieces = kws.load(sp_model(PIECES))
    with pytest.raises(ValueError, match="'XQ' cannot be split"):
        kws.tokens("XQ", pieces)
    with pytest.raises(ValueError, match="not a unigram"):
        kws.load(sp_model(PIECES, model_type=2))
    with pytest.raises(ValueError, match="wire type 3"):
        kws.load(pb_varint(1 << 3 | 3))
    assert kws.main(["kws-tokens.py"]) == 2
    assert "usage: kws-tokens.py [--pieces] BPE_MODEL" in capsys.readouterr().err


def test_kws_tokens_pieces_table(tmp_path):
    (tmp_path / "bpe.model").write_bytes(sp_model(PIECES[:4]))
    out = io.StringIO()
    assert kws.main(["kws-tokens.py", "--pieces", str(tmp_path / "bpe.model")], io.StringIO(""), out) == 0
    assert out.getvalue() == "▁\t-3.0\nH\t-4.0\nE\t-4.0\n"
    assert kws.main(["kws-tokens.py", "--other", str(tmp_path / "bpe.model")]) == 2


def test_the_packaged_pieces_table():
    # Every letter and the apostrophe, also alone, so that any word can be split
    table = pieces_table()
    assert len(table) == 497 and "▁" in table
    assert all(c in table for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ'")
    assert " ".join(kws.tokens("HEY PLINIUS", table)) == "▁HE Y ▁P LI N I US"


def test_kws_tokens_as_a_program(tmp_path):
    (tmp_path / "bpe.model").write_bytes(sp_model(PIECES))
    r = subprocess.run([sys.executable, "-I", str(ROOT / "tools" / "kws-tokens.py"), str(tmp_path / "bpe.model")],
                       input="HEY PLINIUS\n", capture_output=True, text=True, check=True)
    assert r.stdout == "▁HE Y ▁P LI N I US @HEY_PLINIUS\n"


def test_the_packaged_wake_word():
    # As kws-tokens.py writes it, also as "Hey Plenius" (how the English model hears a German
    # "Plinius", measured on the phone 2026-12-07), each with its bonus and threshold
    assert (PKG / "plinius-wakeword" / "keywords.txt").read_text().splitlines() == [
        "▁HE Y ▁P LI N I US :1.5 #0.12 @HEY_PLINIUS", "▁HE Y ▁P LE N I US :1.5 #0.12 @HEY_PLINIUS"]
    pieces = kws.load(sp_model(PIECES + [("LE", -5.0)]))
    assert " ".join(kws.tokens("HEY PLENIUS", pieces)) == "▁HE Y ▁P LE N I US"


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

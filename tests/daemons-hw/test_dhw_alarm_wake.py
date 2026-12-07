# plinius-alarm-wake (gnome-clocks-plinius): the alarms of GNOME Clocks as lines "START END" for
# plinius-suspend, and Clocks started in the background while one is set. GSettings runs on the
# memory backend with a compiled org.gnome.clocks schema of its own, the session bus is
# fakes/dhw_scripted_gdbus.h, the runtime directory a tmp directory.

import functools
import subprocess
from datetime import datetime, timedelta, timezone

import pytest

from dhw_harness import PKG, build_harness, run, sandboxed_source

SRC = PKG / "gnome-clocks-plinius" / "plinius-alarm-wake.c"

SCHEMA = """<?xml version="1.0" encoding="UTF-8"?>
<schemalist>
  <schema id="org.gnome.clocks" path="/org/gnome/clocks/">
    <key name="alarms" type="aa{sv}"><default>[]</default></key>
  </schema>
  <schema id="org.example.other" path="/org/example/other/">
    <key name="world-clocks" type="as"><default>[]</default></key>
  </schema>
</schemalist>
"""

HARNESS = r"""
#define G_DISABLE_CAST_CHECKS
#include <gio/gio.h>
#include <stdio.h>
#include <stdlib.h>
#include "dhw_scripted_gdbus.h"

static void script_loop(GMainLoop *loop);
#define g_main_loop_run script_loop

/* The fake keeps no appeared handler: kept here */
static GBusNameAppearedCallback appeared_cb;
static guint watch_with_appeared(GDBusConnection *bus, const char *name, GBusNameWatcherFlags flags,
				 GBusNameAppearedCallback appeared, GBusNameVanishedCallback vanished, gpointer data,
				 GDestroyNotify destroy)
{
	appeared_cb = appeared;
	return sg_watch_name(bus, name, flags, appeared, vanished, data, destroy);
}
#undef g_bus_watch_name_on_connection
#define g_bus_watch_name_on_connection watch_with_appeared
#define g_error(...) (g_printerr(__VA_ARGS__), g_printerr("\n"), exit(99))

#define main real_main
#include "plinius-alarm-wake.c"
#undef main
#undef g_main_loop_run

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

static void command(const char *a)
{
	if (g_str_has_prefix(a, "reply:")) {
		g_auto(GStrv) kv = g_strsplit(a + 6, "=", 2);
		sg_reply(kv[0], kv[1]);
	} else if (g_str_has_prefix(a, "set:")) {
		g_autoptr(GSettings) s = g_settings_new("org.gnome.clocks");
		g_autoptr(GError) error = NULL;
		GVariant *v = g_variant_parse(G_VARIANT_TYPE("aa{sv}"), a + 4, NULL, NULL, &error);
		if (!v)
			g_error("%s", error->message);
		g_settings_set_value(s, "alarms", v);
	} else if (g_str_has_prefix(a, "run:")) {
		run_for(atoi(a + 4));
	} else if (!strcmp(a, "appear")) {
		appeared_cb(sg.bus, "org.gnome.clocks", ":1.50", NULL);
	} else if (!strcmp(a, "vanish")) {
		sg_vanish("org.gnome.clocks");
	} else if (g_str_has_prefix(a, "age:")) {
		/* The last start lies that many seconds further back */
		st.started -= atoi(a + 4) * G_TIME_SPAN_SECOND;
	} else if (!strcmp(a, "retry-now")) {
		/* The waiting start's timeout comes */
		if (st.retry) {
			g_source_remove(st.retry);
			on_retry(NULL);
		}
	} else if (!strcmp(a, "file")) {
		g_autofree char *text = NULL;
		if (g_file_get_contents(st.path, &text, NULL, NULL)) {
			g_strdelimit(text, "\n", '|');
			printf("file=%s\n", text);
		} else {
			printf("file=none\n");
		}
	} else if (!strcmp(a, "state")) {
		printf("state running=%d starting=%d retry=%d\n", st.running, st.starting, st.retry != 0);
	} else if (!strcmp(a, "term")) {
		on_term(NULL);
	} else if (!strcmp(a, "no-bus")) {
		sg.no_bus = TRUE;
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


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    d = tmp_path_factory.mktemp("alarm-wake")
    sandboxed_source(SRC, d, [])
    (d / "schemas").mkdir()
    (d / "schemas/clocks.gschema.xml").write_text(SCHEMA)
    subprocess.run(["glib-compile-schemas", str(d / "schemas")], check=True)
    exe = build_harness(d, "alarm_wake", HARNESS, pkgs=("gio-unix-2.0",))
    return d, exe


@pytest.fixture
def wake(built, tmp_path):
    d, exe = built
    env = {"GSETTINGS_BACKEND": "memory", "GSETTINGS_SCHEMA_DIR": str(d / "schemas"),
           "XDG_RUNTIME_DIR": str(tmp_path), "PATH": "/usr/bin"}
    return tmp_path, functools.partial(run, exe, env=env)


def iso(dt):
    return dt.isoformat()


def alarm(ring=None, minutes=None, name="Work"):
    parts = [f"'name': <'{name}'>", "'id': <'a1'>", "'hour': <int32 6>", "'minute': <int32 30>",
             "'days': <@ai []>"]
    if ring is not None:
        parts.append(f"'ring_time': <'{ring}'>")
    if minutes is not None:
        parts.append(f"'ring_minutes': <int32 {minutes}>")
    return "{" + ", ".join(parts) + "}"


def file_value(out):
    return [line.split("=", 1)[1] for line in out.splitlines() if line.startswith("file=")]


START = "reply:ActivateAction=()"
T = datetime(2026, 12, 8, 6, 30, tzinfo=timezone(timedelta(hours=1)))


def test_writes_start_and_end_of_each_active_alarm(wake):
    tmp, binary = wake
    off = alarm(name="Off")
    other = alarm(iso(T + timedelta(days=1)), 10, name="Late")
    r = binary("--", START, f"set:[{alarm(iso(T))}, {off}, {other}]", "start", "file", "state")
    start = int(T.timestamp())
    # 5 minutes by default, 10 when it says so; an alarm without a ring time is off
    assert file_value(r.stdout) == [f"{start} {start + 300}|{start + 86400} {start + 86400 + 600}|"]
    assert (tmp / "plinius-alarms").stat().st_mode & 0o777 == 0o644
    # Clocks is not on the bus: started in the background through D-Bus activation
    assert ("call org.gnome.clocks /org/gnome/clocks org.freedesktop.Application "
            "ActivateAction('background', [], {})") in r.stdout
    assert "starting Clocks in the background" in r.stderr
    assert "watch org.gnome.clocks" in r.stdout


def test_no_alarm_set_starts_nothing(wake):
    tmp, binary = wake
    r = binary("--", START, f"set:[{alarm()}]", "start", "file", "run:20", "state")
    assert file_value(r.stdout) == [""]
    assert "ActivateAction" not in r.stdout
    assert "state running=0 starting=0 retry=0" in r.stdout


def test_follows_the_setting(wake):
    tmp, binary = wake
    start = int(T.timestamp())
    r = binary("--", START, "start", "appear", "file", f"set:[{alarm(iso(T))}]", "run:50", "file",
               f"set:[{alarm()}]", "run:50", "file")
    # Clocks runs already: nothing to start
    assert file_value(r.stdout) == ["", f"{start} {start + 300}|", ""]
    assert "ActivateAction" not in r.stdout


def test_a_broken_ring_time_is_skipped(wake):
    tmp, binary = wake
    r = binary("--", START, f"set:[{alarm('tomorrow morning', 0)}]", "start", "file")
    assert file_value(r.stdout) == [""]
    assert "alarm with an unreadable ring time: tomorrow morning" in r.stderr
    assert "ActivateAction" not in r.stdout


def test_zero_ring_minutes_take_the_default(wake):
    tmp, binary = wake
    start = int(T.timestamp())
    r = binary("--", START, f"set:[{alarm(iso(T), 0)}]", "start", "file")
    assert file_value(r.stdout) == [f"{start} {start + 300}|"]


def test_clocks_ending_is_started_again_but_not_in_a_loop(wake):
    tmp, binary = wake
    r = binary("--", START, f"set:[{alarm(iso(T))}]", "start", "run:20", "appear", "vanish", "run:20", "state",
               "retry-now", "state", "age:31", "retry-now", "run:20", "state")
    starts = r.stdout.count("ActivateAction")
    lines = [line for line in r.stdout.splitlines() if line.startswith("state ")]
    # Gone within 30 s of the start: the next start waits (retry); too early still waits, then comes
    assert lines[0] == "state running=0 starting=0 retry=1"
    assert lines[1] == "state running=0 starting=0 retry=1"
    assert starts == 2 and lines[2] == "state running=0 starting=0 retry=0"


def test_clocks_appearing_cancels_a_waiting_start(wake):
    tmp, binary = wake
    r = binary("--", START, f"set:[{alarm(iso(T))}]", "start", "run:20", "vanish", "state", "appear", "state")
    lines = [line for line in r.stdout.splitlines() if line.startswith("state ")]
    assert lines == ["state running=0 starting=0 retry=1", "state running=1 starting=0 retry=0"]
    assert r.stdout.count("ActivateAction") == 1


def test_a_failed_start_is_logged(wake):
    tmp, binary = wake
    r = binary("--", "reply:ActivateAction=!no such action", f"set:[{alarm(iso(T))}]", "start", "run:20",
               "state")
    assert "starting Clocks: no such action" in r.stderr
    assert "state running=0 starting=0 retry=0" in r.stdout


def test_the_file_goes_with_the_session(wake):
    tmp, binary = wake
    r = binary("--", START, f"set:[{alarm(iso(T))}]", "start", "term", "file", "term")
    assert file_value(r.stdout) == ["none"]
    assert not (tmp / "plinius-alarms").exists()
    assert "plinius-alarms:" not in r.stderr      # already gone: no warning


def test_unwritable_runtime_dir_is_logged(wake):
    tmp, binary = wake
    (tmp / "plinius-alarms").mkdir()
    r = binary("--", START, f"set:[{alarm(iso(T))}]", "start", "term")
    assert "plinius-alarms:" in r.stderr


def test_needs_the_clocks_schema(built, tmp_path):
    d, exe = built
    (tmp_path / "schemas").mkdir()
    (tmp_path / "schemas/other.gschema.xml").write_text(SCHEMA.split("<schema id=\"org.gnome.clocks\"")[0] +
                                                        "</schemalist>\n")
    subprocess.run(["glib-compile-schemas", str(tmp_path / "schemas")], check=True)
    env = {"GSETTINGS_BACKEND": "memory", "GSETTINGS_SCHEMA_DIR": str(tmp_path / "schemas"),
           "XDG_RUNTIME_DIR": str(tmp_path), "XDG_DATA_DIRS": str(tmp_path)}
    r = run(exe, "--", "start", env=env, check=False)
    assert r.returncode == 1
    assert "no org.gnome.clocks schema with alarms: GNOME Clocks is not installed" in r.stderr


def test_needs_the_session_bus(wake):
    tmp, binary = wake
    r = binary("--", "no-bus", "start", check=False)
    assert r.returncode == 1
    assert "session bus: fake bus: no system bus" in r.stderr

# gnss-nmea-bridge: Android gets positions only while location is on for the phone's user. The
# switch is the MaxAccuracyLevel of geoclue's agent (Phosh) on the system bus; here the bus is a
# dbus-daemon of the test alone (dhw_daemon_bus.PrivateBus) and the agents are connections of
# the harness to it, each with the agent's object, so the bridge's real scan (ListNames,
# GetConnectionUnixUser, Properties.Get) and its signal handling run against a real bus.
# libgbinder is fakes/gbinder.h: whether a location reaches Android shows as the one-way
# transaction to its callback ("tx-async 4"), the receiver as setPositionMode/start/stop.

import functools
from pathlib import Path

import pytest

from dhw_daemon_bus import PrivateBus
from dhw_harness import PKG, build_harness, run, sandboxed_source

SRC = PKG / "gnss-nmea-bridge" / "gnss-nmea-bridge.c"

HARNESS = r"""
#include <glib.h>
#include <gio/gio.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>
#include <sys/socket.h>
#include <gbinder.h>

#define main real_main
#include "gnss-nmea-bridge.c"
#undef main

static void flush_log(void)
{
	if (fake_gb_log && fake_gb_log->len) {
		g_auto(GStrv) lines = g_strsplit(fake_gb_log->str, "\n", -1);
		for (char **l = lines; *l; l++)
			if (**l)
				printf("gb %s\n", *l);
		g_string_truncate(fake_gb_log, 0);
	}
}

/* ---- agents: connections of the harness to the test's bus ---- */
static const char agent_xml[] =
	"<node><interface name='org.freedesktop.GeoClue2.Agent'>"
	"<property name='MaxAccuracyLevel' type='u' access='read'/></interface></node>";
/* An agent whose property has another type */
static const char odd_xml[] =
	"<node><interface name='org.freedesktop.GeoClue2.Agent'>"
	"<property name='MaxAccuracyLevel' type='s' access='read'/></interface></node>";

typedef struct {
	GDBusConnection *c;
	guint level;
	gboolean odd;
} Agent;
static Agent agents[8];
static int n_agents;

static GVariant *agent_get(GDBusConnection *c, const char *sender, const char *path, const char *iface,
			   const char *prop, GError **error, gpointer data)
{
	Agent *a = data;
	return a->odd ? g_variant_new_string("exact") : g_variant_new_uint32(a->level);
}
static const GDBusInterfaceVTable agent_vtable = {NULL, agent_get, NULL, {0}};

/* A connection of the test's bus; with an agent's object unless kind is "plain" */
static Agent *connect_agent(const char *kind, guint level)
{
	Agent *a = &agents[n_agents++];
	g_autoptr (GError) err = NULL;
	a->c = g_dbus_connection_new_for_address_sync(getenv("DBUS_SYSTEM_BUS_ADDRESS"),
						      G_DBUS_CONNECTION_FLAGS_AUTHENTICATION_CLIENT |
						      G_DBUS_CONNECTION_FLAGS_MESSAGE_BUS_CONNECTION,
						      NULL, NULL, &err);
	if (!a->c)
		g_error("no bus: %s", err->message);
	a->level = level;
	a->odd = !strcmp(kind, "odd");
	if (strcmp(kind, "plain")) {
		g_autoptr (GDBusNodeInfo) info = g_dbus_node_info_new_for_xml(a->odd ? odd_xml : agent_xml, NULL);
		g_dbus_connection_register_object(a->c, AGENT_PATH, info->interfaces[0], &agent_vtable, a, NULL, NULL);
	}
	printf("agent %d %s\n", n_agents - 1, g_dbus_connection_get_unique_name(a->c));
	return a;
}

/* PropertiesChanged as Phosh's skeleton sends it */
static void emit_level(Agent *a, const char *iface, guint level)
{
	GVariantBuilder b;
	g_variant_builder_init(&b, G_VARIANT_TYPE("a{sv}"));
	g_variant_builder_add(&b, "{sv}", "MaxAccuracyLevel", g_variant_new_uint32(level));
	g_dbus_connection_emit_signal(a->c, NULL, AGENT_PATH, "org.freedesktop.DBus.Properties", "PropertiesChanged",
				      g_variant_new("(sa{sv}as)", iface, &b, NULL), NULL);
	g_dbus_connection_flush_sync(a->c, NULL, NULL);
}

/* The main loop until the bridge's scan is over and the bus has been quiet for 0.4 s */
static void settle(void)
{
	gint64 end = g_get_monotonic_time() + 10 * G_USEC_PER_SEC, quiet = 0;
	while (g_get_monotonic_time() < end) {
		if (g_main_context_iteration(NULL, FALSE)) {
			quiet = 0;
			continue;
		}
		if (!host.pending && ++quiet > 80)
			break;
		g_usleep(5000);
	}
}

static void android_call(guint code, int with_object)
{
	static FakeGbValue v[] = {{'o'}};
	int status;
	fake_gb_request_iface = GNSS_IFACE;
	fake_gb_request_vals = v;
	fake_gb_request_n = with_object;
	fake_gb_sender_euid = 1000;
	on_android_call(NULL, NULL, code, 0, &status, NULL);
	flush_log();
}

int main(int argc, char **argv)
{
	setvbuf(stdout, NULL, _IOLBF, 0);
	agent_min_uid = 0;  /* the test's own uid, whatever it is, counts as a human user's */
	bridge.sm = gbinder_servicemanager_new("/dev/binder");
	/* Every HAL transaction answers EX_NONE */
	static FakeGbValue ok[] = {{'i', 0}};
	fake_gb_reply_vals = ok;
	fake_gb_reply_n = 1;
	for (int i = 1; i < argc; i++) {
		g_auto(GStrv) a = g_strsplit(argv[i], "|", -1);
		if (!strcmp(a[0], "watch")) {
			location_watch(g_bus_get_sync(G_BUS_TYPE_SYSTEM, NULL, NULL));
		} else if (!strcmp(a[0], "nobus")) {
			location_watch(NULL);
		} else if (!strcmp(a[0], "minuid")) {
			/* minuid|+n: the first uid of human users, relative to ours */
			agent_min_uid = geteuid() + atoi(a[1]);
		} else if (!strcmp(a[0], "agent")) {
			/* agent|kind|level: kind agent, odd (a property of another type) or plain (no object) */
			connect_agent(a[1], atoi(a[2]));
		} else if (!strcmp(a[0], "set")) {
			/* set|i|level: the user switches at agent i */
			agents[atoi(a[1])].level = atoi(a[2]);
			emit_level(&agents[atoi(a[1])], AGENT_IFACE, atoi(a[2]));
		} else if (!strcmp(a[0], "emit")) {
			/* emit|i|iface|level: a PropertiesChanged without changing what agent i answers */
			emit_level(&agents[atoi(a[1])], a[2], atoi(a[3]));
		} else if (!strcmp(a[0], "badsignal")) {
			/* badsignal|i: a PropertiesChanged of the wrong signature on the agent's path */
			g_dbus_connection_emit_signal(agents[atoi(a[1])].c, NULL, AGENT_PATH,
						      "org.freedesktop.DBus.Properties", "PropertiesChanged",
						      g_variant_new("(s)", AGENT_IFACE), NULL);
			g_dbus_connection_flush_sync(agents[atoi(a[1])].c, NULL, NULL);
		} else if (!strcmp(a[0], "otherprop")) {
			/* otherprop|i: a PropertiesChanged of the agent's interface without the level */
			GVariantBuilder b;
			g_variant_builder_init(&b, G_VARIANT_TYPE("a{sv}"));
			g_variant_builder_add(&b, "{sv}", "Other", g_variant_new_uint32(0));
			g_dbus_connection_emit_signal(agents[atoi(a[1])].c, NULL, AGENT_PATH,
						      "org.freedesktop.DBus.Properties", "PropertiesChanged",
						      g_variant_new("(sa{sv}as)", AGENT_IFACE, &b, NULL), NULL);
			g_dbus_connection_flush_sync(agents[atoi(a[1])].c, NULL, NULL);
		} else if (!strcmp(a[0], "gone-while-found")) {
			/* An agent the running scan has just found leaves before the scan is over */
			host.pending++;
			host.found = g_hash_table_new_full(g_str_hash, g_str_equal, g_free, NULL);
			g_hash_table_insert(host.found, g_strdup(":1.99"), GUINT_TO_POINTER(8));
			on_name_owner_changed(NULL, DBUS_NAME, DBUS_PATH, DBUS_NAME, "NameOwnerChanged",
					      g_variant_new("(sss)", ":1.99", ":1.99", ""), NULL);
			printf("rescan=%d\n", host.rescan);
		} else if (!strcmp(a[0], "nameowner")) {
			/* nameowner: a NameOwnerChanged of the wrong signature, straight to the handler */
			on_name_owner_changed(NULL, DBUS_NAME, DBUS_PATH, DBUS_NAME, "NameOwnerChanged",
					      g_variant_new("(s)", ":1.1"), NULL);
		} else if (!strcmp(a[0], "close")) {
			g_dbus_connection_close_sync(agents[atoi(a[1])].c, NULL, NULL);
		} else if (!strcmp(a[0], "settle")) {
			settle();
		} else if (!strcmp(a[0], "scan")) {
			/* scan: one more scan at once, a second while it runs */
			location_scan();
			location_scan();
		} else if (!strcmp(a[0], "retry")) {
			/* retry: the retry timer fires now */
			if (host.retry_id) {
				g_source_remove(host.retry_id);
				on_location_retry(NULL);
			}
		} else if (!strcmp(a[0], "client")) {
			/* An NMEA client (geoclue) connects */
			int sv[2];
			if (socketpair(AF_UNIX, SOCK_STREAM, 0, sv) < 0)
				abort();
			GSocket *s = g_socket_new_from_fd(sv[0], NULL);
			GSocketConnection *c = g_socket_connection_factory_create_connection(s);
			g_object_unref(s);
			on_incoming(NULL, c, NULL, NULL);
			g_object_unref(c);
		} else if (!strcmp(a[0], "astart")) {
			/* Android's location service: its callback, then start() */
			android_call(GNSS_SET_CALLBACK, 1);
			android_call(GNSS_START, 0);
		} else if (!strcmp(a[0], "astop")) {
			android_call(GNSS_STOP, 0);
		} else if (!strcmp(a[0], "location")) {
			/* The HAL reports a location: does it reach Android? */
			static FakeGbValue v[] = {{'i', 0}};
			int status;
			fake_gb_request_iface = GNSS_CB_IFACE;
			fake_gb_request_vals = v;
			fake_gb_request_n = 1;
			on_callback(NULL, NULL, CB_LOCATION, 0, &status, NULL);
			flush_log();
			printf("location\n");
		} else if (!strcmp(a[0], "state")) {
			flush_log();
			printf("state allowed=%d agents=%u running=%d retry=%s\n", host.allowed,
			       host.agents ? g_hash_table_size(host.agents) : 0, bridge.running,
			       host.retry_id ? "pending" : "none");
		}
	}
	flush_log();
	return 0;
}
"""


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    d = tmp_path_factory.mktemp("gnss_location")
    sandboxed_source(SRC, d, [("/run/gnss-nmea-bridge/nmea.sock", d / "nmea.sock"),
                              ("/dev/anbox-binder", d / "anbox-binder")],
                     allow=("/dev/binder",))
    return build_harness(d, "gnss_location", HARNESS, pkgs=("gio-unix-2.0",))


@pytest.fixture
def bus(tmp_path):
    b = PrivateBus(tmp_path)
    yield b
    b.close()


@pytest.fixture
def gnss(built, bus):
    import os
    env = dict(os.environ, DBUS_SYSTEM_BUS_ADDRESS=bus.address)
    return functools.partial(run, built, env=env)


def states(out):
    return [line[6:] for line in out.splitlines() if line.startswith("state ")]


def forwarded(out):
    """Per location the HAL reported: whether it went on to Android's callback."""
    result, block = [], []
    for line in out.splitlines():
        if line == "location":
            result.append("gb tx-async 4 flags 1" in block)
            block = []
        else:
            block.append(line)
    return result


RECEIVER_ON = "gb tx 14"      # start()
RECEIVER_OFF = "gb tx 15"     # stop()


def test_location_on_gives_android_positions(gnss):
    r = gnss("agent|agent|8", "watch", "settle", "state", "astart", "location", "state")
    assert states(r.stdout) == ["allowed=1 agents=1 running=0 retry=none", "allowed=1 agents=1 running=1 retry=none"]
    assert forwarded(r.stdout) == [True]
    assert "Location is on: Android gets positions" in r.stderr


def test_switching_off_and_on_follows_the_agent(gnss):
    r = gnss("agent|agent|8", "watch", "settle", "astart", "set|0|0", "settle", "state", "location",
             "set|0|4", "settle", "state", "location")
    s = states(r.stdout)
    # Off: the receiver stops (no NMEA client wants it), nothing goes to Android; on again: both back
    assert s == ["allowed=0 agents=1 running=0 retry=none", "allowed=1 agents=1 running=1 retry=none"]
    assert forwarded(r.stdout) == [False, True]
    off = r.stdout.split("state allowed=0")[0]
    assert off.rindex(RECEIVER_OFF) > off.rindex(RECEIVER_ON)
    assert r.stdout.count(RECEIVER_ON) == 2
    assert "Location is off: Android gets no positions" in r.stderr


def test_location_off_from_the_start(gnss):
    r = gnss("agent|agent|0", "watch", "settle", "astart", "location", "state")
    assert states(r.stdout) == ["allowed=0 agents=1 running=0 retry=none"]
    assert forwarded(r.stdout) == [False]
    assert RECEIVER_ON not in r.stdout


def test_one_agent_off_is_enough(gnss):
    """Two users' agents (or a stray one): positions only if none of them is off."""
    r = gnss("agent|agent|8", "agent|agent|0", "watch", "settle", "state", "set|1|8", "settle", "state")
    assert states(r.stdout) == ["allowed=0 agents=2 running=0 retry=none", "allowed=1 agents=2 running=0 retry=none"]


def test_no_agent_no_positions_and_a_later_look(gnss):
    """Without an agent (Phosh not up, or gone) Android waits; while it wants positions the
    bridge looks again, and finds Phosh once it is there."""
    r = gnss("agent|plain|0", "watch", "settle", "state", "astart", "settle", "state", "location",
             "agent|agent|8", "retry", "settle", "state", "location")
    s = states(r.stdout)
    assert s[0] == "allowed=0 agents=0 running=0 retry=none"
    assert s[1] == "allowed=0 agents=0 running=0 retry=pending"
    assert s[2] == "allowed=1 agents=1 running=1 retry=none"
    assert forwarded(r.stdout) == [False, True]


def test_agent_leaving_takes_positions_away(gnss):
    r = gnss("agent|agent|8", "watch", "settle", "astart", "close|0", "settle", "state", "location")
    assert states(r.stdout) == ["allowed=0 agents=0 running=0 retry=pending"]
    assert forwarded(r.stdout) == [False]


def test_signal_of_an_unknown_connection_is_checked_by_a_scan(gnss):
    """A PropertiesChanged from a connection that is no agent claims nothing; from a new agent it
    makes the bridge find it (and its real level, not the signal's)."""
    r = gnss("agent|plain|0", "watch", "settle", "emit|0|org.freedesktop.GeoClue2.Agent|8", "settle", "state",
             "agent|agent|0", "emit|1|org.freedesktop.GeoClue2.Agent|8", "settle", "state")
    assert states(r.stdout) == ["allowed=0 agents=0 running=0 retry=none", "allowed=0 agents=1 running=0 retry=none"]


def test_other_signals_change_nothing(gnss):
    r = gnss("agent|agent|8", "watch", "settle", "emit|0|org.example.Other|0", "badsignal|0", "otherprop|0",
             "nameowner", "settle", "state")
    assert states(r.stdout) == ["allowed=1 agents=1 running=0 retry=none"]


def test_system_users_are_no_agents(gnss):
    """Connections of system users (below the first human uid) are not asked at all."""
    r = gnss("minuid|1", "agent|agent|8", "watch", "settle", "state")
    assert states(r.stdout) == ["allowed=0 agents=0 running=0 retry=none"]


def test_level_of_another_type_is_no_agent(gnss):
    r = gnss("agent|odd|8", "watch", "settle", "state")
    assert states(r.stdout) == ["allowed=0 agents=0 running=0 retry=none"]


def test_scan_asked_for_while_one_runs_runs_again(gnss):
    """A switch or a departure during a scan: the scan runs once more, so nothing is missed."""
    r = gnss("agent|agent|8", "watch", "settle", "scan", "set|0|0", "settle", "state", "scan", "close|0", "settle",
             "state")
    assert states(r.stdout) == ["allowed=0 agents=1 running=0 retry=none", "allowed=0 agents=0 running=0 retry=none"]


def test_agent_found_by_a_running_scan_leaving_makes_it_run_again(built):
    """Its Get answered before it left: the scan's result would hold it, so it runs again."""
    r = run(built, "nobus", "gone-while-found")
    assert "rescan=1" in r.stdout


def test_without_system_bus_android_gets_nothing(built):
    r = run(built, "nobus", "astart", "location", "scan", "state")
    assert states(r.stdout) == ["allowed=0 agents=0 running=0 retry=none"]
    assert forwarded(r.stdout) == [False]
    assert "No system bus: Android gets no positions" in r.stderr


def test_nmea_clients_do_not_depend_on_it(gnss):
    """geoclue reads the socket whatever the switch (it asks the agent itself); Android still
    gets nothing while the receiver runs for geoclue."""
    r = gnss("agent|agent|0", "watch", "settle", "client", "astart", "location", "state")
    assert states(r.stdout) == ["allowed=0 agents=1 running=1 retry=none"]
    assert forwarded(r.stdout) == [False]


def test_policy_allows_the_bridge_only_the_get():
    conf = (PKG / "gnss-nmea-bridge" / "gnss-nmea-bridge.dbus.conf").read_text()
    import xml.etree.ElementTree as ET
    policies = ET.fromstring(conf).findall("policy")
    assert [p.attrib for p in policies] == [{"user": "gnss-nmea-bridge"}]
    assert [r.attrib for r in policies[0]] == [{"send_interface": "org.freedesktop.DBus.Properties",
                                               "send_member": "Get",
                                               "send_path": "/org/freedesktop/GeoClue2/Agent"}]
    pkgbuild = (PKG / "gnss-nmea-bridge" / "PKGBUILD").read_text()
    assert "usr/share/dbus-1/system.d/gnss-nmea-bridge.conf" in pkgbuild

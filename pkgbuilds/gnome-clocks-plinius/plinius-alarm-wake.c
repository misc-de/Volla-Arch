// plinius-alarm-wake: tells plinius-suspend when the user's alarms ring, and keeps GNOME Clocks
// running while one is set, so that an alarm rings from suspend and also when Clocks has not been
// opened since the phone started.
//
// GNOME Clocks keeps its alarms in org.gnome.clocks alarms (aa{sv}); an active one has its next
// ring time ("ring_time", ISO 8601, moved on by Clocks when it is stopped or snoozed) and rings
// "ring_minutes" long. This user service follows that key and writes one line "START END"
// (seconds since the epoch) per active alarm to $XDG_RUNTIME_DIR/plinius-alarms. plinius-suspend
// reads it before each suspend: it wakes the phone shortly before START and keeps it awake until
// END, or until the line changes because the alarm was stopped. The file goes when the session
// ends.
//
// Clocks rings only while its window exists. While an alarm is active and Clocks is not on the
// session bus, it is started through D-Bus activation with app.background (patch 0001 of
// gnome-clocks-plinius): the window stays hidden, its alarm page ticks and rings. Starts are at
// least RESTART_MIN_S apart, so a Clocks that fails at start does not loop.
//
// Usage: plinius-alarm-wake (a user unit of the graphical session)
// SPDX-License-Identifier: MIT
#include <errno.h>
#include <gio/gio.h>
#include <glib-unix.h>
#include <signal.h>
#include <string.h>
#include <unistd.h>

#define CLOCKS_SCHEMA "org.gnome.clocks"
#define CLOCKS_NAME "org.gnome.clocks"
#define CLOCKS_PATH "/org/gnome/clocks"
#define ALARMS_FILE "plinius-alarms"
// Clocks' default for an alarm that does not say how long it rings
#define RING_MINUTES_DEFAULT 5
// Seconds between two starts of Clocks
#define RESTART_MIN_S 30

static struct {
	GSettings *settings;
	GDBusConnection *bus;
	char *path;		// $XDG_RUNTIME_DIR/plinius-alarms
	gboolean running;	// Clocks is on the bus
	gboolean starting;	// a start is on its way
	gint64 started;		// monotonic µs of the last start, 0: never
	unsigned retry;		// a start waiting for RESTART_MIN_S
	GMainLoop *loop;
} st;

// The lines for plinius-suspend, one per active alarm in the order of the setting; *active
// counts them. Alarms without a ring time are off; a ring time Clocks cannot have written is
// skipped.
static char *alarm_lines(GVariant *alarms, unsigned *active)
{
	GString *out = g_string_new(NULL);
	GVariantIter iter;
	GVariant *alarm;
	*active = 0;
	g_variant_iter_init(&iter, alarms);
	while ((alarm = g_variant_iter_next_value(&iter))) {
		const char *ring = NULL;
		gint32 minutes = RING_MINUTES_DEFAULT;
		g_variant_lookup(alarm, "ring_time", "&s", &ring);
		g_variant_lookup(alarm, "ring_minutes", "i", &minutes);
		g_autoptr(GDateTime) when = ring ? g_date_time_new_from_iso8601(ring, NULL) : NULL;
		if (when) {
			gint64 start = g_date_time_to_unix(when);
			if (minutes <= 0)
				minutes = RING_MINUTES_DEFAULT;
			g_string_append_printf(out, "%" G_GINT64_FORMAT " %" G_GINT64_FORMAT "\n", start,
					       start + minutes * (gint64)60);
			(*active)++;
		} else if (ring) {
			g_warning("alarm with an unreadable ring time: %s", ring);
		}
		g_variant_unref(alarm);
	}
	return g_string_free(out, FALSE);
}

static void write_alarms(const char *text)
{
	g_autoptr(GError) error = NULL;
	// 0644: plinius-suspend reads it as root (it may read /run/user/UID with CAP_DAC_OVERRIDE)
	if (!g_file_set_contents_full(st.path, text, -1, G_FILE_SET_CONTENTS_CONSISTENT, 0644, &error))
		g_warning("%s: %s", st.path, error->message);
}

static void start_clocks(void);

static gboolean on_retry(gpointer data)
{
	st.retry = 0;
	start_clocks();
	return G_SOURCE_REMOVE;
}

static void on_started(GObject *bus, GAsyncResult *result, gpointer data)
{
	g_autoptr(GError) error = NULL;
	g_autoptr(GVariant) reply = g_dbus_connection_call_finish(G_DBUS_CONNECTION(bus), result, &error);
	st.starting = FALSE;
	if (!reply)
		g_warning("starting Clocks: %s", error->message);
}

// Clocks in the background, through D-Bus activation; at most once per RESTART_MIN_S
static void start_clocks(void)
{
	if (st.running || st.starting || st.retry)
		return;
	gint64 now = g_get_monotonic_time();
	gint64 wait = st.started ? st.started + RESTART_MIN_S * G_TIME_SPAN_SECOND - now : 0;
	if (wait > 0) {
		st.retry = g_timeout_add((wait + 999) / 1000, on_retry, NULL);
		return;
	}
	st.started = now;
	st.starting = TRUE;
	g_message("an alarm is set: starting Clocks in the background");
	g_dbus_connection_call(st.bus, CLOCKS_NAME, CLOCKS_PATH, "org.freedesktop.Application", "ActivateAction",
			       g_variant_new("(sava{sv})", "background", NULL, NULL), NULL,
			       G_DBUS_CALL_FLAGS_NONE, 25000, NULL, on_started, NULL);
}

static void update(void)
{
	g_autoptr(GVariant) alarms = g_settings_get_value(st.settings, "alarms");
	unsigned active;
	g_autofree char *lines = alarm_lines(alarms, &active);
	write_alarms(lines);
	if (active)
		start_clocks();
}

static void on_alarms_changed(GSettings *settings, const char *key, gpointer data)
{
	update();
}

static void on_clocks_appeared(GDBusConnection *bus, const char *name, const char *owner, gpointer data)
{
	st.running = TRUE;
	if (st.retry) {
		g_source_remove(st.retry);
		st.retry = 0;
	}
}

// Closed, ended or crashed: started again while an alarm is set
static void on_clocks_vanished(GDBusConnection *bus, const char *name, gpointer data)
{
	st.running = FALSE;
	update();
}

static gboolean on_term(gpointer data)
{
	if (unlink(st.path) < 0 && errno != ENOENT)
		g_warning("%s: %s", st.path, g_strerror(errno));
	g_main_loop_quit(st.loop);
	return G_SOURCE_REMOVE;
}

int main(int argc, char **argv)
{
	g_autoptr(GError) error = NULL;
	GSettingsSchemaSource *source = g_settings_schema_source_get_default();
	g_autoptr(GSettingsSchema) schema = source ? g_settings_schema_source_lookup(source, CLOCKS_SCHEMA, TRUE)
						   : NULL;
	if (!schema || !g_settings_schema_has_key(schema, "alarms")) {
		g_printerr("no %s schema with alarms: GNOME Clocks is not installed\n", CLOCKS_SCHEMA);
		return 1;
	}
	st.bus = g_bus_get_sync(G_BUS_TYPE_SESSION, NULL, &error);
	if (!st.bus) {
		g_printerr("session bus: %s\n", error->message);
		return 1;
	}
	st.path = g_build_filename(g_get_user_runtime_dir(), ALARMS_FILE, NULL);
	st.loop = g_main_loop_new(NULL, FALSE);
	st.settings = g_settings_new(CLOCKS_SCHEMA);
	g_signal_connect(st.settings, "changed::alarms", G_CALLBACK(on_alarms_changed), NULL);
	g_bus_watch_name_on_connection(st.bus, CLOCKS_NAME, G_BUS_NAME_WATCHER_FLAGS_NONE, on_clocks_appeared,
				       on_clocks_vanished, NULL, NULL);
	g_unix_signal_add(SIGTERM, on_term, NULL);
	g_unix_signal_add(SIGINT, on_term, NULL);
	update();
	g_main_loop_run(st.loop);
	return 0;
}

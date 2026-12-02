// SPDX-License-Identifier: MIT
// plinius-datausage: counts mobile data per SIM card and billing period, warns at a threshold
// and pauses mobile data at a limit, as Android's data warning and data limit do.
//
// Counting: NetworkManager names the modem device that carries mobile data and its IP interface
// (ccmni1 and alike); its byte counters in /sys/class/net/<iface>/statistics are read every
// SAMPLE_S seconds while it is up, and at every change of NetworkManager's devices. What they
// grew by since the last reading belongs to the SIM card in that modem (ModemManager, through
// ofono2mm: Modem.Sim -> Sim.SimIdentifier, the ICCID). The counters start at 0 when the phone
// starts; the last readings are kept with the boot ID, so a restart of this service in between
// neither loses nor counts anything twice. The ICCID itself is not kept, only "sim-" and the
// beginning of its SHA-256.
//
// Billing period: from a day of the month (CycleDay, 1-31; in shorter months their last day) at
// 00:00 local time to the same day of the next month. A new period keeps the old one's total as
// "previous" and starts at 0.
//
// Warning and limit (bytes, 0 = off), for the SIM that carries mobile data: at the warning the
// signal Alert(sim, "warning", ...) once per period; at the limit mobile data is paused the way
// Phosh's switch does it (the connection deactivated, autoconnect off) and Alert(sim, "limit",
// ...) is sent. plinius-datausage-notify shows both in the session; "Turn On Again" (Resume) or
// Phosh's switch bring data back, and the limit does not pause it again in the same period. A new
// period, or a limit raised above what is used, turns data that the limit paused back on.
//
// Per app: BPF programs on the root cgroup (datausage.bpf.c) count the bytes of each cgroup's
// sockets over mobile data; a cgroup is an app (app/<desktop id>), a user or system service
// (user/<unit>, system/<unit>), as plinius-energy names them. Android in its container and the
// hotspot (Wi-Fi, USB) reach mobile data forwarded, through no socket of this system: while mobile
// data is the primary connection, what their interfaces (FORWARD_IFACES) carried counts for
// "android" and "tethering", at most what the apps left of the interface's total. The rest is
// "other" (the kernel, cgroups gone before they were named). Kept per SIM for the current period.
//
// org.plinius.DataUsage on the system bus (the methods take the SIM's ICCID, as GNOME Settings
// knows it from ModemManager): GetUsage, SetPlan (root or the user of the unlocked phone),
// Resume (the same).
#include <errno.h>
#include <fcntl.h>
#include <net/if.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#include <bpf/bpf.h>
#include <bpf/libbpf.h>
#include <gio/gio.h>
#include <glib-unix.h>
#include <glib/gstdio.h>

#include "datausage.h"

#define BUS_NAME "org.plinius.DataUsage"
#define OBJECT_PATH "/org/plinius/DataUsage"
#define INTERFACE "org.plinius.DataUsage"

#define NM "org.freedesktop.NetworkManager"
#define NM_PATH "/org/freedesktop/NetworkManager"
#define NM_DEVICE NM ".Device"
#define NM_ACTIVE NM ".Connection.Active"
#define NM_SETTINGS_CONNECTION NM ".Settings.Connection"
#define NM_DEVICE_TYPE_MODEM 8
#define NM_DEVICE_STATE_ACTIVATED 100
#define NM_UPDATE2_TO_DISK 0x1

#define MM "org.freedesktop.ModemManager1"
#define MM_MODEM MM ".Modem"
#define MM_SIM MM ".Sim"

#define SYS_NET "/sys/class/net"
#define BOOT_ID "/proc/sys/kernel/random/boot_id"
/* StateDirectory= of the service */
#define STATE_FILE "/var/lib/plinius-datausage/usage.conf"

#define CALL_TIMEOUT_MS 10000
/* How often the counters are read while mobile data is up: what a limit can overshoot by */
#define SAMPLE_S 10
/* How often the totals go to disk at most while they grow (and at every event, and at the end) */
#define SAVE_S 300
/* While the limit holds data paused: how often to look whether a new period has begun */
#define CYCLE_CHECK_S 3600
#define UNKNOWN_SIM "sim-unknown"

#define BPF_FILE "/usr/lib/plinius-datausage/datausage.bpf.o"
#define CGROUP_ROOT "/sys/fs/cgroup"
/* Apps kept per SIM and period; the bytes of any further one count as "other" */
#define MAX_APPS 300
/* Forwarded traffic: the interface and what it counts for */
static const struct {
	const char *iface, *key;
} FORWARD_IFACES[] = {
	{"waydroid0", "android"},
	{"ap0", "tethering"},
	{"usb0", "tethering"},
};

typedef struct {
	char *key;		 /* "sim-" + 16 hex digits of the ICCID's SHA-256 */
	guint cycle_day;	 /* 1-31 */
	guint64 warning, limit;	 /* bytes, 0: off */
	gint64 cycle_start;	 /* Unix time the current period began, 0: not yet known */
	guint64 rx, tx;		 /* this period */
	gint64 prev_start;	 /* the period before: when it began, 0: none */
	guint64 prev_rx, prev_tx;
	gboolean warned, cut;	 /* warning sent, limit reached (this period) */
	char *paused_connection; /* the limit paused mobile data: the connection and its device */
	char *paused_device;
	GHashTable *apps;	 /* key -> guint64[2], bytes received and sent this period */
} Sim;

static struct {
	GMainLoop *loop;
	GDBusConnection *bus;
	GHashTable *sims;	  /* key -> Sim */
	GHashTable *counters;	  /* iface -> guint64[2], rx and tx at the last reading */
	GHashTable *device_types; /* NetworkManager device path -> type, they never change */
	char *boot_id;
	/* Mobile data now: its interface, modem device, the SIM's key and ICCID (NULL: none) */
	char *iface, *device, *sim, *iccid;
	guint sample_id, cycle_check_id;
	gboolean dirty;
	gint64 saved_at; /* monotonic, seconds */
	/* The BPF programs (NULL: not loaded, everything counts as "other") */
	struct bpf_object *bpf;
	GPtrArray *links;
	int mobile_fd, usage_fd;
	GHashTable *cgroup_last; /* cgroup id -> guint64[2] read from the usage map last time */
	GHashTable *cgroup_keys; /* cgroup id -> app key, "" for a cgroup gone before it was named */
} self;

static gint64 now_s(void)
{
	return g_get_real_time() / G_USEC_PER_SEC;
}

static gint64 monotonic_s(void)
{
	return g_get_monotonic_time() / G_USEC_PER_SEC;
}

/* ---- D-Bus helpers ---- */

static GVariant *call(const char *dest, const char *path, const char *iface, const char *method, GVariant *args,
		      const char *type, GError **error)
{
	return g_dbus_connection_call_sync(self.bus, dest, path, iface, method, args,
					   type ? G_VARIANT_TYPE(type) : NULL, G_DBUS_CALL_FLAGS_NONE,
					   CALL_TIMEOUT_MS, NULL, error);
}

/* A property's value, or NULL (logged at debug level only: devices come and go) */
static GVariant *get_property(const char *dest, const char *path, const char *iface, const char *name)
{
	g_autoptr(GError) error = NULL;
	g_autoptr(GVariant) reply = call(dest, path, "org.freedesktop.DBus.Properties", "Get",
					 g_variant_new("(ss)", iface, name), "(v)", &error);
	GVariant *value = NULL;

	if (!reply) {
		g_debug("%s %s.%s: %s", path, iface, name, error->message);
		return NULL;
	}
	g_variant_get(reply, "(v)", &value);
	return value;
}

static char *get_string(const char *dest, const char *path, const char *iface, const char *name)
{
	g_autoptr(GVariant) v = get_property(dest, path, iface, name);

	if (!v || !(g_variant_is_of_type(v, G_VARIANT_TYPE_STRING) || g_variant_is_of_type(v, G_VARIANT_TYPE_OBJECT_PATH)))
		return NULL;
	return g_variant_dup_string(v, NULL);
}

static gboolean get_uint(const char *dest, const char *path, const char *iface, const char *name, guint32 *out)
{
	g_autoptr(GVariant) v = get_property(dest, path, iface, name);

	if (!v || !g_variant_is_of_type(v, G_VARIANT_TYPE_UINT32))
		return FALSE;
	*out = g_variant_get_uint32(v);
	return TRUE;
}

/* ---- SIM cards and their periods ---- */

static char *sim_key(const char *iccid)
{
	g_autofree char *sum = NULL;

	if (!iccid || !*iccid)
		return g_strdup(UNKNOWN_SIM);
	sum = g_compute_checksum_for_string(G_CHECKSUM_SHA256, iccid, -1);
	return g_strdup_printf("sim-%.16s", sum);
}

static void sim_free(gpointer data)
{
	Sim *sim = data;

	g_free(sim->key);
	g_free(sim->paused_connection);
	g_free(sim->paused_device);
	g_hash_table_destroy(sim->apps);
	g_free(sim);
}

static Sim *sim_get(const char *key)
{
	Sim *sim = g_hash_table_lookup(self.sims, key);

	if (!sim) {
		sim = g_new0(Sim, 1);
		sim->key = g_strdup(key);
		sim->cycle_day = 1;
		sim->apps = g_hash_table_new_full(g_str_hash, g_str_equal, g_free, g_free);
		g_hash_table_insert(self.sims, sim->key, sim);
	}
	return sim;
}

static GDateTime *day_of_month(int year, int month, guint day)
{
	guint last = g_date_get_days_in_month(month, year);

	return g_date_time_new_local(year, month, MIN(day, last), 0, 0, 0);
}

/* Unix time the period with this cycle day began that holds NOW */
static gint64 period_start(gint64 now, guint day)
{
	g_autoptr(GDateTime) t = g_date_time_new_from_unix_local(now);
	int year = g_date_time_get_year(t), month = g_date_time_get_month(t);
	g_autoptr(GDateTime) start = day_of_month(year, month, day);

	if (g_date_time_to_unix(start) > now) {
		g_date_time_unref(start);
		month = month == 1 ? 12 : month - 1;
		year = month == 12 ? year - 1 : year;
		start = day_of_month(year, month, day);
	}
	return g_date_time_to_unix(start);
}

/* Unix time the period after the one that began at START begins */
static gint64 period_end(gint64 start, guint day)
{
	g_autoptr(GDateTime) t = g_date_time_new_from_unix_local(start);
	int year = g_date_time_get_year(t), month = g_date_time_get_month(t);
	g_autoptr(GDateTime) end = NULL;

	month = month == 12 ? 1 : month + 1;
	year = month == 1 ? year + 1 : year;
	end = day_of_month(year, month, day);
	return g_date_time_to_unix(end);
}

static void resume(Sim *sim, const char *why);

/* A new period: the old total becomes "previous"; data the limit paused comes back */
static void roll(Sim *sim)
{
	gint64 start = period_start(now_s(), sim->cycle_day);

	if (sim->cycle_start == start)
		return;
	if (sim->cycle_start) {
		g_message("%s: new billing period, %" G_GUINT64_FORMAT " bytes in the last one", sim->key,
			  sim->rx + sim->tx);
		sim->prev_start = sim->cycle_start;
		sim->prev_rx = sim->rx;
		sim->prev_tx = sim->tx;
		sim->rx = sim->tx = 0;
		sim->warned = sim->cut = FALSE;
		g_hash_table_remove_all(sim->apps);
	}
	sim->cycle_start = start;
	self.dirty = TRUE;
	if (sim->paused_connection)
		resume(sim, "new billing period");
}

/* ---- State on disk ---- */

/* "RX TX" of the state file */
static gboolean parse_pair(const char *value, guint64 pair[2])
{
	g_auto(GStrv) parts = value ? g_strsplit(value, " ", -1) : NULL;

	return parts && g_strv_length(parts) == 2 &&
	       g_ascii_string_to_unsigned(parts[0], 10, 0, G_MAXUINT64, &pair[0], NULL) &&
	       g_ascii_string_to_unsigned(parts[1], 10, 0, G_MAXUINT64, &pair[1], NULL);
}

static char *pair_text(const guint64 pair[2])
{
	return g_strdup_printf("%" G_GUINT64_FORMAT " %" G_GUINT64_FORMAT, pair[0], pair[1]);
}

static void load_state(void)
{
	g_autoptr(GKeyFile) kf = g_key_file_new();
	g_autoptr(GError) error = NULL;
	g_auto(GStrv) groups = NULL;
	g_autofree char *boot = NULL;

	if (!g_key_file_load_from_file(kf, STATE_FILE, G_KEY_FILE_NONE, &error)) {
		if (!g_error_matches(error, G_FILE_ERROR, G_FILE_ERROR_NOENT))
			g_warning("Cannot read %s: %s", STATE_FILE, error->message);
		return;
	}
	groups = g_key_file_get_groups(kf, NULL);
	for (char **g = groups; *g; g++) {
		Sim *sim;

		if (!g_str_has_prefix(*g, "sim-"))
			continue;
		if (g_str_has_suffix(*g, " apps")) {
			g_autofree char *key = g_strndup(*g, strlen(*g) - strlen(" apps"));
			g_auto(GStrv) names = g_key_file_get_keys(kf, *g, NULL, NULL);

			sim = sim_get(key);
			for (char **n = names; n && *n; n++) {
				g_autofree char *value = g_key_file_get_string(kf, *g, *n, NULL);
				guint64 pair[2];

				if (parse_pair(value, pair))
					g_hash_table_replace(sim->apps, g_strdup(*n), g_memdup2(pair, sizeof pair));
			}
			continue;
		}
		sim = sim_get(*g);
		sim->cycle_day = CLAMP(g_key_file_get_integer(kf, *g, "cycle-day", NULL), 1, 31);
		sim->warning = g_key_file_get_uint64(kf, *g, "warning", NULL);
		sim->limit = g_key_file_get_uint64(kf, *g, "limit", NULL);
		sim->cycle_start = g_key_file_get_int64(kf, *g, "cycle-start", NULL);
		sim->rx = g_key_file_get_uint64(kf, *g, "received", NULL);
		sim->tx = g_key_file_get_uint64(kf, *g, "sent", NULL);
		sim->prev_start = g_key_file_get_int64(kf, *g, "previous-start", NULL);
		sim->prev_rx = g_key_file_get_uint64(kf, *g, "previous-received", NULL);
		sim->prev_tx = g_key_file_get_uint64(kf, *g, "previous-sent", NULL);
		sim->warned = g_key_file_get_boolean(kf, *g, "warned", NULL);
		sim->cut = g_key_file_get_boolean(kf, *g, "limit-reached", NULL);
		sim->paused_connection = g_key_file_get_string(kf, *g, "paused-connection", NULL);
		sim->paused_device = g_key_file_get_string(kf, *g, "paused-device", NULL);
		if (!sim->paused_connection || !sim->paused_device) {
			g_clear_pointer(&sim->paused_connection, g_free);
			g_clear_pointer(&sim->paused_device, g_free);
		}
	}
	/* The last readings count only in the boot they were taken in: the counters start anew */
	boot = g_key_file_get_string(kf, "counters", "boot-id", NULL);
	if (boot && !g_strcmp0(boot, self.boot_id)) {
		g_auto(GStrv) keys = g_key_file_get_keys(kf, "counters", NULL, NULL);

		for (char **k = keys; k && *k; k++) {
			g_autofree char *value = NULL;
			guint64 pair[2];

			if (!strcmp(*k, "boot-id"))
				continue;
			value = g_key_file_get_string(kf, "counters", *k, NULL);
			if (parse_pair(value, pair))
				g_hash_table_replace(self.counters, g_strdup(*k), g_memdup2(pair, sizeof pair));
		}
	}
}

static void save_state(void)
{
	g_autoptr(GKeyFile) kf = g_key_file_new();
	g_autoptr(GError) error = NULL;
	GHashTableIter it;
	gpointer key, value;

	g_hash_table_iter_init(&it, self.sims);
	while (g_hash_table_iter_next(&it, &key, &value)) {
		Sim *sim = value;
		const char *g = sim->key;

		g_key_file_set_integer(kf, g, "cycle-day", sim->cycle_day);
		g_key_file_set_uint64(kf, g, "warning", sim->warning);
		g_key_file_set_uint64(kf, g, "limit", sim->limit);
		g_key_file_set_int64(kf, g, "cycle-start", sim->cycle_start);
		g_key_file_set_uint64(kf, g, "received", sim->rx);
		g_key_file_set_uint64(kf, g, "sent", sim->tx);
		g_key_file_set_int64(kf, g, "previous-start", sim->prev_start);
		g_key_file_set_uint64(kf, g, "previous-received", sim->prev_rx);
		g_key_file_set_uint64(kf, g, "previous-sent", sim->prev_tx);
		g_key_file_set_boolean(kf, g, "warned", sim->warned);
		g_key_file_set_boolean(kf, g, "limit-reached", sim->cut);
		if (sim->paused_connection) {
			g_key_file_set_string(kf, g, "paused-connection", sim->paused_connection);
			g_key_file_set_string(kf, g, "paused-device", sim->paused_device);
		}
		if (g_hash_table_size(sim->apps)) {
			g_autofree char *group = g_strconcat(sim->key, " apps", NULL);
			GHashTableIter ait;
			gpointer name, pair;

			g_hash_table_iter_init(&ait, sim->apps);
			while (g_hash_table_iter_next(&ait, &name, &pair)) {
				g_autofree char *text = pair_text(pair);

				g_key_file_set_string(kf, group, name, text);
			}
		}
	}
	if (self.boot_id)
		g_key_file_set_string(kf, "counters", "boot-id", self.boot_id);
	g_hash_table_iter_init(&it, self.counters);
	while (g_hash_table_iter_next(&it, &key, &value)) {
		g_autofree char *text = pair_text(value);

		g_key_file_set_string(kf, "counters", key, text);
	}
	if (!g_key_file_save_to_file(kf, STATE_FILE, &error))
		g_warning("Cannot write %s: %s", STATE_FILE, error->message);
	self.dirty = FALSE;
	self.saved_at = monotonic_s();
}

/* ---- Mobile data on and off ---- */

/* connection.autoconnect of a saved connection, as Phosh's switch sets it */
static gboolean set_autoconnect(const char *connection, gboolean on, GError **error)
{
	g_autoptr(GVariant) reply = call(NM, connection, NM_SETTINGS_CONNECTION, "GetSettings", NULL,
					 "(a{sa{sv}})", error);
	g_autoptr(GVariant) settings = NULL, done = NULL;
	GVariantBuilder all;
	GVariantIter it;
	const char *group;
	GVariant *entries;

	if (!reply)
		return FALSE;
	settings = g_variant_get_child_value(reply, 0);
	g_variant_builder_init(&all, G_VARIANT_TYPE("a{sa{sv}}"));
	g_variant_iter_init(&it, settings);
	while (g_variant_iter_loop(&it, "{&s@a{sv}}", &group, &entries)) {
		GVariantBuilder one;
		GVariantIter eit;
		const char *name;
		GVariant *v;

		g_variant_builder_init(&one, G_VARIANT_TYPE("a{sv}"));
		g_variant_iter_init(&eit, entries);
		while (g_variant_iter_loop(&eit, "{&sv}", &name, &v))
			if (strcmp(group, "connection") || strcmp(name, "autoconnect"))
				g_variant_builder_add(&one, "{sv}", name, v);
		if (!strcmp(group, "connection"))
			g_variant_builder_add(&one, "{sv}", "autoconnect", g_variant_new_boolean(on));
		g_variant_builder_add(&all, "{sa{sv}}", group, &one);
	}
	done = call(NM, connection, NM_SETTINGS_CONNECTION, "Update2",
		    g_variant_new("(a{sa{sv}}u@a{sv})", &all, (guint32)NM_UPDATE2_TO_DISK,
				  g_variant_new_array(G_VARIANT_TYPE("{sv}"), NULL, 0)),
		    "(a{sv})", error);
	return done != NULL;
}

/* The limit is reached: pause mobile data on DEVICE, as Phosh's switch turns it off */
static void pause_data(Sim *sim, const char *device)
{
	g_autoptr(GError) error = NULL;
	g_autofree char *active = get_string(NM, device, NM_DEVICE, "ActiveConnection");
	g_autofree char *connection = NULL;
	g_autoptr(GVariant) done = NULL;

	if (!active || !strcmp(active, "/")) {
		g_warning("%s: limit reached, but %s carries no connection", sim->key, device);
		return;
	}
	connection = get_string(NM, active, NM_ACTIVE, "Connection");
	if (!connection) {
		g_warning("%s: limit reached, the connection of %s is unknown", sim->key, active);
		return;
	}
	/* First, or NetworkManager could bring it straight back */
	if (!set_autoconnect(connection, FALSE, &error)) {
		g_warning("%s: cannot switch autoconnect off: %s", sim->key, error->message);
		g_clear_error(&error);
	}
	done = call(NM, NM_PATH, NM, "DeactivateConnection", g_variant_new("(o)", active), NULL, &error);
	if (!done) {
		g_warning("%s: limit reached, cannot pause mobile data: %s", sim->key, error->message);
		return;
	}
	g_message("%s: data limit reached, mobile data paused", sim->key);
	g_free(sim->paused_connection);
	g_free(sim->paused_device);
	sim->paused_connection = g_steal_pointer(&connection);
	sim->paused_device = g_strdup(device);
}

static gboolean on_cycle_check(gpointer user_data);

/* While the limit holds data paused, look every hour whether a new period has begun */
static void update_cycle_check(void)
{
	GHashTableIter it;
	gpointer value;
	gboolean paused = FALSE;

	g_hash_table_iter_init(&it, self.sims);
	while (g_hash_table_iter_next(&it, NULL, &value))
		paused |= ((Sim *)value)->paused_connection != NULL;
	if (paused && !self.cycle_check_id)
		self.cycle_check_id = g_timeout_add_seconds(CYCLE_CHECK_S, on_cycle_check, NULL);
	else if (!paused && self.cycle_check_id)
		g_clear_handle_id(&self.cycle_check_id, g_source_remove);
}

/* Data the limit paused comes back: the connection as it was, on its device */
static void resume(Sim *sim, const char *why)
{
	g_autoptr(GError) error = NULL;
	g_autofree char *active = NULL;
	g_autoptr(GVariant) done = NULL;

	if (!sim->paused_connection)
		return;
	if (!set_autoconnect(sim->paused_connection, TRUE, &error)) {
		g_warning("%s: cannot switch autoconnect on: %s", sim->key, error->message);
		g_clear_error(&error);
	}
	/* Already back (Phosh's switch): nothing to activate */
	active = get_string(NM, sim->paused_device, NM_DEVICE, "ActiveConnection");
	if (!active || !strcmp(active, "/")) {
		done = call(NM, NM_PATH, NM, "ActivateConnection",
			    g_variant_new("(ooo)", sim->paused_connection, sim->paused_device, "/"), "(o)", &error);
		if (!done)
			g_warning("%s: cannot turn mobile data back on: %s", sim->key, error->message);
	}
	g_message("%s: mobile data on again (%s)", sim->key, why);
	g_clear_pointer(&sim->paused_connection, g_free);
	g_clear_pointer(&sim->paused_device, g_free);
	self.dirty = TRUE;
	update_cycle_check();
}

static void alert(Sim *sim, const char *kind, guint64 threshold)
{
	g_autoptr(GError) error = NULL;

	if (!g_dbus_connection_emit_signal(self.bus, NULL, OBJECT_PATH, INTERFACE, "Alert",
					   g_variant_new("(ssttx)", self.iccid ? self.iccid : "", kind,
							 sim->rx + sim->tx, threshold,
							 period_end(sim->cycle_start, sim->cycle_day)),
					   &error))
		g_warning("Cannot send the %s alert: %s", kind, error->message);
}

/* Warning and limit of the SIM that carries mobile data now */
static void check_thresholds(Sim *sim)
{
	guint64 used = sim->rx + sim->tx;

	if (!self.device || g_strcmp0(sim->key, self.sim))
		return;
	if (sim->warning && !sim->warned && used >= sim->warning) {
		sim->warned = TRUE;
		self.dirty = TRUE;
		g_message("%s: data warning, %" G_GUINT64_FORMAT " of %" G_GUINT64_FORMAT " bytes", sim->key, used,
			  sim->warning);
		alert(sim, "warning", sim->warning);
	}
	if (sim->limit && !sim->cut && used >= sim->limit) {
		sim->cut = TRUE;
		self.dirty = TRUE;
		pause_data(sim, self.device);
		alert(sim, "limit", sim->limit);
		update_cycle_check();
	}
}

/* ---- Counting ---- */

static gboolean read_counter(const char *iface, const char *name, guint64 *out)
{
	g_autofree char *path = g_build_filename(SYS_NET, iface, "statistics", name, NULL);
	g_autofree char *text = NULL;

	if (!g_file_get_contents(path, &text, NULL, NULL))
		return FALSE;
	return g_ascii_string_to_unsigned(g_strstrip(text), 10, 0, G_MAXUINT64, out, NULL);
}

/* What the counters of IFACE grew by since the last reading, which becomes the new one. A
 * counter lower than before: the interface was made anew, all of it is new. Not seen in this
 * boot yet: its counters started at 0 when it was made. */
static gboolean grown(const char *iface, guint64 *drx, guint64 *dtx)
{
	guint64 rx, tx, *last;

	if (!read_counter(iface, "rx_bytes", &rx) || !read_counter(iface, "tx_bytes", &tx))
		return FALSE;
	last = g_hash_table_lookup(self.counters, iface);
	if (!last) {
		last = g_new0(guint64, 2);
		g_hash_table_insert(self.counters, g_strdup(iface), last);
	}
	*drx = rx >= last[0] ? rx - last[0] : rx;
	*dtx = tx >= last[1] ? tx - last[1] : tx;
	last[0] = rx;
	last[1] = tx;
	return TRUE;
}

/* ---- Apps: cgroups and their names (as plinius-energy names them) ---- */

/* systemd's \xNN escapes in unit names */
static char *unescape_unit(const char *text)
{
	GString *out = g_string_new(NULL);
	gsize len = strlen(text);

	for (gsize i = 0; i < len; i++) {
		if (text[i] == '\\' && i + 3 < len && text[i + 1] == 'x' && g_ascii_isxdigit(text[i + 2]) &&
		    g_ascii_isxdigit(text[i + 3])) {
			g_string_append_c(out, g_ascii_xdigit_value(text[i + 2]) * 16 + g_ascii_xdigit_value(text[i + 3]));
			i += 3;
		} else {
			g_string_append_c(out, text[i]);
		}
	}
	return g_string_free(out, FALSE);
}

/* The part of TEXT between PREFIX and SUFFIX; for a scope without the "-<pid>" before the suffix */
static char *between(const char *text, const char *prefix, const char *suffix)
{
	const char *start, *end;

	if (!g_str_has_prefix(text, prefix) || !g_str_has_suffix(text, suffix))
		return NULL;
	start = text + strlen(prefix);
	end = text + strlen(text) - strlen(suffix);
	if (g_str_equal(suffix, ".scope")) {
		const char *digits = end;

		while (digits > start && g_ascii_isdigit(digits[-1]))
			digits--;
		if (digits == end || digits <= start + 1 || digits[-1] != '-')
			return NULL;
		end = digits - 1;
	}
	return end > start ? g_strndup(start, end - start) : NULL;
}

/* D-Bus activated apps: "dbus-:1.2-org.gnome.Settings@3.service" in the slice
 * "app-dbus-:1.2-org.gnome.Settings.slice"; the name after the bus address */
static char *dbus_app(const char *unit)
{
	g_autofree char *rest = between(unit, "dbus-:", ".service");
	const char *dash, *at;

	if (!rest)
		rest = between(unit, "app-dbus-:", ".slice");
	if (!rest || !(dash = strchr(rest, '-')) || dash[1] == '\0')
		return NULL;
	at = strrchr(dash, '@');
	return at ? (at > dash + 1 ? g_strndup(dash + 1, at - dash - 1) : NULL) : g_strdup(dash + 1);
}

static gboolean is_unit(const char *name)
{
	static const char *const suffixes[] = {".service", ".scope", ".slice", ".mount", ".socket", ".swap", NULL};

	for (const char *const *x = suffixes; *x; x++)
		if (g_str_has_suffix(name, *x))
			return TRUE;
	return FALSE;
}

/* What a cgroup (its path below CGROUP_ROOT) is in the list: an app by desktop id, a user or
 * system unit, Android, the kernel. A cgroup a service makes inside its unit counts for the unit. */
static char *cgroup_key(const char *rel)
{
	g_auto(GStrv) parts = NULL;
	g_autofree char *unit = NULL;
	char *id;
	int n;

	if (*rel == '\0')
		return g_strdup("kernel");
	if (g_str_has_prefix(rel, "lxc.payload.") || g_str_has_prefix(rel, "lxc.monitor."))
		return g_strdup("android");
	parts = g_strsplit(rel, "/", -1);
	for (n = g_strv_length(parts) - 1; n > 0 && !is_unit(parts[n]); n--)
		;
	unit = unescape_unit(parts[n]);
	if ((id = between(unit, "app-gnome-", ".scope")) || (id = between(unit, "app-flatpak-", ".scope")) ||
	    (id = dbus_app(unit)) || (id = between(unit, "app-", ".scope"))) {
		char *key = g_strconcat("app/", id, NULL);

		g_free(id);
		return key;
	}
	if (g_str_has_prefix(unit, "app-") && strchr(unit, '@') && g_str_has_suffix(unit, ".service")) {
		g_autofree char *app = g_strndup(unit + 4, strchr(unit, '@') - unit - 4);

		return g_strconcat("app/", app, NULL);
	}
	if (g_str_has_prefix(rel, "user.slice/")) {
		if (g_str_has_prefix(unit, "session-") && g_str_has_suffix(unit, ".scope"))
			return g_strdup("user/session.scope");
		if (g_str_equal(unit, "init.scope"))
			return g_strdup("user/systemd");
		return g_strconcat("user/", unit, NULL);
	}
	return g_strconcat("system/", unit, NULL);
}

/* Every cgroup below DIR (REL its path below the root) into self.cgroup_keys, by id (its inode
 * number on cgroup2), for the ids in WANTED */
static void walk_cgroups(const char *dir, const char *rel, GHashTable *wanted)
{
	g_autoptr(GDir) d = g_dir_open(dir, 0, NULL);
	struct stat st;
	const char *name;

	if (stat(dir, &st) == 0 && g_hash_table_contains(wanted, &(guint64){st.st_ino}))
		g_hash_table_replace(self.cgroup_keys, g_memdup2(&(guint64){st.st_ino}, sizeof(guint64)),
				     cgroup_key(rel));
	while (d && (name = g_dir_read_name(d))) {
		g_autofree char *path = g_build_filename(dir, name, NULL);
		g_autofree char *sub = *rel ? g_strconcat(rel, "/", name, NULL) : g_strdup(name);

		if (g_file_test(path, G_FILE_TEST_IS_DIR) && !g_file_test(path, G_FILE_TEST_IS_SYMLINK))
			walk_cgroups(path, sub, wanted);
	}
}

/* Keys of the state file: no brackets or "=", which a key file cannot hold */
static char *app_name(const char *key)
{
	return g_strcanon(g_strdup(key), G_CSET_A_2_Z G_CSET_a_2_z G_CSET_DIGITS "/._-@:+~\\ ", '_');
}

static void add_app(Sim *sim, const char *key, guint64 rx, guint64 tx)
{
	g_autofree char *name = NULL;
	guint64 *pair;

	if (!rx && !tx)
		return;
	name = app_name(key);
	pair = g_hash_table_lookup(sim->apps, name);
	if (!pair && g_hash_table_size(sim->apps) >= MAX_APPS && strcmp(name, "other")) {
		add_app(sim, "other", rx, tx);
		return;
	}
	if (!pair) {
		pair = g_new0(guint64, 2);
		g_hash_table_insert(sim->apps, g_steal_pointer(&name), pair);
	}
	pair[0] += rx;
	pair[1] += tx;
}

/* What each cgroup's sockets sent and received over mobile data since the last reading goes to
 * its app; returns the sum in ARX/ATX */
static void read_apps(Sim *sim, guint64 *arx, guint64 *atx)
{
	g_autoptr(GHashTable) seen = g_hash_table_new_full(g_int64_hash, g_int64_equal, g_free, NULL);
	g_autoptr(GArray) gone = g_array_new(FALSE, FALSE, sizeof(guint64));
	g_autoptr(GArray) ids = g_array_new(FALSE, FALSE, sizeof(guint64));
	g_autoptr(GArray) values = g_array_new(FALSE, FALSE, sizeof(struct du_bytes));
	__u64 key = 0, next;
	gboolean first = TRUE, unnamed = FALSE;
	GHashTableIter it;
	gpointer k;

	if (!self.bpf)
		return;
	while (bpf_map_get_next_key(self.usage_fd, first ? NULL : &key, &next) == 0) {
		struct du_bytes v;

		first = FALSE;
		key = next;
		if (bpf_map_lookup_elem(self.usage_fd, &key, &v) != 0)
			continue;
		g_array_append_val(ids, key);
		g_array_append_val(values, v);
		g_hash_table_add(seen, g_memdup2(&key, sizeof key));
		unnamed |= !g_hash_table_contains(self.cgroup_keys, &key);
	}
	/* New cgroups: named in one walk over the tree */
	if (unnamed)
		walk_cgroups(CGROUP_ROOT, "", seen);
	for (guint i = 0; i < ids->len; i++) {
		guint64 id = g_array_index(ids, guint64, i);
		struct du_bytes *v = &g_array_index(values, struct du_bytes, i);
		guint64 *last = g_hash_table_lookup(self.cgroup_last, &id), drx, dtx;
		const char *name = g_hash_table_lookup(self.cgroup_keys, &id);

		if (!last) {
			last = g_new0(guint64, 2);
			g_hash_table_insert(self.cgroup_last, g_memdup2(&id, sizeof id), last);
		}
		drx = v->rx >= last[0] ? v->rx - last[0] : v->rx;
		dtx = v->tx >= last[1] ? v->tx - last[1] : v->tx;
		last[0] = v->rx;
		last[1] = v->tx;
		if (!name) {
			/* Gone before it was named: its bytes are "other", its entry is not needed any more */
			g_hash_table_replace(self.cgroup_keys, g_memdup2(&id, sizeof id), g_strdup(""));
			g_array_append_val(gone, id);
			continue;
		}
		/* Android's own sockets live in its network namespace: counted on its interface */
		if (!*name || g_str_equal(name, "android"))
			continue;
		add_app(sim, name, drx, dtx);
		*arx += drx;
		*atx += dtx;
	}
	for (guint i = 0; i < gone->len; i++) {
		__u64 id = g_array_index(gone, guint64, i);

		bpf_map_delete_elem(self.usage_fd, &id);
		g_hash_table_remove(self.cgroup_last, &id);
	}
	/* cgroups no longer in the map: forgotten */
	g_hash_table_iter_init(&it, self.cgroup_keys);
	while (g_hash_table_iter_next(&it, &k, NULL))
		if (!g_hash_table_contains(seen, k))
			g_hash_table_iter_remove(&it);
	g_hash_table_iter_init(&it, self.cgroup_last);
	while (g_hash_table_iter_next(&it, &k, NULL))
		if (!g_hash_table_contains(seen, k))
			g_hash_table_iter_remove(&it);
}

/* Mobile data the primary connection? Only then forwarded traffic went through it */
static gboolean mobile_is_primary(void)
{
	g_autofree char *type = get_string(NM, NM_PATH, NM, "PrimaryConnectionType");

	return type && g_str_equal(type, "gsm");
}

/* The interface's growth DRX/DTX goes to its SIM, and to its apps */
static void attribute(Sim *sim, guint64 drx, guint64 dtx)
{
	guint64 arx = 0, atx = 0, frx[G_N_ELEMENTS(FORWARD_IFACES)], ftx[G_N_ELEMENTS(FORWARD_IFACES)];
	guint64 sum_rx = 0, sum_tx = 0, left_rx, left_tx;
	gboolean primary = mobile_is_primary();

	read_apps(sim, &arx, &atx);
	left_rx = drx > arx ? drx - arx : 0;
	left_tx = dtx > atx ? dtx - atx : 0;
	/* What the clients behind an interface sent (its rx) went out over mobile data (tx) */
	for (guint i = 0; i < G_N_ELEMENTS(FORWARD_IFACES); i++) {
		frx[i] = ftx[i] = 0;
		if (grown(FORWARD_IFACES[i].iface, &ftx[i], &frx[i]) && primary) {
			sum_rx += frx[i];
			sum_tx += ftx[i];
		} else {
			frx[i] = ftx[i] = 0;
		}
	}
	/* At most what the apps left, shared in proportion: traffic between the phone and its
	 * clients is no mobile data */
	if (sum_rx > left_rx)
		for (guint i = 0; i < G_N_ELEMENTS(FORWARD_IFACES); i++)
			frx[i] = (guint64)((double)frx[i] * left_rx / sum_rx);
	if (sum_tx > left_tx)
		for (guint i = 0; i < G_N_ELEMENTS(FORWARD_IFACES); i++)
			ftx[i] = (guint64)((double)ftx[i] * left_tx / sum_tx);
	for (guint i = 0; i < G_N_ELEMENTS(FORWARD_IFACES); i++) {
		add_app(sim, FORWARD_IFACES[i].key, frx[i], ftx[i]);
		left_rx -= MIN(frx[i], left_rx);
		left_tx -= MIN(ftx[i], left_tx);
	}
	add_app(sim, "other", left_rx, left_tx);
}

/* What the counters of mobile data's interface grew by goes to its SIM */
static void sample(void)
{
	guint64 drx, dtx;
	Sim *sim;

	if (!self.iface)
		return;
	if (!grown(self.iface, &drx, &dtx)) {
		g_debug("No counters for %s", self.iface);
		return;
	}
	sim = sim_get(self.sim);
	roll(sim);
	sim->rx += drx;
	sim->tx += dtx;
	if (drx || dtx) {
		self.dirty = TRUE;
		attribute(sim, drx, dtx);
	}
	check_thresholds(sim);
	if (self.dirty && monotonic_s() - self.saved_at >= SAVE_S)
		save_state();
}

static gboolean on_sample(gpointer user_data)
{
	sample();
	return G_SOURCE_CONTINUE;
}

static gboolean on_cycle_check(gpointer user_data)
{
	guint id = self.cycle_check_id;
	GHashTableIter it;
	gpointer value;
	gboolean paused = FALSE;

	/* This source decides about itself: a resume in roll() must not remove it */
	self.cycle_check_id = 0;
	g_hash_table_iter_init(&it, self.sims);
	while (g_hash_table_iter_next(&it, NULL, &value))
		roll(value);
	if (self.dirty)
		save_state();
	g_hash_table_iter_init(&it, self.sims);
	while (g_hash_table_iter_next(&it, NULL, &value))
		paused |= ((Sim *)value)->paused_connection != NULL;
	if (!paused || self.cycle_check_id)
		return G_SOURCE_REMOVE;
	self.cycle_check_id = id;
	return G_SOURCE_CONTINUE;
}

/* The modem device that carries mobile data: device, interface and the ICCID of its SIM */
static gboolean find_mobile(char **device, char **iface, char **iccid)
{
	g_autoptr(GError) error = NULL;
	g_autoptr(GVariant) reply = call(NM, NM_PATH, NM, "GetDevices", NULL, "(ao)", &error);
	g_autoptr(GVariantIter) it = NULL;
	const char *path;

	if (!reply) {
		g_debug("No devices: %s", error->message);
		return FALSE;
	}
	g_variant_get(reply, "(ao)", &it);
	while (g_variant_iter_next(it, "&o", &path)) {
		gpointer known;
		guint32 type = 0, state = 0;
		g_autofree char *ip = NULL, *modem = NULL, *sim = NULL;

		if (g_hash_table_lookup_extended(self.device_types, path, NULL, &known)) {
			type = GPOINTER_TO_UINT(known);
		} else if (get_uint(NM, path, NM_DEVICE, "DeviceType", &type)) {
			g_hash_table_insert(self.device_types, g_strdup(path), GUINT_TO_POINTER(type));
		}
		if (type != NM_DEVICE_TYPE_MODEM || !get_uint(NM, path, NM_DEVICE, "State", &state) ||
		    state != NM_DEVICE_STATE_ACTIVATED)
			continue;
		ip = get_string(NM, path, NM_DEVICE, "IpInterface");
		if (!ip || !*ip || strchr(ip, '/') || ip[0] == '.')
			continue;
		modem = get_string(NM, path, NM_DEVICE, "Udi");
		sim = modem ? get_string(MM, modem, MM_MODEM, "Sim") : NULL;
		*iccid = sim && strcmp(sim, "/") ? get_string(MM, sim, MM_SIM, "SimIdentifier") : NULL;
		*device = g_strdup(path);
		*iface = g_steal_pointer(&ip);
		return TRUE;
	}
	return FALSE;
}

/* ---- The BPF programs ---- */

/* Only the packets of mobile data's interface are counted: its index into the "mobile" map */
static void set_mobile_iface(const char *iface)
{
	g_autoptr(GArray) old = g_array_new(FALSE, FALSE, sizeof(__u32));
	g_autofree char *path = NULL, *text = NULL;
	__u32 key = 0, next;
	guint64 index;
	__u8 one = 1;

	if (!self.bpf)
		return;
	while (bpf_map_get_next_key(self.mobile_fd, old->len ? &key : NULL, &next) == 0) {
		key = next;
		g_array_append_val(old, key);
	}
	for (guint i = 0; i < old->len; i++)
		bpf_map_delete_elem(self.mobile_fd, &g_array_index(old, __u32, i));
	if (!iface)
		return;
	path = g_build_filename(SYS_NET, iface, "ifindex", NULL);
	if (!g_file_get_contents(path, &text, NULL, NULL) ||
	    !g_ascii_string_to_unsigned(g_strstrip(text), 10, 1, G_MAXUINT32, &index, NULL)) {
		g_warning("No interface index of %s, its apps are not counted", iface);
		return;
	}
	key = index;
	if (bpf_map_update_elem(self.mobile_fd, &key, &one, BPF_ANY) != 0)
		g_warning("Cannot count the apps on %s: %s", iface, g_strerror(errno));
}

static void link_free(gpointer link)
{
	bpf_link__destroy(link);
}

static void bpf_stop(void)
{
	g_ptr_array_set_size(self.links, 0);
	g_clear_pointer(&self.bpf, bpf_object__close);
}

/* Loads the programs and attaches them to the root cgroup. Without them mobile data is still
 * counted per SIM, only not per app. */
static void bpf_start(void)
{
	struct bpf_program *prog;
	int cgroup;

	self.bpf = bpf_object__open_file(BPF_FILE, NULL);
	if (!self.bpf) {
		g_warning("Cannot open %s: %s", BPF_FILE, g_strerror(errno));
		return;
	}
	if (bpf_object__load(self.bpf) != 0) {
		g_warning("Cannot load the BPF programs, no usage per app");
		bpf_stop();
		return;
	}
	self.mobile_fd = bpf_object__find_map_fd_by_name(self.bpf, "mobile");
	self.usage_fd = bpf_object__find_map_fd_by_name(self.bpf, "usage");
	cgroup = open(CGROUP_ROOT, O_RDONLY | O_DIRECTORY | O_CLOEXEC);
	if (self.mobile_fd < 0 || self.usage_fd < 0 || cgroup < 0) {
		g_warning("Cannot count per app: %s", cgroup < 0 ? g_strerror(errno) : "maps missing");
		if (cgroup >= 0)
			close(cgroup);
		bpf_stop();
		return;
	}
	bpf_object__for_each_program(prog, self.bpf) {
		struct bpf_link *link = bpf_program__attach_cgroup(prog, cgroup);

		if (!link) {
			g_warning("Cannot attach %s: %s", bpf_program__name(prog), g_strerror(errno));
			close(cgroup);
			bpf_stop();
			return;
		}
		g_ptr_array_add(self.links, link);
	}
	close(cgroup);
	g_message("Counting mobile data per app");
}

/* NetworkManager's devices changed: count up to now with what was, then follow */
static void refresh(void)
{
	g_autofree char *device = NULL, *iface = NULL, *iccid = NULL, *key = NULL;

	sample();
	if (find_mobile(&device, &iface, &iccid))
		key = sim_key(iccid);
	if (!g_strcmp0(iface, self.iface) && !g_strcmp0(key, self.sim) && !g_strcmp0(device, self.device))
		return;
	if (iface)
		g_message("Mobile data on %s, %s", iface, key);
	else if (self.iface)
		g_message("Mobile data off");
	g_free(self.iface);
	g_free(self.device);
	g_free(self.sim);
	g_free(self.iccid);
	self.iface = g_steal_pointer(&iface);
	self.device = g_steal_pointer(&device);
	self.sim = g_steal_pointer(&key);
	self.iccid = g_steal_pointer(&iccid);
	set_mobile_iface(self.iface);
	/* What the forwarding interfaces carried until now did not go over this connection */
	for (guint i = 0; self.iface && i < G_N_ELEMENTS(FORWARD_IFACES); i++) {
		guint64 drx, dtx;

		grown(FORWARD_IFACES[i].iface, &drx, &dtx);
	}
	if (self.iface && !self.sample_id)
		self.sample_id = g_timeout_add_seconds(SAMPLE_S, on_sample, NULL);
	else if (!self.iface && self.sample_id)
		g_clear_handle_id(&self.sample_id, g_source_remove);
	/* What came before the first reading: counted now, and the thresholds looked at */
	sample();
	if (self.dirty)
		save_state();
}

static void on_device_state(GDBusConnection *bus, const char *sender, const char *path, const char *iface,
			    const char *signal, GVariant *params, gpointer user_data)
{
	refresh();
}

static void on_nm_appeared(GDBusConnection *bus, const char *name, const char *owner, gpointer user_data)
{
	refresh();
}

static void on_nm_vanished(GDBusConnection *bus, const char *name, gpointer user_data)
{
	sample();
	g_clear_pointer(&self.iface, g_free);
	g_clear_pointer(&self.device, g_free);
	g_clear_pointer(&self.sim, g_free);
	g_clear_pointer(&self.iccid, g_free);
	g_hash_table_remove_all(self.device_types);
	g_clear_handle_id(&self.sample_id, g_source_remove);
	set_mobile_iface(NULL);
	if (self.dirty)
		save_state();
}

/* ---- Exported object ---- */

/* Who may change the plan or turn data back on: root, or the user in front of the unlocked phone */
static gboolean caller_allowed(const char *sender, GError **error)
{
	g_autoptr(GVariant) reply = call("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
					 "GetConnectionUnixUser", g_variant_new("(s)", sender), "(u)", error);
	g_autoptr(GVariant) session = NULL, user = NULL, locked = NULL;
	const char *path;
	guint32 uid, owner;

	if (!reply)
		return FALSE;
	g_variant_get(reply, "(u)", &uid);
	if (uid == 0)
		return TRUE;
	session = get_property("org.freedesktop.login1", "/org/freedesktop/login1/seat/seat0",
			       "org.freedesktop.login1.Seat", "ActiveSession");
	if (session && g_variant_is_of_type(session, G_VARIANT_TYPE("(so)"))) {
		g_variant_get(session, "(&s&o)", NULL, &path);
		user = get_property("org.freedesktop.login1", path, "org.freedesktop.login1.Session", "User");
		locked = get_property("org.freedesktop.login1", path, "org.freedesktop.login1.Session", "LockedHint");
	}
	if (user && g_variant_is_of_type(user, G_VARIANT_TYPE("(uo)")) && locked &&
	    g_variant_is_of_type(locked, G_VARIANT_TYPE_BOOLEAN)) {
		g_variant_get(user, "(uo)", &owner, NULL);
		if (owner == uid && !g_variant_get_boolean(locked))
			return TRUE;
	}
	g_set_error(error, G_DBUS_ERROR, G_DBUS_ERROR_ACCESS_DENIED,
		    "Only the user of the unlocked phone may change mobile data settings");
	return FALSE;
}

static gint by_total(gconstpointer a, gconstpointer b, gpointer apps)
{
	const guint64 *x = g_hash_table_lookup(apps, *(const char **)a), *y = g_hash_table_lookup(apps, *(const char **)b);
	guint64 tx = x[0] + x[1], ty = y[0] + y[1];

	return tx < ty ? 1 : tx > ty ? -1 : strcmp(*(const char **)a, *(const char **)b);
}

/* The apps of this period, the largest first: (key, received, sent) */
static GVariant *apps_variant(Sim *sim)
{
	g_autoptr(GPtrArray) keys = g_hash_table_get_keys_as_ptr_array(sim->apps);
	GVariantBuilder b;

	g_ptr_array_sort_with_data(keys, by_total, sim->apps);
	g_variant_builder_init(&b, G_VARIANT_TYPE("a(stt)"));
	for (guint i = 0; i < keys->len; i++) {
		guint64 *pair = g_hash_table_lookup(sim->apps, keys->pdata[i]);

		g_variant_builder_add(&b, "(stt)", keys->pdata[i], pair[0], pair[1]);
	}
	return g_variant_builder_end(&b);
}

static GVariant *usage_variant(Sim *sim)
{
	GVariantBuilder b;

	g_variant_builder_init(&b, G_VARIANT_TYPE("a{sv}"));
	g_variant_builder_add(&b, "{sv}", "cycle-day", g_variant_new_uint32(sim->cycle_day));
	g_variant_builder_add(&b, "{sv}", "cycle-start", g_variant_new_int64(sim->cycle_start));
	g_variant_builder_add(&b, "{sv}", "cycle-end", g_variant_new_int64(period_end(sim->cycle_start, sim->cycle_day)));
	g_variant_builder_add(&b, "{sv}", "received", g_variant_new_uint64(sim->rx));
	g_variant_builder_add(&b, "{sv}", "sent", g_variant_new_uint64(sim->tx));
	g_variant_builder_add(&b, "{sv}", "previous-start", g_variant_new_int64(sim->prev_start));
	g_variant_builder_add(&b, "{sv}", "previous-received", g_variant_new_uint64(sim->prev_rx));
	g_variant_builder_add(&b, "{sv}", "previous-sent", g_variant_new_uint64(sim->prev_tx));
	g_variant_builder_add(&b, "{sv}", "warning", g_variant_new_uint64(sim->warning));
	g_variant_builder_add(&b, "{sv}", "limit", g_variant_new_uint64(sim->limit));
	g_variant_builder_add(&b, "{sv}", "limit-reached", g_variant_new_boolean(sim->cut));
	g_variant_builder_add(&b, "{sv}", "paused", g_variant_new_boolean(sim->paused_connection != NULL));
	g_variant_builder_add(&b, "{sv}", "active", g_variant_new_boolean(!g_strcmp0(sim->key, self.sim)));
	g_variant_builder_add(&b, "{sv}", "apps", apps_variant(sim));
	return g_variant_new("(@a{sv})", g_variant_builder_end(&b));
}

static void on_method_call(GDBusConnection *bus, const char *sender, const char *path, const char *iface,
			   const char *method, GVariant *params, GDBusMethodInvocation *inv, gpointer user_data)
{
	g_autoptr(GError) error = NULL;
	g_autofree char *key = NULL;
	const char *iccid;
	Sim *sim;

	g_variant_get_child(params, 0, "&s", &iccid);
	key = sim_key(iccid);
	if (g_str_equal(method, "GetUsage")) {
		/* Up to now, for the SIM that carries data */
		if (!g_strcmp0(key, self.sim))
			sample();
		sim = sim_get(key);
		roll(sim);
		g_dbus_method_invocation_return_value(inv, usage_variant(sim));
	} else if (!caller_allowed(g_dbus_method_invocation_get_sender(inv), &error)) {
		g_dbus_method_invocation_return_gerror(inv, error);
		return;
	} else if (g_str_equal(method, "SetPlan")) {
		guint32 day;
		guint64 warning, limit, used;

		g_variant_get(params, "(&sutt)", NULL, &day, &warning, &limit);
		if (day < 1 || day > 31) {
			g_dbus_method_invocation_return_error(inv, G_DBUS_ERROR, G_DBUS_ERROR_INVALID_ARGS,
							      "The cycle day is 1 to 31, not %u", day);
			return;
		}
		if (!g_strcmp0(key, self.sim))
			sample();
		sim = sim_get(key);
		roll(sim);
		if (sim->cycle_day != day) {
			sim->cycle_day = day;
			/* The same totals, in the period the new day gives */
			sim->cycle_start = period_start(now_s(), day);
		}
		sim->warning = warning;
		sim->limit = limit;
		used = sim->rx + sim->tx;
		/* Thresholds above what is used count again; data the old limit paused comes back */
		if (!warning || used < warning)
			sim->warned = FALSE;
		if (!limit || used < limit) {
			sim->cut = FALSE;
			resume(sim, "limit raised");
		}
		g_message("%s: cycle day %u, warning %" G_GUINT64_FORMAT ", limit %" G_GUINT64_FORMAT, sim->key, day,
			  warning, limit);
		self.dirty = TRUE;
		check_thresholds(sim);
		save_state();
		g_dbus_method_invocation_return_value(inv, g_variant_new("()"));
	} else if (g_str_equal(method, "Resume")) {
		sim = sim_get(key);
		if (!sim->paused_connection) {
			g_dbus_method_invocation_return_error(inv, G_DBUS_ERROR, G_DBUS_ERROR_FAILED,
							      "Mobile data of this SIM is not paused by its limit");
			return;
		}
		resume(sim, "asked for");
		save_state();
		g_dbus_method_invocation_return_value(inv, g_variant_new("()"));
	}
}

static const char introspection[] =
	"<node>"
	" <interface name='" INTERFACE "'>"
	"  <method name='GetUsage'><arg name='sim' type='s' direction='in'/>"
	"   <arg name='usage' type='a{sv}' direction='out'/></method>"
	"  <method name='SetPlan'><arg name='sim' type='s' direction='in'/>"
	"   <arg name='cycle_day' type='u' direction='in'/><arg name='warning' type='t' direction='in'/>"
	"   <arg name='limit' type='t' direction='in'/></method>"
	"  <method name='Resume'><arg name='sim' type='s' direction='in'/></method>"
	"  <signal name='Alert'><arg name='sim' type='s'/><arg name='kind' type='s'/><arg name='used' type='t'/>"
	"   <arg name='threshold' type='t'/><arg name='period_end' type='x'/></signal>"
	" </interface>"
	"</node>";

static const GDBusInterfaceVTable vtable = {on_method_call, NULL, NULL, {0}};

static void on_name_lost(GDBusConnection *bus, const char *name, gpointer user_data)
{
	g_warning("Lost the bus name %s", name);
	g_main_loop_quit(self.loop);
}

static gboolean on_signal(gpointer user_data)
{
	g_main_loop_quit(self.loop);
	return G_SOURCE_REMOVE;
}

int main(int argc, char **argv)
{
	g_autoptr(GError) error = NULL;
	GDBusNodeInfo *info;

	if (argc > 1) {
		g_printerr("Usage: %s\n", argv[0]);
		return 2;
	}
	self.sims = g_hash_table_new_full(g_str_hash, g_str_equal, NULL, sim_free);
	self.counters = g_hash_table_new_full(g_str_hash, g_str_equal, g_free, g_free);
	self.device_types = g_hash_table_new_full(g_str_hash, g_str_equal, g_free, NULL);
	self.cgroup_last = g_hash_table_new_full(g_int64_hash, g_int64_equal, g_free, g_free);
	self.cgroup_keys = g_hash_table_new_full(g_int64_hash, g_int64_equal, g_free, g_free);
	self.links = g_ptr_array_new_with_free_func(link_free);
	if (g_file_get_contents(BOOT_ID, &self.boot_id, NULL, NULL))
		g_strstrip(self.boot_id);
	load_state();
	self.saved_at = monotonic_s();
	bpf_start();

	self.bus = g_bus_get_sync(G_BUS_TYPE_SYSTEM, NULL, &error);
	if (!self.bus) {
		g_warning("No system bus: %s", error->message);
		return 1;
	}
	info = g_dbus_node_info_new_for_xml(introspection, NULL);
	g_dbus_connection_register_object(self.bus, OBJECT_PATH, info->interfaces[0], &vtable, NULL, NULL, NULL);
	g_dbus_node_info_unref(info);

	g_dbus_connection_signal_subscribe(self.bus, NM, NM_DEVICE, "StateChanged", NULL, NULL,
					   G_DBUS_SIGNAL_FLAGS_NONE, on_device_state, NULL, NULL);
	g_bus_watch_name_on_connection(self.bus, NM, G_BUS_NAME_WATCHER_FLAGS_NONE, on_nm_appeared, on_nm_vanished,
				       NULL, NULL);
	g_bus_own_name_on_connection(self.bus, BUS_NAME, G_BUS_NAME_OWNER_FLAGS_NONE, NULL, on_name_lost, NULL,
				     NULL);
	update_cycle_check();

	self.loop = g_main_loop_new(NULL, FALSE);
	g_unix_signal_add(SIGTERM, on_signal, NULL);
	g_unix_signal_add(SIGINT, on_signal, NULL);
	g_main_loop_run(self.loop);

	/* The last bytes, and everything to disk */
	sample();
	save_state();
	g_dbus_connection_flush_sync(self.bus, NULL, NULL);
	g_hash_table_destroy(self.sims);
	g_hash_table_destroy(self.counters);
	g_hash_table_destroy(self.device_types);
	g_hash_table_destroy(self.cgroup_last);
	g_hash_table_destroy(self.cgroup_keys);
	/* The programs end with their links */
	bpf_stop();
	g_ptr_array_unref(self.links);
	return 0;
}

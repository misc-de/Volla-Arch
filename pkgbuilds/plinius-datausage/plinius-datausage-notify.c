// SPDX-License-Identifier: MIT
// plinius-datausage-notify: shows in the session what plinius-datausage reports on the system
// bus (signal Alert): the data warning, and that the data limit paused mobile data, with "Turn On
// Again" (Resume). Tapping a notification opens Settings on Mobile Network.
#include <gio/gio.h>
#include <glib-unix.h>
#include <glib/gi18n.h>
#include <locale.h>

#define GETTEXT_DOMAIN "plinius-datausage"

#define DU_NAME "org.plinius.DataUsage"
#define DU_PATH "/org/plinius/DataUsage"
#define DU_INTERFACE "org.plinius.DataUsage"

#define NOTIFY_NAME "org.freedesktop.Notifications"
#define NOTIFY_PATH "/org/freedesktop/Notifications"
#define NOTIFY_INTERFACE "org.freedesktop.Notifications"

#define SETTINGS_NAME "org.gnome.Settings"
#define SETTINGS_PATH "/org/gnome/Settings"

static struct {
	GMainLoop *loop;
	GDBusConnection *system, *session;
	guint32 warning_id, limit_id; /* the notifications shown, 0 if none */
	char *limit_sim;	      /* the SIM whose data the limit paused */
} self;

static guint32 notify(guint32 replaces, const char *icon, const char *title, const char *body,
		      const char *const *actions)
{
	g_autoptr(GVariant) reply = NULL;
	g_autoptr(GError) error = NULL;
	GVariantBuilder hints;
	guint32 id = 0;

	g_variant_builder_init(&hints, G_VARIANT_TYPE("a{sv}"));
	/* Shown as coming from Settings: on a tap Phosh brings its window to the front */
	g_variant_builder_add(&hints, "{sv}", "desktop-entry", g_variant_new_string("org.gnome.Settings"));
	g_variant_builder_add(&hints, "{sv}", "category", g_variant_new_string("network"));
	g_variant_builder_add(&hints, "{sv}", "urgency", g_variant_new_byte(1));
	reply = g_dbus_connection_call_sync(self.session, NOTIFY_NAME, NOTIFY_PATH, NOTIFY_INTERFACE, "Notify",
					    g_variant_new("(susss^asa{sv}i)",
							  /* Translators: who the notification is from */
							  _("Mobile Network"), replaces, icon, title, body, actions,
							  &hints, -1),
					    G_VARIANT_TYPE("(u)"), G_DBUS_CALL_FLAGS_NONE, 2000, NULL, &error);
	if (!reply) {
		g_warning("Cannot show the notification: %s", error->message);
		return 0;
	}
	g_variant_get(reply, "(u)", &id);
	return id;
}

static void on_alert(GDBusConnection *connection, const char *sender, const char *path, const char *iface,
		     const char *signal_name, GVariant *params, gpointer user_data)
{
	const char *sim, *kind;
	guint64 used, threshold;
	gint64 end;
	g_autofree char *amount = NULL, *body = NULL, *date = NULL;
	g_autoptr(GDateTime) until = NULL;

	if (!g_variant_is_of_type(params, G_VARIANT_TYPE("(ssttx)")))
		return;
	g_variant_get(params, "(&s&sttx)", &sim, &kind, &used, &threshold, &end);
	if (g_str_equal(kind, "warning")) {
		amount = g_format_size(used);
		/* Translators: %s is an amount of data, e.g. "2.0 GB" */
		body = g_strdup_printf(_("%s of mobile data used in this billing period."), amount);
		self.warning_id = notify(self.warning_id, "network-cellular-connected-symbolic", _("Data Warning"), body,
					 (const char *const[]){"default", _("Mobile Network"), NULL});
	} else if (g_str_equal(kind, "limit")) {
		amount = g_format_size(threshold);
		until = g_date_time_new_from_unix_local(end);
		date = until ? g_date_time_format(until, "%x") : g_strdup("");
		/* Translators: the first %s is the data limit, e.g. "5.0 GB", the second a date */
		body = g_strdup_printf(_("The data limit of %s is reached. Mobile data stays off until %s."), amount,
				       date);
		self.limit_id = notify(self.limit_id, "network-cellular-disabled-symbolic", _("Mobile Data Paused"),
				       body,
				       (const char *const[]){"default", _("Mobile Network"), "resume",
							     _("Turn On Again"), NULL});
		g_free(self.limit_sim);
		self.limit_sim = g_strdup(sim);
	}
}

static void on_resumed(GObject *source, GAsyncResult *result, gpointer user_data)
{
	g_autoptr(GError) error = NULL;
	g_autoptr(GVariant) reply = g_dbus_connection_call_finish(G_DBUS_CONNECTION(source), result, &error);

	if (!reply)
		g_warning("Cannot turn mobile data back on: %s", error->message);
}

/* Settings on its Mobile Network panel (D-Bus activation starts it if it is not running) */
static void open_panel(void)
{
	GVariantBuilder panels;

	g_variant_builder_init(&panels, G_VARIANT_TYPE("av"));
	g_variant_builder_add(&panels, "v", g_variant_new("(s@av)", "wwan", g_variant_new_array(G_VARIANT_TYPE_VARIANT, NULL, 0)));
	g_dbus_connection_call(self.session, SETTINGS_NAME, SETTINGS_PATH, "org.freedesktop.Application",
			       "ActivateAction",
			       g_variant_new("(sav@a{sv})", "launch-panel", &panels,
					     g_variant_new_array(G_VARIANT_TYPE("{sv}"), NULL, 0)),
			       NULL, G_DBUS_CALL_FLAGS_NONE, 30000, NULL, NULL, NULL);
}

static void on_notify_signal(GDBusConnection *connection, const char *sender, const char *path, const char *iface,
			     const char *signal_name, GVariant *params, gpointer user_data)
{
	guint32 id = 0;
	const char *action = NULL;

	if (g_str_equal(signal_name, "ActionInvoked") && g_variant_is_of_type(params, G_VARIANT_TYPE("(us)"))) {
		g_variant_get(params, "(u&s)", &id, &action);
		if (!id || (id != self.warning_id && id != self.limit_id))
			return;
		if (g_str_equal(action, "resume") && id == self.limit_id && self.limit_sim)
			g_dbus_connection_call(self.system, DU_NAME, DU_PATH, DU_INTERFACE, "Resume",
					       g_variant_new("(s)", self.limit_sim), NULL, G_DBUS_CALL_FLAGS_NONE,
					       30000, NULL, on_resumed, NULL);
		else if (g_str_equal(action, "default"))
			open_panel();
	} else if (g_str_equal(signal_name, "NotificationClosed") &&
		   g_variant_is_of_type(params, G_VARIANT_TYPE("(uu)"))) {
		g_variant_get(params, "(uu)", &id, NULL);
		if (id && id == self.warning_id)
			self.warning_id = 0;
		if (id && id == self.limit_id)
			self.limit_id = 0;
	}
}

static gboolean on_signal(gpointer user_data)
{
	g_main_loop_quit(self.loop);
	return G_SOURCE_REMOVE;
}

int main(void)
{
	g_autoptr(GError) error = NULL;

	setlocale(LC_ALL, "");
	textdomain(GETTEXT_DOMAIN);
	bind_textdomain_codeset(GETTEXT_DOMAIN, "UTF-8");

	self.session = g_bus_get_sync(G_BUS_TYPE_SESSION, NULL, &error);
	if (!self.session) {
		g_warning("No session bus: %s", error->message);
		return 1;
	}
	self.system = g_bus_get_sync(G_BUS_TYPE_SYSTEM, NULL, &error);
	if (!self.system) {
		g_warning("No system bus: %s", error->message);
		return 1;
	}
	g_dbus_connection_signal_subscribe(self.system, DU_NAME, DU_INTERFACE, "Alert", DU_PATH, NULL,
					   G_DBUS_SIGNAL_FLAGS_NONE, on_alert, NULL, NULL);
	g_dbus_connection_signal_subscribe(self.session, NOTIFY_NAME, NOTIFY_INTERFACE, NULL, NOTIFY_PATH, NULL,
					   G_DBUS_SIGNAL_FLAGS_NONE, on_notify_signal, NULL, NULL);

	self.loop = g_main_loop_new(NULL, FALSE);
	g_unix_signal_add(SIGTERM, on_signal, NULL);
	g_unix_signal_add(SIGINT, on_signal, NULL);
	g_main_loop_run(self.loop);
	g_dbus_connection_flush_sync(self.session, NULL, NULL);
	return 0;
}

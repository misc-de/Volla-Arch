// SPDX-License-Identifier: MIT
// plinius-appaccess-agent: the question in the session when plinius-appaccessd refused an app a
// camera, a security key, the network or the microphone because its policy is "ask". Three buttons: Allow Once
// (until the app is closed), Always Allow, Don't Allow (no more questions). The refused attempt
// itself stays refused: the app has to try again, the body says so. Without an answer nothing
// changes and the next attempt asks again (at most every 20 s).
// The question is Phosh's access dialog, the same as the portals' questions (phosh-plinius 0109:
// org.freedesktop.impl.portal.Access on mobi.phosh.Shell.Portal) with the app's name and icon
// from its desktop file; "plinius-once" keeps Phosh away from the permission store, the button
// comes back in "plinius-choice". One dialog at a time: a question that comes while one is open
// waits for it, the same question again (app and resource) is not asked twice. Without Phosh's
// dialog (not running, or busy with a question of a portal) it is a notification with the
// three buttons instead; it names the app that asked (desktop-entry): Phosh shows its name and
// icon and, on a button, brings that app up again, where the user tries once more.
// "Always Allow" and "Don't Allow" set the app's policy, which holds for every account on the
// phone; plinius-appaccessd takes that only from an administrator (group wheel). In the session
// of any other account the question offers Allow Once and Don't Allow, and Don't Allow only
// closes it: the next attempt asks again (attack review 2026-11-18, L15).
//
// Refusals of the phone's own cameras: those reach the apps through the camera portal
// (xdg-desktop-portal) and PipeWire, which decide themselves, so plinius-appaccessd never sees
// them refused. The agent watches its session bus as a monitor (org.freedesktop.DBus.Monitoring,
// open to every user on their own session bus): an app's AccessCamera call and the Response
// signal of that request, sent to the app on
// /org/freedesktop/portal/desktop/request/<sender, ':' dropped, '.' as '_'>/<handle_token>.
// A response other than 0 (1: the user said no, 2: the permission store said no) is counted
// for the app of the calling process as a refused attempt (CountRefused). Not seen: a native
// app that asks PipeWire directly and gets no camera node from the WirePlumber hook. Without
// the monitor the questions work as before and nothing of the portal is counted.
//
// The microphone: WirePlumber's hook (find-plinius-microphone-access.lua) reports every new
// recording of an app in its state file ~/.local/state/wireplumber/plinius-appaccess-microphone,
// "<serial of the stream> = used|refused <pid> <app>" (pid 0 and app "-" when not known), the
// last few. The agent passes each new one on (CountAttempt): plinius-appaccessd counts it and,
// for a refusal of an app that asks, sends the AccessDenied that brings the question here.
//
// SMS and calls: ofono2mm waits with the SMS, the call or the USSD request until the user has
// answered (plinius-appaccessd's Ask). The agent registers with the daemon (RegisterAgent, again
// whenever the daemon comes back), which sends it the questions of its account alone (Question)
// and takes back one it decided without it (QuestionClosed: no answer in 60 s). The question is
// Phosh's dialog again, with the number: Allow Once (for that process, until it ends), Always
// Allow (only for an app the daemon knows by its desktop file, and only for an administrator),
// Don't Allow; swiped away, or the notification closed, is Don't Allow. The app's name comes from
// its desktop file in /usr/share/applications (translated), never from the user's own data
// directories, where any program may put one; a program without an app is named by its path.
// While the phone is locked (logind's LockedHint of the session in front, or that session is not
// this user's) nobody can answer: Don't Allow at once, and a notification says what was blocked.
#include <gio/gdesktopappinfo.h>
#include <grp.h>
#include <gio/gio.h>
#include <glib-unix.h>
#include <glib/gi18n.h>
#include <locale.h>
#include <unistd.h>

#define GETTEXT_DOMAIN "plinius-appaccess"

/* The desktop files that name an app of a question (root's, as the daemon's) */
#ifndef AA_SYSTEM_APPS
#define AA_SYSTEM_APPS "/usr/share/applications"
#endif

#define LOGIN_NAME "org.freedesktop.login1"
#define LOGIN_SEAT "/org/freedesktop/login1/seat/seat0"

#define AA_NAME "org.plinius.AppAccess1"
#define AA_PATH "/org/plinius/AppAccess1"
#define AA_INTERFACE "org.plinius.AppAccess1"

#define PERM_STORE_NAME "org.freedesktop.impl.portal.PermissionStore"
#define PERM_STORE_PATH "/org/freedesktop/impl/portal/PermissionStore"
#define PERM_STORE_INTERFACE "org.freedesktop.impl.portal.PermissionStore"

#define NOTIFY_NAME "org.freedesktop.Notifications"
#define NOTIFY_PATH "/org/freedesktop/Notifications"
#define NOTIFY_INTERFACE "org.freedesktop.Notifications"

#define DIALOG_NAME "mobi.phosh.Shell.Portal"
#define DIALOG_PATH "/org/freedesktop/portal/desktop"
#define DIALOG_INTERFACE "org.freedesktop.impl.portal.Access"
/* The request handle of each dialog: an object Phosh exports while it is open */
#define DIALOG_HANDLE "/org/plinius/AppAccessAgent/dialog/"

#define DBUS_NAME "org.freedesktop.DBus"
#define DBUS_PATH "/org/freedesktop/DBus"

#define DIALOG_REQUEST_INTERFACE "org.freedesktop.impl.portal.Request"

#define PORTAL_CAMERA_INTERFACE "org.freedesktop.portal.Camera"
#define PORTAL_REQUEST_INTERFACE "org.freedesktop.portal.Request"
#define PORTAL_REQUEST_PREFIX "/org/freedesktop/portal/desktop/request/"
/* A request the portal has not answered by then is forgotten */
#define REQUEST_MAX_AGE (10 * 60 * G_USEC_PER_SEC)

/* WirePlumber's state file of the microphone hook (below the user's state directory), its group */
#define MIC_REPORTS "plinius-appaccess-microphone"

enum { POLICY_ASK = 0, POLICY_ALLOW = 1, POLICY_DENY = 2 };

/* The answers to the daemon's Question (Answer) */
enum { CHOICE_DENY = 0, CHOICE_ONCE = 1, CHOICE_ALWAYS = 2 };

typedef struct {
	char *app;
	char *resource;
	/* A question of the daemon (an SMS or a call that waits for the answer), else 0: an app was
	 * refused and may try again */
	guint32 id;
	char *name;	    /* the app's name or the program's path */
	char *icon;	    /* "" none */
	char *detail;	    /* the number, or "USSD " and the request */
	gboolean persistent; /* an app the daemon knows: Always Allow can be answered */
	char *handle;	    /* the dialog's request handle while it shows */
	gboolean closed;    /* the daemon took it back: no answer any more */
} Question;

/* An app's AccessCamera call the portal has not answered yet (reference counted: GRcBox) */
typedef struct {
	char *sender;     /* the app's unique name */
	char *path;       /* the request's object path, NULL if the app gave no handle_token */
	char *prefix;     /* the object paths of all the app's requests start with it */
	gint64 since;     /* monotonic */
	guint32 pid;      /* the app's process, 0 until the bus said (or if it could not) */
	gboolean looking; /* the bus has not answered yet */
	gboolean refused; /* refused before the bus answered: counted with the answer */
} Request;

/* A message the monitor saw, for the main thread */
typedef struct {
	gboolean call; /* AccessCamera, else a Response signal */
	char *peer;    /* the app: the call's sender, the signal's destination */
	char *path;
	GVariant *body;
} Seen;

static struct {
	GMainLoop *loop;
	GDBusConnection *system;
	GDBusConnection *session;
	GDBusConnection *monitor; /* the session bus once more, as a monitor; NULL without */
	GHashTable *questions;    /* notification id -> Question */
	Question *dialog;         /* the question in Phosh's dialog, NULL while none is open */
	GQueue waiting;           /* Question, asked while the dialog was open */
	guint dialogs;            /* dialogs opened, for their handles */
	GPtrArray *requests;      /* Request, oldest first */
	char *mic_file;           /* the hook's reports */
	GFileMonitor *mic_monitor;
	GHashTable *mic_seen;     /* the reports passed on already (their keys) */
} self;

static Question *question_new(const char *app, const char *resource)
{
	Question *q = g_new0(Question, 1);

	q->app = g_strdup(app);
	q->resource = g_strdup(resource);
	return q;
}

static void question_free(Question *q)
{
	g_free(q->app);
	g_free(q->resource);
	g_free(q->name);
	g_free(q->icon);
	g_free(q->detail);
	g_free(q->handle);
	g_free(q);
}

static Question *question_dup(const Question *q)
{
	Question *c = question_new(q->app, q->resource);

	c->id = q->id;
	c->name = g_strdup(q->name);
	c->icon = g_strdup(q->icon);
	c->detail = g_strdup(q->detail);
	c->persistent = q->persistent;
	return c;
}

/* The same refusal: an app and a resource (a question of the daemon is always one of its own) */
static gboolean question_is(const Question *q, const char *app, const char *resource)
{
	return q->id == 0 && g_str_equal(q->app, app) && g_str_equal(q->resource, resource);
}

/* The app's name as its desktop file has it, else its id; @has_desktop: there is a desktop file */
static char *app_name(const char *app, gboolean *has_desktop)
{
	g_autofree char *desktop = g_strconcat(app, ".desktop", NULL);
	g_autoptr(GDesktopAppInfo) info = g_desktop_app_info_new(desktop);

	*has_desktop = info != NULL;
	return g_strdup(info ? g_app_info_get_display_name(G_APP_INFO(info)) : app);
}

/* The app's icon as its desktop file names it (a name or a file), NULL without one */
static char *app_icon(const char *app)
{
	g_autofree char *desktop = g_strconcat(app, ".desktop", NULL);
	g_autoptr(GDesktopAppInfo) info = g_desktop_app_info_new(desktop);
	GIcon *icon = info ? g_app_info_get_icon(G_APP_INFO(info)) : NULL;

	return icon ? g_icon_to_string(icon) : NULL;
}

static char *title_for(const char *resource, const char *name)
{
	if (g_str_equal(resource, "camera"))
		/* TRANSLATORS: %s is the name of an app */
		return g_strdup_printf(_("%s wants to use a camera"), name);
	if (g_str_equal(resource, "security-key"))
		/* TRANSLATORS: %s is the name of an app */
		return g_strdup_printf(_("%s wants to use a FIDO key"), name);
	if (g_str_equal(resource, "microphone"))
		/* TRANSLATORS: %s is the name of an app */
		return g_strdup_printf(_("%s wants to use the microphone"), name);
	/* TRANSLATORS: %s is the name of an app */
	return g_strdup_printf(_("%s wants to use the network"), name);
}

static const char *icon_for(const char *resource)
{
	if (g_str_equal(resource, "camera"))
		return "camera-web-symbolic";
	if (g_str_equal(resource, "security-key"))
		return "security-high-symbolic";
	if (g_str_equal(resource, "microphone"))
		return "audio-input-microphone-symbolic";
	if (g_str_equal(resource, "sms"))
		return "mail-message-new-symbolic";
	if (g_str_equal(resource, "call"))
		return "call-start-symbolic";
	return "network-workgroup-symbolic";
}

/* ----- SMS and calls: the daemon's questions ----- */

static gboolean is_sms(const Question *q)
{
	return g_str_equal(q->resource, "sms");
}

static gboolean is_ussd(const Question *q)
{
	return !is_sms(q) && g_str_has_prefix(q->detail, "USSD ");
}

static const char *ask_title(const Question *q)
{
	if (is_sms(q))
		return _("Send SMS?");
	if (is_ussd(q))
		return _("Send Request?");
	return _("Place Call?");
}

static char *ask_body(const Question *q)
{
	if (is_sms(q))
		/* TRANSLATORS: the name of an app (or a program's path), then a phone number */
		return g_strdup_printf(_("%s wants to send an SMS to %s."), q->name, q->detail);
	if (is_ussd(q))
		/* TRANSLATORS: the name of an app (or a program's path), then a request such as *100# */
		return g_strdup_printf(_("%s wants to send the request %s to your mobile network."), q->name,
				       q->detail + strlen("USSD "));
	/* TRANSLATORS: the name of an app (or a program's path), then a phone number */
	return g_strdup_printf(_("%s wants to call %s."), q->name, q->detail);
}

static const char *locked_title(const Question *q)
{
	if (is_sms(q))
		return _("SMS Blocked");
	if (is_ussd(q))
		return _("Request Blocked");
	return _("Call Blocked");
}

static char *locked_body(const Question *q)
{
	if (is_sms(q))
		/* TRANSLATORS: the name of an app (or a program's path), then a phone number */
		return g_strdup_printf(_("%s tried to send an SMS to %s while the phone was locked."), q->name,
				       q->detail);
	if (is_ussd(q))
		/* TRANSLATORS: the name of an app (or a program's path), then a request such as *100# */
		return g_strdup_printf(_("%s tried to send the request %s to your mobile network while the phone "
					 "was locked."),
				       q->name, q->detail + strlen("USSD "));
	/* TRANSLATORS: the name of an app (or a program's path), then a phone number */
	return g_strdup_printf(_("%s tried to call %s while the phone was locked."), q->name, q->detail);
}

/* The app's name in the user's language from its desktop file among root's, NULL without one */
static char *system_app_name(const char *app)
{
	g_autofree char *path = g_strconcat(AA_SYSTEM_APPS "/", app, ".desktop", NULL);
	g_autoptr(GKeyFile) kf = g_key_file_new();

	if (!g_key_file_load_from_file(kf, path, G_KEY_FILE_NONE, NULL))
		return NULL;
	return g_key_file_get_locale_string(kf, G_KEY_FILE_DESKTOP_GROUP, G_KEY_FILE_DESKTOP_KEY_NAME, NULL, NULL);
}

static GVariant *login_property(const char *path, const char *iface, const char *property)
{
	g_autoptr(GVariant) reply = NULL;
	GVariant *value = NULL;

	reply = g_dbus_connection_call_sync(self.system, LOGIN_NAME, path, "org.freedesktop.DBus.Properties", "Get",
					    g_variant_new("(ss)", iface, property), G_VARIANT_TYPE("(v)"),
					    G_DBUS_CALL_FLAGS_NONE, 2000, NULL, NULL);
	if (reply)
		g_variant_get(reply, "(v)", &value);
	return value;
}

/* Someone can answer here: the session in front on seat0 is this user's and not locked; anything
 * logind does not say counts as no */
static gboolean session_open(void)
{
	g_autoptr(GVariant) session = login_property(LOGIN_SEAT, "org.freedesktop.login1.Seat", "ActiveSession");
	g_autoptr(GVariant) user = NULL;
	g_autoptr(GVariant) locked = NULL;
	const char *path;
	guint32 uid;

	if (!session || !g_variant_is_of_type(session, G_VARIANT_TYPE("(so)")))
		return FALSE;
	g_variant_get(session, "(&s&o)", NULL, &path);
	user = login_property(path, "org.freedesktop.login1.Session", "User");
	locked = login_property(path, "org.freedesktop.login1.Session", "LockedHint");
	if (!user || !g_variant_is_of_type(user, G_VARIANT_TYPE("(uo)")) || !locked ||
	    !g_variant_is_of_type(locked, G_VARIANT_TYPE_BOOLEAN))
		return FALSE;
	g_variant_get(user, "(uo)", &uid, NULL);
	return uid == getuid() && !g_variant_get_boolean(locked);
}

/* This session's user is an administrator: the process is in the group wheel */
static gboolean is_admin(void)
{
	struct group *wheel = getgrnam("wheel");
	g_autofree gid_t *groups = NULL;
	int n;

	if (!wheel)
		return FALSE;
	if (getgid() == wheel->gr_gid)
		return TRUE;
	n = getgroups(0, NULL);
	if (n <= 0)
		return FALSE;
	groups = g_new(gid_t, n);
	n = getgroups(n, groups);
	for (int i = 0; i < n; i++)
		if (groups[i] == wheel->gr_gid)
			return TRUE;
	return FALSE;
}

#define BODY N_("Access was blocked. If you allow it, try again in the app.")

/* Notification bodies may be markup: a program's path is taken as text */
static void notify(const char *icon, const char *title, const char *body, const char *const *actions,
		   const char *desktop, guint32 replaces, guint32 *id)
{
	g_autofree char *escaped = g_markup_escape_text(body, -1);
	g_autoptr(GVariant) reply = NULL;
	g_autoptr(GError) error = NULL;
	GVariantBuilder hints;

	g_variant_builder_init(&hints, G_VARIANT_TYPE("a{sv}"));
	g_variant_builder_add(&hints, "{sv}", "urgency", g_variant_new_byte(1));
	g_variant_builder_add(&hints, "{sv}", "category", g_variant_new_string("device"));
	if (desktop)
		g_variant_builder_add(&hints, "{sv}", "desktop-entry", g_variant_new_string(desktop));
	reply = g_dbus_connection_call_sync(self.session, NOTIFY_NAME, NOTIFY_PATH, NOTIFY_INTERFACE, "Notify",
					    g_variant_new("(susss^asa{sv}i)", "plinius-appaccess", replaces, icon, title,
							  escaped, actions, &hints, -1),
					    G_VARIANT_TYPE("(u)"), G_DBUS_CALL_FLAGS_NONE, 2000, NULL, &error);
	if (!reply) {
		g_warning("Cannot show the notification: %s", error->message);
		return;
	}
	if (id)
		g_variant_get(reply, "(u)", id);
}

/* The question as a notification: without Phosh's dialog */
static void notify_ask(const char *app, const char *resource)
{
	const char *const admin_actions[] = {"once", _("Allow Once"), "always", _("Always Allow"), "never",
					     _("Don't Allow"), NULL};
	/* "dismiss": closes the question, sets nothing */
	const char *const user_actions[] = {"once", _("Allow Once"), "dismiss", _("Don't Allow"), NULL};
	gboolean has_desktop = FALSE;
	g_autofree char *name = app_name(app, &has_desktop);
	g_autofree char *title = title_for(resource, name);
	GHashTableIter iter;
	gpointer key;
	Question *q;
	guint32 id = 0, replaces = 0;

	/* The same question still open: show it again instead of a second one */
	g_hash_table_iter_init(&iter, self.questions);
	while (g_hash_table_iter_next(&iter, &key, (gpointer *)&q))
		if (question_is(q, app, resource)) {
			replaces = GPOINTER_TO_UINT(key);
			g_hash_table_iter_remove(&iter);
			break;
		}
	/* Not Settings: a button would open it (at its top level); the app itself is where to go on */
	notify(icon_for(resource), title, _(BODY), is_admin() ? admin_actions : user_actions, has_desktop ? app : NULL,
	       replaces, &id);
	if (id)
		g_hash_table_replace(self.questions, GUINT_TO_POINTER(id), question_new(app, resource));
}

/* The buttons of a question of the daemon: Always Allow only about an app, for an administrator */
static gboolean ask_always(const Question *q)
{
	return q->persistent && is_admin();
}

/* A question of the daemon as a notification: without Phosh's dialog */
static void notify_question(const Question *q)
{
	const char *const admin_actions[] = {"once", _("Allow Once"), "always", _("Always Allow"), "never",
					     _("Don't Allow"), NULL};
	const char *const user_actions[] = {"once", _("Allow Once"), "never", _("Don't Allow"), NULL};
	g_autofree char *body = ask_body(q);
	guint32 id = 0;

	notify(*q->icon ? q->icon : icon_for(q->resource), ask_title(q), body,
	       ask_always(q) ? admin_actions : user_actions, q->persistent ? q->app : NULL, 0, &id);
	if (id)
		g_hash_table_replace(self.questions, GUINT_TO_POINTER(id), question_dup(q));
}

static void on_answered(GObject *source, GAsyncResult *result, gpointer user_data)
{
	g_autoptr(GVariant) reply = NULL;
	g_autoptr(GError) error = NULL;

	reply = g_dbus_connection_call_finish(G_DBUS_CONNECTION(source), result, &error);
	if (!reply)
		g_warning("The answer did not count: %s", error->message);
}

/* The camera portal decides for the phone's own cameras with its own answer per app (permission
 * store, table devices, id camera); "always" and "never" go there too, so that both agree. "Once"
 * stays with plinius-appaccess: the portal asks itself next time. */
static void portal_camera_set(const char *app, gboolean allowed)
{
	const char *const value[] = {allowed ? "yes" : "no", NULL};

	g_dbus_connection_call(self.session, PERM_STORE_NAME, PERM_STORE_PATH, PERM_STORE_INTERFACE, "SetPermission",
			       g_variant_new("(sbss^as)", "devices", TRUE, "camera", app, value), NULL,
			       G_DBUS_CALL_FLAGS_NONE, -1, NULL, on_answered, NULL);
}

/* What an answer does: "once" allows until the app is closed; "always" and "never" set the
 * policy, only for an administrator; anything else ("dismiss", "cancel") nothing. A question of
 * the daemon gets its answer: anything but "once" and "always" is Don't Allow */
static void answer(const Question *q, const char *key)
{
	if (q->id) {
		guint32 choice = g_str_equal(key, "once")     ? CHOICE_ONCE
				 : g_str_equal(key, "always") ? CHOICE_ALWAYS
							      : CHOICE_DENY;

		g_dbus_connection_call(self.system, AA_NAME, AA_PATH, AA_INTERFACE, "Answer",
				       g_variant_new("(uu)", q->id, choice), NULL, G_DBUS_CALL_FLAGS_NONE, -1, NULL,
				       on_answered, NULL);
		return;
	}
	if (g_str_equal(key, "once")) {
		g_dbus_connection_call(self.system, AA_NAME, AA_PATH, AA_INTERFACE, "AllowOnce",
				       g_variant_new("(ss)", q->app, q->resource), NULL, G_DBUS_CALL_FLAGS_NONE, -1,
				       NULL, on_answered, NULL);
	} else if ((g_str_equal(key, "always") || g_str_equal(key, "never")) && is_admin()) {
		g_dbus_connection_call(self.system, AA_NAME, AA_PATH, AA_INTERFACE, "SetPolicy",
				       g_variant_new("(ssu)", q->app, q->resource,
						     g_str_equal(key, "always") ? POLICY_ALLOW : POLICY_DENY),
				       NULL, G_DBUS_CALL_FLAGS_NONE, -1, NULL, on_answered, NULL);
		if (g_str_equal(q->resource, "camera"))
			portal_camera_set(q->app, g_str_equal(key, "always"));
	}
}

static void dialog_open(Question *q);

/* The next question that waited for the dialog */
static void dialog_next(void)
{
	Question *q = g_queue_pop_head(&self.waiting);

	if (q)
		dialog_open(q);
}

static void on_dialog_answered(GObject *source, GAsyncResult *result, gpointer user_data)
{
	Question *q = user_data;
	g_autoptr(GVariant) reply = NULL;
	g_autoptr(GError) error = NULL;

	reply = g_dbus_connection_call_finish(G_DBUS_CONNECTION(source), result, &error);
	self.dialog = NULL;
	if (q->closed) {
		/* The daemon decided without it: the dialog was closed, nothing to answer */
	} else if (!reply) {
		g_warning("No dialog from Phosh, a notification instead: %s", error->message);
		if (q->id)
			notify_question(q);
		else
			notify_ask(q->app, q->resource);
	} else {
		g_autoptr(GVariant) results = NULL;
		const char *key = NULL;
		guint32 response = 2;

		g_variant_get(reply, "(u@a{sv})", &response, &results);
		/* A Phosh without the three buttons: granted is the least, once */
		if (!g_variant_lookup(results, "plinius-choice", "&s", &key))
			key = response == 0 ? "once" : "cancel";
		answer(q, key);
	}
	question_free(q);
	dialog_next();
}

/* The question in Phosh's access dialog */
static void dialog_open(Question *q)
{
	const char *const admin_buttons[] = {"once", "always", "never", NULL};
	/* "never" of another user only closes it (answer()) */
	const char *const user_buttons[] = {"once", "never", NULL};
	gboolean has_desktop = FALSE, admin = q->id ? ask_always(q) : is_admin();
	g_autofree char *name = q->id ? NULL : app_name(q->app, &has_desktop);
	g_autofree char *icon = q->id ? g_strdup(*q->icon ? q->icon : NULL) : app_icon(q->app);
	g_autofree char *title = q->id ? g_strdup(ask_title(q)) : title_for(q->resource, name);
	g_autofree char *body = q->id ? ask_body(q) : g_strdup(_(BODY));
	GVariantBuilder options;

	g_free(q->handle);
	q->handle = g_strdup_printf(DIALOG_HANDLE "%u", ++self.dialogs);
	g_variant_builder_init(&options, G_VARIANT_TYPE_VARDICT);
	g_variant_builder_add(&options, "{sv}", "icon", g_variant_new_string(icon ? icon : icon_for(q->resource)));
	g_variant_builder_add(&options, "{sv}", "plinius-once", g_variant_new_boolean(TRUE));
	g_variant_builder_add(&options, "{sv}", "plinius-buttons",
			      g_variant_new_strv(admin ? admin_buttons : user_buttons, -1));
	self.dialog = q;
	/* No timeout: the dialog stays until it is answered (or the daemon takes the question back).
	 * A program without an app is no app for Phosh either */
	g_dbus_connection_call(self.session, DIALOG_NAME, DIALOG_PATH, DIALOG_INTERFACE, "AccessDialog",
			       g_variant_new("(osssssa{sv})", q->handle, q->id && !q->persistent ? "" : q->app, "",
					     title, "", body, &options),
			       G_VARIANT_TYPE("(ua{sv})"), G_DBUS_CALL_FLAGS_NO_AUTO_START, G_MAXINT, NULL,
			       on_dialog_answered, q);
}

/* Phosh shows the question, or it waits for the one Phosh shows */
static void dialog_ask(Question *q)
{
	if (self.dialog)
		g_queue_push_tail(&self.waiting, q);
	else
		dialog_open(q);
}

static void ask(const char *app, const char *resource)
{
	GHashTableIter iter;
	Question *q;

	/* The same question still open or waiting: once is enough */
	if (self.dialog && question_is(self.dialog, app, resource))
		return;
	for (GList *l = self.waiting.head; l; l = l->next)
		if (question_is(l->data, app, resource))
			return;
	/* Already a notification (Phosh had no dialog then): shown again in its place */
	g_hash_table_iter_init(&iter, self.questions);
	while (g_hash_table_iter_next(&iter, NULL, (gpointer *)&q))
		if (question_is(q, app, resource)) {
			notify_ask(app, resource);
			return;
		}
	dialog_ask(question_new(app, resource));
}

/* An SMS or a call waits for the answer to question @params of the daemon */
static void on_question(GVariant *params)
{
	const char *app, *name, *icon, *resource, *detail;
	gboolean persistent;
	guint32 id, uid;
	Question *q;

	g_variant_get(params, "(u&s&s&s&s&sbu)", &id, &app, &name, &icon, &resource, &detail, &persistent, &uid);
	if (uid != getuid())
		return;
	q = question_new(app, resource);
	q->id = id;
	q->icon = g_strdup(icon);
	q->detail = g_strdup(detail);
	q->persistent = persistent;
	q->name = persistent ? system_app_name(app) : NULL;
	if (!q->name)
		q->name = g_strdup(name);
	if (!session_open()) {
		g_autofree char *body = locked_body(q);

		/* Nobody can answer now: no, and say what was blocked */
		answer(q, "never");
		notify(icon_for(q->resource), locked_title(q), body, (const char *const[]){NULL},
		       persistent ? app : NULL, 0, NULL);
		question_free(q);
		return;
	}
	dialog_ask(q);
}

/* The daemon decided question @id without the user: it goes, wherever it is */
static void on_question_closed(guint32 id)
{
	GHashTableIter iter;
	gpointer key;
	Question *q;

	if (self.dialog && self.dialog->id == id) {
		/* Phosh answers the dialog's call once it is closed; that answer is no answer */
		self.dialog->closed = TRUE;
		g_dbus_connection_call(self.session, DIALOG_NAME, self.dialog->handle, DIALOG_REQUEST_INTERFACE, "Close",
				       NULL, NULL, G_DBUS_CALL_FLAGS_NO_AUTO_START, -1, NULL, NULL, NULL);
		return;
	}
	for (GList *l = self.waiting.head; l; l = l->next)
		if (((Question *)l->data)->id == id) {
			question_free(l->data);
			g_queue_delete_link(&self.waiting, l);
			return;
		}
	g_hash_table_iter_init(&iter, self.questions);
	while (g_hash_table_iter_next(&iter, &key, (gpointer *)&q))
		if (q->id == id) {
			g_dbus_connection_call(self.session, NOTIFY_NAME, NOTIFY_PATH, NOTIFY_INTERFACE,
					       "CloseNotification", g_variant_new("(u)", GPOINTER_TO_UINT(key)), NULL,
					       G_DBUS_CALL_FLAGS_NONE, -1, NULL, NULL, NULL);
			g_hash_table_iter_remove(&iter);
			return;
		}
}

static void on_aa_signal(GDBusConnection *connection, const char *sender, const char *path, const char *iface,
			 const char *signal_name, GVariant *params, gpointer user_data)
{
	const char *app = NULL, *resource = NULL;
	guint32 policy, uid;

	if (g_str_equal(signal_name, "Question") && g_variant_is_of_type(params, G_VARIANT_TYPE("(usssssbu)"))) {
		on_question(params);
		return;
	}
	if (g_str_equal(signal_name, "QuestionClosed") && g_variant_is_of_type(params, G_VARIANT_TYPE("(u)"))) {
		g_variant_get(params, "(u)", &policy);
		on_question_closed(policy);
		return;
	}
	if (!g_str_equal(signal_name, "AccessDenied") || !g_variant_is_of_type(params, G_VARIANT_TYPE("(ssuu)")))
		return;
	g_variant_get(params, "(&s&suu)", &app, &resource, &policy, &uid);
	/* Only the apps of this session, and only what is to be asked */
	if (uid != getuid() || policy != POLICY_ASK)
		return;
	ask(app, resource);
}

static void on_notify_signal(GDBusConnection *connection, const char *sender, const char *path, const char *iface,
			     const char *signal_name, GVariant *params, gpointer user_data)
{
	guint32 id = 0;

	if (g_str_equal(signal_name, "NotificationClosed")) {
		Question *q;

		g_variant_get(params, "(uu)", &id, NULL);
		q = g_hash_table_lookup(self.questions, GUINT_TO_POINTER(id));
		/* A question of the daemon closed without a button: Don't Allow, the app waits for it */
		if (q && q->id)
			answer(q, "never");
		g_hash_table_remove(self.questions, GUINT_TO_POINTER(id));
	} else if (g_str_equal(signal_name, "ActionInvoked")) {
		const char *key = NULL;
		Question *q;

		g_variant_get(params, "(u&s)", &id, &key);
		q = g_hash_table_lookup(self.questions, GUINT_TO_POINTER(id));
		if (!q)
			return;
		answer(q, key);
		g_hash_table_remove(self.questions, GUINT_TO_POINTER(id));
	}
}

/* ----- The microphone: what WirePlumber's hook saw ----- */

static void on_counted(GObject *source, GAsyncResult *result, gpointer user_data);

static void count_attempt(const char *app, guint32 pid, gboolean allowed)
{
	g_dbus_connection_call(self.system, AA_NAME, AA_PATH, AA_INTERFACE, "CountAttempt",
			       g_variant_new("(susb)", app, pid, "microphone", allowed), G_VARIANT_TYPE("(s)"),
			       G_DBUS_CALL_FLAGS_NONE, -1, NULL, on_counted, NULL);
}

/* Passes on the reports not seen yet (@pass: else they only count as seen, at the start) */
static void mic_reports_read(gboolean pass)
{
	g_autoptr(GKeyFile) kf = g_key_file_new();
	g_auto(GStrv) keys = NULL;
	GHashTable *seen = g_hash_table_new_full(g_str_hash, g_str_equal, g_free, NULL);

	if (g_key_file_load_from_file(kf, self.mic_file, G_KEY_FILE_NONE, NULL))
		keys = g_key_file_get_keys(kf, MIC_REPORTS, NULL, NULL);
	for (char **k = keys; k && *k; k++) {
		g_autofree char *value = g_key_file_get_string(kf, MIC_REPORTS, *k, NULL);
		char kind[16], app[256];
		guint pid;

		g_hash_table_add(seen, g_strdup(*k));
		if (!pass || g_hash_table_contains(self.mic_seen, *k) || !value ||
		    sscanf(value, "%15s %u %255s", kind, &pid, app) != 3 ||
		    (!g_str_equal(kind, "used") && !g_str_equal(kind, "refused")))
			continue;
		count_attempt(g_str_equal(app, "-") ? "" : app, pid, g_str_equal(kind, "used"));
	}
	g_hash_table_unref(self.mic_seen);
	self.mic_seen = seen;
}

static void on_mic_reports(GFileMonitor *monitor, GFile *file, GFile *other, GFileMonitorEvent event,
			   gpointer user_data)
{
	if (event != G_FILE_MONITOR_EVENT_DELETED)
		mic_reports_read(TRUE);
}

static void mic_start(void)
{
	g_autoptr(GFile) file = NULL;
	g_autoptr(GError) error = NULL;

	self.mic_file = g_build_filename(g_get_user_state_dir(), "wireplumber", MIC_REPORTS, NULL);
	self.mic_seen = g_hash_table_new_full(g_str_hash, g_str_equal, g_free, NULL);
	/* What was reported before the agent ran is old */
	mic_reports_read(FALSE);
	file = g_file_new_for_path(self.mic_file);
	self.mic_monitor = g_file_monitor_file(file, G_FILE_MONITOR_NONE, NULL, &error);
	if (!self.mic_monitor) {
		g_warning("The microphone's attempts are not seen: %s", error->message);
		return;
	}
	g_signal_connect(self.mic_monitor, "changed", G_CALLBACK(on_mic_reports), NULL);
}

/* ----- Refusals of the phone's own cameras ----- */

static void request_clear(Request *r)
{
	g_free(r->sender);
	g_free(r->path);
	g_free(r->prefix);
}

static void request_release(Request *r)
{
	g_rc_box_release_full(r, (GDestroyNotify)request_clear);
}

static void on_counted(GObject *source, GAsyncResult *result, gpointer user_data)
{
	g_autoptr(GVariant) reply = NULL;
	g_autoptr(GError) error = NULL;

	reply = g_dbus_connection_call_finish(G_DBUS_CONNECTION(source), result, &error);
	if (!reply)
		g_warning("An attempt did not count: %s", error->message);
}

static void count_refused(guint32 pid)
{
	g_dbus_connection_call(self.system, AA_NAME, AA_PATH, AA_INTERFACE, "CountRefused",
			       g_variant_new("(us)", pid, "camera"), G_VARIANT_TYPE("(s)"), G_DBUS_CALL_FLAGS_NONE, -1,
			       NULL, on_counted, NULL);
}

static void on_request_pid(GObject *source, GAsyncResult *result, gpointer user_data)
{
	Request *r = user_data;
	g_autoptr(GVariant) reply = NULL;

	reply = g_dbus_connection_call_finish(G_DBUS_CONNECTION(source), result, NULL);
	r->looking = FALSE;
	/* Without an answer the app is gone already: nothing can be counted for it */
	if (reply)
		g_variant_get(reply, "(u)", &r->pid);
	if (r->refused && r->pid)
		count_refused(r->pid);
	request_release(r);
}

/* Forgets the requests the portal has not answered in time */
static void requests_prune(void)
{
	gint64 now = g_get_monotonic_time();

	for (guint i = self.requests->len; i-- > 0;) {
		Request *r = self.requests->pdata[i];

		if (now - r->since > REQUEST_MAX_AGE)
			g_ptr_array_remove_index(self.requests, i);
	}
}

/* An app called AccessCamera (@options: its a{sv}) */
static void on_access_camera(const char *sender, GVariant *options)
{
	g_autofree char *escaped = g_strdelimit(g_strdup(sender + (sender[0] == ':')), ".", '_');
	const char *token = NULL;
	Request *r;

	requests_prune();
	r = g_rc_box_new0(Request);
	r->sender = g_strdup(sender);
	r->prefix = g_strconcat(PORTAL_REQUEST_PREFIX, escaped, "/", NULL);
	if (g_variant_lookup(options, "handle_token", "&s", &token))
		r->path = g_strconcat(r->prefix, token, NULL);
	r->since = g_get_monotonic_time();
	r->looking = TRUE;
	g_ptr_array_add(self.requests, r);
	/* At once: the app may be gone by the time the portal answers */
	g_dbus_connection_call(self.session, DBUS_NAME, DBUS_PATH, DBUS_NAME, "GetConnectionUnixProcessID",
			       g_variant_new("(s)", sender), G_VARIANT_TYPE("(u)"), G_DBUS_CALL_FLAGS_NONE, -1, NULL,
			       on_request_pid, g_rc_box_acquire(r));
}

/* A Response signal of the portal to @destination on @path (@body: its (ua{sv})) */
static void on_response(const char *destination, const char *path, GVariant *body)
{
	guint32 response = 0;

	requests_prune();
	g_variant_get(body, "(u@a{sv})", &response, NULL);
	for (guint i = 0; i < self.requests->len; i++) {
		Request *r = self.requests->pdata[i];

		if (!g_str_equal(r->sender, destination))
			continue;
		/* Without a handle_token: the first answer to the app after the call */
		if (r->path ? !g_str_equal(r->path, path) : !g_str_has_prefix(path, r->prefix))
			continue;
		if (response != 0) {
			if (r->pid)
				count_refused(r->pid);
			else
				r->refused = TRUE;
		}
		g_ptr_array_remove_index(self.requests, i);
		return;
	}
}

static void seen_free(Seen *s)
{
	g_free(s->peer);
	g_free(s->path);
	g_variant_unref(s->body);
	g_free(s);
}

static gboolean on_seen(gpointer user_data)
{
	Seen *s = user_data;

	if (s->call && g_variant_is_of_type(s->body, G_VARIANT_TYPE("(a{sv})"))) {
		g_autoptr(GVariant) options = g_variant_get_child_value(s->body, 0);

		on_access_camera(s->peer, options);
	} else if (!s->call && g_variant_is_of_type(s->body, G_VARIANT_TYPE("(ua{sv})"))) {
		on_response(s->peer, s->path, s->body);
	}
	return G_SOURCE_REMOVE;
}

/*
 * Every message the monitor connection receives, in GDBus's worker thread: those of the match
 * rules go to the main thread. Method calls and signals are all somebody else's, so GDBus never
 * gets them (it would answer a call, and a monitor must not send anything); the reply to
 * BecomeMonitor passes.
 */
static GDBusMessage *on_monitored(GDBusConnection *connection, GDBusMessage *message, gboolean incoming,
				  gpointer user_data)
{
	GDBusMessageType type = g_dbus_message_get_message_type(message);
	gboolean call = type == G_DBUS_MESSAGE_TYPE_METHOD_CALL;
	const char *iface = g_dbus_message_get_interface(message);
	const char *member = g_dbus_message_get_member(message);
	const char *peer = call ? g_dbus_message_get_sender(message) : g_dbus_message_get_destination(message);
	GVariant *body = g_dbus_message_get_body(message);

	if (!incoming || (!call && type != G_DBUS_MESSAGE_TYPE_SIGNAL))
		return message;
	if (peer && body &&
	    (call ? g_strcmp0(iface, PORTAL_CAMERA_INTERFACE) == 0 && g_strcmp0(member, "AccessCamera") == 0
		  : g_strcmp0(iface, PORTAL_REQUEST_INTERFACE) == 0 && g_strcmp0(member, "Response") == 0)) {
		Seen *s = g_new0(Seen, 1);

		s->call = call;
		s->peer = g_strdup(peer);
		s->path = g_strdup(g_dbus_message_get_path(message));
		s->body = g_variant_ref(body);
		g_main_context_invoke_full(NULL, G_PRIORITY_DEFAULT, on_seen, s, (GDestroyNotify)seen_free);
	}
	g_object_unref(message);
	return NULL;
}

/* The session bus once more, as a monitor of the camera portal's calls and answers */
static void monitor_start(void)
{
	const char *const rules[] = {
		"type='method_call',interface='" PORTAL_CAMERA_INTERFACE "',member='AccessCamera'",
		"type='signal',interface='" PORTAL_REQUEST_INTERFACE "',member='Response'",
		NULL,
	};
	g_autofree char *address = NULL;
	g_autoptr(GVariant) reply = NULL;
	g_autoptr(GError) error = NULL;

	address = g_dbus_address_get_for_bus_sync(G_BUS_TYPE_SESSION, NULL, &error);
	if (address)
		self.monitor = g_dbus_connection_new_for_address_sync(
			address, G_DBUS_CONNECTION_FLAGS_AUTHENTICATION_CLIENT | G_DBUS_CONNECTION_FLAGS_MESSAGE_BUS_CONNECTION,
			NULL, NULL, &error);
	if (self.monitor) {
		/* Before BecomeMonitor: from its reply on, every message is somebody else's */
		g_dbus_connection_add_filter(self.monitor, on_monitored, NULL, NULL);
		reply = g_dbus_connection_call_sync(self.monitor, DBUS_NAME, DBUS_PATH, DBUS_NAME ".Monitoring",
						    "BecomeMonitor", g_variant_new("(^asu)", rules, 0), NULL,
						    G_DBUS_CALL_FLAGS_NONE, 5000, NULL, &error);
	}
	if (!reply) {
		/* Only the counting is missing: the questions do not need the monitor */
		g_warning("Refused cameras are not counted: %s", error->message);
		if (self.monitor)
			g_dbus_connection_close(self.monitor, NULL, NULL, NULL);
		g_clear_object(&self.monitor);
		return;
	}
	g_debug("Counting the refusals of the camera portal");
}

/* ----- The daemon: this session's agent ----- */

static void on_registered(GObject *source, GAsyncResult *result, gpointer user_data)
{
	g_autoptr(GVariant) reply = NULL;
	g_autoptr(GError) error = NULL;

	reply = g_dbus_connection_call_finish(G_DBUS_CONNECTION(source), result, &error);
	if (!reply)
		g_warning("No questions about SMS and calls: %s", error->message);
}

/* The daemon sends the questions about SMS and calls of this account here */
static void register_agent(void)
{
	g_dbus_connection_call(self.system, AA_NAME, AA_PATH, AA_INTERFACE, "RegisterAgent", NULL, NULL,
			       G_DBUS_CALL_FLAGS_NO_AUTO_START, -1, NULL, on_registered, NULL);
}

/* The daemon came (back): it knows no agent of this session yet */
static void on_aa_owner(GDBusConnection *connection, const char *sender, const char *path, const char *iface,
			const char *signal_name, GVariant *params, gpointer user_data)
{
	const char *new_owner = NULL;

	if (!g_variant_is_of_type(params, G_VARIANT_TYPE("(sss)")))
		return;
	g_variant_get(params, "(&s&s&s)", NULL, NULL, &new_owner);
	if (*new_owner)
		register_agent();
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
	self.questions = g_hash_table_new_full(NULL, NULL, NULL, (GDestroyNotify)question_free);
	self.requests = g_ptr_array_new_with_free_func((GDestroyNotify)request_release);

	g_dbus_connection_signal_subscribe(self.system, AA_NAME, AA_INTERFACE, "AccessDenied", AA_PATH, NULL,
					   G_DBUS_SIGNAL_FLAGS_NONE, on_aa_signal, NULL, NULL);
	/* Sent to this agent alone */
	g_dbus_connection_signal_subscribe(self.system, AA_NAME, AA_INTERFACE, "Question", AA_PATH, NULL,
					   G_DBUS_SIGNAL_FLAGS_NONE, on_aa_signal, NULL, NULL);
	g_dbus_connection_signal_subscribe(self.system, AA_NAME, AA_INTERFACE, "QuestionClosed", AA_PATH, NULL,
					   G_DBUS_SIGNAL_FLAGS_NONE, on_aa_signal, NULL, NULL);
	g_dbus_connection_signal_subscribe(self.system, DBUS_NAME, DBUS_NAME, "NameOwnerChanged", DBUS_PATH, AA_NAME,
					   G_DBUS_SIGNAL_FLAGS_NONE, on_aa_owner, NULL, NULL);
	register_agent();
	g_dbus_connection_signal_subscribe(self.session, NOTIFY_NAME, NOTIFY_INTERFACE, NULL, NOTIFY_PATH, NULL,
					   G_DBUS_SIGNAL_FLAGS_NONE, on_notify_signal, NULL, NULL);
	monitor_start();
	mic_start();

	self.loop = g_main_loop_new(NULL, FALSE);
	g_unix_signal_add(SIGTERM, on_signal, NULL);
	g_unix_signal_add(SIGINT, on_signal, NULL);
	g_main_loop_run(self.loop);
	return 0;
}

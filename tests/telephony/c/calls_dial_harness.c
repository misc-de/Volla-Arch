/* GNOME Calls' application as built (gnome-calls-plinius 0006): what other programs may ask it to
 * dial. The functions of calls-application.c and on_dial_protocol_activated () of calls-manager.c
 * come from the prepared tree (calls_dial_code.c, written by the test) and run in a GApplication
 * on the session bus (DBUS_SESSION_BUS_ADDRESS) under the application id of the test. The main
 * window, the manager and the origins are stand-ins that print what they are asked to do:
 *
 *   show TARGET     the target was put into the dial pad, for a tap on Call
 *   dial TARGET     the main window dials it (calls_main_window_dial: a call or a USSD code)
 *   origin-dial T   an origin dials it directly (app.dial-tel with an origin id)
 *   present         the main window was shown
 *   message TEXT    a message to the user
 *   credentials PID the bus's credentials of the caller of Dial were looked at
 *
 * Environment: HARNESS_APP_ID the application id; HARNESS_SERVE=1 stays on the bus until
 * SIGTERM; HARNESS_LOCAL=NUMBER activates app.dial and app.dial-tel inside the program, as the
 * call buttons of contacts and the history do; HARNESS_LABEL replaces the AppArmor label in the
 * bus's answer to GetConnectionCredentials ("none" takes it out, "-" as if the bus failed). */

#include <gio/gio.h>
#include <glib-unix.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>

#define _(s) (s)

G_DECLARE_FINAL_TYPE (CallsApplication, calls_application, CALLS, APPLICATION, GApplication)

typedef struct { int unused; } CallsMainWindow;
typedef struct { int unused; } CallsOrigin;
typedef struct { int unused; } CallsManager;
typedef enum { GTK_MESSAGE_INFO, GTK_MESSAGE_WARNING } GtkMessageType;

struct _CallsApplication {
  GApplication     parent_instance;

  CallsMainWindow *main_window;
  char            *uri;
  guint            dial_object_id;
  guint            from_outside;
};

G_DEFINE_TYPE (CallsApplication, calls_application, G_TYPE_APPLICATION)

static void
say (const char *format, ...)
{
  va_list args;

  va_start (args, format);
  vprintf (format, args);
  va_end (args);
  putchar ('\n');
  fflush (stdout);
}

/* ----- the main window, the manager and the origins ----- */

static CallsMainWindow the_window;
static CallsOrigin the_origin;

#define GTK_WINDOW(w) (w)
#define CALLS_MESSAGE_SOURCE(s) (s)

static void gtk_window_present (CallsMainWindow *window) { say ("present"); }
static void calls_main_window_dial (CallsMainWindow *window, const char *target) { say ("dial %s", target); }
static void calls_main_window_show_target (CallsMainWindow *window, const char *target) { say ("show %s", target); }
static void start_proper (CallsApplication *self) { self->main_window = &the_window; }
static gpointer calls_manager_get_default (void) { return NULL; }
static void calls_message_source_emit_message (gpointer source, const char *message, GtkMessageType type)
{ say ("message %s", message); }
static CallsOrigin *calls_manager_get_origin_by_id (CallsManager *self, const char *id)
{ return g_strcmp0 (id, "sim") == 0 ? &the_origin : NULL; }
static void calls_origin_dial (CallsOrigin *origin, const char *target) { say ("origin-dial %s", target); }
static void calls_log_increase_verbosity (void) { }
static guint calls_log_get_verbosity (void) { return 0; }
static gint calls_log_set_verbosity (guint level) { return 0; }

/* ----- the bus's answer about the caller, with the label of the test ----- */

static GVariant *
harness_call_finish (GDBusConnection *connection, GAsyncResult *result, GError **error)
{
  g_autoptr (GVariant) reply = g_dbus_connection_call_finish (connection, result, error);
  const char *label = g_getenv ("HARNESS_LABEL");
  g_autoptr (GVariant) credentials = NULL;
  GVariantDict dict;
  guint32 pid = 0;

  if (!reply)
    return NULL;

  credentials = g_variant_get_child_value (reply, 0);
  g_variant_lookup (credentials, "ProcessID", "u", &pid);
  say ("credentials %u", pid);
  if (!label)
    return g_steal_pointer (&reply);
  if (g_str_equal (label, "-"))
    return NULL;

  g_variant_dict_init (&dict, credentials);
  if (g_str_equal (label, "none"))
    g_variant_dict_remove (&dict, "LinuxSecurityLabel");
  else
    g_variant_dict_insert_value (&dict, "LinuxSecurityLabel", g_variant_new_bytestring (label));
  return g_variant_ref_sink (g_variant_new ("(@a{sv})", g_variant_dict_end (&dict)));
}

#define g_dbus_connection_call_finish harness_call_finish

static gboolean open_target (CallsApplication *self, const char *target, gboolean at_once);

#include "calls_dial_code.c"

/* ----- the application ----- */

static gboolean
harness_dbus_register (GApplication *application, GDBusConnection *connection,
                       const char *object_path, GError **error)
{
  if (!G_APPLICATION_CLASS (calls_application_parent_class)->dbus_register (application, connection,
                                                                             object_path, error))
    return FALSE;

  return dial_interface_register (CALLS_APPLICATION (application), connection, object_path, error);
}

static void
dial_protocol (GSimpleAction *action, GVariant *parameter, gpointer user_data)
{
  on_dial_protocol_activated (action, parameter, NULL);
}

static const GActionEntry actions[] = {
  { "dial", dial_action, "s" },
  { "dial-tel", dial_protocol, "(ss)" },
};

static void
harness_startup (GApplication *application)
{
  const char *local = g_getenv ("HARNESS_LOCAL");

  G_APPLICATION_CLASS (calls_application_parent_class)->startup (application);
  g_action_map_add_action_entries (G_ACTION_MAP (application), actions, G_N_ELEMENTS (actions),
                                   application);
  start_proper (CALLS_APPLICATION (application));

  if (local) {
    g_action_group_activate_action (G_ACTION_GROUP (application), "dial", g_variant_new_string (local));
    g_action_group_activate_action (G_ACTION_GROUP (application), "dial-tel",
                                    g_variant_new ("(ss)", local, "sim"));
  }

  if (g_getenv ("HARNESS_SERVE"))
    g_application_hold (application);
}

static gboolean
quit (gpointer application)
{
  g_application_quit (application);
  return G_SOURCE_REMOVE;
}

static void
calls_application_finalize (GObject *object)
{
  g_free (CALLS_APPLICATION (object)->uri);
  G_OBJECT_CLASS (calls_application_parent_class)->finalize (object);
}

static void
calls_application_class_init (CallsApplicationClass *klass)
{
  GApplicationClass *application_class = G_APPLICATION_CLASS (klass);

  G_OBJECT_CLASS (klass)->finalize = calls_application_finalize;
  application_class->startup = harness_startup;
  application_class->command_line = calls_application_command_line;
  application_class->activate = activate;
  application_class->open = app_open;
  application_class->dbus_register = harness_dbus_register;
  application_class->before_emit = calls_application_before_emit;
  application_class->after_emit = calls_application_after_emit;
}

static void
calls_application_init (CallsApplication *self)
{
  const GOptionEntry options[] = {
    { "plugins", 'p', G_OPTION_FLAG_NONE, G_OPTION_ARG_STRING_ARRAY, NULL, "", "" },
    { "dial", 'l', G_OPTION_FLAG_NONE, G_OPTION_ARG_STRING, NULL, "", "" },
    { NULL }
  };

  g_application_add_main_option_entries (G_APPLICATION (self), options);
}

int
main (int argc, char *argv[])
{
  g_autoptr (GApplication) app = g_object_new (calls_application_get_type (),
                                                "application-id", g_getenv ("HARNESS_APP_ID"),
                                                "flags", G_APPLICATION_HANDLES_OPEN |
                                                         G_APPLICATION_HANDLES_COMMAND_LINE,
                                                NULL);

  g_unix_signal_add (SIGTERM, quit, app);
  return g_application_run (app, argc, argv);
}

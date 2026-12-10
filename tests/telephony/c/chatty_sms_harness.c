/* Chatty's org.plinius.Chatty1.SendSms as built (chatty-plinius 0003): the voice assistant sends
 * an SMS through Chatty, nobody else may. The interface and the dbus_register/dbus_unregister of
 * chatty-application.c come from the prepared tree (chatty_sms_code.c, written by the test) and
 * run in a GApplication on the session bus (DBUS_SESSION_BUS_ADDRESS) under the application id of
 * the test. The modem account, the SMS URI, the chat and the message are stand-ins:
 *
 *   send NUMBER: TEXT   the chat with NUMBER sends TEXT, as one typed there
 *   credentials PID     the bus's credentials of the caller were looked at
 *
 * Environment: HARNESS_APP_ID the application id; HARNESS_MODEM "none" (no modem account),
 * "offline" (not connected), else connected; HARNESS_LABEL replaces the AppArmor label in the
 * bus's answer to GetConnectionCredentials ("none" takes it out, "-" as if the bus failed). It
 * stays on the bus until SIGTERM. */

#include <gio/gio.h>
#include <glib-unix.h>
#include <signal.h>
#include <stdio.h>
#include <time.h>

G_DECLARE_FINAL_TYPE (ChattyApplication, chatty_application, CHATTY, APPLICATION, GApplication)

struct _ChattyApplication {
  GApplication  parent_instance;

  gpointer      manager;
  guint         sms_object_id;
};

G_DEFINE_TYPE (ChattyApplication, chatty_application, G_TYPE_APPLICATION)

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

/* ----- the modem account, its chats and messages ----- */

typedef enum { CHATTY_DISCONNECTED, CHATTY_CONNECTING, CHATTY_CONNECTED } ChattyStatus;
typedef enum { CHATTY_MESSAGE_TEXT } ChattyMsgType;
typedef enum { CHATTY_DIRECTION_IN, CHATTY_DIRECTION_OUT } ChattyMsgDirection;

typedef struct { int unused; } ChattyAccount;
typedef ChattyAccount ChattyMmAccount;
#define CHATTY_MM_ACCOUNT(a) (a)

static ChattyAccount the_account;

static ChattyAccount *
chatty_manager_get_mm_account (gpointer manager)
{
  return g_strcmp0 (g_getenv ("HARNESS_MODEM"), "none") == 0 ? NULL : &the_account;
}

static ChattyStatus
chatty_account_get_status (ChattyAccount *account)
{
  return g_strcmp0 (g_getenv ("HARNESS_MODEM"), "offline") == 0 ? CHATTY_DISCONNECTED : CHATTY_CONNECTED;
}

/* sms:NUMBER[,NUMBER...]: valid when every number is digits, '+', spaces or dashes */
typedef struct {
  GPtrArray *numbers;
  gboolean   valid;
} ChattySmsUri;

static ChattySmsUri *
chatty_sms_uri_new (const char *uri)
{
  ChattySmsUri *self = g_new0 (ChattySmsUri, 1);
  g_auto (GStrv) parts = g_strsplit (uri + strlen ("sms:"), ",", -1);

  self->numbers = g_ptr_array_new_with_free_func (g_free);
  self->valid = parts[0] != NULL;
  for (guint i = 0; parts[i]; i++) {
    self->valid = self->valid && *parts[i] && strspn (parts[i], "+0123456789 -") == strlen (parts[i]);
    g_ptr_array_add (self->numbers, g_strdup (parts[i]));
  }
  return self;
}

static gboolean chatty_sms_uri_is_valid (ChattySmsUri *self) { return self->valid; }
static GPtrArray *chatty_sms_uri_get_numbers (ChattySmsUri *self) { return self->numbers; }

static void
chatty_sms_uri_free (ChattySmsUri *self)
{
  g_ptr_array_unref (self->numbers);
  g_free (self);
}
G_DEFINE_AUTOPTR_CLEANUP_FUNC (ChattySmsUri, chatty_sms_uri_free)

typedef struct {
  char *number;
} ChattyChat;

static ChattyChat the_chat;

static ChattyChat *
chatty_mm_account_start_chat_with_uri (ChattyMmAccount *account, ChattySmsUri *uri)
{
  g_free (the_chat.number);
  the_chat.number = g_strdup (g_ptr_array_index (uri->numbers, 0));
  return &the_chat;
}

typedef struct {
  char *text;
} ChattyMessage;

static ChattyMessage *
chatty_message_new (gpointer user, const char *text, const char *uid, time_t time,
                    ChattyMsgType type, ChattyMsgDirection direction, int status)
{
  ChattyMessage *self = g_new0 (ChattyMessage, 1);

  g_assert (type == CHATTY_MESSAGE_TEXT && direction == CHATTY_DIRECTION_OUT);
  self->text = g_strdup (text);
  return self;
}

static void
chatty_message_free (ChattyMessage *self)
{
  g_free (self->text);
  g_free (self);
}
G_DEFINE_AUTOPTR_CLEANUP_FUNC (ChattyMessage, chatty_message_free)

static void
chatty_chat_send_message_async (ChattyChat *chat, ChattyMessage *message, GAsyncReadyCallback callback,
                                gpointer user_data)
{
  say ("send %s: %s", chat->number, message->text);
}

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

#include "chatty_sms_code.c"

/* ----- the application ----- */

static void
harness_startup (GApplication *application)
{
  G_APPLICATION_CLASS (chatty_application_parent_class)->startup (application);
  g_application_hold (application);
}

static void harness_activate (GApplication *application) { }

static gboolean
quit (gpointer application)
{
  g_application_quit (application);
  return G_SOURCE_REMOVE;
}

static void
chatty_application_class_init (ChattyApplicationClass *klass)
{
  GApplicationClass *application_class = G_APPLICATION_CLASS (klass);

  application_class->startup = harness_startup;
  application_class->activate = harness_activate;
  application_class->dbus_register = chatty_application_dbus_register;
  application_class->dbus_unregister = chatty_application_dbus_unregister;
}

static void chatty_application_init (ChattyApplication *self) { }

int
main (int argc, char *argv[])
{
  g_autoptr (GApplication) app = g_object_new (chatty_application_get_type (),
                                                "application-id", g_getenv ("HARNESS_APP_ID"),
                                                NULL);
  int status;

  g_unix_signal_add (SIGTERM, quit, app);
  status = g_application_run (app, argc, argv);
  g_free (the_chat.number);
  return status;
}

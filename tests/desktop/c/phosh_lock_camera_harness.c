/*
 * Harness for lock-camera.c of phosh-plinius 0144 (taken from the patch as it is, see
 * test_desktop_phosh_lock_camera.py): the camera opened from the lock screen. Stand-ins for
 * the shell (locked, shell-state, its action map), the calls manager (active-call), the lock
 * screen (its page), the app tracker, the compositor's plinius_lock_camera_manager_v1 and
 * gnome_start_systemd_scope() print what Phosh would do; the permission store is a fake on the
 * private session bus of the test. On that bus the harness owns org.plinius.Test at /test:
 *
 *   Enabled () -> (b)       whether the shell's action lock-camera.open is enabled
 *   Activate ()             activates it, as the lock screen's camera button does
 *   Running () -> (b)       phosh_lock_camera_get_running(), the same as its property "running"
 *   Lock (b)                the shell's "locked"
 *   Blank (b)               PHOSH_STATE_BLANKED in the shell's "shell-state"
 *   Call (s handle)         the calls manager's "active-call" ("" for none)
 *   Setting (b)             org.plinius.display lockscreen-camera
 *   Dispose ()              drops the PhoshLockCamera, as Phosh's shell does when it ends
 *
 * Environment: FAKE_CAMERA the program started for the camera, LOCK_CAMERA_GLOBAL=0 the
 * compositor without the global, LOCK_CAMERA_CALLS=0 a shell without calls manager,
 * LOCK_CAMERA_SCREEN=0 one without lock screen. TEST_BUS is the bus of the test (the session
 * bus of lock-camera.c is DBUS_SESSION_BUS_ADDRESS, the same one unless a test takes it away).
 *
 * Printed on stdout: "compositor PID" (set_camera), "page unlock", "launch DESKTOP-ID",
 * "scope APP-ID PID"; "ready" once the name is owned; SIGTERM ends it ("exit").
 */
#include <gio/gio.h>
#include <glib-unix.h>
#include <stdio.h>
#include <string.h>

#include "shell.h"
#include "app-tracker.h"
#include "calls-manager.h"
#include "lockscreen-manager.h"
#include "lockscreen.h"
#include "phosh-wayland.h"
#include <libgnome-desktop/gnome-systemd.h>

static const char *
fake_camera (void)
{
  return g_getenv ("FAKE_CAMERA");
}
#define LOCK_CAMERA_EXEC fake_camera ()

/* ---- the shell ---------------------------------------------------------------------------- */

struct _PhoshShell {
  GSimpleActionGroup parent;
  gboolean           locked;
  guint              state;
};
G_DEFINE_TYPE (PhoshShell, phosh_shell, G_TYPE_SIMPLE_ACTION_GROUP)

enum { SHELL_PROP_0, SHELL_PROP_LOCKED, SHELL_PROP_STATE };

static void
shell_set_property (GObject *object, guint id, const GValue *value, GParamSpec *pspec)
{
  PhoshShell *self = (PhoshShell *)object;

  if (id == SHELL_PROP_LOCKED)
    self->locked = g_value_get_boolean (value);
  else
    self->state = g_value_get_uint (value);
}

static void
shell_get_property (GObject *object, guint id, GValue *value, GParamSpec *pspec)
{
  PhoshShell *self = (PhoshShell *)object;

  if (id == SHELL_PROP_LOCKED)
    g_value_set_boolean (value, self->locked);
  else
    g_value_set_uint (value, self->state);
}

static void
phosh_shell_class_init (PhoshShellClass *klass)
{
  GObjectClass *object_class = G_OBJECT_CLASS (klass);

  object_class->set_property = shell_set_property;
  object_class->get_property = shell_get_property;
  g_object_class_install_property (object_class, SHELL_PROP_LOCKED,
                                   g_param_spec_boolean ("locked", "", "", FALSE, G_PARAM_READWRITE));
  g_object_class_install_property (object_class, SHELL_PROP_STATE,
                                   g_param_spec_uint ("shell-state", "", "", 0, G_MAXUINT, 0,
                                                      G_PARAM_READWRITE));
}

static void
phosh_shell_init (PhoshShell *self)
{
}

struct _PhoshCallsManager {
  GObject parent;
  char   *active;
};
G_DEFINE_TYPE (PhoshCallsManager, phosh_calls_manager, G_TYPE_OBJECT)

static void
calls_set_property (GObject *object, guint id, const GValue *value, GParamSpec *pspec)
{
  PhoshCallsManager *self = (PhoshCallsManager *)object;

  g_free (self->active);
  self->active = g_value_dup_string (value);
}

static void
calls_get_property (GObject *object, guint id, GValue *value, GParamSpec *pspec)
{
  g_value_set_string (value, ((PhoshCallsManager *)object)->active);
}

static void
calls_finalize (GObject *object)
{
  g_free (((PhoshCallsManager *)object)->active);
  G_OBJECT_CLASS (phosh_calls_manager_parent_class)->finalize (object);
}

static void
phosh_calls_manager_class_init (PhoshCallsManagerClass *klass)
{
  GObjectClass *object_class = G_OBJECT_CLASS (klass);

  object_class->set_property = calls_set_property;
  object_class->get_property = calls_get_property;
  object_class->finalize = calls_finalize;
  g_object_class_install_property (object_class, 1,
                                   g_param_spec_string ("active-call", "", "", NULL, G_PARAM_READWRITE));
}

static void
phosh_calls_manager_init (PhoshCallsManager *self)
{
}

const char *
phosh_calls_manager_get_active_call_handle (PhoshCallsManager *self)
{
  return self->active;
}

static PhoshShell        *shell;
static PhoshCallsManager *calls;
static gboolean           with_screen = TRUE;
static int                lockscreen_dummy, manager_dummy, tracker_dummy, wayland_dummy;
static struct plinius_lock_camera_manager_v1 { int dummy; } compositor_global;
static gboolean           with_global = TRUE;

gboolean
phosh_shell_get_locked (PhoshShell *self)
{
  return self->locked;
}

PhoshShellStateFlags
phosh_shell_get_state (PhoshShell *self)
{
  return self->state;
}

PhoshCallsManager *
phosh_shell_get_calls_manager (PhoshShell *self)
{
  return calls;
}

PhoshAppTracker *
phosh_shell_get_app_tracker (PhoshShell *self)
{
  return (PhoshAppTracker *)&tracker_dummy;
}

PhoshLockscreenManager *
phosh_shell_get_lockscreen_manager (PhoshShell *self)
{
  return with_screen ? (PhoshLockscreenManager *)&manager_dummy : NULL;
}

PhoshLockscreen *
phosh_lockscreen_manager_get_lockscreen (PhoshLockscreenManager *self)
{
  g_assert (self == (PhoshLockscreenManager *)&manager_dummy);
  return (PhoshLockscreen *)&lockscreen_dummy;
}

void
phosh_lockscreen_set_page (PhoshLockscreen *self, PhoshLockscreenPage page)
{
  g_assert (self == (PhoshLockscreen *)&lockscreen_dummy);
  printf ("page %s\n", page == PHOSH_LOCKSCREEN_PAGE_UNLOCK ? "unlock" : "other");
}

void
phosh_app_tracker_launch_app_info (PhoshAppTracker *self, GAppInfo *info)
{
  g_assert (self == (PhoshAppTracker *)&tracker_dummy);
  printf ("launch %s\n", g_app_info_get_id (info));
}

PhoshWayland *
phosh_wayland_get_default (void)
{
  return (PhoshWayland *)&wayland_dummy;
}

struct plinius_lock_camera_manager_v1 *
phosh_wayland_get_plinius_lock_camera_manager_v1 (PhoshWayland *self)
{
  g_assert (self == (PhoshWayland *)&wayland_dummy);
  return with_global ? &compositor_global : NULL;
}

void
plinius_lock_camera_manager_v1_set_camera (struct plinius_lock_camera_manager_v1 *manager, int32_t pid)
{
  g_assert (manager == &compositor_global);
  printf ("compositor %d\n", pid);
}

void
gnome_start_systemd_scope (const char *name, gint32 pid, const char *description,
                           GDBusConnection *connection, GCancellable *cancellable,
                           GAsyncReadyCallback callback, gpointer user_data)
{
  g_autoptr (GTask) task = g_task_new (NULL, cancellable, callback, user_data);

  printf ("scope %s %d\n", name, pid);
  if (g_getenv ("LOCK_CAMERA_SCOPE_FAILS"))
    g_task_return_new_error (task, G_IO_ERROR, G_IO_ERROR_FAILED, "No systemd");
  else
    g_task_return_boolean (task, TRUE);
}

gboolean
gnome_start_systemd_scope_finish (GAsyncResult *res, GError **error)
{
  return g_task_propagate_boolean (G_TASK (res), error);
}

#include LOCK_CAMERA_SOURCE

/* ---- the test's bus ------------------------------------------------------------------------ */

static PhoshLockCamera *camera;

static const char introspection[] =
  "<node><interface name='org.plinius.Test'>"
  "  <method name='Enabled'><arg direction='out' type='b'/></method>"
  "  <method name='Activate'/>"
  "  <method name='Running'><arg direction='out' type='b'/></method>"
  "  <method name='Lock'><arg direction='in' type='b'/></method>"
  "  <method name='Blank'><arg direction='in' type='b'/></method>"
  "  <method name='Call'><arg direction='in' type='s'/></method>"
  "  <method name='Setting'><arg direction='in' type='b'/></method>"
  "  <method name='Dispose'/>"
  "</interface></node>";

static void
on_call (GDBusConnection *bus, const char *sender, const char *path, const char *iface,
         const char *method, GVariant *params, GDBusMethodInvocation *invocation, gpointer data)
{
  GVariant *reply = NULL;

  if (g_str_equal (method, "Enabled")) {
    reply = g_variant_new ("(b)", g_action_group_get_action_enabled (G_ACTION_GROUP (shell),
                                                                     "lock-camera.open"));
  } else if (g_str_equal (method, "Activate")) {
    g_action_group_activate_action (G_ACTION_GROUP (shell), "lock-camera.open", NULL);
  } else if (g_str_equal (method, "Running")) {
    gboolean running = FALSE;

    if (camera) {
      g_object_get (camera, "running", &running, NULL);
      g_assert_cmpint (running, ==, phosh_lock_camera_get_running (camera));
    }
    reply = g_variant_new ("(b)", running);
  } else if (g_str_equal (method, "Lock")) {
    gboolean locked;

    g_variant_get (params, "(b)", &locked);
    g_object_set (shell, "locked", locked, NULL);
  } else if (g_str_equal (method, "Blank")) {
    gboolean blank;

    g_variant_get (params, "(b)", &blank);
    g_object_set (shell, "shell-state", blank ? PHOSH_STATE_BLANKED : 0, NULL);
  } else if (g_str_equal (method, "Call")) {
    const char *handle;

    g_variant_get (params, "(&s)", &handle);
    if (calls)
      g_object_set (calls, "active-call", *handle ? handle : NULL, NULL);
  } else if (g_str_equal (method, "Setting")) {
    g_autoptr (GSettings) settings = g_settings_new ("org.plinius.display");
    gboolean on;

    g_variant_get (params, "(b)", &on);
    g_settings_set_boolean (settings, "lockscreen-camera", on);
  } else {
    g_clear_object (&camera);
  }
  fflush (stdout);
  g_dbus_method_invocation_return_value (invocation, reply);
}

static gboolean
on_term (gpointer loop)
{
  g_main_loop_quit (loop);
  return G_SOURCE_REMOVE;
}

int
main (void)
{
  static const GDBusInterfaceVTable vtable = { on_call, NULL, NULL, { 0 } };
  g_autoptr (GError) err = NULL;
  g_autoptr (GDBusConnection) bus = NULL;
  g_autoptr (GDBusNodeInfo) info = NULL;
  g_autoptr (GVariant) reply = NULL;
  g_autoptr (GMainLoop) loop = g_main_loop_new (NULL, FALSE);

  setvbuf (stdout, NULL, _IOLBF, 0);
  with_global = g_strcmp0 (g_getenv ("LOCK_CAMERA_GLOBAL"), "0") != 0;
  with_screen = g_strcmp0 (g_getenv ("LOCK_CAMERA_SCREEN"), "0") != 0;
  shell = g_object_new (PHOSH_TYPE_SHELL, "locked", TRUE, NULL);
  if (g_strcmp0 (g_getenv ("LOCK_CAMERA_CALLS"), "0") != 0)
    calls = g_object_new (PHOSH_TYPE_CALLS_MANAGER, NULL);
  camera = phosh_lock_camera_new (shell);

  {
    g_autoptr (PhoshShell) owner = NULL;

    g_object_get (camera, "shell", &owner, NULL);
    g_assert_true (owner == shell);
  }

  bus = g_dbus_connection_new_for_address_sync (g_getenv ("TEST_BUS"),
                                                G_DBUS_CONNECTION_FLAGS_AUTHENTICATION_CLIENT |
                                                G_DBUS_CONNECTION_FLAGS_MESSAGE_BUS_CONNECTION,
                                                NULL, NULL, &err);
  g_assert_no_error (err);
  info = g_dbus_node_info_new_for_xml (introspection, &err);
  g_assert_no_error (err);
  g_dbus_connection_register_object (bus, "/test", info->interfaces[0], &vtable, NULL, NULL, &err);
  g_assert_no_error (err);
  reply = g_dbus_connection_call_sync (bus, "org.freedesktop.DBus", "/org/freedesktop/DBus",
                                       "org.freedesktop.DBus", "RequestName",
                                       g_variant_new ("(su)", "org.plinius.Test", 0), NULL,
                                       G_DBUS_CALL_FLAGS_NONE, 5000, NULL, &err);
  g_assert_no_error (err);
  printf ("ready\n");

  g_unix_signal_add (SIGTERM, on_term, loop);
  g_main_loop_run (loop);

  g_clear_object (&camera);
  /* Dropped: the action is gone from the shell */
  g_assert_false (g_action_group_has_action (G_ACTION_GROUP (shell), "lock-camera.open"));
  g_clear_object (&calls);
  g_clear_object (&shell);
  printf ("exit\n");
  return 0;
}

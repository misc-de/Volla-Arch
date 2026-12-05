/*
 * Host harness for the microphone key of the on-screen keyboard (stevia-plinius 0002, 0008,
 * 0009, 0012, 0013): Stevia's PosInputSurface (src/pos-input-surface.c of the prepared tree) is
 * included here and driven by a script of steps given as arguments; PosOskWidget comes from
 * stevia_osk_access.c, PosEmojiPicker from stevia_emoji_access.c (both with a few accessors),
 * everything else from Stevia's own static library.
 *
 * Only the two ends that need a compositor are stand-ins (showing the layer surface itself is
 * left out: "visible" sets the keyboard's state only):
 * - PosInputMethod (zwp_input_method_v2): a field's state (active, purpose, hint, surrounding
 *   text) is applied the way the real one applies the compositor's "done"; what Stevia sends
 *   is printed ("commit <text>").
 * - PosVirtualKeyboard (zwp_virtual_keyboard_v1): the keymaps Stevia sends are compiled with
 *   xkbcommon and every key press is decoded with them, so "typed" is the text an app would get.
 * Feedback (libfeedback) is caught where Stevia triggers it ("feedback <event>").
 *
 * Typing with word suggestions (stevia-plinius 0015) runs through the same surface: "key" feeds
 * a symbol as a key of the keyboard does, "pick" taps a suggestion of the bar, "completions"
 * prints the bar. The words completer is compiled into the program from the tree with its
 * lists taken from $PLINIUS_TEST_WORDS_DIR (stevia_harness.harness_program()).
 *
 * The dictation service is a stand-in for org.plinius.Dictate1 on the private session bus the
 * test starts, served from a thread of its own with the introspection XML of the real service
 * (plinius-dictated.c, passed in a file): it prints each call ("call Start"), answers Start as
 * the script says and emits the signals the script asks for, to the caller as the real one does.
 *
 * Output: one line per event or query; GLib warnings and criticals as "WARNING"/"CRITICAL".
 */

#include "pos-input-surface.c"

#include "stevia_osk_access.h"

void plinius_test_emoji_picker_skip_fill (PosEmojiPicker *self);

#include <handy.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <xkbcommon/xkbcommon.h>

static GMutex out_lock;

static void G_GNUC_PRINTF (1, 2)
out (const char *fmt, ...)
{
  va_list args;

  g_mutex_lock (&out_lock);
  va_start (args, fmt);
  vprintf (fmt, args);
  va_end (args);
  putchar ('\n');
  fflush (stdout);
  g_mutex_unlock (&out_lock);
}


static GLogWriterOutput
log_writer (GLogLevelFlags level, const GLogField *fields, gsize n_fields, gpointer data)
{
  const char *message = NULL, *domain = "";
  const char *kind;

  if (level & G_LOG_LEVEL_CRITICAL)
    kind = "CRITICAL";
  else if (level & G_LOG_LEVEL_WARNING)
    kind = "WARNING";
  else if ((level & G_LOG_LEVEL_DEBUG) && g_getenv ("HARNESS_DEBUG"))
    kind = "DEBUG";
  else
    return G_LOG_WRITER_HANDLED;

  for (gsize i = 0; i < n_fields; i++) {
    if (g_str_equal (fields[i].key, "MESSAGE"))
      message = fields[i].value;
    else if (g_str_equal (fields[i].key, "GLIB_DOMAIN"))
      domain = fields[i].value;
  }
  out ("%s %s: %s", kind, domain, message ?: "");
  return G_LOG_WRITER_HANDLED;
}

/* ----- PosInputMethod: the field as the compositor reports it ----- */

struct _PosInputMethod {
  GObject     parent;
  PosImState  pending;
  PosImState  submitted;
  guint       serial;
};

enum {
  IM_PROP_0,
  IM_PROP_ACTIVE,
  IM_PROP_SURROUNDING_TEXT,
  IM_PROP_TEXT_CHANGE_CAUSE,
  IM_PROP_PURPOSE,
  IM_PROP_HINT,
  IM_PROP_LAST_PROP
};
static GParamSpec *im_props[IM_PROP_LAST_PROP];

G_DEFINE_TYPE (PosInputMethod, pos_input_method, G_TYPE_OBJECT)

static void
pos_input_method_get_property (GObject *object, guint id, GValue *value, GParamSpec *pspec)
{
  PosInputMethod *self = POS_INPUT_METHOD (object);

  switch (id) {
  case IM_PROP_ACTIVE:
    g_value_set_boolean (value, self->submitted.active);
    break;
  case IM_PROP_SURROUNDING_TEXT:
    g_value_set_string (value, self->submitted.surrounding_text);
    break;
  case IM_PROP_TEXT_CHANGE_CAUSE:
    g_value_set_enum (value, self->submitted.text_change_cause);
    break;
  case IM_PROP_PURPOSE:
    g_value_set_enum (value, self->submitted.purpose);
    break;
  case IM_PROP_HINT:
    g_value_set_enum (value, self->submitted.hint);
    break;
  default:
    G_OBJECT_WARN_INVALID_PROPERTY_ID (object, id, pspec);
  }
}

static void
pos_input_method_finalize (GObject *object)
{
  PosInputMethod *self = POS_INPUT_METHOD (object);

  g_free (self->pending.surrounding_text);
  g_free (self->submitted.surrounding_text);
  G_OBJECT_CLASS (pos_input_method_parent_class)->finalize (object);
}

static void
pos_input_method_class_init (PosInputMethodClass *klass)
{
  GObjectClass *object_class = G_OBJECT_CLASS (klass);

  object_class->get_property = pos_input_method_get_property;
  object_class->finalize = pos_input_method_finalize;
  /* As the real one: the compositor's raw values (a hint is a set of bits) */
  im_props[IM_PROP_ACTIVE] = g_param_spec_boolean ("active", "", "", FALSE, G_PARAM_READABLE);
  im_props[IM_PROP_SURROUNDING_TEXT] = g_param_spec_string ("surrounding-text", "", "", NULL,
                                                            G_PARAM_READABLE);
  im_props[IM_PROP_TEXT_CHANGE_CAUSE] = g_param_spec_uint ("text-change-cause", "", "", 0,
                                                           G_MAXUINT, 0, G_PARAM_READABLE);
  im_props[IM_PROP_PURPOSE] = g_param_spec_uint ("purpose", "", "", 0, G_MAXUINT, 0,
                                                 G_PARAM_READABLE);
  im_props[IM_PROP_HINT] = g_param_spec_uint ("hint", "", "", 0, G_MAXUINT, 0, G_PARAM_READABLE);
  g_object_class_install_properties (object_class, IM_PROP_LAST_PROP, im_props);
}

static void
pos_input_method_init (PosInputMethod *self)
{
}

PosInputMethod *
pos_input_method_new (gpointer manager, gpointer seat)
{
  return g_object_new (POS_TYPE_INPUT_METHOD, NULL);
}

/* What the real one does on the compositor's "done": apply the pending state, notify changes */
static void
im_done (PosInputMethod *self)
{
  PosImState current = self->submitted;

  self->serial++;
  g_object_freeze_notify (G_OBJECT (self));
  self->submitted = self->pending;
  self->submitted.surrounding_text = g_strdup (self->pending.surrounding_text);

  if (current.active != self->submitted.active)
    g_object_notify_by_pspec (G_OBJECT (self), im_props[IM_PROP_ACTIVE]);
  if (g_strcmp0 (current.surrounding_text, self->submitted.surrounding_text) ||
      current.cursor != self->submitted.cursor || current.anchor != self->submitted.anchor)
    g_object_notify_by_pspec (G_OBJECT (self), im_props[IM_PROP_SURROUNDING_TEXT]);
  if (current.text_change_cause != self->submitted.text_change_cause)
    g_object_notify_by_pspec (G_OBJECT (self), im_props[IM_PROP_TEXT_CHANGE_CAUSE]);
  if (current.purpose != self->submitted.purpose)
    g_object_notify_by_pspec (G_OBJECT (self), im_props[IM_PROP_PURPOSE]);
  if (current.hint != self->submitted.hint)
    g_object_notify_by_pspec (G_OBJECT (self), im_props[IM_PROP_HINT]);
  g_object_thaw_notify (G_OBJECT (self));
  g_free (current.surrounding_text);
}

gboolean
pos_input_method_get_active (PosInputMethod *self)
{
  g_return_val_if_fail (POS_IS_INPUT_METHOD (self), FALSE);
  return self->submitted.active;
}

PosInputMethodTextChangeCause
pos_input_method_get_text_change_cause (PosInputMethod *self)
{
  g_return_val_if_fail (POS_IS_INPUT_METHOD (self), POS_INPUT_METHOD_TEXT_CHANGE_CAUSE_IM);
  return self->submitted.text_change_cause;
}

PosInputMethodPurpose
pos_input_method_get_purpose (PosInputMethod *self)
{
  g_return_val_if_fail (POS_IS_INPUT_METHOD (self), POS_INPUT_METHOD_PURPOSE_NORMAL);
  return self->submitted.purpose;
}

PosInputMethodHint
pos_input_method_get_hint (PosInputMethod *self)
{
  g_return_val_if_fail (POS_IS_INPUT_METHOD (self), POS_INPUT_METHOD_HINT_NONE);
  return self->submitted.hint;
}

const char *
pos_input_method_get_surrounding_text (PosInputMethod *self, guint *anchor, guint *cursor)
{
  g_return_val_if_fail (POS_IS_INPUT_METHOD (self), NULL);
  if (anchor)
    *anchor = self->submitted.anchor;
  if (cursor)
    *cursor = self->submitted.cursor;
  return self->submitted.surrounding_text;
}

guint
pos_input_method_get_serial (PosInputMethod *self)
{
  return self->serial;
}

void
pos_input_method_send_string (PosInputMethod *self, const char *string, gboolean commit)
{
  out ("commit %s", string);
}

void
pos_input_method_send_preedit (PosInputMethod *self, const char *preedit, guint cstart,
                               guint cend, gboolean commit)
{
  if (preedit && *preedit)
    out ("preedit %s", preedit);
}

void
pos_input_method_delete_surrounding_text (PosInputMethod *self, guint before_length,
                                          guint after_length, gboolean commit)
{
  out ("delete %u %u", before_length, after_length);
}

void
pos_input_method_commit (PosInputMethod *self)
{
}

/* ----- PosVirtualKeyboard: keymaps and key presses decoded as an app would ----- */

struct _PosVirtualKeyboard {
  GObject             parent;
  struct xkb_context *context;
  struct xkb_keymap  *keymap;
  char               *first_keymap;  /* the layout's, set when the keyboard starts */
  guint               n_keymaps;
  guint               depressed;
  GString            *typed;
  gboolean            backspace_seen;
};

G_DEFINE_TYPE (PosVirtualKeyboard, pos_virtual_keyboard, G_TYPE_OBJECT)

static void
pos_virtual_keyboard_finalize (GObject *object)
{
  PosVirtualKeyboard *self = POS_VIRTUAL_KEYBOARD (object);

  g_clear_pointer (&self->keymap, xkb_keymap_unref);
  g_clear_pointer (&self->context, xkb_context_unref);
  g_free (self->first_keymap);
  g_string_free (self->typed, TRUE);
  G_OBJECT_CLASS (pos_virtual_keyboard_parent_class)->finalize (object);
}

static void
pos_virtual_keyboard_class_init (PosVirtualKeyboardClass *klass)
{
  G_OBJECT_CLASS (klass)->finalize = pos_virtual_keyboard_finalize;
}

static void
pos_virtual_keyboard_init (PosVirtualKeyboard *self)
{
  self->context = xkb_context_new (XKB_CONTEXT_NO_ENVIRONMENT_NAMES);
  self->typed = g_string_new (NULL);
}

PosVirtualKeyboard *
pos_virtual_keyboard_new (struct zwp_virtual_keyboard_manager_v1 *manager, struct wl_seat *seat)
{
  return g_object_new (POS_TYPE_VIRTUAL_KEYBOARD, NULL);
}

void
pos_virtual_keyboard_set_keymap (PosVirtualKeyboard *self, const char *keymap)
{
  g_clear_pointer (&self->keymap, xkb_keymap_unref);
  self->keymap = xkb_keymap_new_from_string (self->context, keymap, XKB_KEYMAP_FORMAT_TEXT_V1,
                                             XKB_KEYMAP_COMPILE_NO_FLAGS);
  if (self->keymap == NULL)
    out ("keymap INVALID");
  if (self->first_keymap == NULL)
    self->first_keymap = g_strdup (keymap);
  self->n_keymaps++;
  out ("keymap %s", g_strcmp0 (keymap, self->first_keymap) == 0 ? "layout" : "other");
}

void
pos_virtual_keyboard_set_modifiers (PosVirtualKeyboard *self,
                                    PosVirtualKeyboardModifierFlags depressed,
                                    PosVirtualKeyboardModifierFlags latched,
                                    PosVirtualKeyboardModifierFlags locked)
{
  self->depressed = depressed;
}

void
pos_virtual_keyboard_press (PosVirtualKeyboard *self, guint keycode)
{
  struct xkb_state *state;
  char buf[64] = "";

  if (self->keymap == NULL)
    return;
  state = xkb_state_new (self->keymap);
  xkb_state_update_mask (state, self->depressed, 0, 0, 0, 0, 0);
  /* Wayland sends evdev codes: xkb's are 8 higher */
  xkb_state_key_get_utf8 (state, keycode + 8, buf, sizeof buf);
  if (xkb_state_key_get_one_sym (state, keycode + 8) == XKB_KEY_BackSpace)
    self->backspace_seen = TRUE;
  xkb_state_unref (state);
  /* Only text: the keyboard's own BackSpace a second after its start (delayed_init) is not */
  if (!g_unichar_iscntrl (g_utf8_get_char (buf)))
    g_string_append (self->typed, buf);
}

void
pos_virtual_keyboard_release (PosVirtualKeyboard *self, guint keycode)
{
}

/* ----- Feedback: caught where Stevia triggers it ----- */

void
lfb_event_trigger_feedback_async (LfbEvent *event, GCancellable *cancellable,
                                  GAsyncReadyCallback callback, gpointer user_data)
{
  out ("feedback %s", lfb_event_get_event (event));
}

/* ----- The dictation service on the private session bus, in a thread of its own ----- */

typedef struct {
  GMainContext    *context;
  GDBusConnection *bus;
  GDBusNodeInfo   *info;
  char            *start_reply;  /* ok, error, delay=<ms> or never */
  char            *caller;       /* unique name of the last Start's caller */
  guint            owner_id;
  gboolean         ready;
  GMutex           lock;
  GCond            cond;
} Service;

static Service svc;

static gboolean
reply_later (gpointer data)
{
  GDBusMethodInvocation *inv = data;

  g_dbus_method_invocation_return_value (inv, NULL);
  return G_SOURCE_REMOVE;
}

static void
on_service_call (GDBusConnection *bus, const char *sender, const char *path, const char *iface,
                 const char *method, GVariant *params, GDBusMethodInvocation *inv, gpointer data)
{
  g_autofree char *reply = NULL;

  out ("call %s", method);
  if (!g_str_equal (method, "Start")) {
    g_dbus_method_invocation_return_value (inv, NULL);
    return;
  }

  g_mutex_lock (&svc.lock);
  g_set_str (&svc.caller, sender);
  reply = g_strdup (svc.start_reply);
  g_mutex_unlock (&svc.lock);

  if (g_str_equal (reply, "error")) {
    g_dbus_method_invocation_return_dbus_error (inv, "org.plinius.Dictate1.Error.Microphone",
                                                "No microphone");
  } else if (g_str_equal (reply, "never")) {
    /* A service that hangs: the call stays open (the invocation is kept, never answered) */
    g_object_ref (inv);
  } else if (g_str_has_prefix (reply, "delay=")) {
    GSource *source = g_timeout_source_new (atoi (reply + 6));

    g_source_set_callback (source, reply_later, inv, NULL);
    g_source_attach (source, svc.context);
    g_source_unref (source);
  } else {
    g_dbus_method_invocation_return_value (inv, NULL);
  }
}

static GVariant *
on_service_get_property (GDBusConnection *bus, const char *sender, const char *path,
                         const char *iface, const char *name, GError **error, gpointer data)
{
  return g_variant_new_string ("idle");
}

static const GDBusInterfaceVTable service_vtable = {
  .method_call = on_service_call,
  .get_property = on_service_get_property,
};

static void
on_service_name (GDBusConnection *bus, const char *name, gpointer data)
{
  g_mutex_lock (&svc.lock);
  svc.ready = TRUE;
  g_cond_signal (&svc.cond);
  g_mutex_unlock (&svc.lock);
}

static gpointer
service_thread (gpointer data)
{
  const char *xml_file = data;
  g_autofree char *xml = NULL;
  g_autoptr (GError) err = NULL;
  g_autoptr (GMainLoop) loop = NULL;

  g_main_context_push_thread_default (svc.context);
  loop = g_main_loop_new (svc.context, FALSE);
  if (!g_file_get_contents (xml_file, &xml, NULL, &err))
    g_error ("Service XML: %s", err->message);
  svc.info = g_dbus_node_info_new_for_xml (xml, &err);
  if (svc.info == NULL)
    g_error ("Service XML: %s", err->message);
  svc.bus = g_dbus_connection_new_for_address_sync (g_getenv ("DBUS_SESSION_BUS_ADDRESS"),
                                                    G_DBUS_CONNECTION_FLAGS_AUTHENTICATION_CLIENT |
                                                    G_DBUS_CONNECTION_FLAGS_MESSAGE_BUS_CONNECTION,
                                                    NULL, NULL, &err);
  if (svc.bus == NULL)
    g_error ("Service bus: %s", err->message);
  if (!g_dbus_connection_register_object (svc.bus, DICTATE_PATH,
                                          g_dbus_node_info_lookup_interface (svc.info,
                                                                             DICTATE_IFACE),
                                          &service_vtable, NULL, NULL, &err))
    g_error ("Service object: %s", err->message);
  svc.owner_id = g_bus_own_name_on_connection (svc.bus, DICTATE_BUS_NAME,
                                               G_BUS_NAME_OWNER_FLAGS_NONE,
                                               on_service_name, NULL, NULL, NULL);
  g_main_loop_run (loop);
  return NULL;
}

static void
service_start (const char *xml_file)
{
  svc.context = g_main_context_new ();
  g_thread_new ("dictate-service", service_thread, (gpointer) xml_file);
  g_mutex_lock (&svc.lock);
  while (!svc.ready)
    g_cond_wait (&svc.cond, &svc.lock);
  g_mutex_unlock (&svc.lock);
}

/* ----- The keyboard ----- */

static PosInputSurface *surface;
static PosInputMethod *im;
static PosVirtualKeyboard *vk;
static PosOskWidget *osk;          /* the osk the touch and query steps work on */
static GtkWidget *osk_window;      /* an osk of its own lives in an offscreen window */
static guint signals_seen;

static void
iterate_ms (guint ms)
{
  gint64 end = g_get_monotonic_time () + ms * 1000;

  while (g_get_monotonic_time () < end) {
    while (g_main_context_iteration (NULL, FALSE))
      ;
    g_usleep (2000);
  }
  while (g_main_context_iteration (NULL, FALSE))
    ;
}

static void
on_signal_seen (GDBusConnection *bus, const char *sender, const char *path, const char *iface,
                const char *signal, GVariant *params, gpointer data)
{
  signals_seen++;
}

static void
on_osk_signal (PosOskWidget *widget, const char *symbol, gpointer data)
{
  out ("signal %s %s", (const char *) data, symbol ?: "-");
}

static void
watch_osk (PosOskWidget *widget)
{
  g_signal_connect (widget, "key-down", G_CALLBACK (on_osk_signal), "key-down");
  g_signal_connect (widget, "key-up", G_CALLBACK (on_osk_signal), "key-up");
  g_signal_connect (widget, "key-cancelled", G_CALLBACK (on_osk_signal), "key-cancelled");
  g_signal_connect (widget, "key-symbol", G_CALLBACK (on_osk_signal), "key-symbol");
}

static void
allocate (PosOskWidget *widget, int width, int height)
{
  GtkAllocation alloc = { 0, 0, width, height };
  int min, nat;

  gtk_widget_get_preferred_width (GTK_WIDGET (widget), &min, &nat);
  gtk_widget_get_preferred_height_for_width (GTK_WIDGET (widget), width, &min, &nat);
  gtk_widget_size_allocate (GTK_WIDGET (widget), &alloc);
}

static void
make_surface (void)
{
  PosVkDriver *driver;
  PosCompleterManager *completers;

  im = pos_input_method_new (NULL, NULL);
  vk = pos_virtual_keyboard_new (NULL, NULL);
  driver = pos_vk_driver_new (vk);
  completers = pos_completer_manager_new ();
  surface = g_object_new (POS_TYPE_INPUT_SURFACE,
                          "input-method", im,
                          "keyboard-driver", driver,
                          "completer-manager", completers,
                          NULL);
  g_object_unref (driver);
  g_object_unref (completers);
  /* The emoji picker fills its few thousand buttons in an idle: a second for nothing here */
  plinius_test_emoji_picker_skip_fill (POS_EMOJI_PICKER (surface->emoji_picker));
  /* Each osk as the surface lays it out on a phone: 360 x 200, keys 50 high */
  for (guint i = 0; i < surface->osks->len; i++) {
    PosOskWidget *widget = g_ptr_array_index (surface->osks, i);

    pos_osk_widget_set_key_height (widget, 50);
    allocate (widget, 360, 200);
    watch_osk (widget);
  }
  osk = surface->osks->len ? g_ptr_array_index (surface->osks, 0) : NULL;
  /* To know when a signal of the service has reached the keyboard (see emit()) */
  if (surface->session_bus)
    g_dbus_connection_signal_subscribe (surface->session_bus, DICTATE_BUS_NAME, DICTATE_IFACE,
                                        NULL, DICTATE_PATH, NULL, G_DBUS_SIGNAL_FLAGS_NONE,
                                        on_signal_seen, NULL, NULL);
  out ("surface %u osks", surface->osks->len);
}

/*
 * A second or two after its start the keyboard sends a BackSpace from a timeout that is not
 * removed when it goes (delayed_init): destroyed before that, the timeout would use a freed
 * keyboard. Stevia's keyboard lives as long as the session; destroyed here only after it.
 */
static void
destroy_surface (void)
{
  gint64 deadline = g_get_monotonic_time () + 3 * G_USEC_PER_SEC;

  while (!vk->backspace_seen && g_get_monotonic_time () < deadline)
    iterate_ms (20);
  gtk_widget_destroy (GTK_WIDGET (surface));
  surface = NULL;
  osk = NULL;
  out ("destroyed");
  /* Nothing of it may run any more (tail, idle and start timers, D-Bus replies) */
  iterate_ms (500);
}

static void
make_osk (const char *layout)
{
  g_autoptr (GError) err = NULL;

  /* <layout>[+<variant>], as the layout files are named */
  g_auto (GStrv) parts = g_strsplit (layout, "+", 2);

  osk = pos_osk_widget_new (PHOSH_OSK_FEATURE_DEFAULT);
  if (!pos_osk_widget_set_layout (osk, layout, layout, layout, parts[0], parts[1], &err)) {
    out ("osk ERROR %s", err->message);
    exit (1);
  }
  pos_osk_widget_set_key_height (osk, 50);
  osk_window = gtk_offscreen_window_new ();
  gtk_container_add (GTK_CONTAINER (osk_window), GTK_WIDGET (osk));
  gtk_widget_show_all (osk_window);
  allocate (osk, 360, 200);
  watch_osk (osk);
  out ("osk %s", layout);
}

/* Key description: what it shows, its width, its style; "*" for an expanding key */
static char *
describe_key (PosOskKey *key)
{
  g_autofree char *style = NULL;
  g_autofree char *owned = NULL;
  const char *what;

  g_object_get (key, "style", &style, NULL);
  if (plinius_test_osk_is_dictation_key (key))
    what = "MIC";
  else if (g_strcmp0 (pos_osk_key_get_symbol (key), " ") == 0)
    what = "SPACE";
  else if (pos_osk_key_get_icon (key))
    what = pos_osk_key_get_icon (key);
  else
    what = pos_osk_key_get_label (key) ?: pos_osk_key_get_symbol (key) ?: "?";
  /* Labels may have lines of their own (ABC) */
  owned = g_strdelimit (g_strdup (what), "\n ", '_');
  return g_strdup_printf ("%s=%.2f%s%s%s", owned, pos_osk_key_get_width (key),
                          pos_osk_key_get_expand (key) ? "*" : "", style ? "/" : "", style ?: "");
}

static void
print_rows (PosOskWidget *widget)
{
  for (int l = 0; l <= POS_OSK_WIDGET_LAST_LAYER; l++) {
    GPtrArray *keys;
    double width;
    g_autoptr (GString) line = g_string_new (NULL);

    if (!plinius_test_osk_bottom_row (widget, l, &keys, &width))
      continue;
    for (guint k = 0; k < keys->len; k++) {
      g_autofree char *d = describe_key (g_ptr_array_index (keys, k));
      g_string_append_printf (line, " %s", d);
    }
    out ("row %d width=%.2f:%s", l, width, line->str);
  }
}

/* The key's box in the osk: of the microphone, or of the first key with this symbol */
static const GdkRectangle *
find_box (const char *what)
{
  PosOskWidgetLayer layer = pos_osk_widget_get_layer (osk);
  GPtrArray *keys;
  double width;

  if (!plinius_test_osk_bottom_row (osk, layer, &keys, &width))
    return NULL;
  for (guint k = 0; k < keys->len; k++) {
    PosOskKey *key = g_ptr_array_index (keys, k);

    if (g_str_equal (what, "mic") ? plinius_test_osk_is_dictation_key (key) :
        g_strcmp0 (pos_osk_key_get_symbol (key), what) == 0)
      return pos_osk_key_get_box (key);
  }
  return NULL;
}

static void
touch (GdkEventType type, const char *what)
{
  const GdkRectangle *box;
  GdkEventTouch event = { 0 };

  /* GTK would allocate again after the key was shown or hidden (queue_resize) */
  if (type == GDK_TOUCH_BEGIN)
    allocate (osk, 360, 200);
  box = find_box (what);

  if (box == NULL || box->width <= 0) {
    out ("touch NOKEY %s", what);
    return;
  }
  event.type = type;
  event.x = box->x + box->width / 2.0;
  event.y = box->y + box->height / 2.0;
  event.sequence = (GdkEventSequence *) GINT_TO_POINTER (1);
  GTK_WIDGET_GET_CLASS (osk)->touch_event (GTK_WIDGET (osk), &event);
}

/*
 * Pixels of the osk drawn now: a hash of those inside the microphone key and of the others.
 * clipped: drawn as the animation redraws, only the microphone key's area.
 */
static void
draw_hashes (gboolean clipped)
{
  int w = gtk_widget_get_allocated_width (GTK_WIDGET (osk));
  int h = gtk_widget_get_allocated_height (GTK_WIDGET (osk));
  cairo_surface_t *img = cairo_image_surface_create (CAIRO_FORMAT_ARGB32, w, h);
  cairo_t *cr = cairo_create (img);
  const GdkRectangle *box = find_box ("mic");
  guint32 inside = 5381, outside = 5381;
  guint32 *data;
  int stride;

  if (clipped && box) {
    cairo_rectangle (cr, box->x, box->y, box->width, box->height);
    cairo_clip (cr);
  }
  gtk_widget_draw (GTK_WIDGET (osk), cr);
  cairo_surface_flush (img);
  data = (guint32 *) cairo_image_surface_get_data (img);
  stride = cairo_image_surface_get_stride (img) / 4;
  for (int y = 0; y < h; y++) {
    for (int x = 0; x < w; x++) {
      gboolean in = box && x >= box->x && x < box->x + box->width &&
        y >= box->y && y < box->y + box->height;
      guint32 *hash = in ? &inside : &outside;

      *hash = *hash * 33 + data[y * stride + x];
    }
  }
  out ("draw mic=%08x rest=%08x", inside, outside);
  cairo_destroy (cr);
  cairo_surface_destroy (img);
}

static void
print_state (void)
{
  guint activity;
  double level, shown;
  gboolean ticking, active;
  PosOskKey *mic = osk ? plinius_test_osk_dictation_key (osk) : NULL;
  g_autofree char *style = NULL;

  if (mic)
    g_object_get (mic, "style", &style, NULL);
  if (osk) {
    plinius_test_osk_dictation_state (osk, &activity, &level, &shown, &ticking, &active);
    out ("key shown=%d lit=%d style=%s activity=%u level=%.2f drawn=%.2f ticking=%d",
         mic != NULL, active, style ?: "-", activity, level, shown, ticking);
  }
  if (surface)
    out ("dictation shown=%d on=%d accept=%d held=%d activity=%s",
         surface->dictate_shown, surface->dictating, surface->dictate_accept,
         surface->dictate_held, surface->dictate_activity ?: "-");
}

/* im:active=1,purpose=7,hint=0xc0,text=Hello,cursor=5,cause=1 (cursor in bytes, as on the
   wire; cause 0: the input method changed the text, 1: something else did) */
static void
set_field (const char *spec)
{
  g_auto (GStrv) parts = g_strsplit (spec, ",", -1);

  for (int i = 0; parts[i]; i++) {
    g_auto (GStrv) kv = g_strsplit (parts[i], "=", 2);

    if (g_str_equal (kv[0], "active"))
      im->pending.active = atoi (kv[1]);
    else if (g_str_equal (kv[0], "purpose"))
      im->pending.purpose = atoi (kv[1]);
    else if (g_str_equal (kv[0], "hint"))
      im->pending.hint = strtoul (kv[1], NULL, 0);
    else if (g_str_equal (kv[0], "text"))
      g_set_str (&im->pending.surrounding_text, *kv[1] ? kv[1] : NULL);
    else if (g_str_equal (kv[0], "cursor"))
      im->pending.cursor = im->pending.anchor = atoi (kv[1]);
    else if (g_str_equal (kv[0], "cause"))
      im->pending.text_change_cause = atoi (kv[1]);
  }
  im_done (im);
}

/* Emits a signal of the service; waits until it reached the keyboard, or 300 ms if nobody
   is to get it any more (wait_for_it FALSE) */
static void
emit (const char *spec, gboolean wait_for_it)
{
  g_auto (GStrv) parts = g_strsplit (spec, ":", 2);
  g_autofree char *caller = NULL;
  g_autoptr (GError) err = NULL;
  GVariant *params;
  guint before = signals_seen;
  gint64 deadline;

  /* <Signal>:<value>, or <Signal>:int:<n> for arguments of the wrong type */
  if (g_str_has_prefix (parts[1], "int:"))
    params = g_variant_new ("(i)", atoi (parts[1] + 4));
  else if (g_str_equal (parts[0], "Level"))
    params = g_variant_new ("(d)", g_ascii_strtod (parts[1], NULL));
  else
    params = g_variant_new ("(s)", parts[1]);
  g_mutex_lock (&svc.lock);
  caller = g_strdup (svc.caller);
  g_mutex_unlock (&svc.lock);
  /* As the real service: to its caller only, once there is one */
  if (!g_dbus_connection_emit_signal (svc.bus, caller, DICTATE_PATH, DICTATE_IFACE, parts[0],
                                      params, &err))
    out ("emit ERROR %s", err->message);
  g_dbus_connection_flush_sync (svc.bus, NULL, NULL);
  if (!wait_for_it) {
    iterate_ms (300);
    return;
  }
  deadline = g_get_monotonic_time () + 3 * G_USEC_PER_SEC;
  while (signals_seen == before && g_get_monotonic_time () < deadline)
    g_main_context_iteration (NULL, FALSE);
  if (signals_seen == before)
    out ("emit TIMEOUT %s", parts[0]);
  iterate_ms (10);
}

static void
on_test_action (GSimpleAction *action, GVariant *parameter, gpointer data)
{
  out ("action %s", g_action_get_name (G_ACTION (action)));
}

static void
step (const char *arg)
{
  g_auto (GStrv) cmd = g_strsplit (arg, ":", 2);
  const char *name = cmd[0];
  const char *val = cmd[1] ?: "";

  out ("> %s", arg);
  if (g_str_equal (name, "surface")) {
    make_surface ();
  } else if (g_str_equal (name, "osk")) {
    make_osk (val);
  } else if (g_str_equal (name, "service")) {
    service_start (val);
  } else if (g_str_equal (name, "start-reply")) {
    g_mutex_lock (&svc.lock);
    g_set_str (&svc.start_reply, val);
    g_mutex_unlock (&svc.lock);
  } else if (g_str_equal (name, "field")) {
    set_field (val);
  } else if (g_str_equal (name, "visible")) {
    pos_input_surface_set_visible (surface, atoi (val));
    /* Showing or hiding the layer surface itself needs the compositor: only the state */
    g_clear_handle_id (&surface->animation.id, g_source_remove);
  } else if (g_str_equal (name, "enabled")) {
    g_autoptr (GSettings) settings = g_settings_new (DICTATE_SCHEMA);

    g_settings_set_boolean (settings, "enabled", atoi (val));
    iterate_ms (10);
  } else if (g_str_equal (name, "rows")) {
    print_rows (osk);
  } else if (g_str_equal (name, "all-rows")) {
    for (guint i = 0; i < surface->osks->len; i++) {
      PosOskWidget *widget = g_ptr_array_index (surface->osks, i);

      out ("osk %s", pos_osk_widget_get_name (widget));
      print_rows (widget);
    }
    out ("osk terminal");
    print_rows (POS_OSK_WIDGET (surface->osk_terminal));
  } else if (g_str_equal (name, "dictation")) {
    pos_osk_widget_set_dictation (osk, atoi (val));
    allocate (osk, 360, 200);
  } else if (g_str_equal (name, "lit")) {
    pos_osk_widget_set_dictation_active (osk, atoi (val));
  } else if (g_str_equal (name, "activity")) {
    pos_osk_widget_set_dictation_activity (osk, *val ? val : NULL);
  } else if (g_str_equal (name, "level")) {
    pos_osk_widget_set_dictation_level (osk, g_ascii_strtod (val, NULL));
  } else if (g_str_equal (name, "frame")) {
    out ("frame more=%d", plinius_test_osk_dictation_step (osk, atoi (val)));
  } else if (g_str_equal (name, "layer")) {
    pos_osk_widget_set_layer (osk, atoi (val));
  } else if (g_str_equal (name, "relayout")) {
    g_autoptr (GError) err = NULL;
    if (!pos_osk_widget_set_layout (osk, val, val, val, val, NULL, &err))
      out ("relayout ERROR %s", err->message);
    allocate (osk, 360, 200);
  } else if (g_str_equal (name, "actions")) {
    g_autoptr (GSimpleActionGroup) group = g_simple_action_group_new ();
    g_auto (GStrv) names = g_strsplit (val, ",", -1);

    for (int i = 0; names[i]; i++) {
      g_autoptr (GSimpleAction) action = g_simple_action_new (names[i], NULL);

      g_signal_connect (action, "activate", G_CALLBACK (on_test_action), NULL);
      g_action_map_add_action (G_ACTION_MAP (group), G_ACTION (action));
    }
    gtk_widget_insert_action_group (GTK_WIDGET (osk), "win", G_ACTION_GROUP (group));
  } else if (g_str_equal (name, "press")) {
    touch (GDK_TOUCH_BEGIN, *val ? val : "mic");
  } else if (g_str_equal (name, "release")) {
    touch (GDK_TOUCH_END, *val ? val : "mic");
  } else if (g_str_equal (name, "slide")) {
    touch (GDK_TOUCH_UPDATE, val);
  } else if (g_str_equal (name, "tap")) {
    touch (GDK_TOUCH_BEGIN, "mic");
    iterate_ms (20);
    touch (GDK_TOUCH_END, "mic");
  } else if (g_str_equal (name, "action")) {
    g_action_group_activate_action (G_ACTION_GROUP (surface->action_map), val, NULL);
  } else if (g_str_equal (name, "emit")) {
    emit (val, TRUE);
  } else if (g_str_equal (name, "emit-unheard")) {
    emit (val, FALSE);
  } else if (g_str_equal (name, "wait")) {
    iterate_ms (atoi (val));
  } else if (g_str_equal (name, "destroy")) {
    destroy_surface ();
  } else if (g_str_equal (name, "state")) {
    print_state ();
  } else if (g_str_equal (name, "draw")) {
    draw_hashes (FALSE);
  } else if (g_str_equal (name, "draw-clipped")) {
    draw_hashes (TRUE);
  } else if (g_str_equal (name, "key")) {
    pos_input_surface_submit_symbol (surface, val);
  } else if (g_str_equal (name, "pick")) {
    on_completion_selected (surface, val);
  } else if (g_str_equal (name, "completions")) {
    g_auto (GStrv) completions = surface->completer ?
      pos_completer_get_completions (surface->completer) : NULL;
    g_autofree char *joined = completions ? g_strjoinv (" ", completions) : g_strdup ("");

    out ("completions [%s] active=%d", joined, pos_input_surface_is_completion_mode (surface));
    if (g_getenv ("HARNESS_DEBUG"))
      out ("completer=%s enabled=%d im=%d purpose=%d child=%s", surface->completer ?
           pos_completer_get_name (surface->completer) : "-", surface->completion_enabled,
           pos_input_method_get_active (im), pos_input_method_get_purpose (im),
           G_OBJECT_TYPE_NAME (hdy_deck_get_visible_child (surface->deck)));
  } else if (g_str_equal (name, "typed")) {
    out ("typed [%s] keymaps=%u", vk->typed->str, vk->n_keymaps);
    g_string_truncate (vk->typed, 0);
  } else {
    out ("UNKNOWN step %s", arg);
    exit (2);
  }
}

int
main (int argc, char **argv)
{
  g_log_set_writer_func (log_writer, NULL, NULL);
  g_mutex_init (&out_lock);
  svc.start_reply = g_strdup ("ok");

  if (!gtk_init_check (&argc, &argv)) {
    out ("NO DISPLAY");
    return 77;
  }
  hdy_init ();
  pos_init ();

  for (int i = 1; i < argc; i++)
    step (argv[i]);

  /*
   * Calls the keyboard sent may not have been printed by the service yet: a call of ours that
   * the service's thread answers after them (the D-Bus daemon keeps the order of a sender)
   */
  if (svc.bus && surface && surface->session_bus) {
    g_autoptr (GVariant) ret =
      g_dbus_connection_call_sync (surface->session_bus, DICTATE_BUS_NAME, DICTATE_PATH,
                                   "org.freedesktop.DBus.Properties", "Get",
                                   g_variant_new ("(ss)", DICTATE_IFACE, "State"), NULL,
                                   G_DBUS_CALL_FLAGS_NO_AUTO_START, 3000, NULL, NULL);
  }
  /* Not before the BackSpace of its start, see destroy_surface() */
  if (surface && vk->backspace_seen)
    destroy_surface ();
  out ("END");
  return 0;
}

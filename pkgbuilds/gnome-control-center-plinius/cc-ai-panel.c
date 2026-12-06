/*
 * cc-ai-panel.c
 *
 * Plinius: "AI", a panel of its own in the sidebar below Android, for plinius-ai (docs/PLAN-KI.md):
 * - Voice Assistant: the switch enables the user unit plinius-ai-assistant.service and starts it
 *   ("systemctl --user enable --now"), off disables and stops it; the language model server
 *   (plinius-ai-llm.service, PartOf= the assistant) goes with it. Whether it is on is the link
 *   "systemctl enable" makes, checked without a process. Without a model the switch only turns
 *   off.
 * - Language Model: the file ~/.local/share/plinius-ai/models/assistant.gguf (a link to the chosen
 *   one), its name and the memory the assistant keeps while it is on: the model is locked in RAM,
 *   and about 2.7 GB more stay with it (its context, speech recognition, the voice).
 * - Conversation: the settings org.plinius.ai, which the assistant reads at every press of the
 *   button: waiting for follow-up questions, the form of address, the language of the answers,
 *   and whether it answers on the lock screen.
 *
 * The panel is only listed when plinius-ai is installed (its schema).
 * Our own strings use the gettext domain plinius-control-center (not GNOME's po/).
 *
 * SPDX-License-Identifier: MIT
 */

#include "config.h"

#include <adwaita.h>
#include <glib/gi18n.h>

#include "cc-ai-panel.h"
#include "shell/cc-application.h"

#define PLINIUS_DOMAIN "plinius-control-center"
#define P_(String) g_dgettext (PLINIUS_DOMAIN, String)

#define AI_SCHEMA "org.plinius.ai"
#define UNIT "plinius-ai-assistant.service"
/* What the model needs besides its file while the assistant is on: context and buffers of the
 * language model, speech recognition, one voice (measured, docs/PLAN-KI.md) */
#define EXTRA_BYTES (2.7 * 1000 * 1000 * 1000)

/* The settings' nicks in the order of the rows */
static const char *const address_nicks[] = { "auto", "formal", "informal" };
static const char *const language_nicks[] = { "auto", "de", "en", "fr" };

struct _CcAiPanel {
    CcPanel parent_instance;

    AdwSwitchRow *assistant_row;
    AdwActionRow *model_row;
    AdwSwitchRow *follow_row;
    AdwComboRow *address_row;
    AdwComboRow *language_row;
    AdwSwitchRow *lock_row;

    GSettings *settings;
    gboolean syncing; /* the rows are set from the system, not by the user */
};

G_DEFINE_TYPE (CcAiPanel, cc_ai_panel, CC_TYPE_PANEL)

/* The assistant is enabled: the link "systemctl enable" makes (WantedBy=graphical-session.target) */
static gboolean
assistant_enabled (void)
{
    g_autofree char *link = g_build_filename (g_get_user_config_dir (), "systemd", "user",
                                              "graphical-session.target.wants", UNIT, NULL);

    return g_file_test (link, G_FILE_TEST_EXISTS);
}

static char *
model_path (void)
{
    return g_build_filename (g_get_user_data_dir (), "plinius-ai", "models", "assistant.gguf", NULL);
}

/* The model's name (the file the link points at, without .gguf) and its size; FALSE without one */
static gboolean
model_info (char **name, goffset *size)
{
    g_autofree char *path = model_path ();
    g_autoptr(GFile) file = g_file_new_for_path (path);
    g_autoptr(GFileInfo) info = g_file_query_info (file, G_FILE_ATTRIBUTE_STANDARD_SIZE ","
                                                   G_FILE_ATTRIBUTE_STANDARD_TYPE,
                                                   G_FILE_QUERY_INFO_NONE, NULL, NULL);
    g_autofree char *target = NULL;
    g_autofree char *base = NULL;

    if (info == NULL || g_file_info_get_file_type (info) != G_FILE_TYPE_REGULAR)
        return FALSE;

    target = g_file_read_link (path, NULL);
    base = g_path_get_basename (target ? target : path);
    if (g_str_has_suffix (base, ".gguf"))
        base[strlen (base) - strlen (".gguf")] = '\0';
    *name = g_steal_pointer (&base);
    *size = g_file_info_get_size (info);
    return TRUE;
}

static guint
index_of (const char *const *nicks, guint n, const char *nick)
{
    for (guint i = 0; i < n; i++)
        if (g_strcmp0 (nicks[i], nick) == 0)
            return i;
    return 0;
}

/* All rows as the system and the settings say */
static void
sync_panel (CcAiPanel *self)
{
    gboolean enabled = assistant_enabled ();
    g_autofree char *name = NULL;
    g_autofree char *address = g_settings_get_string (self->settings, "address");
    g_autofree char *language = g_settings_get_string (self->settings, "language");
    goffset size = 0;
    gboolean has_model = model_info (&name, &size);

    self->syncing = TRUE;

    adw_switch_row_set_active (self->assistant_row, enabled);
    /* Without a model it can be switched off, not on */
    gtk_widget_set_sensitive (GTK_WIDGET (self->assistant_row), has_model || enabled);
    if (!has_model)
        adw_action_row_set_subtitle (ADW_ACTION_ROW (self->assistant_row), P_("Needs a language model"));
    else if (enabled)
        adw_action_row_set_subtitle (ADW_ACTION_ROW (self->assistant_row), P_("Press the assistant button and speak"));
    else
        adw_action_row_set_subtitle (ADW_ACTION_ROW (self->assistant_row), P_("Off: the button does what is set for it"));

    if (has_model) {
        g_autofree char *amount = g_format_size ((guint64) (size + EXTRA_BYTES));
        g_autofree char *memory = NULL;
        g_autofree char *subtitle = NULL;

        /* TRANSLATORS: %s is an amount of memory, e.g. "6.1 GB" */
        memory = g_strdup_printf (P_("Keeps %s of memory while the assistant is on"), amount);
        subtitle = g_strdup_printf ("%s\n%s", name, memory);
        adw_action_row_set_subtitle (self->model_row, subtitle);
    } else {
        adw_action_row_set_subtitle (self->model_row, P_("Not installed"));
    }

    adw_combo_row_set_selected (self->address_row, index_of (address_nicks, G_N_ELEMENTS (address_nicks), address));
    adw_combo_row_set_selected (self->language_row,
                                index_of (language_nicks, G_N_ELEMENTS (language_nicks), language));

    self->syncing = FALSE;
}

static void
systemctl_done_cb (GObject *source, GAsyncResult *result, gpointer user_data)
{
    g_autoptr(CcAiPanel) self = user_data;
    g_autoptr(GError) error = NULL;

    if (!g_subprocess_wait_check_finish (G_SUBPROCESS (source), result, &error))
        g_warning ("systemctl failed: %s", error->message);

    /* Also on failure: the switch goes back to what is true */
    gtk_widget_set_sensitive (GTK_WIDGET (self->assistant_row), TRUE);
    sync_panel (self);
}

static void
on_assistant_changed (CcAiPanel *self)
{
    /* Stopping the assistant stops its language model too (PartOf= in plinius-ai-llm.service) */
    const char *on[] = { "systemctl", "--user", "enable", "--now", UNIT, NULL };
    const char *off[] = { "systemctl", "--user", "disable", "--now", UNIT, NULL };
    g_autoptr(GSubprocess) process = NULL;
    g_autoptr(GError) error = NULL;

    if (self->syncing)
        return;

    gtk_widget_set_sensitive (GTK_WIDGET (self->assistant_row), FALSE);
    process = g_subprocess_newv (adw_switch_row_get_active (self->assistant_row) ? on : off,
                                 G_SUBPROCESS_FLAGS_STDOUT_SILENCE | G_SUBPROCESS_FLAGS_STDERR_SILENCE, &error);
    if (process == NULL) {
        g_warning ("Cannot run systemctl: %s", error->message);
        gtk_widget_set_sensitive (GTK_WIDGET (self->assistant_row), TRUE);
        sync_panel (self);
        return;
    }
    g_subprocess_wait_check_async (process, NULL, systemctl_done_cb, g_object_ref (self));
}

static void
on_address_selected (CcAiPanel *self)
{
    guint i = adw_combo_row_get_selected (self->address_row);

    if (!self->syncing && i < G_N_ELEMENTS (address_nicks))
        g_settings_set_string (self->settings, "address", address_nicks[i]);
}

static void
on_language_selected (CcAiPanel *self)
{
    guint i = adw_combo_row_get_selected (self->language_row);

    if (!self->syncing && i < G_N_ELEMENTS (language_nicks))
        g_settings_set_string (self->settings, "language", language_nicks[i]);
}

static AdwComboRow *
combo_row (const char *title, const char *const *labels)
{
    AdwComboRow *row = ADW_COMBO_ROW (adw_combo_row_new ());
    g_autoptr(GtkStringList) model = gtk_string_list_new (labels);

    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (row), title);
    adw_combo_row_set_model (row, G_LIST_MODEL (model));
    return row;
}

static AdwSwitchRow *
switch_row (const char *title, const char *subtitle)
{
    AdwSwitchRow *row = ADW_SWITCH_ROW (adw_switch_row_new ());

    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (row), title);
    adw_action_row_set_subtitle (ADW_ACTION_ROW (row), subtitle);
    return row;
}

static void
cc_ai_panel_dispose (GObject *object)
{
    CcAiPanel *self = CC_AI_PANEL (object);

    g_clear_object (&self->settings);

    G_OBJECT_CLASS (cc_ai_panel_parent_class)->dispose (object);
}

static void
cc_ai_panel_class_init (CcAiPanelClass *klass)
{
    G_OBJECT_CLASS (klass)->dispose = cc_ai_panel_dispose;
}

static void
cc_ai_panel_init (CcAiPanel *self)
{
    GtkWidget *toolbar = adw_toolbar_view_new ();
    GtkWidget *page = adw_preferences_page_new ();
    GtkWidget *assistant_group = adw_preferences_group_new ();
    GtkWidget *talk_group = adw_preferences_group_new ();
    const char *address_labels[] = { P_("Automatic"), P_("Formal"), P_("Informal"), NULL };
    /* Each language in its own words, as language choosers show them */
    const char *language_labels[] = { P_("Automatic"), "Deutsch", "English", "Français", NULL };

    adw_navigation_page_set_title (ADW_NAVIGATION_PAGE (self), P_("AI"));
    adw_toolbar_view_add_top_bar (ADW_TOOLBAR_VIEW (toolbar), adw_header_bar_new ());
    adw_toolbar_view_set_content (ADW_TOOLBAR_VIEW (toolbar), page);
    adw_navigation_page_set_child (ADW_NAVIGATION_PAGE (self), toolbar);

    self->settings = g_settings_new (AI_SCHEMA);

    /* The assistant and its model */
    adw_preferences_group_set_description (ADW_PREFERENCES_GROUP (assistant_group),
                                           P_("Everything stays on the phone. What you say and the answers are not saved."));
    self->assistant_row = switch_row (P_("Voice Assistant"), NULL);
    g_signal_connect_swapped (self->assistant_row, "notify::active", G_CALLBACK (on_assistant_changed), self);
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (assistant_group), GTK_WIDGET (self->assistant_row));

    self->model_row = ADW_ACTION_ROW (adw_action_row_new ());
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (self->model_row), P_("Language Model"));
    adw_action_row_add_prefix (self->model_row, gtk_image_new_from_icon_name ("plinius-ai-symbolic"));
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (assistant_group), GTK_WIDGET (self->model_row));
    adw_preferences_page_add (ADW_PREFERENCES_PAGE (page), ADW_PREFERENCES_GROUP (assistant_group));

    /* How it talks: read by the assistant at every press */
    adw_preferences_group_set_title (ADW_PREFERENCES_GROUP (talk_group), P_("Conversation"));
    self->follow_row = switch_row (P_("Wait for Follow-up Questions"),
                                   P_("After a list of appointments the microphone stays open for a few seconds, for questions like “Where is the second one?”"));
    g_settings_bind (self->settings, "follow-up-listening", self->follow_row, "active", G_SETTINGS_BIND_DEFAULT);
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (talk_group), GTK_WIDGET (self->follow_row));

    self->address_row = combo_row (P_("Form of Address"), address_labels);
    adw_action_row_set_subtitle (ADW_ACTION_ROW (self->address_row), P_("Automatic answers the way you speak"));
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (talk_group), GTK_WIDGET (self->address_row));

    self->language_row = combo_row (P_("Language"), language_labels);
    adw_action_row_set_subtitle (ADW_ACTION_ROW (self->language_row), P_("Automatic answers in the language you speak"));
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (talk_group), GTK_WIDGET (self->language_row));

    self->lock_row = switch_row (P_("On the Lock Screen"),
                                 P_("Time, timer, torch and music also while the phone is locked; contacts, calls and appointments only after unlocking"));
    g_settings_bind (self->settings, "lock-screen", self->lock_row, "active", G_SETTINGS_BIND_DEFAULT);
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (talk_group), GTK_WIDGET (self->lock_row));
    adw_preferences_page_add (ADW_PREFERENCES_PAGE (page), ADW_PREFERENCES_GROUP (talk_group));

    sync_panel (self);
    g_signal_connect_swapped (self->address_row, "notify::selected", G_CALLBACK (on_address_selected), self);
    g_signal_connect_swapped (self->language_row, "notify::selected", G_CALLBACK (on_language_selected), self);
    g_signal_connect_object (self->settings, "changed::address", G_CALLBACK (sync_panel), self, G_CONNECT_SWAPPED);
    g_signal_connect_object (self->settings, "changed::language", G_CALLBACK (sync_panel), self, G_CONNECT_SWAPPED);
}

/* Only with plinius-ai (its schema) */
void
cc_ai_panel_static_init_func (void)
{
    CcApplication *application = CC_APPLICATION (g_application_get_default ());
    GSettingsSchemaSource *source = g_settings_schema_source_get_default ();
    g_autoptr(GSettingsSchema) schema = source ? g_settings_schema_source_lookup (source, AI_SCHEMA, TRUE) : NULL;

    cc_shell_model_set_panel_visibility (cc_application_get_model (application), "ai",
                                         schema ? CC_PANEL_VISIBLE : CC_PANEL_HIDDEN);
}

/*
 * cc-password-store-dialog.c
 *
 * Plinius: how the Password Store opens (the login keyring of gnome-keyring, plinius-login-keyring):
 * with the PIN, when the phone is unlocked, or with a password of its own, asked by the keyring
 * when an app first needs it after a start. The first start asks the same (plinius-greeter); here
 * it can be changed afterwards, and a password of its own can be changed. The keyring's password
 * is changed by plinius-login-keyring itself ("mode pin|own", the current password and the new one
 * as JSON on its stdin): it checks the current one against the keyring, a new PIN against the
 * account (counted by plinius-pinguard like a try on the lock screen), and writes the mode the
 * row shows. A wrong password or PIN waits two seconds before the next try.
 * Our own strings use the gettext domain plinius-control-center (not GNOME's po/).
 *
 * SPDX-License-Identifier: MIT
 */

#undef G_LOG_DOMAIN
#define G_LOG_DOMAIN "cc-password-store-dialog"

#include "config.h"

#include <string.h>

#include <adwaita.h>
#include <glib.h>
#include <gtk/gtk.h>

#include "cc-password-store-dialog.h"

#define PLINIUS_DOMAIN "plinius-control-center"
#define P_(String) g_dgettext (PLINIUS_DOMAIN, String)

#define STORE_TOOL          "/usr/lib/plinius-login-keyring/plinius-login-keyring"
/* Written by STORE_TOOL, below the user's config directory: "pin" or "own" */
#define MODE_FILE           "plinius-login-keyring/mode"
#define WRONG_DELAY_MS      2000
/* As plinius-greeter and plinius-greeter-config allow it */
#define PASSWORD_MIN        6
#define PASSWORD_MAX        128

/* Exit statuses of "plinius-login-keyring mode" */
#define STATUS_WRONG_CURRENT 3
#define STATUS_WRONG_PIN     4
#define STATUS_NO_SERVICE    5

struct _CcPasswordStoreDialog {
    AdwDialog         parent_instance;

    /* The mode as it is now, and as chosen in the dialog */
    gboolean          own_now;
    GCancellable     *cancellable;
    guint             wrong_id;
    /* The field emptied after a wrong try, focused when the wait is over */
    AdwEntryRow      *wrong_row;

    GtkCheckButton   *pin_check;
    GtkCheckButton   *own_check;
    AdwEntryRow      *current_row;
    AdwEntryRow      *new_row;
    AdwEntryRow      *confirm_row;
    AdwEntryRow      *pin_row;
    GtkWidget        *entries;
    GtkLabel         *status_label;
    GtkButton        *save_button;
};

G_DEFINE_FINAL_TYPE (CcPasswordStoreDialog, cc_password_store_dialog, ADW_TYPE_DIALOG)

static gboolean
own_chosen (CcPasswordStoreDialog *self)
{
    return gtk_check_button_get_active (self->own_check);
}

static const char *
text_of (AdwEntryRow *row)
{
    return gtk_editable_get_text (GTK_EDITABLE (row));
}

static void
set_status (CcPasswordStoreDialog *self, const char *text, gboolean error)
{
    gtk_label_set_text (self->status_label, text);
    gtk_widget_set_visible (GTK_WIDGET (self->status_label), text[0] != '\0');
    if (error)
        gtk_widget_add_css_class (GTK_WIDGET (self->status_label), "error");
    else
        gtk_widget_remove_css_class (GTK_WIDGET (self->status_label), "error");
}

/* Save only with every field shown filled in, and with something to change */
static void
update_save (CcPasswordStoreDialog *self)
{
    gboolean own = own_chosen (self);
    gboolean ready = (own || self->own_now) && self->wrong_id == 0 && text_of (self->current_row)[0] != '\0';

    if (own)
        ready = ready && text_of (self->new_row)[0] != '\0' && text_of (self->confirm_row)[0] != '\0';
    else
        ready = ready && text_of (self->pin_row)[0] != '\0';
    gtk_widget_set_sensitive (GTK_WIDGET (self->save_button), ready);
}

/*
 * The fields the choice needs. From the PIN to a password of its own: the PIN, which opens the
 * Password Store now, and the new password twice. A password of its own changed: the current
 * one and the new one twice. Back to the PIN: the current password and the PIN.
 */
static void
update_fields (CcPasswordStoreDialog *self)
{
    gboolean own = own_chosen (self);

    gtk_widget_set_visible (self->entries, own || self->own_now);
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (self->current_row),
                                   self->own_now ? P_("Current Password") : P_("PIN"));
    gtk_widget_set_visible (GTK_WIDGET (self->new_row), own);
    gtk_widget_set_visible (GTK_WIDGET (self->confirm_row), own);
    gtk_widget_set_visible (GTK_WIDGET (self->pin_row), !own);
    gtk_button_set_label (self->save_button, own && self->own_now ? P_("Change Password") : P_("Save"));
    set_status (self, "", FALSE);
    update_save (self);
}

/* Why this cannot be the Password Store's own password, or NULL (as plinius-greeter says it) */
static const char *
password_problem (const char *password, const char *again)
{
    glong length = g_utf8_strlen (password, -1);

    if (length < PASSWORD_MIN || length > PASSWORD_MAX)
        return P_("A password has at least 6 characters.");
    for (const char *p = password; *p; p++) {
        if ((guchar) *p < 0x20 || *p == 0x7f)
            return P_("A password has at least 6 characters.");
    }
    if (strcmp (password, again) != 0)
        return P_("The passwords do not match. Please enter them again.");
    return NULL;
}

/* A JSON string: what the entry holds, with quotes, backslashes and control characters escaped */
static void
append_json_string (GString *out, const char *text)
{
    g_string_append_c (out, '"');
    for (const char *p = text; *p; p++) {
        guchar c = (guchar) *p;

        if (c == '"' || c == '\\')
            g_string_append_printf (out, "\\%c", c);
        else if (c < 0x20 || c == 0x7f)
            g_string_append_printf (out, "\\u%04x", c);
        else
            g_string_append_c (out, c);
    }
    g_string_append_c (out, '"');
}

/* The request holds the secrets: zeroed before it is freed */
static void
wipe_request (gpointer data)
{
    GString *request = data;

    explicit_bzero (request->str, request->len);
    g_string_free (request, TRUE);
}

static void
set_busy (CcPasswordStoreDialog *self, gboolean busy)
{
    gtk_widget_set_sensitive (GTK_WIDGET (self->pin_check), !busy);
    gtk_widget_set_sensitive (GTK_WIDGET (self->own_check), !busy);
    gtk_widget_set_sensitive (self->entries, !busy);
    if (busy)
        gtk_widget_set_sensitive (GTK_WIDGET (self->save_button), FALSE);
    else
        update_save (self);
}

static gboolean
on_wrong_timeout (gpointer user_data)
{
    CcPasswordStoreDialog *self = user_data;

    self->wrong_id = 0;
    set_busy (self, FALSE);
    gtk_widget_grab_focus (GTK_WIDGET (self->wrong_row));
    return G_SOURCE_REMOVE;
}

/* A wrong password or PIN: the field emptied, the next try after a wait */
static void
wrong (CcPasswordStoreDialog *self, AdwEntryRow *row, const char *text)
{
    set_status (self, text, TRUE);
    gtk_editable_set_text (GTK_EDITABLE (row), "");
    self->wrong_row = row;
    self->wrong_id = g_timeout_add (WRONG_DELAY_MS, on_wrong_timeout, self);
}

static void
on_mode_set (GObject *source, GAsyncResult *result, gpointer user_data)
{
    g_autoptr(CcPasswordStoreDialog) self = user_data;
    g_autoptr(GError) error = NULL;
    GSubprocess *process = G_SUBPROCESS (source);
    int status = -1;

    if (!g_subprocess_communicate_finish (process, result, NULL, NULL, &error)) {
        if (g_error_matches (error, G_IO_ERROR, G_IO_ERROR_CANCELLED))
            return;
        g_warning ("Changing the Password Store failed: %s", error->message);
    } else if (g_subprocess_get_if_exited (process)) {
        status = g_subprocess_get_exit_status (process);
    }

    if (status == 0) {
        adw_dialog_close (ADW_DIALOG (self));
        return;
    }
    if (status == STATUS_WRONG_CURRENT) {
        wrong (self, self->current_row, self->own_now ? P_("Wrong password. Try again.")
                                                      : P_("Wrong PIN. Try again."));
        return;
    }
    if (status == STATUS_WRONG_PIN) {
        wrong (self, self->pin_row, P_("Wrong PIN. Try again."));
        return;
    }
    set_status (self, status == STATUS_NO_SERVICE ? P_("The Password Store is not running.")
                                                  : P_("The Password Store could not be changed."), TRUE);
    set_busy (self, FALSE);
}

static void
on_save_clicked (CcPasswordStoreDialog *self)
{
    g_autoptr(GSubprocess) process = NULL;
    g_autoptr(GError) error = NULL;
    g_autoptr(GBytes) input = NULL;
    GString *request;
    gboolean own = own_chosen (self);
    const char *new_secret = own ? text_of (self->new_row) : text_of (self->pin_row);

    if (!gtk_widget_get_sensitive (GTK_WIDGET (self->save_button)))
        return;
    if (own) {
        const char *problem = password_problem (new_secret, text_of (self->confirm_row));

        if (problem) {
            set_status (self, problem, TRUE);
            gtk_editable_set_text (GTK_EDITABLE (self->confirm_row), "");
            gtk_widget_grab_focus (GTK_WIDGET (self->new_row));
            return;
        }
    }

    /* Room enough at once: no copy of the secrets left behind by growing */
    request = g_string_sized_new (4096);
    g_string_append (request, "{\"current\": ");
    append_json_string (request, text_of (self->current_row));
    g_string_append (request, ", \"new\": ");
    append_json_string (request, new_secret);
    g_string_append (request, "}\n");

    process = g_subprocess_new (G_SUBPROCESS_FLAGS_STDIN_PIPE | G_SUBPROCESS_FLAGS_STDOUT_SILENCE |
                                G_SUBPROCESS_FLAGS_STDERR_SILENCE, &error,
                                STORE_TOOL, "mode", own ? "own" : "pin", NULL);
    if (process == NULL) {
        wipe_request (request);
        g_warning ("Running %s failed: %s", STORE_TOOL, error->message);
        set_status (self, P_("The Password Store could not be changed."), TRUE);
        return;
    }
    set_status (self, "", FALSE);
    set_busy (self, TRUE);
    input = g_bytes_new_with_free_func (request->str, request->len, wipe_request, request);
    request = NULL;
    g_subprocess_communicate_async (process, input, self->cancellable, on_mode_set, g_object_ref (self));
}

/* Closed: a change still running is left to the tool, its answer is not waited for */
static void
on_closed (CcPasswordStoreDialog *self)
{
    g_cancellable_cancel (self->cancellable);
    g_clear_handle_id (&self->wrong_id, g_source_remove);
}

static void
cc_password_store_dialog_dispose (GObject *object)
{
    CcPasswordStoreDialog *self = CC_PASSWORD_STORE_DIALOG (object);

    g_cancellable_cancel (self->cancellable);
    g_clear_object (&self->cancellable);
    g_clear_handle_id (&self->wrong_id, g_source_remove);

    G_OBJECT_CLASS (cc_password_store_dialog_parent_class)->dispose (object);
}

static void
cc_password_store_dialog_class_init (CcPasswordStoreDialogClass *klass)
{
    G_OBJECT_CLASS (klass)->dispose = cc_password_store_dialog_dispose;
}

static GtkCheckButton *
add_choice (AdwPreferencesGroup *group, const char *title, const char *subtitle, GtkCheckButton *first)
{
    GtkWidget *row = adw_action_row_new ();
    GtkWidget *check = gtk_check_button_new ();

    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (row), title);
    adw_action_row_set_subtitle (ADW_ACTION_ROW (row), subtitle);
    gtk_widget_set_valign (check, GTK_ALIGN_CENTER);
    if (first)
        gtk_check_button_set_group (GTK_CHECK_BUTTON (check), first);
    adw_action_row_add_prefix (ADW_ACTION_ROW (row), check);
    adw_action_row_set_activatable_widget (ADW_ACTION_ROW (row), check);
    adw_preferences_group_add (group, row);
    return GTK_CHECK_BUTTON (check);
}

static AdwEntryRow *
add_entry (CcPasswordStoreDialog *self, AdwPreferencesGroup *group, const char *title)
{
    AdwEntryRow *row = ADW_ENTRY_ROW (adw_password_entry_row_new ());

    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (row), title);
    adw_preferences_group_add (group, GTK_WIDGET (row));
    g_signal_connect_swapped (row, "changed", G_CALLBACK (update_save), self);
    g_signal_connect_swapped (row, "entry-activated", G_CALLBACK (on_save_clicked), self);
    return row;
}

static void
cc_password_store_dialog_init (CcPasswordStoreDialog *self)
{
    GtkWidget *toolbar = adw_toolbar_view_new ();
    GtkWidget *scrolled = gtk_scrolled_window_new ();
    GtkWidget *clamp = adw_clamp_new ();
    GtkWidget *box = gtk_box_new (GTK_ORIENTATION_VERTICAL, 18);
    GtkWidget *label;
    AdwPreferencesGroup *choices, *entries;

    self->cancellable = g_cancellable_new ();
    self->own_now = cc_password_store_dialog_has_own_password ();

    adw_dialog_set_title (ADW_DIALOG (self), P_("Password Store"));
    /* The dialog grows with the fields a choice shows; the clamp keeps it narrow on a wide screen */
    adw_dialog_set_follows_content_size (ADW_DIALOG (self), TRUE);
    adw_clamp_set_maximum_size (ADW_CLAMP (clamp), 400);
    adw_clamp_set_tightening_threshold (ADW_CLAMP (clamp), 400);
    adw_clamp_set_child (ADW_CLAMP (clamp), box);
    adw_toolbar_view_add_top_bar (ADW_TOOLBAR_VIEW (toolbar), adw_header_bar_new ());
    gtk_scrolled_window_set_policy (GTK_SCROLLED_WINDOW (scrolled), GTK_POLICY_NEVER, GTK_POLICY_AUTOMATIC);
    gtk_scrolled_window_set_propagate_natural_height (GTK_SCROLLED_WINDOW (scrolled), TRUE);
    gtk_scrolled_window_set_child (GTK_SCROLLED_WINDOW (scrolled), clamp);
    adw_toolbar_view_set_content (ADW_TOOLBAR_VIEW (toolbar), scrolled);
    adw_dialog_set_child (ADW_DIALOG (self), toolbar);
    gtk_widget_set_margin_top (box, 12);
    gtk_widget_set_margin_bottom (box, 24);
    gtk_widget_set_margin_start (box, 12);
    gtk_widget_set_margin_end (box, 12);

    label = gtk_label_new (P_("Apps keep the passwords of your accounts here. Choose how it opens."));
    gtk_label_set_wrap (GTK_LABEL (label), TRUE);
    gtk_label_set_justify (GTK_LABEL (label), GTK_JUSTIFY_CENTER);
    gtk_box_append (GTK_BOX (box), label);

    choices = ADW_PREFERENCES_GROUP (adw_preferences_group_new ());
    self->pin_check = add_choice (choices, P_("With your PIN"),
                                  P_("Opens when you unlock the phone, and follows a new PIN."), NULL);
    self->own_check = add_choice (choices, P_("With a password of its own"),
                                  P_("Asked once after each start. Safer if copies of your files leave "
                                     "the phone."), self->pin_check);
    gtk_box_append (GTK_BOX (box), GTK_WIDGET (choices));

    entries = ADW_PREFERENCES_GROUP (adw_preferences_group_new ());
    self->entries = GTK_WIDGET (entries);
    self->current_row = add_entry (self, entries, P_("PIN"));
    self->new_row = add_entry (self, entries, P_("New Password"));
    self->confirm_row = add_entry (self, entries, P_("Confirm Password"));
    self->pin_row = add_entry (self, entries, P_("PIN"));
    gtk_box_append (GTK_BOX (box), self->entries);

    self->status_label = GTK_LABEL (gtk_label_new (""));
    gtk_label_set_wrap (self->status_label, TRUE);
    gtk_label_set_justify (self->status_label, GTK_JUSTIFY_CENTER);
    gtk_box_append (GTK_BOX (box), GTK_WIDGET (self->status_label));

    self->save_button = GTK_BUTTON (gtk_button_new_with_label (P_("Save")));
    gtk_widget_set_halign (GTK_WIDGET (self->save_button), GTK_ALIGN_CENTER);
    gtk_widget_add_css_class (GTK_WIDGET (self->save_button), "pill");
    gtk_widget_add_css_class (GTK_WIDGET (self->save_button), "suggested-action");
    gtk_box_append (GTK_BOX (box), GTK_WIDGET (self->save_button));
    g_signal_connect_swapped (self->save_button, "clicked", G_CALLBACK (on_save_clicked), self);

    gtk_check_button_set_active (self->own_now ? self->own_check : self->pin_check, TRUE);
    g_signal_connect_swapped (self->own_check, "notify::active", G_CALLBACK (update_fields), self);
    g_signal_connect (self, "closed", G_CALLBACK (on_closed), NULL);
    update_fields (self);
}

CcPasswordStoreDialog *
cc_password_store_dialog_new (void)
{
    return g_object_new (CC_TYPE_PASSWORD_STORE_DIALOG, NULL);
}

gboolean
cc_password_store_dialog_is_available (void)
{
    return g_file_test (STORE_TOOL, G_FILE_TEST_IS_EXECUTABLE);
}

gboolean
cc_password_store_dialog_has_own_password (void)
{
    g_autofree char *path = g_build_filename (g_get_user_config_dir (), MODE_FILE, NULL);
    g_autofree char *contents = NULL;

    return g_file_get_contents (path, &contents, NULL, NULL) && g_str_equal (g_strstrip (contents), "own");
}

void
cc_password_store_dialog_update_row (CcListRow *row)
{
    cc_list_row_set_secondary_label (row, cc_password_store_dialog_has_own_password () ? P_("Own Password")
                                                                                         : P_("PIN"));
}

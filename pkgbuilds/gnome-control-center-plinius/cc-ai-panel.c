/*
 * cc-ai-panel.c
 *
 * Plinius: "AI", a panel of its own in the sidebar below Android, for plinius-ai (docs/PLAN-KI.md):
 * - Voice Assistant: the switch enables the user unit plinius-ai-assistant.service and starts it
 *   ("systemctl --user enable --now"), off disables and stops it; the language model server
 *   (plinius-ai-llm.service, PartOf= the assistant) goes with it. Whether it is on is the link
 *   "systemctl enable" makes, checked without a process. Without a language model, switching it
 *   on offers the recommended one for download and switches the assistant on once it is there.
 * - Wake Word, a page of its own: on and off (org.plinius.wakeword enabled) and the words that
 *   start the assistant (phrase, "Hey Plinius" by default), taken only when they hold letters by
 *   plinius-wakeword's rules (wake_words). The row is there only with plinius-wakeword, and usable
 *   only while the assistant is on.
 * - Language Model, a page of its own: the models of the catalog below and model files of the
 *   user's own in ~/.local/share/plinius-ai/models. The one chosen is where the link assistant.gguf
 *   in that folder leads; choosing another sets the link anew and restarts the language model
 *   server if it runs. A catalog model is downloaded from Hugging Face at a fixed revision with
 *   curl, resumed where an earlier download stopped (<file>.part), and checked against its
 *   SHA-256 before it is put in place; it then becomes the one chosen. A model in the folder that
 *   is not chosen can be removed. Each shows the memory the assistant keeps with it while on: the
 *   model is locked in RAM, and about 2.7 GB more stay with it (its context, speech recognition,
 *   the voice).
 * - Conversation: the settings org.plinius.ai, which the assistant reads at every press of the
 *   button: waiting for follow-up questions, the form of address, the language of the answers,
 *   reading out new SMS as they come (off, only with a headset, always; only with access to
 *   messages) and whether it answers on the lock screen.
 * - Access to Your Data: one switch per area of data-access (org.plinius.ai): contacts, calls,
 *   messages, email, calendar, notifications, music and podcasts, files and photos. The assistant reads the list
 *   at every press; an area switched off is neither read nor used, and asked about it says so.
 * - Online Sources: services on the internet the assistant may ask (online-sources, empty by
 *   default): the weather from Open-Meteo, with the place named or the phone's location rounded.
 *
 * The panel is only listed when plinius-ai is installed (its schema).
 * Our own strings use the gettext domain plinius-control-center (not GNOME's po/).
 *
 * SPDX-License-Identifier: MIT
 */

#include "config.h"

#include <errno.h>
#include <stdlib.h>
#include <unistd.h>

#include <adwaita.h>
#include <glib/gi18n.h>
#include <glib/gstdio.h>

#include "cc-ai-panel.h"
#include "shell/cc-application.h"

#define PLINIUS_DOMAIN "plinius-control-center"
#define P_(String) g_dgettext (PLINIUS_DOMAIN, String)
#define NP_(Singular, Plural, N) g_dngettext (PLINIUS_DOMAIN, Singular, Plural, N)
#define N_(String) (String)

#define AI_SCHEMA "org.plinius.ai"
#define WAKE_SCHEMA "org.plinius.wakeword"
#define UNIT "plinius-ai-assistant.service"
#define LLM_UNIT "plinius-ai-llm.service"
/* What the model needs besides its file while the assistant is on: context and buffers of the
 * language model, speech recognition, one voice (measured, docs/PLAN-KI.md) */
#define EXTRA_BYTES (2.7 * 1000 * 1000 * 1000)
/* The words plinius-wakeword is tuned for, as they are written by default and as its words */
#define WAKE_DEFAULT "HEY PLINIUS"
/* The longest phrase taken, in characters */
#define WAKE_MAX 40
/* Rate and time left of a download only after it has run this long */
#define RATE_AFTER_US (2 * G_USEC_PER_SEC)

/* The settings' nicks in the order of the rows */
static const char *const address_nicks[] = { "auto", "formal", "informal" };
static const char *const language_nicks[] = { "auto", "de", "en", "fr", "es" };
static const char *const read_nicks[] = { "off", "headset", "always" };

/* The areas of data-access in the order of their rows; the nicks as plinius-ai knows them */
typedef struct {
    const char *nick;
    const char *icon;
    const char *title;    /* translated when shown */
    const char *subtitle; /* translated when shown */
} Area;

static const Area areas[] = {
    { "contacts", "x-office-address-book-symbolic", N_("Contacts"),
      N_("Numbers, addresses and birthdays; names for calls and messages") },
    { "calls", "call-start-symbolic", N_("Calls"), N_("Calling, missed calls") },
    { "messages", "chat-message-new-symbolic", N_("Messages"), N_("Unread SMS, reading them out, sending SMS") },
    { "email", "mail-unread-symbolic", N_("Email"), N_("Reading and sending emails, notifications of mail apps") },
    { "calendar", "x-office-calendar-symbolic", N_("Calendar"), N_("Reading, adding, moving and deleting appointments") },
    { "notifications", "preferences-system-notifications-symbolic", N_("Notifications"),
      N_("What other apps report, for “Anything new?”") },
    { "media", "audio-x-generic-symbolic", N_("Music and Podcasts"),
      N_("Library, stations, podcasts, YouTube and voice memos in Emilia; pausing and skipping always work") },
    { "files", "folder-pictures-symbolic", N_("Files and Photos"),
      N_("Finding files and showing photos in your folders") },
};

/* The services of online-sources in the order of their rows, off by default */
static const Area sources[] = {
    { "weather", "weather-few-clouds-symbolic", N_("Weather"),
      N_("Open-Meteo, with the place you name or the phone's location rounded to about a kilometer") },
};

/* A language model to download: from Hugging Face at a fixed revision, checked against the
 * SHA-256 Hugging Face gives for that file (all Apache-2.0, none gated; checked 2026-12-07) */
typedef struct {
    const char *name;
    const char *file;
    const char *url;
    const char *sha256;
    guint64 size;
    const char *about; /* translated when shown */
} Model;

/* The first is the recommended one: the assistant is made and measured for it (docs/PLAN-KI.md,
 * M3e and M6), and it is offered when the assistant is switched on without a model */
static const Model catalog[] = {
    { "Gemma 4 E2B", "gemma-4-E2B_q4_0-it.gguf",
      "https://huggingface.co/google/gemma-4-E2B-it-qat-q4_0-gguf/resolve/"
      "675cff42a74c774d6cb76f76d8eacb49b48c9b93/gemma-4-E2B_q4_0-it.gguf",
      "fa401b55b07ee70a54c6dae3903c783a6e65064312529ea57175cb5f8dec6634", G_GUINT64_CONSTANT (3349516256),
      N_("Recommended: understands best what you want, and quickly") },
    { "Gemma 4 E4B", "gemma-4-E4B_q4_0-it.gguf",
      "https://huggingface.co/google/gemma-4-E4B-it-qat-q4_0-gguf/resolve/"
      "4b4a2c1d584be7264f87aac328a1bc739ce81b6c/gemma-4-E4B_q4_0-it.gguf",
      "676c35070db6dbe52f93e9c864ee0fba4eddea94b9c875d9cb10daff453fbaee", G_GUINT64_CONSTANT (5154941280),
      N_("Larger, answers more slowly") },
    { "Qwen3.5 2B", "Qwen3.5-2B-Q4_K_M.gguf",
      "https://huggingface.co/unsloth/Qwen3.5-2B-GGUF/resolve/"
      "f6d5376be1edb4d416d56da11e5397a961aca8ae/Qwen3.5-2B-Q4_K_M.gguf",
      "aaf42c8b7c3cab2bf3d69c355048d4a0ee9973d48f16c731c0520ee914699223", G_GUINT64_CONSTANT (1280835840),
      N_("Smaller, misunderstands more often") },
    { "Qwen3.5 4B", "Qwen3.5-4B-Q4_0.gguf",
      "https://huggingface.co/unsloth/Qwen3.5-4B-GGUF/resolve/"
      "e87f176479d0855a907a41277aca2f8ee7a09523/Qwen3.5-4B-Q4_0.gguf",
      "298fcb5fe7a77ccc79745ae24751560c5ac56874caff4bb39b1f2055bd72b8bb", G_GUINT64_CONSTANT (2583221408),
      N_("Larger, answers more slowly") },
};

/* A row of the Language Model page: a model of the catalog or a file of the user's own */
typedef struct {
    const Model *model; /* NULL: a file of the user's own */
    char *name;
    char *path;         /* where it is, or where its download goes */
    guint64 size;       /* of the file, or of the download */
    guint64 part;       /* bytes of a download that stopped */
    gboolean installed;
    gboolean removable; /* in the models folder and not chosen */
    gboolean active;    /* the one assistant.gguf leads to */
} Entry;

struct _CcAiPanel {
    CcPanel parent_instance;

    AdwSwitchRow *assistant_row;
    AdwActionRow *wake_row; /* NULL without plinius-wakeword */
    AdwActionRow *model_row;
    AdwSwitchRow *follow_row;
    AdwComboRow *address_row;
    AdwComboRow *language_row;
    AdwComboRow *read_row;
    AdwSwitchRow *lock_row;
    AdwSwitchRow *area_rows[G_N_ELEMENTS (areas)];
    AdwSwitchRow *source_rows[G_N_ELEMENTS (sources)];

    /* The Wake Word page */
    AdwNavigationPage *wake_page;
    AdwSwitchRow *wake_switch;
    AdwEntryRow *wake_entry;   /* NULL with a plinius-wakeword that has no phrase */
    GtkWidget *wake_reset;

    /* The Language Model page */
    AdwNavigationPage *model_page;
    AdwPreferencesGroup *models_group;
    GPtrArray *model_rows;
    GPtrArray *entries;
    AdwActionRow *progress_row;
    GtkProgressBar *bar;

    /* Downloading a model */
    const Model *busy;         /* NULL: no download */
    gboolean enable_after;     /* switch the assistant on once it is there */
    gboolean checking;         /* downloaded, its SHA-256 is computed */
    gint checked_kib;          /* how far the check is, written by its thread */
    GSubprocess *curl;
    GCancellable *cancellable;
    guint poll_id;
    gint64 rate_since;
    guint64 rate_start;

    GSettings *settings;
    GSettings *wake_settings;
    gboolean syncing; /* the rows are set from the system, not by the user */
};

G_DEFINE_TYPE (CcAiPanel, cc_ai_panel, CC_TYPE_PANEL)

static void sync_panel (CcAiPanel *self);
static void rebuild_models (CcAiPanel *self);

/* The assistant is enabled: the link "systemctl enable" makes (WantedBy=graphical-session.target) */
static gboolean
assistant_enabled (void)
{
    g_autofree char *link = g_build_filename (g_get_user_config_dir (), "systemd", "user",
                                              "graphical-session.target.wants", UNIT, NULL);

    return g_file_test (link, G_FILE_TEST_EXISTS);
}

static char *
models_dir (void)
{
    return g_build_filename (g_get_user_data_dir (), "plinius-ai", "models", NULL);
}

static char *
model_path (void)
{
    return g_build_filename (g_get_user_data_dir (), "plinius-ai", "models", "assistant.gguf", NULL);
}

/* The file at path with every link resolved, if it is a regular file */
static char *
real_file (const char *path)
{
    char *real = realpath (path, NULL);
    char *out = NULL;

    if (real && g_file_test (real, G_FILE_TEST_IS_REGULAR))
        out = g_strdup (real);
    free (real);
    return out;
}

static guint64
file_size (const char *path)
{
    GStatBuf st;

    return g_stat (path, &st) == 0 ? (guint64) st.st_size : 0;
}

/* A file name without its ".gguf" */
static char *
model_name (const char *path)
{
    char *base = g_path_get_basename (path);

    if (g_str_has_suffix (base, ".gguf"))
        base[strlen (base) - strlen (".gguf")] = '\0';
    return base;
}

static void
entry_free (gpointer data)
{
    Entry *e = data;

    g_free (e->name);
    g_free (e->path);
    g_free (e);
}

static int
entry_by_name (gconstpointer a, gconstpointer b)
{
    const Entry *x = *(Entry *const *) a;
    const Entry *y = *(Entry *const *) b;

    return g_utf8_collate (x->name, y->name);
}

static gboolean
in_catalog (const char *file)
{
    for (guint i = 0; i < G_N_ELEMENTS (catalog); i++)
        if (g_str_equal (catalog[i].file, file))
            return TRUE;
    return FALSE;
}

static Entry *
own_entry (const char *path, const char *active, gboolean removable)
{
    Entry *e = g_new0 (Entry, 1);

    e->name = model_name (path);
    e->path = g_strdup (path);
    e->size = file_size (path);
    e->installed = TRUE;
    e->active = active && g_strcmp0 (active, path) == 0;
    e->removable = removable && !e->active;
    return e;
}

/* The rows of the Language Model page: the catalog in its order, then the user's own files in the
 * models folder by name, then the chosen file if it is none of these (a link out of the folder) */
static GPtrArray *
collect_entries (void)
{
    GPtrArray *entries = g_ptr_array_new_with_free_func (entry_free);
    g_autoptr(GPtrArray) own = g_ptr_array_new ();
    g_autofree char *dir = models_dir ();
    g_autofree char *link = model_path ();
    g_autofree char *active = real_file (link);
    g_autofree char *active_base = active ? g_path_get_basename (active) : NULL;
    g_autoptr(GDir) d = g_dir_open (dir, 0, NULL);
    gboolean listed = FALSE;
    const char *name;

    for (guint i = 0; i < G_N_ELEMENTS (catalog); i++) {
        Entry *e = g_new0 (Entry, 1);
        g_autofree char *real = NULL;

        e->model = &catalog[i];
        e->name = g_strdup (catalog[i].name);
        e->path = g_build_filename (dir, catalog[i].file, NULL);
        e->size = catalog[i].size;
        real = real_file (e->path);
        if (real) {
            e->installed = TRUE;
            e->active = g_strcmp0 (real, active) == 0;
            e->removable = !e->active;
            e->size = file_size (real);
        } else if (g_strcmp0 (active_base, catalog[i].file) == 0) {
            /* Chosen where it lies (a link out of the folder): not this page's to remove */
            g_free (e->path);
            e->path = g_strdup (active);
            e->installed = e->active = TRUE;
            e->size = file_size (active);
        } else {
            g_autofree char *part = g_strconcat (e->path, ".part", NULL);

            e->part = MIN (file_size (part), e->size);
        }
        listed |= e->active;
        g_ptr_array_add (entries, e);
    }

    while (d && (name = g_dir_read_name (d))) {
        g_autofree char *path = g_build_filename (dir, name, NULL);
        g_autofree char *real = NULL;

        if (name[0] == '.' || !g_str_has_suffix (name, ".gguf") || g_str_equal (name, "assistant.gguf") ||
            in_catalog (name) || !(real = real_file (path)))
            continue;
        g_ptr_array_add (own, own_entry (path, g_strcmp0 (real, active) == 0 ? path : NULL, TRUE));
    }
    g_ptr_array_sort (own, entry_by_name);
    for (guint i = 0; i < own->len; i++) {
        listed |= ((Entry *) own->pdata[i])->active;
        g_ptr_array_add (entries, own->pdata[i]);
    }

    if (active && !listed)
        g_ptr_array_add (entries, own_entry (active, active, FALSE));
    return entries;
}

/* The chosen model: its name and size; NULL without one */
static Entry *
active_entry (GPtrArray *entries)
{
    for (guint i = 0; i < entries->len; i++)
        if (((Entry *) entries->pdata[i])->active)
            return entries->pdata[i];
    return NULL;
}

/* "Keeps 6.1 GB of memory while the assistant is on" */
static char *
memory_text (guint64 size)
{
    g_autofree char *amount = g_format_size ((guint64) (size + EXTRA_BYTES));

    /* TRANSLATORS: %s is an amount of memory, e.g. "6.1 GB" */
    return g_strdup_printf (P_("Keeps %s of memory while the assistant is on"), amount);
}

static guint
index_of (const char *const *nicks, guint n, const char *nick)
{
    for (guint i = 0; i < n; i++)
        if (g_strcmp0 (nicks[i], nick) == 0)
            return i;
    return 0;
}

/* ----- Wake Word ----- */

static void
add_letters (GString *word, GPtrArray *words, const char *text)
{
    for (const char *p = text; *p; p++) {
        if (g_ascii_isalpha (*p) || (*p == '\'' && word->len > 0)) {
            g_string_append_c (word, g_ascii_toupper (*p));
            continue;
        }
        while (word->len > 0 && word->str[word->len - 1] == '\'')
            g_string_truncate (word, word->len - 1);
        if (word->len > 0)
            g_ptr_array_add (words, g_strdup (word->str));
        g_string_truncate (word, 0);
    }
}

/* The phrase as plinius-wakeword takes it (its phrase_words, the same rules): upper case letters,
 * umlauts as AE, OE, UE, ß as SS, other letters without their accents; spaces, hyphens, digits and
 * signs part the words. NULL if no letter is left. */
static char *
wake_words (const char *phrase)
{
    g_autoptr(GPtrArray) words = g_ptr_array_new_with_free_func (g_free);
    g_autoptr(GString) word = g_string_new (NULL);

    for (const char *p = phrase; *p; p = g_utf8_next_char (p)) {
        gunichar c = g_unichar_toupper (g_utf8_get_char (p));
        char one[8] = { 0 };
        g_autofree char *ascii = NULL;

        switch (c) {
        case 0xc4: add_letters (word, words, "AE"); continue;
        case 0xd6: add_letters (word, words, "OE"); continue;
        case 0xdc: add_letters (word, words, "UE"); continue;
        case 0xdf: case 0x1e9e: add_letters (word, words, "SS"); continue;
        }
        g_unichar_to_utf8 (c, one);
        ascii = g_str_to_ascii (one, "C");
        add_letters (word, words, g_ascii_isalpha (ascii[0]) || ascii[0] == '\'' ? ascii : " ");
    }
    add_letters (word, words, " ");
    if (words->len == 0)
        return NULL;
    g_ptr_array_add (words, NULL);
    return g_strjoinv (" ", (char **) words->pdata);
}

/* The phrase set, or "Hey Plinius" with a plinius-wakeword that knows no other */
static char *
wake_phrase (CcAiPanel *self)
{
    return self->wake_entry ? g_settings_get_string (self->wake_settings, "phrase") : g_strdup ("Hey Plinius");
}

static void
sync_wake (CcAiPanel *self)
{
    g_autofree char *phrase = NULL;
    g_autofree char *words = NULL;

    if (self->wake_row == NULL)
        return;
    phrase = wake_phrase (self);
    if (g_settings_get_boolean (self->wake_settings, "enabled")) {
        /* TRANSLATORS: %s is the wake word, e.g. "Hey Plinius" */
        g_autofree char *on = g_strdup_printf (P_("On: “%s”"), phrase);

        adw_action_row_set_subtitle (self->wake_row, on);
    } else {
        adw_action_row_set_subtitle (self->wake_row, P_("Off"));
    }
    if (self->wake_entry == NULL)
        return;
    words = wake_words (phrase);
    if (g_strcmp0 (gtk_editable_get_text (GTK_EDITABLE (self->wake_entry)), phrase) != 0) {
        gtk_editable_set_text (GTK_EDITABLE (self->wake_entry), phrase);
        gtk_widget_remove_css_class (GTK_WIDGET (self->wake_entry), "error");
    }
    gtk_widget_set_visible (self->wake_reset, g_strcmp0 (words, WAKE_DEFAULT) != 0);
}

/* Taken only with letters plinius-wakeword can use; empty goes back to "Hey Plinius" */
static void
on_wake_apply (CcAiPanel *self)
{
    g_autofree char *text = g_strstrip (g_strdup (gtk_editable_get_text (GTK_EDITABLE (self->wake_entry))));
    g_autofree char *words = NULL;

    if (*text == '\0') {
        g_settings_reset (self->wake_settings, "phrase");
        sync_wake (self);
        return;
    }
    words = wake_words (text);
    if (words == NULL || g_utf8_strlen (text, -1) > WAKE_MAX) {
        gtk_widget_add_css_class (GTK_WIDGET (self->wake_entry), "error");
        return;
    }
    gtk_widget_remove_css_class (GTK_WIDGET (self->wake_entry), "error");
    g_settings_set_string (self->wake_settings, "phrase", text);
    sync_wake (self);
}

static void
on_wake_changed (CcAiPanel *self)
{
    gtk_widget_remove_css_class (GTK_WIDGET (self->wake_entry), "error");
}

static void
on_wake_reset (CcAiPanel *self)
{
    g_settings_reset (self->wake_settings, "phrase");
    sync_wake (self);
}

/* ----- All rows ----- */

/* All rows as the system and the settings say */
static void
sync_panel (CcAiPanel *self)
{
    gboolean enabled = assistant_enabled ();
    g_autoptr(GPtrArray) entries = collect_entries ();
    Entry *model = active_entry (entries);
    g_autofree char *address = g_settings_get_string (self->settings, "address");
    g_autofree char *language = g_settings_get_string (self->settings, "language");
    g_auto(GStrv) access = g_settings_get_strv (self->settings, "data-access");
    g_autofree char *read = g_settings_get_string (self->settings, "read-messages");
    g_auto(GStrv) online = g_settings_get_strv (self->settings, "online-sources");
    gboolean messages = g_strv_contains ((const char *const *) access, "messages");

    self->syncing = TRUE;

    adw_switch_row_set_active (self->assistant_row, enabled);
    /* Without a model, switching it on offers the recommended one */
    if (!model)
        adw_action_row_set_subtitle (ADW_ACTION_ROW (self->assistant_row), P_("Needs a language model"));
    else if (enabled)
        adw_action_row_set_subtitle (ADW_ACTION_ROW (self->assistant_row), P_("Press the assistant button and speak"));
    else
        adw_action_row_set_subtitle (ADW_ACTION_ROW (self->assistant_row), P_("Off: the button does what is set for it"));
    if (self->wake_row)
        gtk_widget_set_sensitive (GTK_WIDGET (self->wake_row), enabled);
    sync_wake (self);

    if (model) {
        g_autofree char *memory = memory_text (model->size);
        g_autofree char *subtitle = g_strdup_printf ("%s\n%s", model->name, memory);

        adw_action_row_set_subtitle (self->model_row, subtitle);
    } else {
        adw_action_row_set_subtitle (self->model_row, P_("Not installed"));
    }

    adw_combo_row_set_selected (self->address_row, index_of (address_nicks, G_N_ELEMENTS (address_nicks), address));
    adw_combo_row_set_selected (self->language_row,
                                index_of (language_nicks, G_N_ELEMENTS (language_nicks), language));
    for (guint i = 0; i < G_N_ELEMENTS (areas); i++)
        adw_switch_row_set_active (self->area_rows[i], g_strv_contains ((const char *const *) access, areas[i].nick));
    for (guint i = 0; i < G_N_ELEMENTS (sources); i++)
        adw_switch_row_set_active (self->source_rows[i],
                                   g_strv_contains ((const char *const *) online, sources[i].nick));

    /* New SMS are read out only with access to the messages */
    adw_combo_row_set_selected (self->read_row, index_of (read_nicks, G_N_ELEMENTS (read_nicks), read));
    gtk_widget_set_sensitive (GTK_WIDGET (self->read_row), messages);
    adw_action_row_set_subtitle (ADW_ACTION_ROW (self->read_row),
                                 messages ? P_("New SMS as they arrive, not during calls") : P_("Needs access to messages"));

    self->syncing = FALSE;
}

/* ----- The assistant on and off ----- */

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
set_assistant (CcAiPanel *self, gboolean on)
{
    /* Stopping the assistant stops its language model too (PartOf= in plinius-ai-llm.service) */
    const char *enable[] = { "systemctl", "--user", "enable", "--now", UNIT, NULL };
    const char *disable[] = { "systemctl", "--user", "disable", "--now", UNIT, NULL };
    g_autoptr(GSubprocess) process = NULL;
    g_autoptr(GError) error = NULL;

    gtk_widget_set_sensitive (GTK_WIDGET (self->assistant_row), FALSE);
    process = g_subprocess_newv (on ? enable : disable,
                                 G_SUBPROCESS_FLAGS_STDOUT_SILENCE | G_SUBPROCESS_FLAGS_STDERR_SILENCE, &error);
    if (process == NULL) {
        g_warning ("Cannot run systemctl: %s", error->message);
        gtk_widget_set_sensitive (GTK_WIDGET (self->assistant_row), TRUE);
        sync_panel (self);
        return;
    }
    g_subprocess_wait_check_async (process, NULL, systemctl_done_cb, g_object_ref (self));
}

static void ask_download (CcAiPanel *self, const Model *model, gboolean enable_after);

static void
on_assistant_changed (CcAiPanel *self)
{
    gboolean on = adw_switch_row_get_active (self->assistant_row);
    g_autofree char *link = NULL;
    g_autofree char *model = NULL;

    /* Set from the system (also late, as the switch passes it on): nothing to do */
    if (self->syncing || on == assistant_enabled ())
        return;

    link = model_path ();
    model = real_file (link);
    if (on && model == NULL) {
        /* Nothing to answer with yet: the switch stays off, the recommended model is offered */
        sync_panel (self);
        if (self->busy == NULL)
            ask_download (self, &catalog[0], TRUE);
        return;
    }
    set_assistant (self, on);
}

/* ----- Language Model ----- */

static void
llm_restarted_cb (GObject *source, GAsyncResult *result, gpointer user_data)
{
    g_autoptr(GError) error = NULL;

    if (!g_subprocess_wait_check_finish (G_SUBPROCESS (source), result, &error))
        g_warning ("Cannot restart the language model: %s", error->message);
}

/* A model server that runs takes the new model only when it starts anew */
static void
restart_llm (void)
{
    g_autoptr(GSubprocess) process = NULL;
    g_autoptr(GError) error = NULL;

    process = g_subprocess_new (G_SUBPROCESS_FLAGS_STDOUT_SILENCE | G_SUBPROCESS_FLAGS_STDERR_SILENCE, &error,
                                "systemctl", "--user", "try-restart", LLM_UNIT, NULL);
    if (process == NULL) {
        g_warning ("Cannot run systemctl: %s", error->message);
        return;
    }
    g_subprocess_wait_check_async (process, NULL, llm_restarted_cb, NULL);
}

/* assistant.gguf leads to target from now on (replaced at once, never missing). A model file
 * there in place of the link is kept as assistant-own.gguf. */
static gboolean
choose_file (const char *target)
{
    g_autofree char *dir = models_dir ();
    g_autofree char *link = model_path ();
    g_autofree char *next = g_build_filename (dir, ".assistant.gguf.new", NULL);
    GStatBuf st;

    g_mkdir_with_parents (dir, 0755);
    if (g_lstat (link, &st) == 0 && S_ISREG (st.st_mode)) {
        g_autofree char *keep = g_build_filename (dir, "assistant-own.gguf", NULL);

        if (g_file_test (keep, G_FILE_TEST_EXISTS) || g_rename (link, keep) != 0) {
            g_warning ("Cannot keep the model file %s", link);
            return FALSE;
        }
    }
    g_unlink (next);
    if (symlink (target, next) != 0 || g_rename (next, link) != 0) {
        g_warning ("Cannot link %s to %s: %s", link, target, g_strerror (errno));
        g_unlink (next);
        return FALSE;
    }
    restart_llm ();
    return TRUE;
}

static void
on_model_toggled (GtkCheckButton *check, CcAiPanel *self)
{
    Entry *e;

    if (self->syncing || !gtk_check_button_get_active (check))
        return;
    e = g_object_get_data (G_OBJECT (check), "plinius-entry");
    choose_file (e->path);
    sync_panel (self);
    rebuild_models (self);
}

static void
remove_response_cb (AdwAlertDialog *alert, const char *response, CcAiPanel *self)
{
    const char *path = g_object_get_data (G_OBJECT (alert), "plinius-path");

    if (g_strcmp0 (response, "remove") != 0)
        return;
    if (g_unlink (path) != 0)
        g_warning ("Cannot remove %s: %s", path, g_strerror (errno));
    sync_panel (self);
    rebuild_models (self);
}

static void
on_remove_clicked (GtkButton *button, CcAiPanel *self)
{
    Entry *e = g_object_get_data (G_OBJECT (button), "plinius-entry");
    g_autofree char *size = g_format_size (e->size);
    g_autofree char *body = NULL;
    AdwDialog *alert;

    /* TRANSLATORS: %1$s is the model's name, %2$s its size, e.g. "3.3 GB" */
    body = g_strdup_printf (P_("%1$s is removed from the phone and frees %2$s. It can be downloaded again."),
                            e->name, size);
    alert = adw_alert_dialog_new (P_("Remove Language Model?"), body);
    adw_alert_dialog_add_responses (ADW_ALERT_DIALOG (alert), "cancel", P_("_Cancel"), "remove", P_("_Remove"), NULL);
    adw_alert_dialog_set_response_appearance (ADW_ALERT_DIALOG (alert), "remove", ADW_RESPONSE_DESTRUCTIVE);
    adw_alert_dialog_set_close_response (ADW_ALERT_DIALOG (alert), "cancel");
    g_object_set_data_full (G_OBJECT (alert), "plinius-path", g_strdup (e->path), g_free);
    g_signal_connect_object (alert, "response", G_CALLBACK (remove_response_cb), self, 0);
    adw_dialog_present (alert, GTK_WIDGET (self));
}

static void
on_download_clicked (GtkButton *button, CcAiPanel *self)
{
    Entry *e = g_object_get_data (G_OBJECT (button), "plinius-entry");

    ask_download (self, e->model, FALSE);
}

static GtkWidget *
icon_button (const char *icon, const char *tooltip)
{
    GtkWidget *button = gtk_button_new_from_icon_name (icon);

    gtk_widget_set_valign (button, GTK_ALIGN_CENTER);
    gtk_widget_add_css_class (button, "flat");
    gtk_widget_set_tooltip_text (button, tooltip);
    return button;
}

/* What a row says below the name: what it is, then its memory, size or download */
static char *
entry_subtitle (Entry *e)
{
    const char *about = e->model ? P_(e->model->about) : P_("A model file of your own");
    g_autofree char *second = NULL;

    if (e->installed) {
        second = memory_text (e->size);
    } else if (e->part > 0) {
        g_autofree char *have = g_format_size (e->part);
        g_autofree char *all = g_format_size (e->size);

        /* TRANSLATORS: bytes downloaded of all, e.g. "350 MB of 1.2 GB" */
        second = g_strdup_printf (P_("%s of %s downloaded"), have, all);
    } else {
        g_autofree char *size = g_format_size (e->size);
        g_autofree char *amount = g_format_size ((guint64) (e->size + EXTRA_BYTES));

        /* TRANSLATORS: %1$s is the download size, %2$s the memory it keeps, e.g. "3.3 GB" and "6.0 GB" */
        second = g_strdup_printf (P_("Download of %1$s, keeps %2$s of memory"), size, amount);
    }
    return g_strdup_printf ("%s\n%s", about, second);
}

/* The rows anew from the folder: installed models to choose, catalog models to download */
static void
rebuild_models (CcAiPanel *self)
{
    GtkCheckButton *group = NULL;

    for (guint i = 0; i < self->model_rows->len; i++)
        adw_preferences_group_remove (self->models_group, self->model_rows->pdata[i]);
    g_ptr_array_set_size (self->model_rows, 0);
    g_clear_pointer (&self->entries, g_ptr_array_unref);
    self->entries = collect_entries ();

    self->syncing = TRUE;
    for (guint i = 0; i < self->entries->len; i++) {
        Entry *e = self->entries->pdata[i];
        GtkWidget *row = adw_action_row_new ();
        g_autofree char *subtitle = entry_subtitle (e);

        adw_preferences_row_set_title (ADW_PREFERENCES_ROW (row), e->name);
        adw_action_row_set_subtitle (ADW_ACTION_ROW (row), subtitle);
        if (e->installed) {
            GtkWidget *check = gtk_check_button_new ();

            gtk_check_button_set_group (GTK_CHECK_BUTTON (check), group);
            group = group ? group : GTK_CHECK_BUTTON (check);
            gtk_check_button_set_active (GTK_CHECK_BUTTON (check), e->active);
            gtk_widget_set_valign (check, GTK_ALIGN_CENTER);
            g_object_set_data (G_OBJECT (check), "plinius-entry", e);
            g_signal_connect (check, "toggled", G_CALLBACK (on_model_toggled), self);
            adw_action_row_add_prefix (ADW_ACTION_ROW (row), check);
            adw_action_row_set_activatable_widget (ADW_ACTION_ROW (row), check);
            if (e->removable) {
                GtkWidget *remove = icon_button ("user-trash-symbolic", P_("Remove"));

                g_object_set_data (G_OBJECT (remove), "plinius-entry", e);
                g_signal_connect (remove, "clicked", G_CALLBACK (on_remove_clicked), self);
                adw_action_row_add_suffix (ADW_ACTION_ROW (row), remove);
            }
        } else {
            GtkWidget *download = icon_button ("folder-download-symbolic", P_("Download"));

            gtk_widget_set_sensitive (download, self->busy == NULL);
            g_object_set_data (G_OBJECT (download), "plinius-entry", e);
            g_signal_connect (download, "clicked", G_CALLBACK (on_download_clicked), self);
            adw_action_row_add_suffix (ADW_ACTION_ROW (row), download);
            adw_action_row_set_activatable_widget (ADW_ACTION_ROW (row), download);
        }
        adw_preferences_group_add (self->models_group, row);
        g_ptr_array_add (self->model_rows, row);
    }
    self->syncing = FALSE;
}

/* ----- Downloading a model ----- */

static char *
part_path (const Model *m)
{
    g_autofree char *dir = models_dir ();
    g_autofree char *part = g_strconcat (m->file, ".part", NULL);

    return g_build_filename (dir, part, NULL);
}

/* The download ends: with an error to show, or none (done or stopped) */
static void
download_finished (CcAiPanel *self, const char *heading, const char *message)
{
    self->busy = NULL;
    self->checking = FALSE;
    self->enable_after = FALSE;
    g_clear_handle_id (&self->poll_id, g_source_remove);
    g_clear_object (&self->curl);
    gtk_widget_set_visible (GTK_WIDGET (self->progress_row), FALSE);
    sync_panel (self);
    rebuild_models (self);
    if (heading) {
        AdwDialog *alert = adw_alert_dialog_new (heading, message);

        adw_alert_dialog_add_response (ADW_ALERT_DIALOG (alert), "close", P_("_Close"));
        adw_dialog_present (alert, GTK_WIDGET (self));
    }
}

/* The bar and the amount of this step; rate and time left only while bytes come, never at the end */
static gboolean
poll_download (gpointer data)
{
    CcAiPanel *self = data;
    const Model *m = self->busy;
    gint64 now = g_get_monotonic_time ();
    guint64 done;
    g_autofree char *have = NULL;
    g_autofree char *all = g_format_size (m->size);
    g_autofree char *amount = NULL;
    g_autofree char *title = NULL;

    if (self->checking) {
        done = MIN ((guint64) g_atomic_int_get (&self->checked_kib) * 1024, m->size);
        /* TRANSLATORS: %s is the model's name */
        title = g_strdup_printf (P_("Step 2 of 2: Checking %s"), m->name);
    } else {
        g_autofree char *part = part_path (m);

        done = MIN (file_size (part), m->size);
        /* TRANSLATORS: %s is the model's name */
        title = g_strdup_printf (P_("Step 1 of 2: Downloading %s"), m->name);
    }
    have = g_format_size (done);
    amount = g_strdup_printf (P_("%s of %s"), have, all);
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (self->progress_row), title);
    gtk_progress_bar_set_fraction (self->bar, (double) done / m->size);
    if (!self->checking && done < m->size && now - self->rate_since >= RATE_AFTER_US && done > self->rate_start) {
        double rate = (done - self->rate_start) / ((now - self->rate_since) / (double) G_USEC_PER_SEC);
        guint left = (guint) ((m->size - done) / rate);
        g_autofree char *speed = g_format_size ((guint64) rate);
        g_autofree char *eta = NULL;
        g_autofree char *text = NULL;

        if (left < 60)
            eta = g_strdup (P_("less than a minute left"));
        else
            eta = g_strdup_printf (NP_("about %u minute left", "about %u minutes left", (left + 30) / 60),
                                   (left + 30) / 60);
        text = g_strdup_printf (P_("%s · %s/s · %s"), amount, speed, eta);
        adw_action_row_set_subtitle (self->progress_row, text);
    } else {
        adw_action_row_set_subtitle (self->progress_row, amount);
    }
    return G_SOURCE_CONTINUE;
}

typedef struct {
    char *path;
    char *sha256;
    gint *progress; /* KiB read, for the bar */
} Check;

static void
check_free (gpointer data)
{
    Check *c = data;

    g_free (c->path);
    g_free (c->sha256);
    g_free (c);
}

/* In a thread: whether the downloaded file has its SHA-256 */
static void
check_thread (GTask *task, gpointer source, gpointer data, GCancellable *cancellable)
{
    Check *c = data;
    g_autoptr(GChecksum) sum = g_checksum_new (G_CHECKSUM_SHA256);
    g_autoptr(GFile) file = g_file_new_for_path (c->path);
    g_autoptr(GFileInputStream) in = g_file_read (file, cancellable, NULL);
    guint64 read = 0;
    guchar buf[65536];
    gssize n;

    while (in && (n = g_input_stream_read (G_INPUT_STREAM (in), buf, sizeof buf, cancellable, NULL)) > 0) {
        g_checksum_update (sum, buf, n);
        read += n;
        g_atomic_int_set (c->progress, (gint) (read / 1024));
    }
    if (g_task_return_error_if_cancelled (task))
        return;
    g_task_return_boolean (task, in && g_str_equal (g_checksum_get_string (sum), c->sha256));
}

static void
check_done_cb (GObject *source, GAsyncResult *result, gpointer user_data)
{
    CcAiPanel *self = CC_AI_PANEL (source);
    g_autoptr(GError) error = NULL;
    gboolean ok = g_task_propagate_boolean (G_TASK (result), &error);
    const Model *m = self->busy;
    g_autofree char *part = NULL;
    g_autofree char *dir = NULL;
    g_autofree char *path = NULL;
    gboolean enable = self->enable_after;

    if (g_error_matches (error, G_IO_ERROR, G_IO_ERROR_CANCELLED))
        return;
    part = part_path (m);
    if (!ok) {
        g_warning ("%s is not the file it should be", m->url);
        g_unlink (part);
        download_finished (self, P_("Language Model Not Installed"),
                           P_("The downloaded file is not the one expected. Try again later."));
        return;
    }
    dir = models_dir ();
    path = g_build_filename (dir, m->file, NULL);
    if (g_rename (part, path) != 0) {
        g_warning ("Cannot put %s in place: %s", path, g_strerror (errno));
        download_finished (self, P_("Language Model Not Installed"), P_("The model could not be stored on the phone."));
        return;
    }
    choose_file (path);
    download_finished (self, NULL, NULL);
    if (enable)
        set_assistant (self, TRUE);
}

static void
start_check (CcAiPanel *self)
{
    Check *c = g_new0 (Check, 1);
    g_autoptr(GTask) task = g_task_new (self, self->cancellable, check_done_cb, NULL);

    self->checking = TRUE;
    g_atomic_int_set (&self->checked_kib, 0);
    c->path = part_path (self->busy);
    c->sha256 = g_strdup (self->busy->sha256);
    c->progress = &self->checked_kib;
    g_task_set_task_data (task, c, check_free);
    g_task_run_in_thread (task, check_thread);
    poll_download (self);
}

static void
curl_done_cb (GObject *source, GAsyncResult *result, gpointer user_data)
{
    g_autoptr(CcAiPanel) self = user_data;
    g_autoptr(GError) error = NULL;

    if (!g_subprocess_wait_check_finish (G_SUBPROCESS (source), result, &error)) {
        if (g_error_matches (error, G_IO_ERROR, G_IO_ERROR_CANCELLED))
            return;
        g_warning ("Download failed: %s", error->message);
        download_finished (self, P_("Download Failed"),
                           P_("Check the internet connection and try again. The download goes on where it stopped."));
        return;
    }
    g_clear_object (&self->curl);
    start_check (self);
}

/* curl, https only (also after a redirect), on from what is there in <file>.part */
static void
start_download (CcAiPanel *self, const Model *m, gboolean enable_after)
{
    g_autoptr(GError) error = NULL;
    g_autofree char *part = part_path (m);

    self->busy = m;
    self->enable_after = enable_after;
    self->checking = FALSE;
    self->rate_since = g_get_monotonic_time ();
    self->rate_start = file_size (part);
    rebuild_models (self);
    gtk_widget_set_visible (GTK_WIDGET (self->progress_row), TRUE);
    self->poll_id = g_timeout_add (500, poll_download, self);
    if (self->rate_start >= m->size) {
        /* All there already: a check that was stopped */
        start_check (self);
        return;
    }
    poll_download (self);
    self->curl = g_subprocess_new (G_SUBPROCESS_FLAGS_STDOUT_SILENCE | G_SUBPROCESS_FLAGS_STDERR_SILENCE, &error,
                                   "curl", "-fsSL", "--proto", "=https", "--proto-redir", "=https", "--retry", "2",
                                   "--connect-timeout", "20", "-C", "-", "-o", part, m->url, NULL);
    if (self->curl == NULL) {
        g_warning ("Cannot run curl: %s", error->message);
        download_finished (self, P_("Download Failed"), P_("The download could not be started."));
        return;
    }
    g_subprocess_wait_check_async (self->curl, self->cancellable, curl_done_cb, g_object_ref (self));
}

/* Stops the download; what came stays in <file>.part for the next time */
static void
on_stop_clicked (CcAiPanel *self)
{
    g_cancellable_cancel (self->cancellable);
    g_clear_object (&self->cancellable);
    self->cancellable = g_cancellable_new ();
    if (self->curl)
        g_subprocess_force_exit (self->curl);
    download_finished (self, NULL, NULL);
}

static void
download_response_cb (AdwAlertDialog *alert, const char *response, CcAiPanel *self)
{
    const Model *m = g_object_get_data (G_OBJECT (alert), "plinius-model");

    if (g_strcmp0 (response, "download") == 0 && self->busy == NULL)
        start_download (self, m, GPOINTER_TO_INT (g_object_get_data (G_OBJECT (alert), "plinius-enable")));
}

/* Free bytes where the models go; unknown counts as enough */
static guint64
free_space (const char *dir)
{
    g_autoptr(GFile) file = g_file_new_for_path (dir);
    g_autoptr(GFileInfo) info = g_file_query_filesystem_info (file, G_FILE_ATTRIBUTE_FILESYSTEM_FREE, NULL, NULL);

    return info ? g_file_info_get_attribute_uint64 (info, G_FILE_ATTRIBUTE_FILESYSTEM_FREE) : G_MAXUINT64;
}

/* The size and where it comes from, then the download; or why it does not fit */
static void
ask_download (CcAiPanel *self, const Model *m, gboolean enable_after)
{
    g_autofree char *dir = models_dir ();
    g_autofree char *part = part_path (m);
    guint64 need = m->size - MIN (file_size (part), m->size);
    guint64 free;
    g_autofree char *size = g_format_size (m->size);
    g_autofree char *body = NULL;
    AdwDialog *alert;

    g_mkdir_with_parents (dir, 0755);
    free = free_space (dir);
    if (free < need) {
        g_autofree char *needed = g_format_size (need);
        g_autofree char *left = g_format_size (free);

        /* TRANSLATORS: %1$s is the model's name, %2$s the storage it needs, %3$s the free storage */
        body = g_strdup_printf (P_("%1$s needs %2$s of free storage, %3$s are free. Remove files or apps first."),
                                m->name, needed, left);
        alert = adw_alert_dialog_new (P_("Not Enough Storage"), body);
        adw_alert_dialog_add_response (ADW_ALERT_DIALOG (alert), "close", P_("_Close"));
        adw_dialog_present (alert, GTK_WIDGET (self));
        return;
    }
    /* TRANSLATORS: %1$s is the model's name, %2$s the download size, e.g. "3.3 GB" */
    body = g_strdup_printf (P_("%1$s is downloaded now from Hugging Face (%2$s). Hugging Face sees the phone's "
                               "internet address, no account is needed. The model then works on the phone "
                               "only, without the internet."),
                            m->name, size);
    alert = adw_alert_dialog_new (P_("Download Language Model?"), body);
    adw_alert_dialog_add_responses (ADW_ALERT_DIALOG (alert), "cancel", P_("_Cancel"), "download", P_("_Download"),
                                    NULL);
    adw_alert_dialog_set_response_appearance (ADW_ALERT_DIALOG (alert), "download", ADW_RESPONSE_SUGGESTED);
    adw_alert_dialog_set_close_response (ADW_ALERT_DIALOG (alert), "cancel");
    g_object_set_data (G_OBJECT (alert), "plinius-model", (gpointer) m);
    g_object_set_data (G_OBJECT (alert), "plinius-enable", GINT_TO_POINTER (enable_after));
    g_signal_connect_object (alert, "response", G_CALLBACK (download_response_cb), self, 0);
    adw_dialog_present (alert, GTK_WIDGET (self));
}

/* ----- Conversation, data and sources ----- */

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

/* The areas switched on, in the order of the rows */
static void
on_area_changed (CcAiPanel *self)
{
    g_autoptr(GStrvBuilder) builder = g_strv_builder_new ();
    g_auto(GStrv) access = NULL;

    if (self->syncing)
        return;

    for (guint i = 0; i < G_N_ELEMENTS (areas); i++)
        if (adw_switch_row_get_active (self->area_rows[i]))
            g_strv_builder_add (builder, areas[i].nick);
    access = g_strv_builder_end (builder);
    g_settings_set_strv (self->settings, "data-access", (const char *const *) access);
}

/* The online sources switched on, in the order of the rows */
static void
on_source_changed (CcAiPanel *self)
{
    g_autoptr(GStrvBuilder) builder = g_strv_builder_new ();
    g_auto(GStrv) online = NULL;

    if (self->syncing)
        return;

    for (guint i = 0; i < G_N_ELEMENTS (sources); i++)
        if (adw_switch_row_get_active (self->source_rows[i]))
            g_strv_builder_add (builder, sources[i].nick);
    online = g_strv_builder_end (builder);
    g_settings_set_strv (self->settings, "online-sources", (const char *const *) online);
}

static void
on_read_selected (CcAiPanel *self)
{
    guint i = adw_combo_row_get_selected (self->read_row);

    if (!self->syncing && i < G_N_ELEMENTS (read_nicks))
        g_settings_set_string (self->settings, "read-messages", read_nicks[i]);
}

/* ----- Building the pages ----- */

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

/* A row that opens a page of the panel */
static AdwActionRow *
page_row (const char *title)
{
    AdwActionRow *row = ADW_ACTION_ROW (adw_action_row_new ());

    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (row), title);
    adw_action_row_add_suffix (row, gtk_image_new_from_icon_name ("go-next-symbolic"));
    gtk_list_box_row_set_activatable (GTK_LIST_BOX_ROW (row), TRUE);
    return row;
}

static AdwNavigationPage *
subpage (CcAiPanel *self, const char *title, const char *tag, GtkWidget *content)
{
    GtkWidget *toolbar = adw_toolbar_view_new ();
    AdwNavigationPage *page;

    adw_toolbar_view_add_top_bar (ADW_TOOLBAR_VIEW (toolbar), adw_header_bar_new ());
    adw_toolbar_view_set_content (ADW_TOOLBAR_VIEW (toolbar), content);
    page = adw_navigation_page_new (toolbar, title);
    adw_navigation_page_set_tag (page, tag);
    cc_panel_add_subpage (CC_PANEL (self), tag, page);
    return page;
}

static void
on_wake_row_activated (CcAiPanel *self)
{
    cc_panel_push_subpage (CC_PANEL (self), self->wake_page);
}

static void
on_model_row_activated (CcAiPanel *self)
{
    rebuild_models (self);
    cc_panel_push_subpage (CC_PANEL (self), self->model_page);
}

/* Switch and words; the words only with a plinius-wakeword that has them */
static void
build_wake_page (CcAiPanel *self, GSettingsSchema *schema)
{
    GtkWidget *page = adw_preferences_page_new ();
    GtkWidget *group = adw_preferences_group_new ();

    self->wake_switch = switch_row (P_("Wake Word"),
                                    P_("The microphone listens all the time while the screen is on, the phone charges "
                                       "or a car kit is connected; nothing is recorded or sent"));
    g_settings_bind (self->wake_settings, "enabled", self->wake_switch, "active", G_SETTINGS_BIND_DEFAULT);
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (group), GTK_WIDGET (self->wake_switch));
    adw_preferences_page_add (ADW_PREFERENCES_PAGE (page), ADW_PREFERENCES_GROUP (group));

    if (g_settings_schema_has_key (schema, "phrase")) {
        GtkWidget *words = adw_preferences_group_new ();

        adw_preferences_group_set_title (ADW_PREFERENCES_GROUP (words), P_("Words"));
        adw_preferences_group_set_description (ADW_PREFERENCES_GROUP (words),
                                               P_("Two or three words you rarely say otherwise, with a short pause "
                                                  "before and after them. Words in the assistant’s language are "
                                                  "recognized best."));
        self->wake_entry = ADW_ENTRY_ROW (adw_entry_row_new ());
        adw_preferences_row_set_title (ADW_PREFERENCES_ROW (self->wake_entry), P_("Say"));
        adw_entry_row_set_show_apply_button (self->wake_entry, TRUE);
        g_signal_connect_swapped (self->wake_entry, "apply", G_CALLBACK (on_wake_apply), self);
        g_signal_connect_swapped (self->wake_entry, "changed", G_CALLBACK (on_wake_changed), self);
        adw_preferences_group_add (ADW_PREFERENCES_GROUP (words), GTK_WIDGET (self->wake_entry));
        self->wake_reset = adw_button_row_new ();
        adw_preferences_row_set_title (ADW_PREFERENCES_ROW (self->wake_reset), P_("Back to “Hey Plinius”"));
        g_signal_connect_swapped (self->wake_reset, "activated", G_CALLBACK (on_wake_reset), self);
        adw_preferences_group_add (ADW_PREFERENCES_GROUP (words), self->wake_reset);
        adw_preferences_page_add (ADW_PREFERENCES_PAGE (page), ADW_PREFERENCES_GROUP (words));
        g_signal_connect_object (self->wake_settings, "changed::phrase", G_CALLBACK (sync_wake), self,
                                 G_CONNECT_SWAPPED);
    }
    g_signal_connect_object (self->wake_settings, "changed::enabled", G_CALLBACK (sync_wake), self, G_CONNECT_SWAPPED);
    self->wake_page = subpage (self, P_("Wake Word"), "ai-wake-word", page);
}

/* The download's progress, then the models */
static void
build_model_page (CcAiPanel *self)
{
    GtkWidget *page = adw_preferences_page_new ();
    GtkWidget *progress = adw_preferences_group_new ();
    GtkWidget *bar = gtk_progress_bar_new ();
    GtkWidget *stop = gtk_button_new_with_mnemonic (P_("_Cancel"));

    self->progress_row = ADW_ACTION_ROW (adw_action_row_new ());
    self->bar = GTK_PROGRESS_BAR (bar);
    gtk_widget_set_valign (bar, GTK_ALIGN_CENTER);
    gtk_widget_set_size_request (bar, 96, -1);
    adw_action_row_add_suffix (self->progress_row, bar);
    gtk_widget_set_valign (stop, GTK_ALIGN_CENTER);
    g_signal_connect_swapped (stop, "clicked", G_CALLBACK (on_stop_clicked), self);
    adw_action_row_add_suffix (self->progress_row, stop);
    gtk_widget_set_visible (GTK_WIDGET (self->progress_row), FALSE);
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (progress), GTK_WIDGET (self->progress_row));
    adw_preferences_page_add (ADW_PREFERENCES_PAGE (page), ADW_PREFERENCES_GROUP (progress));

    self->models_group = ADW_PREFERENCES_GROUP (adw_preferences_group_new ());
    adw_preferences_group_set_description (self->models_group,
                                           P_("The assistant thinks with the model chosen here. The models are "
                                              "downloaded from Hugging Face and then work on the phone only."));
    adw_preferences_page_add (ADW_PREFERENCES_PAGE (page), self->models_group);
    self->model_rows = g_ptr_array_new ();
    self->model_page = subpage (self, P_("Language Model"), "ai-language-model", page);
    rebuild_models (self);
}

static void
cc_ai_panel_dispose (GObject *object)
{
    CcAiPanel *self = CC_AI_PANEL (object);

    g_cancellable_cancel (self->cancellable);
    if (self->curl)
        g_subprocess_force_exit (self->curl);
    g_clear_object (&self->curl);
    g_clear_object (&self->cancellable);
    g_clear_handle_id (&self->poll_id, g_source_remove);
    g_clear_pointer (&self->model_rows, g_ptr_array_unref);
    g_clear_pointer (&self->entries, g_ptr_array_unref);
    g_clear_object (&self->settings);
    g_clear_object (&self->wake_settings);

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
    GtkWidget *data_group = adw_preferences_group_new ();
    GtkWidget *online_group = adw_preferences_group_new ();
    const char *address_labels[] = { P_("Automatic"), P_("Formal"), P_("Informal"), NULL };
    /* Each language in its own words, as language choosers show them */
    const char *language_labels[] = { P_("Automatic"), "Deutsch", "English", "Français", "Español", NULL };
    const char *read_labels[] = { P_("Off"), P_("Only with a Headset"), P_("Always"), NULL };

    adw_navigation_page_set_title (ADW_NAVIGATION_PAGE (self), P_("AI"));
    adw_toolbar_view_add_top_bar (ADW_TOOLBAR_VIEW (toolbar), adw_header_bar_new ());
    adw_toolbar_view_set_content (ADW_TOOLBAR_VIEW (toolbar), page);
    adw_navigation_page_set_child (ADW_NAVIGATION_PAGE (self), toolbar);

    self->settings = g_settings_new (AI_SCHEMA);
    self->cancellable = g_cancellable_new ();

    /* The assistant and its model */
    self->assistant_row = switch_row (P_("Voice Assistant"), NULL);
    g_signal_connect_swapped (self->assistant_row, "notify::active", G_CALLBACK (on_assistant_changed), self);
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (assistant_group), GTK_WIDGET (self->assistant_row));

    {
        GSettingsSchemaSource *source = g_settings_schema_source_get_default ();
        g_autoptr(GSettingsSchema) wake = source ? g_settings_schema_source_lookup (source, WAKE_SCHEMA, TRUE) : NULL;

        if (wake) {
            self->wake_settings = g_settings_new (WAKE_SCHEMA);
            self->wake_row = page_row (P_("Wake Word"));
            g_signal_connect_swapped (self->wake_row, "activated", G_CALLBACK (on_wake_row_activated), self);
            adw_preferences_group_add (ADW_PREFERENCES_GROUP (assistant_group), GTK_WIDGET (self->wake_row));
            build_wake_page (self, wake);
        }
    }

    self->model_row = page_row (P_("Language Model"));
    adw_action_row_add_prefix (self->model_row, gtk_image_new_from_icon_name ("plinius-ai-symbolic"));
    g_signal_connect_swapped (self->model_row, "activated", G_CALLBACK (on_model_row_activated), self);
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (assistant_group), GTK_WIDGET (self->model_row));
    adw_preferences_page_add (ADW_PREFERENCES_PAGE (page), ADW_PREFERENCES_GROUP (assistant_group));
    build_model_page (self);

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

    self->read_row = combo_row (P_("Read Out New Messages"), read_labels);
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (talk_group), GTK_WIDGET (self->read_row));

    self->lock_row = switch_row (P_("On the Lock Screen"),
                                 P_("Time, timer, torch and music also while the phone is locked; contacts, calls and appointments only after unlocking"));
    g_settings_bind (self->settings, "lock-screen", self->lock_row, "active", G_SETTINGS_BIND_DEFAULT);
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (talk_group), GTK_WIDGET (self->lock_row));
    adw_preferences_page_add (ADW_PREFERENCES_PAGE (page), ADW_PREFERENCES_GROUP (talk_group));

    /* What it may read and use: read by the assistant at every press */
    adw_preferences_group_set_title (ADW_PREFERENCES_GROUP (data_group), P_("Access to Your Data"));
    for (guint i = 0; i < G_N_ELEMENTS (areas); i++) {
        self->area_rows[i] = switch_row (P_(areas[i].title), P_(areas[i].subtitle));
        adw_action_row_add_prefix (ADW_ACTION_ROW (self->area_rows[i]), gtk_image_new_from_icon_name (areas[i].icon));
        adw_preferences_group_add (ADW_PREFERENCES_GROUP (data_group), GTK_WIDGET (self->area_rows[i]));
    }
    adw_preferences_page_add (ADW_PREFERENCES_PAGE (page), ADW_PREFERENCES_GROUP (data_group));

    /* What may leave the phone: nothing unless switched on here */
    adw_preferences_group_set_title (ADW_PREFERENCES_GROUP (online_group), P_("Online Sources"));
    for (guint i = 0; i < G_N_ELEMENTS (sources); i++) {
        self->source_rows[i] = switch_row (P_(sources[i].title), P_(sources[i].subtitle));
        adw_action_row_add_prefix (ADW_ACTION_ROW (self->source_rows[i]), gtk_image_new_from_icon_name (sources[i].icon));
        adw_preferences_group_add (ADW_PREFERENCES_GROUP (online_group), GTK_WIDGET (self->source_rows[i]));
    }
    adw_preferences_page_add (ADW_PREFERENCES_PAGE (page), ADW_PREFERENCES_GROUP (online_group));

    sync_panel (self);
    g_signal_connect_swapped (self->address_row, "notify::selected", G_CALLBACK (on_address_selected), self);
    g_signal_connect_swapped (self->language_row, "notify::selected", G_CALLBACK (on_language_selected), self);
    g_signal_connect_swapped (self->read_row, "notify::selected", G_CALLBACK (on_read_selected), self);
    g_signal_connect_object (self->settings, "changed::address", G_CALLBACK (sync_panel), self, G_CONNECT_SWAPPED);
    g_signal_connect_object (self->settings, "changed::language", G_CALLBACK (sync_panel), self, G_CONNECT_SWAPPED);
    for (guint i = 0; i < G_N_ELEMENTS (areas); i++)
        g_signal_connect_swapped (self->area_rows[i], "notify::active", G_CALLBACK (on_area_changed), self);
    g_signal_connect_object (self->settings, "changed::data-access", G_CALLBACK (sync_panel), self, G_CONNECT_SWAPPED);
    g_signal_connect_object (self->settings, "changed::read-messages", G_CALLBACK (sync_panel), self, G_CONNECT_SWAPPED);
    for (guint i = 0; i < G_N_ELEMENTS (sources); i++)
        g_signal_connect_swapped (self->source_rows[i], "notify::active", G_CALLBACK (on_source_changed), self);
    g_signal_connect_object (self->settings, "changed::online-sources", G_CALLBACK (sync_panel), self, G_CONNECT_SWAPPED);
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

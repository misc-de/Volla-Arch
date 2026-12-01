/* The settings of Bluetooth headphones on the device page, from plinius-headset.
 *
 * The service gives a list of settings per group ("audio": codec, battery, the phone's
 * equalizer; "vendor": what the headphones themselves offer), each an a{sv} with id, category,
 * category-label, type (toggle, select, range, equalizer, info, action), label and value, and
 * for some types options/option-labels, min/max/step, bands and fraction-digits. Settings of the
 * category "audio" are rows of the audio group; every other category is a row that opens a page
 * with its settings. A change goes to the service at once (the equalizer's bands a moment after
 * the last move), whose answer is the group's new list; rows are updated in place as long as
 * the same settings are there, so a slider under the finger stays where it is.
 *
 * Texts are plinius-headset's (its translation domain), not GNOME Bluetooth's. */

#include <math.h>

#include "bluetooth-plinius-headset.h"

#define H_(s) g_dgettext ("plinius-headset", (s))

#define HEADSET_NAME  "org.plinius.Headset"
#define HEADSET_PATH  "/org/plinius/Headset"
#define HEADSET_IFACE "org.plinius.Headset1"

/* The headphones' own settings take one or two connections of a few seconds each */
#define AUDIO_TIMEOUT_MS  10000
#define VENDOR_TIMEOUT_MS 60000
/* The equalizer's bands go out this long after the last move of a slider */
#define BANDS_DELAY_MS 250

typedef struct {
    AdwPreferencesGroup *audio_group;
    AdwPreferencesGroup *vendor_group;
    AdwNavigationView *nav;
    char *address;
    GDBusConnection *bus;
    GCancellable *cancel;

    GVariant *audio;  /* aa{sv}, NULL before the first answer */
    GVariant *vendor; /* aa{sv} */
    char *vendor_name;
    char *vendor_error;
    gboolean vendor_loading;

    /* Rows the groups got from here (the groups hold the other rows of the page) */
    GPtrArray *audio_rows;
    GPtrArray *vendor_rows;

    /* The open page of a category */
    AdwNavigationPage *subpage;
    AdwPreferencesGroup *subgroup;
    GPtrArray *subrows;
    char *sub_group;    /* "audio" or "vendor" */
    char *sub_category;
    char *sub_signature;

    /* Setting id → row on the open page, for updates in place */
    GHashTable *rows;
    gboolean updating;

    /* A move of the equalizer waiting to go out */
    guint bands_timeout;
    char *bands_group;
    char *bands_id;
    GtkWidget *bands_box;
} Headset;

typedef struct {
    Headset *hs;
    char *group;
    char *id;
} RowData;

static void render_main (Headset *hs);
static void render_subpage (Headset *hs);
static void set_setting (Headset *hs, const char *group, const char *id, GVariant *value);
static void load_vendor (Headset *hs);

/* ----- settings (a{sv}) ----- */

static const char *
str_of (GVariant *s, const char *key)
{
    const char *v = NULL;

    if (!g_variant_lookup (s, key, "&s", &v))
        return "";
    return v;
}

static GVariant *
value_of (GVariant *s)
{
    GVariant *outer = g_variant_lookup_value (s, "value", G_VARIANT_TYPE_VARIANT);
    GVariant *inner;

    if (!outer)
        return NULL;
    inner = g_variant_get_variant (outer);
    g_variant_unref (outer);
    return inner;
}

static int
int_of (GVariant *s, const char *key, int fallback)
{
    gint32 v;

    if (!g_variant_lookup (s, key, "i", &v))
        return fallback;
    return v;
}

static gboolean
sensitive_of (GVariant *s)
{
    gboolean v;

    if (!g_variant_lookup (s, "sensitive", "b", &v))
        return TRUE;
    return v;
}

static const char *
kind_of (GVariant *s)
{
    return str_of (s, "type");
}

static GVariant *
settings_of (Headset *hs, const char *group)
{
    return g_strcmp0 (group, "vendor") == 0 ? hs->vendor : hs->audio;
}

/* The settings of one category, in order (borrowed references in the array) */
static GPtrArray *
settings_in (GVariant *settings, const char *category)
{
    GPtrArray *out = g_ptr_array_new_with_free_func ((GDestroyNotify) g_variant_unref);
    GVariantIter iter;
    GVariant *s;

    if (!settings)
        return out;
    g_variant_iter_init (&iter, settings);
    while ((s = g_variant_iter_next_value (&iter))) {
        if (g_strcmp0 (str_of (s, "category"), category) == 0)
            g_ptr_array_add (out, s);
        else
            g_variant_unref (s);
    }
    return out;
}

/* Categories in the order of their first setting: [id, label, …] */
static GPtrArray *
categories_of (GVariant *settings)
{
    GPtrArray *out = g_ptr_array_new_with_free_func (g_free);
    GVariantIter iter;
    GVariant *s;

    if (!settings)
        return out;
    g_variant_iter_init (&iter, settings);
    while ((s = g_variant_iter_next_value (&iter))) {
        const char *id = str_of (s, "category");
        gboolean seen = FALSE;

        for (guint i = 0; i < out->len; i += 2)
            if (g_strcmp0 (out->pdata[i], id) == 0)
                seen = TRUE;
        if (!seen) {
            g_ptr_array_add (out, g_strdup (id));
            g_ptr_array_add (out, g_strdup (str_of (s, "category-label")));
        }
        g_variant_unref (s);
    }
    return out;
}

/* What the rows of a category are made of (ids, types, choices): the same signature means
 * the rows can stay and only take new values */
static char *
signature_of (GPtrArray *settings)
{
    GString *sig = g_string_new (NULL);

    for (guint i = 0; i < settings->len; i++) {
        GVariant *s = settings->pdata[i];
        g_autoptr (GVariant) options = g_variant_lookup_value (s, "option-labels", G_VARIANT_TYPE_STRING_ARRAY);
        g_autoptr (GVariant) bands = g_variant_lookup_value (s, "bands", G_VARIANT_TYPE ("ai"));

        g_string_append_printf (sig, "%s/%s/%s/", str_of (s, "id"), kind_of (s), str_of (s, "label"));
        if (options) {
            g_autofree char *text = g_variant_print (options, FALSE);

            g_string_append (sig, text);
        }
        if (bands) {
            g_autofree char *text = g_variant_print (bands, FALSE);

            g_string_append (sig, text);
        }
        g_string_append_c (sig, ';');
    }
    return g_string_free (sig, FALSE);
}

static GVariant *
find_setting (GVariant *settings, const char *id)
{
    GVariantIter iter;
    GVariant *s;

    if (!settings)
        return NULL;
    g_variant_iter_init (&iter, settings);
    while ((s = g_variant_iter_next_value (&iter))) {
        if (g_strcmp0 (str_of (s, "id"), id) == 0)
            return s;
        g_variant_unref (s);
    }
    return NULL;
}

/* ----- the equalizer ----- */

static char *
format_level (int value, int digits)
{
    double v = value / pow (10, digits);

    return g_strdup_printf ("%+.*f", digits, v);
}

static char *
format_band (int hz)
{
    if (hz >= 1000)
        return hz % 1000 ? g_strdup_printf ("%.1fk", hz / 1000.0) : g_strdup_printf ("%dk", hz / 1000);
    return g_strdup_printf ("%d", hz);
}

static GVariant *
bands_value (GtkWidget *box)
{
    GVariantBuilder b;

    g_variant_builder_init (&b, G_VARIANT_TYPE ("ai"));
    for (GtkWidget *col = gtk_widget_get_first_child (box); col; col = gtk_widget_get_next_sibling (col)) {
        GtkRange *scale = g_object_get_data (G_OBJECT (col), "scale");

        g_variant_builder_add (&b, "i", (gint32) lround (gtk_range_get_value (scale)));
    }
    return g_variant_builder_end (&b);
}

static gboolean
bands_send (gpointer data)
{
    Headset *hs = data;
    g_autofree char *group = g_steal_pointer (&hs->bands_group);
    g_autofree char *id = g_steal_pointer (&hs->bands_id);

    hs->bands_timeout = 0;
    if (hs->bands_box && id)
        set_setting (hs, group, id, bands_value (hs->bands_box));
    return G_SOURCE_REMOVE;
}

static void
on_band_changed (GtkRange *scale, RowData *rd)
{
    Headset *hs = rd->hs;
    GtkWidget *col = gtk_widget_get_parent (GTK_WIDGET (scale));
    GtkLabel *level = g_object_get_data (G_OBJECT (col), "level");
    int digits = GPOINTER_TO_INT (g_object_get_data (G_OBJECT (col), "digits"));
    g_autofree char *text = format_level ((int) lround (gtk_range_get_value (scale)), digits);

    gtk_label_set_label (level, text);
    if (hs->updating)
        return;
    hs->bands_box = gtk_widget_get_parent (col);
    g_free (hs->bands_group);
    hs->bands_group = g_strdup (rd->group);
    g_free (hs->bands_id);
    hs->bands_id = g_strdup (rd->id);
    g_clear_handle_id (&hs->bands_timeout, g_source_remove);
    hs->bands_timeout = g_timeout_add (BANDS_DELAY_MS, bands_send, hs);
}

static void
set_bands (GtkWidget *box, GVariant *value)
{
    gsize n = value ? g_variant_n_children (value) : 0;
    gsize i = 0;

    for (GtkWidget *col = gtk_widget_get_first_child (box); col; col = gtk_widget_get_next_sibling (col), i++) {
        GtkRange *scale = g_object_get_data (G_OBJECT (col), "scale");
        gint32 v = 0;

        if (i < n)
            g_variant_get_child (value, i, "i", &v);
        gtk_range_set_value (scale, v);
    }
}

static GtkWidget *
equalizer_new (GVariant *s, RowData *rd)
{
    g_autoptr (GVariant) bands = g_variant_lookup_value (s, "bands", G_VARIANT_TYPE ("ai"));
    g_autoptr (GVariant) value = value_of (s);
    int min = int_of (s, "min", -120), max = int_of (s, "max", 120);
    int digits = int_of (s, "fraction-digits", 0);
    GtkWidget *box = gtk_box_new (GTK_ORIENTATION_HORIZONTAL, 0);
    gsize n = bands ? g_variant_n_children (bands) : 0;

    gtk_box_set_homogeneous (GTK_BOX (box), TRUE);
    gtk_widget_add_css_class (box, "card");
    gtk_widget_set_margin_top (box, 6);
    gtk_accessible_update_property (GTK_ACCESSIBLE (box), GTK_ACCESSIBLE_PROPERTY_LABEL, str_of (s, "label"), -1);
    for (gsize i = 0; i < n; i++) {
        gint32 hz;
        GtkWidget *col = gtk_box_new (GTK_ORIENTATION_VERTICAL, 4);
        GtkWidget *level = gtk_label_new (NULL);
        GtkWidget *scale = gtk_scale_new_with_range (GTK_ORIENTATION_VERTICAL, min, max, 1);
        g_autofree char *band = NULL;
        g_autofree char *name = NULL;
        GtkWidget *label;

        g_variant_get_child (bands, i, "i", &hz);
        band = format_band (hz);
        name = g_strdup_printf ("%d Hz", hz);
        label = gtk_label_new (band);
        gtk_widget_add_css_class (level, "caption");
        gtk_widget_add_css_class (level, "numeric");
        gtk_widget_add_css_class (label, "caption");
        gtk_widget_add_css_class (label, "dim-label");
        gtk_range_set_inverted (GTK_RANGE (scale), TRUE);
        gtk_scale_set_draw_value (GTK_SCALE (scale), FALSE);
        gtk_scale_add_mark (GTK_SCALE (scale), 0, GTK_POS_LEFT, NULL);
        gtk_range_set_increments (GTK_RANGE (scale), 5, 10);
        gtk_widget_set_size_request (scale, -1, 180);
        gtk_widget_set_halign (scale, GTK_ALIGN_CENTER);
        gtk_widget_set_tooltip_text (scale, name);
        gtk_accessible_update_property (GTK_ACCESSIBLE (scale), GTK_ACCESSIBLE_PROPERTY_LABEL, name, -1);
        gtk_box_append (GTK_BOX (col), level);
        gtk_box_append (GTK_BOX (col), scale);
        gtk_box_append (GTK_BOX (col), label);
        gtk_widget_set_margin_top (col, 8);
        gtk_widget_set_margin_bottom (col, 8);
        g_object_set_data (G_OBJECT (col), "scale", scale);
        g_object_set_data (G_OBJECT (col), "level", level);
        g_object_set_data (G_OBJECT (col), "digits", GINT_TO_POINTER (digits));
        g_signal_connect (scale, "value-changed", G_CALLBACK (on_band_changed), rd);
        gtk_box_append (GTK_BOX (box), col);
    }
    rd->hs->updating = TRUE;
    set_bands (box, value);
    /* The labels also for bands that stayed at 0 */
    for (GtkWidget *col = gtk_widget_get_first_child (box); col; col = gtk_widget_get_next_sibling (col))
        on_band_changed (g_object_get_data (G_OBJECT (col), "scale"), rd);
    rd->hs->updating = FALSE;
    return box;
}

/* ----- rows ----- */

static void
row_data_free (gpointer data)
{
    RowData *rd = data;

    g_free (rd->group);
    g_free (rd->id);
    g_free (rd);
}

static RowData *
row_data_new (Headset *hs, GtkWidget *row, const char *group, const char *id)
{
    RowData *rd = g_new0 (RowData, 1);

    rd->hs = hs;
    rd->group = g_strdup (group);
    rd->id = g_strdup (id);
    g_object_set_data_full (G_OBJECT (row), "plinius-headset-row", rd, row_data_free);
    return rd;
}

static GVariant *
option_at (GVariant *s, guint index)
{
    g_autoptr (GVariant) options = g_variant_lookup_value (s, "options", G_VARIANT_TYPE_STRING_ARRAY);

    if (!options || index >= g_variant_n_children (options))
        return NULL;
    return g_variant_get_child_value (options, index);
}

static guint
option_index (GVariant *s, const char *value)
{
    g_autoptr (GVariant) options = g_variant_lookup_value (s, "options", G_VARIANT_TYPE_STRING_ARRAY);
    gsize n = options ? g_variant_n_children (options) : 0;

    for (gsize i = 0; i < n; i++) {
        const char *o;

        g_variant_get_child (options, i, "&s", &o);
        if (g_strcmp0 (o, value) == 0)
            return i;
    }
    return GTK_INVALID_LIST_POSITION;
}

static void
on_switch (AdwSwitchRow *row, GParamSpec *pspec, RowData *rd)
{
    if (!rd->hs->updating)
        set_setting (rd->hs, rd->group, rd->id, g_variant_new_boolean (adw_switch_row_get_active (row)));
}

static void
on_combo (AdwComboRow *row, GParamSpec *pspec, RowData *rd)
{
    g_autoptr (GVariant) s = NULL;
    GVariant *option;

    if (rd->hs->updating)
        return;
    s = find_setting (settings_of (rd->hs, rd->group), rd->id);
    option = s ? option_at (s, adw_combo_row_get_selected (row)) : NULL;
    if (option)
        set_setting (rd->hs, rd->group, rd->id, option);
}

static void
on_spin (AdwSpinRow *row, GParamSpec *pspec, RowData *rd)
{
    if (!rd->hs->updating)
        set_setting (rd->hs, rd->group, rd->id, g_variant_new_int32 ((gint32) lround (adw_spin_row_get_value (row))));
}

static void
on_action (AdwButtonRow *row, RowData *rd)
{
    set_setting (rd->hs, rd->group, rd->id, g_variant_new_boolean (TRUE));
}

/* A new value into an existing row (without sending it back) */
static void
update_row (Headset *hs, GtkWidget *row, GVariant *s)
{
    g_autoptr (GVariant) value = value_of (s);
    const char *kind = kind_of (s);

    hs->updating = TRUE;
    gtk_widget_set_sensitive (row, sensitive_of (s));
    if (g_str_equal (kind, "toggle") && value)
        adw_switch_row_set_active (ADW_SWITCH_ROW (row), g_variant_get_boolean (value));
    else if (g_str_equal (kind, "select") && value)
        adw_combo_row_set_selected (ADW_COMBO_ROW (row), option_index (s, g_variant_get_string (value, NULL)));
    else if (g_str_equal (kind, "range") && value)
        adw_spin_row_set_value (ADW_SPIN_ROW (row), g_variant_get_int32 (value));
    else if (g_str_equal (kind, "info"))
        adw_action_row_set_subtitle (ADW_ACTION_ROW (row), value ? g_variant_get_string (value, NULL) : "");
    else if (g_str_equal (kind, "equalizer") && !hs->bands_timeout)
        set_bands (g_object_get_data (G_OBJECT (row), "bands"), value);
    if (ADW_IS_ACTION_ROW (row) && !g_str_equal (kind, "info"))
        adw_action_row_set_subtitle (ADW_ACTION_ROW (row), str_of (s, "subtitle"));
    hs->updating = FALSE;
}

/* A row for one setting; NULL for a type this page does not know */
static GtkWidget *
row_new (Headset *hs, GVariant *s, const char *group)
{
    const char *kind = kind_of (s);
    const char *label = str_of (s, "label");
    GtkWidget *row = NULL;
    RowData *rd;

    if (g_str_equal (kind, "toggle")) {
        row = adw_switch_row_new ();
    } else if (g_str_equal (kind, "select")) {
        g_autoptr (GVariant) labels = g_variant_lookup_value (s, "option-labels", G_VARIANT_TYPE_STRING_ARRAY);
        g_autofree const char **strv = labels ? g_variant_get_strv (labels, NULL) : NULL;
        g_autoptr (GtkStringList) model = gtk_string_list_new (strv);

        row = adw_combo_row_new ();
        adw_combo_row_set_model (ADW_COMBO_ROW (row), G_LIST_MODEL (model));
    } else if (g_str_equal (kind, "range")) {
        int min = int_of (s, "min", 0), max = int_of (s, "max", 0), step = int_of (s, "step", 1);

        row = adw_spin_row_new_with_range (min, MAX (min, max), MAX (step, 1));
    } else if (g_str_equal (kind, "info")) {
        row = adw_action_row_new ();
        gtk_widget_add_css_class (row, "property");
    } else if (g_str_equal (kind, "action")) {
        row = adw_button_row_new ();
    } else if (g_str_equal (kind, "equalizer")) {
        GtkWidget *bands;

        row = adw_preferences_row_new ();
        gtk_list_box_row_set_activatable (GTK_LIST_BOX_ROW (row), FALSE);
        rd = row_data_new (hs, row, group, str_of (s, "id"));
        bands = equalizer_new (s, rd);
        gtk_widget_remove_css_class (bands, "card");
        gtk_list_box_row_set_child (GTK_LIST_BOX_ROW (row), bands);
        g_object_set_data (G_OBJECT (row), "bands", bands);
        adw_preferences_row_set_title (ADW_PREFERENCES_ROW (row), label);
        gtk_widget_set_sensitive (row, sensitive_of (s));
        return row;
    } else {
        return NULL;
    }
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (row), label);
    rd = row_data_new (hs, row, group, str_of (s, "id"));
    update_row (hs, row, s);
    if (g_str_equal (kind, "toggle"))
        g_signal_connect (row, "notify::active", G_CALLBACK (on_switch), rd);
    else if (g_str_equal (kind, "select"))
        g_signal_connect (row, "notify::selected", G_CALLBACK (on_combo), rd);
    else if (g_str_equal (kind, "range"))
        g_signal_connect (row, "notify::value", G_CALLBACK (on_spin), rd);
    else if (g_str_equal (kind, "action"))
        g_signal_connect (row, "activated", G_CALLBACK (on_action), rd);
    return row;
}

static void
clear_rows (AdwPreferencesGroup *group, GPtrArray *rows)
{
    for (guint i = 0; i < rows->len; i++)
        adw_preferences_group_remove (group, rows->pdata[i]);
    g_ptr_array_set_size (rows, 0);
}

static void
add_row (AdwPreferencesGroup *group, GPtrArray *rows, GtkWidget *row)
{
    adw_preferences_group_add (group, row);
    g_ptr_array_add (rows, row);
}

/* ----- the page of a category ----- */

/* What points into the page of a category, forgotten */
static void
forget_subpage (Headset *hs)
{
    hs->subpage = NULL;
    hs->subgroup = NULL;
    hs->bands_box = NULL;
    g_clear_handle_id (&hs->bands_timeout, g_source_remove);
    g_clear_pointer (&hs->subrows, g_ptr_array_unref);
    g_clear_pointer (&hs->sub_group, g_free);
    g_clear_pointer (&hs->sub_category, g_free);
    g_clear_pointer (&hs->sub_signature, g_free);
    g_hash_table_remove_all (hs->rows);
}

/* The page went away with the window before this state did */
static void
on_subpage_finalized (gpointer data, GObject *where_it_was)
{
    forget_subpage (data);
}

static void
release_subpage (Headset *hs)
{
    if (!hs->subpage)
        return;
    g_object_weak_unref (G_OBJECT (hs->subpage), on_subpage_finalized, hs);
    g_signal_handlers_disconnect_by_data (hs->subpage, hs);
}

static void
on_subpage_hidden (AdwNavigationPage *page, Headset *hs)
{
    if (hs->subpage != page)
        return;
    release_subpage (hs);
    /* A move not sent yet still goes out */
    if (hs->bands_timeout) {
        g_clear_handle_id (&hs->bands_timeout, g_source_remove);
        bands_send (hs);
    }
    forget_subpage (hs);
}

static void
render_subpage (Headset *hs)
{
    g_autoptr (GPtrArray) settings = NULL;
    g_autofree char *signature = NULL;

    if (!hs->subpage)
        return;
    settings = settings_in (settings_of (hs, hs->sub_group), hs->sub_category);
    signature = signature_of (settings);
    if (g_strcmp0 (signature, hs->sub_signature) == 0) {
        for (guint i = 0; i < settings->len; i++) {
            GtkWidget *row = g_hash_table_lookup (hs->rows, str_of (settings->pdata[i], "id"));

            if (row)
                update_row (hs, row, settings->pdata[i]);
        }
        return;
    }
    /* Other settings than before: the rows anew */
    if (hs->bands_timeout) {
        g_clear_handle_id (&hs->bands_timeout, g_source_remove);
    }
    hs->bands_box = NULL;
    clear_rows (hs->subgroup, hs->subrows);
    g_hash_table_remove_all (hs->rows);
    for (guint i = 0; i < settings->len; i++) {
        GtkWidget *row = row_new (hs, settings->pdata[i], hs->sub_group);

        if (!row)
            continue;
        add_row (hs->subgroup, hs->subrows, row);
        g_hash_table_insert (hs->rows, g_strdup (str_of (settings->pdata[i], "id")), row);
    }
    g_free (hs->sub_signature);
    hs->sub_signature = g_steal_pointer (&signature);
    /* Gone altogether (the headphones changed what they offer): back */
    if (settings->len == 0)
        adw_navigation_view_pop (hs->nav);
}

static void
open_category (Headset *hs, const char *group, const char *category, const char *title)
{
    GtkWidget *toolbar = adw_toolbar_view_new ();
    GtkWidget *prefs = adw_preferences_page_new ();
    GtkWidget *pgroup = adw_preferences_group_new ();
    AdwNavigationPage *page;

    adw_toolbar_view_add_top_bar (ADW_TOOLBAR_VIEW (toolbar), adw_header_bar_new ());
    adw_preferences_page_add (ADW_PREFERENCES_PAGE (prefs), ADW_PREFERENCES_GROUP (pgroup));
    adw_toolbar_view_set_content (ADW_TOOLBAR_VIEW (toolbar), prefs);
    page = adw_navigation_page_new (toolbar, title);
    gtk_widget_add_css_class (GTK_WIDGET (page), "plinius-headset-page");

    if (hs->subpage)
        on_subpage_hidden (hs->subpage, hs);
    hs->subpage = page;
    hs->subgroup = ADW_PREFERENCES_GROUP (pgroup);
    hs->subrows = g_ptr_array_new ();
    hs->sub_group = g_strdup (group);
    hs->sub_category = g_strdup (category);
    g_signal_connect (page, "hidden", G_CALLBACK (on_subpage_hidden), hs);
    g_object_weak_ref (G_OBJECT (page), on_subpage_finalized, hs);
    render_subpage (hs);
    adw_navigation_view_push (hs->nav, page);
}

static void
on_category_activated (AdwActionRow *row, Headset *hs)
{
    open_category (hs, g_object_get_data (G_OBJECT (row), "group"), g_object_get_data (G_OBJECT (row), "category"),
                   adw_preferences_row_get_title (ADW_PREFERENCES_ROW (row)));
}

/* What the row of a category says about it: the equalizer whether it is on and which preset */
static char *
category_summary (Headset *hs, const char *group, const char *category)
{
    g_autoptr (GVariant) enabled = NULL;
    g_autoptr (GVariant) preset = NULL;
    g_autoptr (GVariant) value = NULL;
    g_autoptr (GVariant) labels = NULL;
    const char *current;
    char *label = NULL;
    guint index;

    if (g_strcmp0 (group, "audio") != 0 || g_strcmp0 (category, "equalizer") != 0)
        return NULL;
    enabled = find_setting (hs->audio, "eq.enabled");
    value = enabled ? value_of (enabled) : NULL;
    if (!value || !g_variant_get_boolean (value))
        return g_strdup (H_("Off"));
    preset = find_setting (hs->audio, "eq.preset");
    g_clear_pointer (&value, g_variant_unref);
    value = preset ? value_of (preset) : NULL;
    if (!value)
        return NULL;
    current = g_variant_get_string (value, NULL);
    index = option_index (preset, current);
    labels = g_variant_lookup_value (preset, "option-labels", G_VARIANT_TYPE_STRING_ARRAY);
    if (!labels || index == GTK_INVALID_LIST_POSITION || index >= g_variant_n_children (labels))
        return NULL;
    g_variant_get_child (labels, index, "s", &label);
    return label;
}

static GtkWidget *
category_row_new (Headset *hs, const char *group, const char *category, const char *label)
{
    GtkWidget *row = adw_action_row_new ();
    g_autofree char *summary = category_summary (hs, group, category);

    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (row), label);
    if (summary)
        adw_action_row_set_subtitle (ADW_ACTION_ROW (row), summary);
    adw_action_row_add_suffix (ADW_ACTION_ROW (row), gtk_image_new_from_icon_name ("go-next-symbolic"));
    gtk_list_box_row_set_activatable (GTK_LIST_BOX_ROW (row), TRUE);
    g_object_set_data_full (G_OBJECT (row), "group", g_strdup (group), g_free);
    g_object_set_data_full (G_OBJECT (row), "category", g_strdup (category), g_free);
    g_signal_connect (row, "activated", G_CALLBACK (on_category_activated), hs);
    return row;
}

/* ----- the two groups ----- */

static void
on_retry (GtkButton *button, Headset *hs)
{
    load_vendor (hs);
}

static void
render_vendor (Headset *hs)
{
    g_autoptr (GPtrArray) categories = categories_of (hs->vendor);
    GtkWidget *row;

    clear_rows (hs->vendor_group, hs->vendor_rows);
    if (!hs->vendor_name) {
        gtk_widget_set_visible (GTK_WIDGET (hs->vendor_group), FALSE);
        return;
    }
    adw_preferences_group_set_title (hs->vendor_group, hs->vendor_name);
    gtk_widget_set_visible (GTK_WIDGET (hs->vendor_group), TRUE);
    if (hs->vendor_loading) {
        row = adw_action_row_new ();
        adw_preferences_row_set_title (ADW_PREFERENCES_ROW (row), H_("Asking the headphones…"));
        adw_action_row_add_suffix (ADW_ACTION_ROW (row), adw_spinner_new ());
        add_row (hs->vendor_group, hs->vendor_rows, row);
        return;
    }
    if (hs->vendor_error) {
        GtkWidget *button = gtk_button_new_with_label (H_("Try Again"));

        gtk_widget_set_valign (button, GTK_ALIGN_CENTER);
        g_signal_connect (button, "clicked", G_CALLBACK (on_retry), hs);
        row = adw_action_row_new ();
        adw_preferences_row_set_title (ADW_PREFERENCES_ROW (row), hs->vendor_error);
        adw_action_row_add_suffix (ADW_ACTION_ROW (row), button);
        add_row (hs->vendor_group, hs->vendor_rows, row);
        return;
    }
    for (guint i = 0; i < categories->len; i += 2)
        add_row (hs->vendor_group, hs->vendor_rows, category_row_new (hs, "vendor", categories->pdata[i], categories->pdata[i + 1]));
    if (categories->len == 0)
        gtk_widget_set_visible (GTK_WIDGET (hs->vendor_group), FALSE);
}

static void
render_audio (Headset *hs)
{
    g_autoptr (GPtrArray) categories = categories_of (hs->audio);
    g_autoptr (GPtrArray) inline_settings = settings_in (hs->audio, "audio");

    clear_rows (hs->audio_group, hs->audio_rows);
    for (guint i = 0; i < inline_settings->len; i++) {
        GtkWidget *row = row_new (hs, inline_settings->pdata[i], "audio");

        if (row)
            add_row (hs->audio_group, hs->audio_rows, row);
    }
    for (guint i = 0; i < categories->len; i += 2) {
        if (g_strcmp0 (categories->pdata[i], "audio") == 0)
            continue;
        add_row (hs->audio_group, hs->audio_rows, category_row_new (hs, "audio", categories->pdata[i], categories->pdata[i + 1]));
    }
    gtk_widget_set_visible (GTK_WIDGET (hs->audio_group), hs->audio_rows->len > 0);
}

static void
render_main (Headset *hs)
{
    render_audio (hs);
    render_vendor (hs);
}

/* ----- the service ----- */

static void
store (Headset *hs, const char *group, GVariant *settings)
{
    GVariant **slot = g_strcmp0 (group, "vendor") == 0 ? &hs->vendor : &hs->audio;

    g_clear_pointer (slot, g_variant_unref);
    *slot = g_variant_ref_sink (settings);
}

static char *
error_text (GError *error)
{
    g_dbus_error_strip_remote_error (error);
    return g_strdup (error->message);
}

typedef struct {
    Headset *hs;
    char *group;
} Call;

static void
call_free (Call *c)
{
    g_free (c->group);
    g_free (c);
}

static void
on_settings (GObject *source, GAsyncResult *result, gpointer data)
{
    Call *c = data;
    g_autoptr (GError) error = NULL;
    g_autoptr (GVariant) reply = g_dbus_connection_call_finish (G_DBUS_CONNECTION (source), result, &error);
    Headset *hs;

    if (g_error_matches (error, G_IO_ERROR, G_IO_ERROR_CANCELLED)) {
        call_free (c);
        return;
    }
    hs = c->hs;
    if (g_str_equal (c->group, "vendor")) {
        hs->vendor_loading = FALSE;
        g_clear_pointer (&hs->vendor_error, g_free);
        if (error)
            hs->vendor_error = error_text (error);
    }
    if (reply) {
        g_autoptr (GVariant) settings = g_variant_get_child_value (reply, 0);

        /* A reason shown for a failed change stays until the next change works */
        store (hs, c->group, settings);
    } else if (error && g_str_equal (c->group, "audio")) {
        g_debug ("plinius-headset: %s", error->message);
    }
    render_main (hs);
    if (hs->subpage && g_strcmp0 (hs->sub_group, c->group) == 0)
        render_subpage (hs);
    call_free (c);
}

static void
get_settings (Headset *hs, const char *group)
{
    Call *c = g_new0 (Call, 1);

    c->hs = hs;
    c->group = g_strdup (group);
    g_dbus_connection_call (hs->bus, HEADSET_NAME, HEADSET_PATH, HEADSET_IFACE, "GetSettings",
                            g_variant_new ("(ss)", hs->address, group), G_VARIANT_TYPE ("(aa{sv})"),
                            G_DBUS_CALL_FLAGS_NONE, g_str_equal (group, "vendor") ? VENDOR_TIMEOUT_MS : AUDIO_TIMEOUT_MS,
                            hs->cancel, on_settings, c);
}

static void
load_vendor (Headset *hs)
{
    hs->vendor_loading = TRUE;
    g_clear_pointer (&hs->vendor_error, g_free);
    adw_preferences_group_set_description (hs->vendor_group, NULL);
    render_vendor (hs);
    get_settings (hs, "vendor");
}

static void
on_vendor_name (GObject *source, GAsyncResult *result, gpointer data)
{
    g_autoptr (GError) error = NULL;
    g_autoptr (GVariant) reply = g_dbus_connection_call_finish (G_DBUS_CONNECTION (source), result, &error);
    Headset *hs = data;
    const char *name = NULL;

    if (g_error_matches (error, G_IO_ERROR, G_IO_ERROR_CANCELLED))
        return;
    if (reply)
        g_variant_get (reply, "(&s)", &name);
    if (!name || !*name)
        return;
    hs->vendor_name = g_strdup (name);
    load_vendor (hs);
}

static void
on_set (GObject *source, GAsyncResult *result, gpointer data)
{
    Call *c = data;
    g_autoptr (GError) error = NULL;
    g_autoptr (GVariant) reply = g_dbus_connection_call_finish (G_DBUS_CONNECTION (source), result, &error);
    Headset *hs;
    AdwPreferencesGroup *group;

    if (g_error_matches (error, G_IO_ERROR, G_IO_ERROR_CANCELLED)) {
        call_free (c);
        return;
    }
    hs = c->hs;
    group = g_str_equal (c->group, "vendor") ? hs->vendor_group : hs->audio_group;
    if (error) {
        g_autofree char *text = error_text (error);

        /* The rows back to what is true */
        adw_preferences_group_set_description (group, text);
        if (hs->subpage)
            adw_preferences_group_set_description (hs->subgroup, text);
        get_settings (hs, c->group);
        call_free (c);
        return;
    }
    adw_preferences_group_set_description (group, NULL);
    if (hs->subpage)
        adw_preferences_group_set_description (hs->subgroup, NULL);
    {
        g_autoptr (GVariant) settings = g_variant_get_child_value (reply, 0);

        store (hs, c->group, settings);
    }
    render_main (hs);
    if (hs->subpage && g_strcmp0 (hs->sub_group, c->group) == 0)
        render_subpage (hs);
    call_free (c);
}

static void
set_setting (Headset *hs, const char *group, const char *id, GVariant *value)
{
    Call *c = g_new0 (Call, 1);

    c->hs = hs;
    c->group = g_strdup (group);
    g_dbus_connection_call (hs->bus, HEADSET_NAME, HEADSET_PATH, HEADSET_IFACE, "SetSetting",
                            g_variant_new ("(ssv)", hs->address, id, value), G_VARIANT_TYPE ("(aa{sv})"),
                            G_DBUS_CALL_FLAGS_NONE, g_str_equal (group, "vendor") ? VENDOR_TIMEOUT_MS : AUDIO_TIMEOUT_MS,
                            hs->cancel, on_set, c);
}

/* ----- start and end ----- */

/* The groups back to empty and hidden, a page of a category closed; only while the widgets
 * are alive (not when the groups go away with the page) */
static void
headset_reset_widgets (Headset *hs)
{
    if (hs->subpage) {
        g_autoptr (GListModel) stack = adw_navigation_view_get_navigation_stack (hs->nav);
        g_autoptr (AdwNavigationPage) root = g_list_model_get_item (stack, 0);

        AdwNavigationPage *page = hs->subpage;

        /* Its rows point here: the page goes, back to where the device page is */
        release_subpage (hs);
        forget_subpage (hs);
        if (root && root != page)
            adw_navigation_view_pop_to_page (hs->nav, root);
    }
    clear_rows (hs->audio_group, hs->audio_rows);
    clear_rows (hs->vendor_group, hs->vendor_rows);
    gtk_widget_set_visible (GTK_WIDGET (hs->audio_group), FALSE);
    gtk_widget_set_visible (GTK_WIDGET (hs->vendor_group), FALSE);
    adw_preferences_group_set_description (hs->audio_group, NULL);
    adw_preferences_group_set_description (hs->vendor_group, NULL);
}

static void
headset_free (gpointer data)
{
    Headset *hs = data;

    g_cancellable_cancel (hs->cancel);
    g_clear_object (&hs->cancel);
    release_subpage (hs);
    forget_subpage (hs);
    g_ptr_array_unref (hs->audio_rows);
    g_ptr_array_unref (hs->vendor_rows);
    g_hash_table_unref (hs->rows);
    g_clear_pointer (&hs->audio, g_variant_unref);
    g_clear_pointer (&hs->vendor, g_variant_unref);
    g_clear_object (&hs->bus);
    g_free (hs->vendor_name);
    g_free (hs->vendor_error);
    g_free (hs->bands_group);
    g_free (hs->bands_id);
    g_free (hs->address);
    g_free (hs);
}

void
bluetooth_plinius_headset_clear (AdwPreferencesGroup *audio_group)
{
    Headset *hs = g_object_get_data (G_OBJECT (audio_group), "plinius-headset");

    if (!hs)
        return;
    headset_reset_widgets (hs);
    g_object_set_data (G_OBJECT (audio_group), "plinius-headset", NULL);
}

void
bluetooth_plinius_headset_show (AdwPreferencesGroup *audio_group,
                                AdwPreferencesGroup *vendor_group,
                                AdwNavigationView   *nav,
                                const char          *address)
{
    g_autoptr (GError) error = NULL;
    Headset *hs;

    bluetooth_plinius_headset_clear (audio_group);
    gtk_widget_set_visible (GTK_WIDGET (audio_group), FALSE);
    gtk_widget_set_visible (GTK_WIDGET (vendor_group), FALSE);
    if (!address)
        return;

    hs = g_new0 (Headset, 1);
    hs->audio_group = audio_group;
    hs->vendor_group = vendor_group;
    hs->nav = nav;
    hs->address = g_strdup (address);
    hs->cancel = g_cancellable_new ();
    hs->audio_rows = g_ptr_array_new ();
    hs->vendor_rows = g_ptr_array_new ();
    hs->rows = g_hash_table_new_full (g_str_hash, g_str_equal, g_free, NULL);
    g_object_set_data_full (G_OBJECT (audio_group), "plinius-headset", hs, headset_free);

    hs->bus = g_bus_get_sync (G_BUS_TYPE_SESSION, NULL, &error);
    if (!hs->bus) {
        g_debug ("plinius-headset: no session bus: %s", error->message);
        return;
    }
    get_settings (hs, "audio");
    g_dbus_connection_call (hs->bus, HEADSET_NAME, HEADSET_PATH, HEADSET_IFACE, "HasVendorSettings",
                            g_variant_new ("(s)", address), G_VARIANT_TYPE ("(s)"), G_DBUS_CALL_FLAGS_NONE,
                            AUDIO_TIMEOUT_MS, hs->cancel, on_vendor_name, hs);
}

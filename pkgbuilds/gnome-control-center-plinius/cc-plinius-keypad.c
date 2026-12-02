/*
 * cc-plinius-keypad.c
 *
 * Plinius: "Scramble PIN Keypad" below the wait after wrong PINs on Lock & Unlock. The switch is
 * Phosh's own setting (mobi.phosh.shell.lockscreen shuffle-keypad, on by default through
 * phosh-plinius' schema override): the digits of the lock screen's keypad in a random order,
 * new each time the keypad shows and after every wrong PIN, so whoever watches the finger does
 * not learn the PIN from where it taps.
 *
 * The phone's own setting, for the user: no PIN asked. Nothing shows without Phosh's schema.
 * Our own strings use the gettext domain plinius-control-center (not GNOME's po/).
 *
 * SPDX-License-Identifier: MIT
 */

#undef G_LOG_DOMAIN
#define G_LOG_DOMAIN "cc-plinius-keypad"

#include "cc-plinius-keypad.h"

#define PLINIUS_DOMAIN "plinius-control-center"
#define P_(String) g_dgettext (PLINIUS_DOMAIN, String)

#define LOCKSCREEN_SCHEMA "mobi.phosh.shell.lockscreen"
#define SHUFFLE_KEY       "shuffle-keypad"

/**
 * cc_plinius_keypad_setup:
 * @page: the Lock & Unlock page
 *
 * Adds a group with the switch at the end of @page. Returns %FALSE without Phosh's setting.
 */
gboolean
cc_plinius_keypad_setup (AdwPreferencesPage *page)
{
    GSettingsSchemaSource *source = g_settings_schema_source_get_default ();
    g_autoptr(GSettingsSchema) schema = NULL;
    g_autoptr(GSettings) settings = NULL;
    GtkWidget *group, *row;

    if (source != NULL)
        schema = g_settings_schema_source_lookup (source, LOCKSCREEN_SCHEMA, TRUE);
    if (schema == NULL || !g_settings_schema_has_key (schema, SHUFFLE_KEY))
        return FALSE;

    group = adw_preferences_group_new ();
    adw_preferences_page_add (page, ADW_PREFERENCES_GROUP (group));

    row = adw_switch_row_new ();
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (row), P_("Scramble PIN Keypad"));
    adw_action_row_set_subtitle (ADW_ACTION_ROW (row),
                                 P_("The digits of the lock screen in a new order each time, so nobody "
                                    "learns the PIN from where the finger taps."));
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (group), row);

    /* The binding holds the settings as long as the row lives */
    settings = g_settings_new (LOCKSCREEN_SCHEMA);
    g_settings_bind (settings, SHUFFLE_KEY, row, "active", G_SETTINGS_BIND_DEFAULT);
    return TRUE;
}

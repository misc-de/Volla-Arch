/*
 * cc-plinius-keypad.c
 *
 * Plinius: two of Phosh's lock screen settings as rows of the lock options on Lock & Unlock,
 * after "Wait After Wrong PINs":
 *
 * - "Scramble PIN Keypad" is Phosh's own setting (mobi.phosh.shell.lockscreen shuffle-keypad, on
 *   by default through phosh-plinius' schema override): the digits of the lock screen's keypad
 *   in a random order, new each time the keypad shows and after every wrong PIN, so whoever
 *   watches the finger does not learn the PIN from where it taps.
 * - "Camera on Lock Screen" is phosh-plinius' setting (org.plinius.display lockscreen-camera,
 *   on by default): a camera button in the lower right corner of the lock screen. The camera
 *   opens over the lock screen without unlocking and shows only the pictures taken since.
 *
 * The phone's own settings, for the user: no PIN asked. A row shows only with its key in the
 * installed schemas. Our own strings use the gettext domain plinius-control-center (not
 * GNOME's po/).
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
#define DISPLAY_SCHEMA    "org.plinius.display"
#define CAMERA_KEY        "lockscreen-camera"

/* A switch bound to @key of @schema_id at the end of @group; nothing without the key */
static gboolean
add_switch (AdwPreferencesGroup *group, const char *schema_id, const char *key, const char *title,
            const char *subtitle)
{
    GSettingsSchemaSource *source = g_settings_schema_source_get_default ();
    g_autoptr(GSettingsSchema) schema = NULL;
    g_autoptr(GSettings) settings = NULL;
    GtkWidget *row;

    if (source != NULL)
        schema = g_settings_schema_source_lookup (source, schema_id, TRUE);
    if (schema == NULL || !g_settings_schema_has_key (schema, key))
        return FALSE;

    row = adw_switch_row_new ();
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (row), title);
    adw_action_row_set_subtitle (ADW_ACTION_ROW (row), subtitle);
    adw_preferences_group_add (group, row);

    /* The binding holds the settings as long as the row lives */
    settings = g_settings_new (schema_id);
    g_settings_bind (settings, key, row, "active", G_SETTINGS_BIND_DEFAULT);
    return TRUE;
}

/**
 * cc_plinius_keypad_setup:
 * @group: the group of the lock options on Lock & Unlock
 *
 * Adds the switches at the end of @group. Returns %FALSE when neither key is installed.
 */
gboolean
cc_plinius_keypad_setup (AdwPreferencesGroup *group)
{
    gboolean added;

    added = add_switch (group, LOCKSCREEN_SCHEMA, SHUFFLE_KEY, P_("Scramble PIN Keypad"),
                        P_("The digits of the lock screen in a new order each time, so nobody "
                           "learns the PIN from where the finger taps."));
    added |= add_switch (group, DISPLAY_SCHEMA, CAMERA_KEY, P_("Camera on Lock Screen"),
                         P_("A camera button in the lower right corner. Pictures can be taken "
                            "without unlocking; only those taken then can be seen."));
    return added;
}

/*
 * cc-plinius-widgets.c
 *
 * Plinius: small widgets that several of our pages build the same way (Android, Software,
 * Desktop over VNC, Battery Usage, DNS Filter, Device Security, Self-Test).
 *
 * SPDX-License-Identifier: MIT
 */

#include "cc-plinius-widgets.h"

/* A centered pill button, with @style (e.g. "suggested-action") if not NULL */
GtkWidget *
cc_plinius_pill_new (const char *label, const char *style)
{
    GtkWidget *button = gtk_button_new_with_label (label);

    gtk_widget_set_halign (button, GTK_ALIGN_CENTER);
    gtk_widget_add_css_class (button, "pill");
    if (style)
        gtk_widget_add_css_class (button, style);
    return button;
}

/* A centered label that wraps, with @style if not NULL */
GtkWidget *
cc_plinius_wrapped_label_new (const char *text, const char *style)
{
    GtkWidget *label = gtk_label_new (text);

    gtk_label_set_wrap (GTK_LABEL (label), TRUE);
    gtk_label_set_justify (GTK_LABEL (label), GTK_JUSTIFY_CENTER);
    if (style)
        gtk_widget_add_css_class (label, style);
    return label;
}

/* A page of the navigation with a header bar around @content */
AdwNavigationPage *
cc_plinius_subpage_new (GtkWidget *content, const char *title, const char *tag)
{
    GtkWidget *toolbar = adw_toolbar_view_new ();

    adw_toolbar_view_add_top_bar (ADW_TOOLBAR_VIEW (toolbar), adw_header_bar_new ());
    adw_toolbar_view_set_content (ADW_TOOLBAR_VIEW (toolbar), content);
    return adw_navigation_page_new_with_tag (toolbar, title, tag);
}

/* A row in @group with @title and a number on the right, @value at first; returns the number's
 * label, and the row in *@row if @row is not NULL */
GtkLabel *
cc_plinius_value_row_new (AdwPreferencesGroup *group, const char *title, const char *value, AdwActionRow **row)
{
    GtkWidget *action_row = adw_action_row_new ();
    GtkWidget *label = gtk_label_new (value);

    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (action_row), title);
    gtk_widget_add_css_class (label, "dim-label");
    gtk_widget_add_css_class (label, "numeric");
    adw_action_row_add_suffix (ADW_ACTION_ROW (action_row), label);
    adw_preferences_group_add (group, action_row);
    if (row)
        *row = ADW_ACTION_ROW (action_row);
    return GTK_LABEL (label);
}

/* A row with a title and a subtitle of any length, both plain text (file names may hold "&") */
GtkWidget *
cc_plinius_text_row_new (const char *title, const char *subtitle)
{
    GtkWidget *row = adw_action_row_new ();

    adw_preferences_row_set_use_markup (ADW_PREFERENCES_ROW (row), FALSE);
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (row), title);
    adw_action_row_set_subtitle (ADW_ACTION_ROW (row), subtitle);
    adw_action_row_set_subtitle_lines (ADW_ACTION_ROW (row), 0);
    return row;
}

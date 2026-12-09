/*
 * cgroup-unit.h
 *
 * Plinius: what a cgroup of systemd's tree is, as a key ("app/<desktop id>", "user/<unit>",
 * "system/<unit>"), shared by plinius-energy, plinius-datausage and plinius-dnsfilter (a link
 * in each package), so that the three name an app the same. Included by one source file of
 * each; every function is static. The kernel's root cgroup and the Android container's cgroups
 * are named by the including file, each its own way.
 *
 * Unit names follow systemd's desktop environment conventions:
 *   app-[<launcher>-]<ApplicationID>-<RANDOM>.scope, app-<ApplicationID>@<RANDOM>.service,
 *   dbus-:<bus id>-<ApplicationID>@<n>.service (D-Bus activated)
 *
 * SPDX-License-Identifier: MIT
 */

#pragma once

#include <glib.h>
#include <string.h>

/* systemd's \xNN escapes in unit names; control characters a key cannot hold become spaces */
static char *
unescape_unit (const char *text)
{
	GString *out = g_string_sized_new (strlen (text));

	for (const char *p = text; *p; p++) {
		if (p[0] == '\\' && p[1] == 'x' && g_ascii_isxdigit (p[2]) && g_ascii_isxdigit (p[3])) {
			g_string_append_c (out, g_ascii_xdigit_value (p[2]) * 16 + g_ascii_xdigit_value (p[3]));
			p += 3;
		} else {
			g_string_append_c (out, *p);
		}
	}
	return g_strdelimit (g_string_free (out, FALSE), "\t\n\r", ' ');
}

/* The part of @text (unescaped unit name) between @prefix and @suffix; for a scope without
 * the "-<pid>" before the suffix */
static char *
between (const char *text, const char *prefix, const char *suffix)
{
	const char *start, *end;

	if (!g_str_has_prefix (text, prefix) || !g_str_has_suffix (text, suffix))
		return NULL;
	start = text + strlen (prefix);
	end = text + strlen (text) - strlen (suffix);
	if (g_str_equal (suffix, ".scope")) {
		const char *digits = end;

		while (digits > start && g_ascii_isdigit (digits[-1]))
			digits--;
		if (digits == end || digits <= start + 1 || digits[-1] != '-')
			return NULL;
		end = digits - 1;
	}
	return end > start ? g_strndup (start, end - start) : NULL;
}

/* D-Bus activated apps: "dbus-:1.2-org.gnome.Settings@3.service" in the slice
 * "app-dbus-:1.2-org.gnome.Settings.slice"; the name after the bus address */
static char *
dbus_app (const char *unit)
{
	g_autofree char *rest = between (unit, "dbus-:", ".service");
	const char *dash, *at;

	if (rest == NULL)
		rest = between (unit, "app-dbus-:", ".slice");
	if (rest == NULL || (dash = strchr (rest, '-')) == NULL || dash[1] == '\0')
		return NULL;
	at = strrchr (dash, '@');
	return at ? (at > dash + 1 ? g_strndup (dash + 1, at - dash - 1) : NULL) : g_strdup (dash + 1);
}

static gboolean
is_unit (const char *name)
{
	static const char *const suffixes[] = { ".service", ".scope", ".slice", ".mount", ".socket", ".swap" };

	for (guint i = 0; i < G_N_ELEMENTS (suffixes); i++)
		if (g_str_has_suffix (name, suffixes[i]))
			return TRUE;
	return FALSE;
}

/* The key of the cgroup @rel (its path below the cgroup root, not the root itself, not in the
 * Android container): an app by its desktop id, a user or a system unit. A cgroup a service
 * makes inside its unit (udev's "workers") counts for the unit. */
static char *
cgroup_unit_key (const char *rel)
{
	g_auto(GStrv) parts = g_strsplit (rel, "/", -1);
	g_autofree char *unit = NULL;
	char *id;
	int n;

	for (n = g_strv_length (parts) - 1; n > 0 && !is_unit (parts[n]); n--)
		;
	unit = unescape_unit (parts[n]);

	/* Apps the shell starts, Flatpak apps, autostart (xdg-autostart-generator), D-Bus activated */
	if ((id = between (unit, "app-gnome-", ".scope")) || (id = between (unit, "app-flatpak-", ".scope")) ||
	    (id = dbus_app (unit)) || (id = between (unit, "app-", ".scope"))) {
		char *key = g_strconcat ("app/", id, NULL);

		g_free (id);
		return key;
	}
	if (g_str_has_prefix (unit, "app-") && strchr (unit, '@') && g_str_has_suffix (unit, ".service")) {
		g_autofree char *app = g_strndup (unit + 4, strchr (unit, '@') - unit - 4);

		return g_strconcat ("app/", app, NULL);
	}
	if (g_str_has_prefix (rel, "user.slice/")) {
		if (g_str_has_prefix (unit, "session-") && g_str_has_suffix (unit, ".scope"))
			return g_strdup ("user/session.scope");
		if (g_str_equal (unit, "init.scope"))
			return g_strdup ("user/systemd");
		return g_strconcat ("user/", unit, NULL);
	}
	return g_strconcat ("system/", unit, NULL);
}

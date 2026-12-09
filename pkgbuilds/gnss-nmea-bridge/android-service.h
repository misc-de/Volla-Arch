// SPDX-License-Identifier: MIT
/* android-service.h: what the bridges that serve a HAL to Android through the container's binder
 * share: gnss-nmea-bridge, health-hal-bridge, nfc-hal-bridge, sensor-proxy-bridge and
 * vibrator-ff-bridge. The file lives in gnss-nmea-bridge; the others link to it, so a fix of the
 * caller check reaches all of them.
 *
 * Before including it a bridge defines ANDROID_DEVICE (the container's binder node),
 * ANDROID_CALLERS(uid) (who may call it) and ANDROID_WHAT (what a refused call was, for the log:
 * "a GNSS"), and has android_start (), which the watch calls once the container opened the node. */

#ifndef PLINIUS_ANDROID_SERVICE_H
#define PLINIUS_ANDROID_SERVICE_H

#include <stdlib.h>

#include <gio/gio.h>
#include <gbinder.h>

static void android_start (void);

/* The name of ANDROID_DEVICE in its directory, set by android_watch () */
static char *android_node;

/* FALSE for a caller that is not ANDROID_CALLERS, told once per uid in a row */
static gboolean
android_caller_allowed (GBinderRemoteRequest *req)
{
  static uid_t refused = (uid_t) -1;
  uid_t uid = gbinder_remote_request_sender_euid (req);

  if (ANDROID_CALLERS (uid))
    return TRUE;
  if (uid != refused)
    g_warning ("Refused %s call from uid %u", ANDROID_WHAT, (unsigned) uid);
  refused = uid;
  return FALSE;
}

static void
on_android_node (GFileMonitor *monitor, GFile *file, GFile *other, GFileMonitorEvent event,
                 gpointer user_data)
{
  g_autofree char *base = g_file_get_basename (file);

  if (event != G_FILE_MONITOR_EVENT_DELETED && g_strcmp0 (base, android_node) == 0)
    android_start ();
}

/* The kernel creates the node at boot, but only the start of the container opens it to users
 * other than root: watch its directory (binderfs reports chmod) instead of polling */
static GFileMonitor *
android_watch (void)
{
  g_autofree char *path = realpath (ANDROID_DEVICE, NULL);
  g_autoptr (GFile) node = g_file_new_for_path (path ? path : ANDROID_DEVICE);
  g_autoptr (GFile) dir = g_file_get_parent (node);
  GFileMonitor *monitor = g_file_monitor_directory (dir, G_FILE_MONITOR_NONE, NULL, NULL);

  g_free (android_node);
  android_node = g_file_get_basename (node);
  if (monitor)
    g_signal_connect (monitor, "changed", G_CALLBACK (on_android_node), NULL);
  return monitor;
}

/* Copies the rest of a parcel (after what reader has read) into w */
G_GNUC_UNUSED static void
append_rest (GBinderWriter *w, const GBinderReader *reader)
{
  gsize size = 0;
  const guint8 *data = gbinder_reader_get_data (reader, &size);
  gsize rest = gbinder_reader_bytes_remaining (reader);

  if (data && rest <= size)
    gbinder_writer_append_bytes (w, data + size - rest, rest);
}

#endif

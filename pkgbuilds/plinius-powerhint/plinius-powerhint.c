/*
 * plinius-powerhint: tells the phone's power HAL when an app starts, as Android's ActivityManager
 * does: Mode::LAUNCH of android.hardware.power.IPower (AIDL version 4, served by the vendor's
 * mtkpower in the Android container).
 *
 * The vendor's LAUNCH scenario (powerscntbl.xml) raises the minimum clock of both CPU clusters to
 * their top, the DRAM operating point and the foreground's uclamp. Measured on the phone
 * (2026-12-11): the clusters go from 1.9/0.9 GHz to 2.0/2.5 GHz at once and stay there while the
 * mode is on; loading GTK 4 and libadwaita into Python, as an app does when it starts, takes 271
 * instead of 342 ms (six runs each). Boost::INTERACTION barely changed the clocks, so the daemon
 * leaves touches alone.
 *
 * An app start is a new app-*.scope or app-*.slice in a user's app.slice: GNOME and Phosh start
 * every app in a scope of its own, D-Bus activated apps get a slice. inotify on the cgroup tree
 * tells at once (IN_CREATE, measured). LAUNCH stays on for LAUNCH_MS after the last start:
 * Android ends it with the app's first frame, which a daemon outside the app cannot see. Starts
 * in a row keep it on for at most LAUNCH_MAX_MS; after that the daemon ignores starts for as long
 * again, so that something starting scopes in a loop cannot keep the clocks up.
 *
 * The HAL is looked up at each change (the container may start later or restart); a HAL that
 * died is dropped and looked up again at the next start.
 *
 * SPDX-License-Identifier: MIT
 */

#include <errno.h>
#include <string.h>
#include <sys/inotify.h>
#include <unistd.h>

#include <glib.h>
#include <glib-unix.h>
#include <gbinder.h>

#define BINDER_DEVICE  "/dev/binder"
#define POWER_IFACE    "android.hardware.power.IPower"
#define POWER_INSTANCE POWER_IFACE "/default"
/* IPower: the n-th method has code n (frozen AIDL) */
#define POWER_SET_MODE 1
#define MODE_LAUNCH    5
/* The users' cgroups: user.slice/user-UID.slice/user@UID.service/app.slice/app-*.scope */
#define CGROUP_USERS   "/sys/fs/cgroup/user.slice"

#ifndef LAUNCH_MS
#define LAUNCH_MS 3000
#endif
#ifndef LAUNCH_MAX_MS
#define LAUNCH_MAX_MS 10000
#endif

/* The levels of the tree below CGROUP_USERS, each with the names of the level below it */
enum { LEVEL_USERS, LEVEL_USER, LEVEL_MANAGER, LEVEL_APPS };

/* A watched directory */
typedef struct {
  int   level;
  char *path;
} Watch;

static struct {
  GBinderServiceManager *sm;
  GBinderRemoteObject   *remote;
  GBinderClient         *client;
  gulong                 death_id;
  gboolean               launch;      /* LAUNCH is on at the HAL */
  gint64                 burst_start; /* when the starts in a row began */
  gint64                 quiet_until; /* starts ignored until then */
  gboolean               capped;      /* the timer ends the row at LAUNCH_MAX_MS */
  guint                  end_id;      /* timer that turns LAUNCH off */
  int                    inotify;
  GHashTable            *watches;     /* wd → Watch */
  GMainLoop             *loop;
} self = { .inotify = -1 };

/* Whether a directory named name belongs one level below a directory of level */
static gboolean
child_matches (int level, const char *name)
{
  switch (level) {
  case LEVEL_USERS:
    return g_str_has_prefix (name, "user-") && g_str_has_suffix (name, ".slice");
  case LEVEL_USER:
    return g_str_has_prefix (name, "user@") && g_str_has_suffix (name, ".service");
  case LEVEL_MANAGER:
    return g_str_equal (name, "app.slice");
  default:
    return g_str_has_prefix (name, "app-") &&
           (g_str_has_suffix (name, ".scope") || g_str_has_suffix (name, ".slice"));
  }
}

/* ---- The power HAL ---- */

static void
hal_drop (void)
{
  if (self.remote && self.death_id)
    gbinder_remote_object_remove_handler (self.remote, self.death_id);
  self.death_id = 0;
  g_clear_pointer (&self.client, gbinder_client_unref);
  g_clear_pointer (&self.remote, gbinder_remote_object_unref);
}

static void
on_hal_died (GBinderRemoteObject *obj, void *user_data)
{
  g_message ("Power HAL gone");
  /* A new HAL starts without our mode */
  self.launch = FALSE;
  hal_drop ();
}

/* Looks up IPower/default; FALSE while there is none */
static gboolean
hal_connect (void)
{
  int status = 0;

  if (self.client)
    return TRUE;
  if (!self.sm && !(self.sm = gbinder_servicemanager_new (BINDER_DEVICE)))
    return FALSE;
  self.remote = gbinder_servicemanager_get_service_sync (self.sm, POWER_INSTANCE, &status);
  if (!self.remote)
    return FALSE;
  /* get_service returns a reference that is released automatically */
  gbinder_remote_object_ref (self.remote);
  self.client = gbinder_client_new (self.remote, POWER_IFACE);
  self.death_id = gbinder_remote_object_add_death_handler (self.remote, on_hal_died, NULL);
  g_message ("Power HAL connected");
  return TRUE;
}

/* setMode(LAUNCH, on) unless the HAL has it already */
static void
set_launch (gboolean on)
{
  GBinderLocalRequest *req;
  GBinderRemoteReply *reply;
  GBinderWriter w;
  int status = 0;

  if (on == self.launch)
    return;
  if (!hal_connect ()) {
    /* No HAL to tell: nothing is on there either */
    self.launch = FALSE;
    return;
  }
  req = gbinder_client_new_request (self.client);
  gbinder_local_request_init_writer (req, &w);
  gbinder_writer_append_int32 (&w, MODE_LAUNCH);
  gbinder_writer_append_int32 (&w, on);
  reply = gbinder_client_transact_sync_reply (self.client, POWER_SET_MODE, req, &status);
  gbinder_local_request_unref (req);
  if (reply)
    gbinder_remote_reply_unref (reply);
  if (status != GBINDER_STATUS_OK) {
    g_warning ("IPower setMode(LAUNCH, %d) failed (status %d)", on, status);
    self.launch = FALSE;
    hal_drop ();
    return;
  }
  self.launch = on;
}

static gboolean
on_launch_end (gpointer user_data)
{
  self.end_id = 0;
  /* Starts in a row up to the limit: as long again without */
  if (self.capped)
    self.quiet_until = (g_get_monotonic_time) () + LAUNCH_MAX_MS * G_TIME_SPAN_MILLISECOND;
  set_launch (FALSE);
  return G_SOURCE_REMOVE;
}

/* An app started: LAUNCH on, off LAUNCH_MS after the last start of a row */
static void
app_started (const char *name)
{
  gint64 now = (g_get_monotonic_time) ();
  gint64 end;

  if (now < self.quiet_until)
    return;
  if (!self.end_id)
    self.burst_start = now;
  end = MIN (now + LAUNCH_MS * G_TIME_SPAN_MILLISECOND,
             self.burst_start + LAUNCH_MAX_MS * G_TIME_SPAN_MILLISECOND);
  self.capped = end == self.burst_start + LAUNCH_MAX_MS * G_TIME_SPAN_MILLISECOND;
  g_debug ("App started: %s", name);
  set_launch (TRUE);
  if (self.end_id)
    g_source_remove (self.end_id);
  /* Rounded up: never before the end */
  self.end_id = g_timeout_add ((guint) ((end - now + G_TIME_SPAN_MILLISECOND - 1) / G_TIME_SPAN_MILLISECOND),
                               on_launch_end, NULL);
}

/* ---- The cgroup tree ---- */

static void watch_dir (const char *path, int level);

/* The directories already there below path (a directory of level) get watched too */
static void
scan_dir (const char *path, int level)
{
  GDir *dir;
  const char *name;

  if (level == LEVEL_APPS || !(dir = g_dir_open (path, 0, NULL)))
    return;
  while ((name = g_dir_read_name (dir))) {
    if (child_matches (level, name)) {
      g_autofree char *child = g_build_filename (path, name, NULL);
      watch_dir (child, level + 1);
    }
  }
  g_dir_close (dir);
}

static void
watch_dir (const char *path, int level)
{
  int wd = inotify_add_watch (self.inotify, path, IN_CREATE | IN_ONLYDIR);

  if (wd < 0) {
    /* Gone again meanwhile, or no user slice yet */
    g_debug ("Cannot watch %s: %s", path, g_strerror (errno));
    return;
  }
  Watch *w = g_new (Watch, 1);
  w->level = level;
  w->path = g_strdup (path);
  /* A wd inotify gives again replaces the old entry */
  g_hash_table_insert (self.watches, GINT_TO_POINTER (wd), w);
  /* What came before the watch: below the users, a user's manager or apps already running */
  scan_dir (path, level);
}

static gboolean
on_inotify (int fd, GIOCondition condition, gpointer user_data)
{
  char buf[4096] __attribute__ ((aligned (__alignof__ (struct inotify_event))));
  ssize_t n = read (fd, buf, sizeof buf);

  if (n <= 0)
    return errno == EAGAIN || errno == EINTR ? G_SOURCE_CONTINUE : G_SOURCE_REMOVE;
  for (char *p = buf; p < buf + n;) {
    const struct inotify_event *ev = (const struct inotify_event *) p;
    Watch *w;

    p += sizeof *ev + ev->len;
    if (ev->mask & IN_IGNORED) {
      /* The directory is gone */
      g_hash_table_remove (self.watches, GINT_TO_POINTER (ev->wd));
      continue;
    }
    if (!(ev->mask & IN_CREATE) || !(ev->mask & IN_ISDIR) || !ev->len ||
        !(w = g_hash_table_lookup (self.watches, GINT_TO_POINTER (ev->wd))) ||
        !child_matches (w->level, ev->name))
      continue;
    if (w->level == LEVEL_APPS) {
      app_started (ev->name);
    } else {
      /* A new user, their manager or its app.slice: watched in turn */
      g_autofree char *child = g_build_filename (w->path, ev->name, NULL);
      watch_dir (child, w->level + 1);
    }
  }
  return G_SOURCE_CONTINUE;
}

static void
watch_free (gpointer data)
{
  Watch *w = data;
  g_free (w->path);
  g_free (w);
}

static gboolean
on_quit (gpointer user_data)
{
  g_main_loop_quit (self.loop);
  return G_SOURCE_CONTINUE;
}

int
main (int argc, char **argv)
{
  self.inotify = inotify_init1 (IN_NONBLOCK | IN_CLOEXEC);
  if (self.inotify < 0) {
    g_printerr ("inotify: %s\n", g_strerror (errno));
    return 1;
  }
  self.watches = g_hash_table_new_full (NULL, NULL, NULL, watch_free);
  watch_dir (CGROUP_USERS, LEVEL_USERS);
  if (!g_hash_table_size (self.watches)) {
    g_printerr ("Cannot watch %s\n", CGROUP_USERS);
    return 1;
  }
  self.loop = g_main_loop_new (NULL, FALSE);
  g_unix_fd_add (self.inotify, G_IO_IN, on_inotify, NULL);
  g_unix_signal_add (SIGTERM, on_quit, NULL);
  g_unix_signal_add (SIGINT, on_quit, NULL);
  g_main_loop_run (self.loop);

  /* Leaves nothing on behind */
  if (self.end_id)
    g_source_remove (self.end_id);
  set_launch (FALSE);
  hal_drop ();
  g_clear_pointer (&self.sm, gbinder_servicemanager_unref);
  g_hash_table_destroy (self.watches);
  g_main_loop_unref (self.loop);
  close (self.inotify);
  return 0;
}

# phoc-plinius 0053: the camera Phosh opens from its lock screen shows over it. The lock screen is
# a layer surface on the overlay layer, every window lies below it; a new privileged global,
# plinius_lock_camera_manager_v1, lets the shell name the process of the camera, whose windows
# are then drawn above the overlay layer and get the touches there.
#
# The new src/lock-camera.c runs here as the patch adds it, against the real libwayland and the
# protocol as the patch adds it (wayland-scanner): a server with a socket and clients in child
# processes, so that each has a process id of its own (SO_PEERCRED). The view is a stand-in with
# only the surface the code looks at. How desktop.c, render.c and output.c use it is checked on
# the patch's lines and on the prepared tree.

import re
import shutil
import subprocess

import pytest

from conftest import PKG, compile_c
from prepare_helper import Unavailable, run_prepare

PHOC = PKG / "phoc-plinius"
PATCH = next(PHOC.glob("0053-desktop-*.patch"))
XML = "protocols/plinius-lock-camera-v1.xml"

VIEW_H = r"""
#pragma once
#include <wayland-server-core.h>
struct wlr_surface { struct wl_resource *resource; };
typedef struct { struct wlr_surface *wlr_surface; } PhocView;
"""

HARNESS = r"""
#include "lock-camera.h"
#include "plinius-lock-camera-v1-client-protocol.h"

#include <glib.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/select.h>
#include <sys/wait.h>
#include <unistd.h>
#include <wayland-client.h>
#include <wayland-server.h>

#define SOCKET "wayland-lock-camera"

/* wl_global_create failing on request, as when out of memory */
static gboolean fail_global;
struct wl_global *__real_wl_global_create (struct wl_display *d, const struct wl_interface *i,
                                           int v, void *data, wl_global_bind_func_t bind);
struct wl_global *
__wrap_wl_global_create (struct wl_display *d, const struct wl_interface *i, int v, void *data,
                         wl_global_bind_func_t bind)
{
  return fail_global ? NULL : __real_wl_global_create (d, i, v, data, bind);
}

/* ----- The clients: each a process of its own ----- */

static struct plinius_lock_camera_manager_v1 *managers[2];

static void
registry_global (void *data, struct wl_registry *registry, uint32_t name, const char *iface,
                 uint32_t version)
{
  if (strcmp (iface, plinius_lock_camera_manager_v1_interface.name) != 0)
    return;
  for (int i = 0; i < 2; i++)
    managers[i] = wl_registry_bind (registry, name, &plinius_lock_camera_manager_v1_interface, 1);
}

static void
registry_remove (void *data, struct wl_registry *registry, uint32_t name)
{
}

static const struct wl_registry_listener registry_listener = { registry_global, registry_remove };

/* Steps, comma separated: "set:N" (N a pid, "self" or "peer"), "set2:N" (the second manager
 * object), "drop" and "drop2" (destroy one), "wait" (until the parent says go on, a line on
 * stdin), "sync" (a roundtrip, then a line "synced" on stdout); the client ends after them */
static int
client (const char *steps, pid_t peer)
{
  struct wl_display *display = wl_display_connect (SOCKET);
  g_auto (GStrv) parts = g_strsplit (steps, ",", -1);
  char line[16];

  g_assert (display);
  wl_registry_add_listener (wl_display_get_registry (display), &registry_listener, NULL);
  wl_display_roundtrip (display);
  if (managers[0] == NULL)
    return 3;

  for (char **s = parts; *s && **s; s++) {
    int which = g_str_has_prefix (*s, "set2:") || g_str_equal (*s, "drop2");
    if (g_str_has_prefix (*s, "set")) {
      const char *arg = strchr (*s, ':') + 1;
      int pid = g_str_equal (arg, "self") ? getpid () : g_str_equal (arg, "peer") ? peer : atoi (arg);
      plinius_lock_camera_manager_v1_set_camera (managers[which], pid);
    } else if (g_str_has_prefix (*s, "drop")) {
      plinius_lock_camera_manager_v1_destroy (managers[which]);
    } else if (g_str_equal (*s, "wait")) {
      wl_display_flush (display);
      if (!fgets (line, sizeof line, stdin))
        break;
    } else if (g_str_equal (*s, "sync")) {
      wl_display_roundtrip (display);
      printf ("synced\n");
      fflush (stdout);
    }
  }
  wl_display_roundtrip (display);
  wl_display_disconnect (display);
  return 0;
}

/* ----- The server ----- */

static PhocLockCamera *camera;
static struct wl_client *clients[4];
static int n_clients;
static int changes;

static void
show (const char *why)
{
  printf ("%s: active %d", why, phoc_lock_camera_is_active (camera));
  for (int i = 0; i < n_clients; i++) {
    struct wl_resource *res;
    struct wlr_surface surface;
    PhocView view = { &surface };

    if (clients[i] == NULL) {
      printf (" c%d gone", i);
      continue;
    }
    res = wl_resource_create (clients[i], &wl_callback_interface, 1, 0);
    surface.resource = res;
    printf (" c%d %d/%d", i, phoc_lock_camera_has_client (camera, clients[i]),
            phoc_lock_camera_has_view (camera, &view));
    wl_resource_destroy (res);
  }
  printf ("\n");
  fflush (stdout);
}

static void
on_changed (gpointer user_data)
{
  g_assert (user_data == &changes);
  changes++;
  show ("changed");
}

static void
on_client_destroyed (struct wl_listener *listener, void *data)
{
  for (int i = 0; i < n_clients; i++)
    if (clients[i] == data)
      clients[i] = NULL;
  free (listener);
}

static void
on_client_created (struct wl_listener *listener, void *data)
{
  struct wl_listener *l = calloc (1, sizeof *l);

  clients[n_clients++] = data;
  l->notify = on_client_destroyed;
  wl_client_add_destroy_listener (data, l);
}

int
main (int argc, char **argv)
{
  struct wl_display *display;
  struct wl_listener created = { .notify = on_client_created };
  pid_t pids[4];
  int to_child[4][2];
  int n = 0, alive;
  struct wlr_surface no_resource = { NULL };
  PhocView view = { &no_resource }, no_surface = { NULL };

  if (argc > 1 && g_str_equal (argv[1], "client"))
    return client (argv[2], argc > 3 ? atoi (argv[3]) : 0);

  display = wl_display_create ();
  g_assert (wl_display_add_socket (display, SOCKET) == 0);
  wl_display_add_client_created_listener (display, &created);

  /* Nothing to ask before the global, without a view, without a surface or a client */
  g_assert (!phoc_lock_camera_is_active (NULL));
  g_assert (!phoc_lock_camera_has_client (NULL, NULL));
  g_assert (!phoc_lock_camera_has_view (NULL, NULL));
  g_assert (phoc_lock_camera_get_global (NULL) == NULL);
  phoc_lock_camera_destroy (NULL);

  fail_global = TRUE;
  g_assert (phoc_lock_camera_create (display, on_changed, &changes) == NULL);
  fail_global = FALSE;
  camera = phoc_lock_camera_create (display, on_changed, &changes);
  g_assert (camera && phoc_lock_camera_get_global (camera));
  g_assert (!phoc_lock_camera_has_view (camera, &view));

  /* argv: one argument per client, its steps; "peer" is the first client's pid */
  for (int i = 1; i < argc; i++) {
    g_assert (pipe (to_child[n]) == 0);
    pids[n] = fork ();
    if (pids[n] == 0) {
      char peer[16];
      dup2 (to_child[n][0], 0);
      close (to_child[n][1]);
      snprintf (peer, sizeof peer, "%d", n ? pids[0] : 0);
      execl ("/proc/self/exe", argv[0], "client", argv[i], peer, NULL);
      _exit (127);
    }
    close (to_child[n][0]);
    printf ("client %d pid %d\n", n, pids[n]);
    fflush (stdout);
    /* One after the other: the next starts once this one is connected */
    while (n_clients <= n) {
      wl_event_loop_dispatch (wl_display_get_event_loop (display), 100);
      wl_display_flush_clients (display);
    }
    n++;
  }
  g_assert (!phoc_lock_camera_has_view (camera, &no_surface));

  /* Serve until every client is gone; commands come from our own stdin, a line each */
  alive = n;
  while (alive) {
    char line[32];
    fd_set fds;
    struct timeval tv = { 0, 0 };
    size_t len = 0;

    wl_event_loop_dispatch (wl_display_get_event_loop (display), 20);
    wl_display_flush_clients (display);
    FD_ZERO (&fds);
    FD_SET (0, &fds);
    if (select (1, &fds, NULL, NULL, &tv) > 0) {
      /* Unbuffered, one line: the next stays for the next select () */
      while (len < sizeof line - 1 && read (0, line + len, 1) == 1 && line[len] != '\n')
        len++;
      line[len] = '\0';
      if (g_str_has_prefix (line, "go ")) {
        int c = atoi (line + 3);
        g_assert (write (to_child[c][1], "go\n", 3) == 3);
      } else if (g_str_has_prefix (line, "show")) {
        show ("now");
      } else if (g_str_has_prefix (line, "destroy")) {
        /* The global goes while clients hold manager objects: they must not reach it */
        phoc_lock_camera_destroy (camera);
        camera = NULL;
        printf ("destroyed\n");
        fflush (stdout);
      }
    }
    for (int i = 0; i < n; i++) {
      int status;
      if (pids[i] && waitpid (pids[i], &status, WNOHANG) == pids[i]) {
        g_assert (WIFEXITED (status) && WEXITSTATUS (status) == 0);
        pids[i] = 0;
        alive--;
      }
    }
  }
  /* The last disconnects */
  wl_event_loop_dispatch (wl_display_get_event_loop (display), 50);
  show ("end");
  printf ("changes %d\n", changes);

  phoc_lock_camera_destroy (camera);
  wl_display_destroy (display);
  return 0;
}
"""


def new_file(path):
    """The file the patch adds at path, as it is in the prepared tree."""
    text = PATCH.read_text()
    part = text.split(f"--- /dev/null\n+++ b/{path}\n", 1)[1].split("\ndiff --git", 1)[0]
    lines = part.split("\n")[1:]                      # after the @@ line
    return "\n".join(l[1:] for l in lines if l.startswith("+")) + "\n"


def added_lines(path):
    text = PATCH.read_text()
    part = text.split(f"+++ b/{path}\n", 1)[1].split("\ndiff --git", 1)[0]
    return [l[1:] for l in part.splitlines() if l.startswith("+")]


@pytest.fixture(scope="module")
def harness(tmp_path_factory):
    if shutil.which("wayland-scanner") is None:
        pytest.skip("no wayland-scanner")
    d = tmp_path_factory.mktemp("phoc-lock-camera")
    for name in ("lock-camera.c", "lock-camera.h"):
        (d / name).write_text(new_file(f"src/{name}"))
    (d / "view.h").write_text(VIEW_H)
    (d / "phoc-config.h").write_text("")
    xml = d / "plinius-lock-camera-v1.xml"
    xml.write_text(new_file(XML))
    for mode, out in (("server-header", "plinius-lock-camera-v1-protocol.h"),
                      ("client-header", "plinius-lock-camera-v1-client-protocol.h"),
                      ("private-code", "plinius-lock-camera-v1-protocol.c")):
        subprocess.run(["wayland-scanner", mode, str(xml), str(d / out)], check=True)
    (d / "harness.c").write_text(HARNESS)
    return compile_c(d / "harness", [d / "harness.c", d / "lock-camera.c",
                                     d / "plinius-lock-camera-v1-protocol.c"],
                     flags=["-I", str(d), "-Wl,--wrap=wl_global_create", "-fsanitize=address",
                            "-fno-omit-frame-pointer"],
                     pkgs=["glib-2.0", "wayland-server", "wayland-client"])


def run(harness, tmp_path, *clients, commands=()):
    """The server with one client per argument (its steps); commands go to the server's stdin
    as the given output lines appear: [(after line, command), ...]"""
    p = subprocess.Popen([str(harness), *clients], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True,
                         env={"XDG_RUNTIME_DIR": str(tmp_path), "PATH": "/usr/bin:/bin",
                              "ASAN_OPTIONS": "detect_leaks=0"})
    lines = []
    pending = list(commands)
    for line in p.stdout:
        lines.append(line.rstrip("\n"))
        while pending and re.search(pending[0][0], lines[-1]):
            p.stdin.write(pending.pop(0)[1] + "\n")
            p.stdin.flush()
    p.stdin.close()
    err = p.stderr.read()
    assert p.wait(timeout=30) == 0, "\n".join(lines) + err
    assert not pending, pending
    return lines


def changed(lines):
    return [l for l in lines if l.startswith("changed")]


def test_the_shell_names_its_own_process(harness, tmp_path):
    lines = run(harness, tmp_path, "set:self,sync,drop,sync")
    # Its windows over the lock screen; destroying the manager object ends it
    assert changed(lines) == ["changed: active 1 c0 1/1", "changed: active 0 c0 0/0"]
    assert lines[-1] == "changes 2"


def test_only_the_named_process(harness, tmp_path):
    # Client 0 stays connected; client 1 (the shell) names client 0, then sets 0 again
    lines = run(harness, tmp_path, "wait", "set:peer,sync,wait,set:0,sync",
                commands=[("^changed: active 1", "go 1"), ("^changed: active 0", "go 0")])
    assert changed(lines) == ["changed: active 1 c0 1/1 c1 0/0", "changed: active 0 c0 0/0 c1 0/0"]


def test_the_same_pid_again_or_none_changes_nothing(harness, tmp_path):
    lines = run(harness, tmp_path, "set:0,set:-5,sync,set:self,set:self,sync,set:0,set:0,sync")
    assert changed(lines) == ["changed: active 1 c0 1/1", "changed: active 0 c0 0/0"]


def test_a_process_that_is_not_connected(harness, tmp_path):
    lines = run(harness, tmp_path, "set:1,sync,drop,sync")
    # Active, but no client of that process: no window of anyone shows over the lock screen
    assert changed(lines) == ["changed: active 1 c0 0/0", "changed: active 0 c0 0/0"]


def test_the_last_request_counts_and_only_its_object_ends_it(harness, tmp_path):
    # Manager 1 names a process, manager 2 another one; dropping manager 1 changes nothing,
    # dropping manager 2 ends it
    lines = run(harness, tmp_path, "set:1,sync,set2:self,sync,drop,sync,wait,drop2,sync",
                commands=[("^synced", "show"), ("^synced", "show"), ("^synced", "show"),
                          ("^now", "go 0")])
    assert changed(lines) == ["changed: active 1 c0 0/0", "changed: active 1 c0 1/1",
                              "changed: active 0 c0 0/0"]
    nows = [l for l in lines if l.startswith("now")]
    assert nows[-1] == "now: active 1 c0 1/1"


def test_a_disconnecting_shell_ends_it(harness, tmp_path):
    lines = run(harness, tmp_path, "set:self,sync")
    assert changed(lines) == ["changed: active 1 c0 1/1", "changed: active 0 c0 gone"]
    assert lines[-2] == "end: active 0 c0 gone"


def test_manager_objects_outlive_the_global(harness, tmp_path):
    # The global goes (phoc shutting down) while the client holds both objects and names
    # itself; later requests and the disconnect reach nothing
    lines = run(harness, tmp_path, "set:self,sync,wait,set:self,set2:0,drop,drop2,sync",
                commands=[("^synced", "destroy"), ("^destroyed", "go 0")])
    assert "destroyed" in lines
    assert changed(lines) == ["changed: active 1 c0 1/1"]


def test_desktop_render_and_output_use_it():
    desktop = "\n".join(added_lines("src/desktop.c"))
    # A privileged global, created and freed with the desktop
    assert "global == phoc_lock_camera_get_global (priv->lock_camera) ||" in desktop
    assert "phoc_lock_camera_create (wl_display, on_lock_camera_changed, self)" in desktop
    assert "g_clear_pointer (&priv->lock_camera, phoc_lock_camera_destroy)" in desktop
    # Visible over the overlay layer, first under a touch, and a change redraws everything
    assert "if (phoc_lock_camera_has_view (priv->lock_camera, view))\n    goto out;" in desktop
    assert "lock_camera_view_at (desktop, lx, ly, &surface, sx, sy)" in desktop
    assert "phoc_output_damage_whole (output)" in desktop
    render = "\n".join(added_lines("src/render.c"))
    assert "render_lock_camera (desktop, workspace, output, ctx);" in render
    assert "!phoc_desktop_view_is_above_lock (desktop, view)" in render
    output = "\n".join(added_lines("src/output.c"))
    assert "phoc_desktop_view_is_above_lock (desktop, view)" in output
    assert "Co-Authored-By" in PATCH.read_text()


def test_the_camera_covers_the_whole_output():
    """A maximized window leaves out the top bar: that strip is black, and touches end there."""
    desktop = "\n".join(added_lines("src/desktop.c"))
    covers = desktop.split("phoc_desktop_lock_camera_covers_output (PhocDesktop *self, PhocOutput *output)\n{", 1)[1]
    covers = covers.split("\n}\n", 1)[0]
    # Only while a mapped window of the camera lies on that output
    assert "if (output == NULL || !phoc_lock_camera_is_active (priv->lock_camera))\n    return FALSE;" in covers
    assert "!phoc_view_is_mapped (view) || !phoc_lock_camera_has_view (priv->lock_camera, view)" in covers
    assert "wlr_output_layout_intersects (self->layout, output->wlr_output, &box)" in covers
    # A touch beside the camera's windows reaches nothing below them, the lock screen included
    assert "      *view = camera;\n    return surface;\n  }\n" \
        "  /* Beside its windows (the strip of the top bar) nothing of the lock screen takes a touch */\n" \
        "  if (phoc_desktop_lock_camera_covers_output (desktop, output))\n    return NULL;" in desktop
    header = "\n".join(added_lines("src/desktop.h"))
    assert "phoc_desktop_lock_camera_covers_output" in header
    # Black over the whole output, under the camera's windows
    render = "\n".join(added_lines("src/render.c"))
    fn = render.split("render_lock_camera (PhocDesktop", 1)[1]
    assert fn.index("if (!phoc_desktop_lock_camera_covers_output (desktop, output))\n    return;") \
        < fn.index(".color = COLOR_BLACK,") < fn.index("render_view (output, view, ctx);")
    assert ".box = { .width = output->wlr_output->width," in fn
    assert ".clip = ctx->damage," in fn
    # Mapping (or moving) the camera's window redraws the whole output, the strip too
    output = "\n".join(added_lines("src/output.c"))
    assert "if (whole && phoc_desktop_view_is_above_lock (phoc_server_get_desktop (phoc_server_get_default ()),\n" \
        "                                                view)) {\n    phoc_output_damage_whole (self);\n    return;" in output


@pytest.fixture(scope="module")
def prepared(tmp_path_factory):
    work = tmp_path_factory.mktemp("phoc-lock-camera-prepare")
    try:
        r = run_prepare("phoc-plinius", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src" / "phoc"


def test_the_prepared_tree(prepared):
    src = prepared / "src"
    assert (src / "lock-camera.c").read_text() == new_file("src/lock-camera.c")
    assert (prepared / XML).read_text() == new_file(XML)
    assert "'lock-camera.c'," in (src / "meson.build").read_text()
    assert "['plinius-lock-camera-v1.xml']," in (prepared / "protocols" / "meson.build").read_text()
    render = (src / "render.c").read_text()
    # After the overlay layer: over the lock screen
    assert render.index("render_layer (ZWLR_LAYER_SHELL_V1_LAYER_OVERLAY, ctx);\n\n  render_lock_camera") > 0
    desktop = (src / "desktop.c").read_text()
    surface_at = desktop.split("phoc_desktop_wlr_surface_at (PhocDesktop *desktop,", 1)[1]
    assert surface_at.index("lock_camera_view_at") < surface_at.index("ZWLR_LAYER_SHELL_V1_LAYER_OVERLAY")
    assert surface_at.index("phoc_desktop_lock_camera_covers_output (desktop, output)") \
        < surface_at.index("ZWLR_LAYER_SHELL_V1_LAYER_OVERLAY")
    # The black is drawn after the overlay layer, under the camera's windows
    camera = render.split("render_lock_camera (PhocDesktop", 1)[1]
    assert camera.index("COLOR_BLACK") < camera.index("render_view (output, view, ctx);")
    output = (src / "output.c").read_text()
    from_view = output.split("phoc_output_damage_from_view (PhocOutput *self, PhocView *view, bool whole)", 1)[1]
    assert from_view.index("phoc_output_damage_whole (self);") < from_view.index("damage_view_blings")
    conf = (PHOC / "plinius-privileged.conf").read_text()
    assert "plinius_lock_camera_manager_v1" in conf

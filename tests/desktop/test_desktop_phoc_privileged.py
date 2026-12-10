# phoc-plinius 0052: every native Wayland client could bind phoc's privileged globals (virtual
# pointer and keyboard, screen capture, clipboard, input method, layer shell, window lists), so
# an app could record the screen, read the clipboard or press "Allow" in a consent dialog. Only
# Flatpak apps were kept out (security-context).
#
# Now such a global goes only to a client whose AppArmor label (SO_PEERSEC of its socket) names a
# profile on the list of plinius-privileged.conf, or to the session phoc spawned itself. Mode log
# lets every client have them and logs the first bind of each global by a client not on the list;
# mode enforce hides them from it. Without AppArmor or a readable label nothing is hidden.
#
# The new src/privileged-clients.c runs here as the patch adds it, against the real libwayland:
# a server with the patch's filter behind a global filter like phoc's, clients in child processes
# that list and bind globals over a socketpair. Only getsockopt (SO_PEERSEC) is a stand-in
# (ld --wrap), so that each client can have the label a test gives it.

import re
import subprocess
import urllib.parse

import pytest

from conftest import PKG, compile_c
from prepare_helper import Unavailable, run_prepare

PHOC = PKG / "phoc-plinius"
PATCH = next(PHOC.glob("0052-server-*.patch"))
CONF = PHOC / "plinius-privileged.conf"

VP = "zwlr_virtual_pointer_manager_v1"
SC = "zwlr_screencopy_manager_v1"
DC = "ext_data_control_manager_v1"
PRIVILEGED = [VP, SC, DC]

HARNESS = r"""
#include "privileged-clients.h"

#include <glib.h>
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <sys/wait.h>
#include <unistd.h>
#include <wayland-client.h>
#include <wayland-server.h>

#define SOCKET "wayland-privileged"

/* Globals with the names of phoc's, without requests: only their names matter */
#define IFACE(var, name) \
  static const struct wl_interface var = { name, 1, 0, NULL, 0, NULL }
IFACE (plain_iface, "wl_harness_plain");
IFACE (vp_iface, "zwlr_virtual_pointer_manager_v1");
IFACE (sc_iface, "zwlr_screencopy_manager_v1");
IFACE (dc_iface, "ext_data_control_manager_v1");
static const struct wl_interface *ifaces[] = { &plain_iface, &vp_iface, &sc_iface, &dc_iface };
#define N_IFACES 4

/* SO_PEERSEC as the kernel answers it: the label a test gave the server's end of a client */
#define MAX_FD 1024
static GBytes *labels[MAX_FD];
static int label_errno[MAX_FD];
static int label_reads[MAX_FD];

int __real_getsockopt (int fd, int level, int name, void *val, socklen_t *len);
int
__wrap_getsockopt (int fd, int level, int name, void *val, socklen_t *len)
{
  gsize size;
  const char *data;

  if (level != SOL_SOCKET || name != SO_PEERSEC || fd < 0 || fd >= MAX_FD)
    return __real_getsockopt (fd, level, name, val, len);

  label_reads[fd]++;
  if (label_errno[fd]) {
    errno = label_errno[fd];
    return -1;
  }
  data = g_bytes_get_data (labels[fd], &size);
  if (*len < size) {
    *len = size;
    errno = ERANGE;
    return -1;
  }
  memcpy (val, data, size);
  *len = size;
  return 0;
}

static struct wl_global *globals[N_IFACES];
static PhocPrivilegedClients *privileged;

/* As phoc_server_filter_globals (): the privileged ones go through the patch's filter */
static bool
filter (const struct wl_client *client, const struct wl_global *global, void *data)
{
  for (int i = 1; i < N_IFACES; i++)
    if (global == globals[i])
      return phoc_privileged_clients_filter (privileged, client, global);
  return true;
}

static void
bind_global (struct wl_client *client, void *data, uint32_t version, uint32_t id)
{
  wl_resource_create (client, data, version, id);
}

static GLogWriterOutput
writer (GLogLevelFlags level, const GLogField *fields, gsize n_fields, gpointer data)
{
  const char *msg = NULL, *domain = NULL;

  for (gsize i = 0; i < n_fields; i++) {
    if (g_strcmp0 (fields[i].key, "MESSAGE") == 0)
      msg = fields[i].value;
    else if (g_strcmp0 (fields[i].key, "GLIB_DOMAIN") == 0)
      domain = fields[i].value;
  }
  printf ("LOG %s %s: %s\n",
          level & G_LOG_LEVEL_WARNING ? "warning" :
          level & G_LOG_LEVEL_MESSAGE ? "message" : "debug", domain, msg);
  fflush (stdout);
  return G_LOG_WRITER_HANDLED;
}

/* The client side, in a child process */
typedef struct {
  int idx;
  uint32_t names[N_IFACES];
  gboolean seen[N_IFACES];
} Seen;

static void
registry_global (void *data, struct wl_registry *registry, uint32_t name,
                 const char *interface, uint32_t version)
{
  Seen *seen = data;

  for (int i = 0; i < N_IFACES; i++) {
    if (strcmp (interface, ifaces[i]->name) == 0) {
      seen->names[i] = name;
      seen->seen[i] = TRUE;
    }
  }
}

static void
registry_remove (void *data, struct wl_registry *registry, uint32_t name)
{
}

static const struct wl_registry_listener registry_listener = { registry_global, registry_remove };

static int
run_client (int idx, gboolean force)
{
  struct sockaddr_un addr = { .sun_family = AF_UNIX, .sun_path = SOCKET };
  int fd = socket (AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
  struct wl_display *display;
  struct wl_registry *registry;
  Seen seen = { idx };
  GString *line = g_string_new (NULL);
  int bound = 0;

  g_assert (connect (fd, (struct sockaddr *)&addr, sizeof addr) == 0);
  display = wl_display_connect_to_fd (fd);

  registry = wl_display_get_registry (display);
  wl_registry_add_listener (registry, &registry_listener, &seen);
  wl_display_roundtrip (display);
  for (int i = 0; i < N_IFACES; i++)
    if (seen.seen[i])
      g_string_append_printf (line, " %s", ifaces[i]->name);
  printf ("client %d sees%s\n", idx, line->str);
  fflush (stdout);

  /* Each global twice and through a second registry: still one line in the log */
  for (int round = 0; round < 2; round++) {
    struct wl_registry *again = wl_display_get_registry (display);

    wl_registry_add_listener (again, &registry_listener, &seen);
    wl_display_roundtrip (display);
    for (int i = 1; i < N_IFACES; i++) {
      if (seen.seen[i]) {
        wl_registry_bind (round ? again : registry, seen.names[i], ifaces[i], 1);
        bound++;
      }
    }
    wl_display_roundtrip (display);
  }

  if (force) {
    /* The privileged globals come after the plain one: a hidden one cannot be bound by name */
    wl_registry_bind (registry, seen.names[0] + 1, ifaces[1], 1);
    wl_display_roundtrip (display);
  }

  printf ("client %d bound %d%s\n", idx, bound,
          wl_display_get_error (display) ? ", then a protocol error" : "");
  fflush (stdout);
  wl_display_disconnect (display);
  return 0;
}

static gboolean destroyed;
static struct wl_client *connected;
static int connected_fd = -1;
static const char *pending_label;

static void
on_destroy (struct wl_listener *listener, void *data)
{
  destroyed = TRUE;
}

static struct wl_listener destroy = { .notify = on_destroy };

/* A client connects to the socket: its end gets the label of the test */
static void
on_client_created (struct wl_listener *listener, void *data)
{
  connected = data;
  connected_fd = wl_client_get_fd (connected);
  g_assert (connected_fd < MAX_FD);
  label_reads[connected_fd] = 0;
  label_errno[connected_fd] = 0;
  g_clear_pointer (&labels[connected_fd], g_bytes_unref);
  if (strcmp (pending_label, "!ENOPROTOOPT") == 0)
    label_errno[connected_fd] = ENOPROTOOPT;
  else
    labels[connected_fd] = g_uri_unescape_bytes (pending_label, -1, NULL, NULL);
  destroyed = FALSE;
  wl_client_add_destroy_listener (connected, &destroy);
}

static struct wl_listener client_created = { .notify = on_client_created };

/* Clients connect to a listening socket as they do to phoc's, each from a process of its own:
 * SO_PEERCRED gives the server its pid. The socket is in the working directory (a short path).
 * argv[1]: configuration files, ':' separated ("-": none); argv[2]: the lsm file;
 * then one argument per client: its label percent-encoded, or "!ENOPROTOOPT", with
 * "+session" (phoc spawned it) and "+force" (binds a hidden global by name) appended */
int
main (int argc, char **argv)
{
  struct wl_display *display = wl_display_create ();
  struct wl_event_loop *loop = wl_display_get_event_loop (display);
  g_auto (GStrv) confs = NULL;

  setvbuf (stdout, NULL, _IOLBF, 0);
  g_log_set_writer_func (writer, NULL, NULL);
  confs = strcmp (argv[1], "-") ? g_strsplit (argv[1], ":", -1) : g_new0 (char *, 1);
  privileged = phoc_privileged_clients_new (display, (const char * const *)confs, argv[2]);
  printf ("mode %d apparmor %d\n", phoc_privileged_clients_get_mode (privileged),
          phoc_privileged_clients_get_apparmor (privileged));
  wl_display_set_global_filter (display, filter, NULL);
  wl_display_add_client_created_listener (display, &client_created);
  {
    struct sockaddr_un addr = { .sun_family = AF_UNIX, .sun_path = SOCKET };
    int fd = socket (AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);

    unlink (SOCKET);
    g_assert (bind (fd, (struct sockaddr *)&addr, sizeof addr) == 0 && listen (fd, 8) == 0);
    g_assert (wl_display_add_socket_fd (display, fd) == 0);
  }
  for (int i = 0; i < N_IFACES; i++)
    globals[i] = wl_global_create (display, ifaces[i], 1, (void *)ifaces[i], bind_global);

  for (int c = 3; c < argc; c++) {
    g_auto (GStrv) spec = g_strsplit (argv[c], "+", -1);
    int status;
    gboolean session = g_strv_contains ((const char * const *)spec, "session");
    pid_t pid;

    pending_label = spec[0] ? spec[0] : "";   /* an empty argument: an empty label */
    connected = NULL;
    pid = fork ();
    if (pid == 0)
      _exit (run_client (c - 2, g_strv_contains ((const char * const *)spec, "force")));
    if (session)
      phoc_privileged_clients_set_session_pid (privileged, pid);
    while (connected == NULL || !destroyed) {
      wl_event_loop_dispatch (loop, 100);
      wl_display_flush_clients (display);
    }
    g_assert (waitpid (pid, &status, 0) == pid && WIFEXITED (status));
    printf ("client %d label read %d times\n", c - 2, label_reads[connected_fd]);
  }

  phoc_privileged_clients_free (privileged);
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
    d = tmp_path_factory.mktemp("phoc-privileged")
    for name in ("privileged-clients.c", "privileged-clients.h"):
        (d / name).write_text(new_file(f"src/{name}"))
    (d / "harness.c").write_text(HARNESS)
    return compile_c(d / "harness", [d / "harness.c", d / "privileged-clients.c"],
                     flags=["-I", str(d), "-Wl,--wrap=getsockopt", "-fsanitize=address",
                            "-fno-omit-frame-pointer"],
                     pkgs=["glib-2.0", "wayland-server", "wayland-client"])


@pytest.fixture
def run(harness, tmp_path):
    def run(*clients, conf=None, confs=None, apparmor=True):
        """apparmor: True, False (not in the list) or None (no list to read)"""
        if conf is not None:
            path = tmp_path / "plinius-privileged.conf"
            path.write_text(conf)
            confs = [path]
        lsm_file = tmp_path / "missing"
        if apparmor is not None:
            lsm_file = tmp_path / "lsm"
            lsm_file.write_text("capability,landlock,lockdown,yama,bpf"
                                + (",apparmor\n" if apparmor else "\n"))
        r = subprocess.run([str(harness), ":".join(map(str, confs)) if confs else "-",
                            str(lsm_file), *clients],
                           capture_output=True, text=True, timeout=30,
                           cwd=tmp_path, env={"ASAN_OPTIONS": "detect_leaks=1"})
        assert r.returncode == 0, r.stdout + r.stderr
        return r.stdout.splitlines()
    return run


def conf(mode, allow="plinius.phosh;plinius.stevia;"):
    return f"[Privileged]\nmode={mode}\nallow={allow}\n"


def label(text):
    return urllib.parse.quote(text, safe="")


def plain(out):
    """The harness's own lines: the mode, then what each client saw and bound"""
    return [l for l in out if not l.startswith("LOG ")]


def logs(out):
    return [l for l in out if l.startswith("LOG ")]


def binds(out):
    return [re.sub(r"exe \S+harness", "exe HARNESS", l) for l in out
            if "binds" in l and l.startswith("LOG message")]


ALL = "client 1 sees wl_harness_plain " + " ".join(PRIVILEGED)
NONE = "client 1 sees wl_harness_plain"


# Labels: what SO_PEERSEC gives for a socket


@pytest.mark.parametrize("raw, allowed", [
    ("plinius.stevia (enforce)", True),
    ("plinius.stevia (enforce)\0", True),               # the kernel counts the NUL
    ("plinius.stevia (complain)\0", True),              # the profile counts, not its mode
    ("plinius.stevia\n", True),                         # a label without mode
    ("plinius.stevia (enforce) (enforce)\0", False),    # only the last mode is cut off
    ("plinius.stevia2 (enforce)\0", False),
    ("unconfined\0", False),
    ("plinius.stevia//&other (enforce)\0", False),      # a stack is not the profile itself
])
def test_the_profile_name_decides(run, raw, allowed):
    out = run(label(raw), conf=conf("enforce"))
    assert plain(out)[1] == (ALL if allowed else NONE)


def test_unconfined_is_logged_with_pid_program_and_label(run):
    out = run(label("unconfined\0"), conf=conf("log"))
    assert plain(out)[1] == ALL
    lines = binds(out)
    assert len(lines) == 3                              # once per global, not per bind
    for name, line in zip(PRIVILEGED, lines):
        assert re.fullmatch(rf"LOG message phoc-privileged: Client not on the list binds {name}: "
                            r"pid \d+, exe HARNESS, label unconfined", line), line
    assert plain(out)[-2:] == ["client 1 bound 6", "client 1 label read 1 times"]


def test_a_long_label_is_read_in_a_second_try(run):
    profile = "plinius." + "x" * 300
    out = run(label(profile + " (enforce)\0"), conf=conf("enforce", allow=profile))
    assert plain(out)[1] == ALL
    assert plain(out)[-1] == "client 1 label read 2 times"
    out = run(label("y" * 300 + " (enforce)\0"), conf=conf("log"))
    assert binds(out)[0].endswith("label " + "y" * 300 + " (enforce)")


@pytest.mark.parametrize("raw", ["!ENOPROTOOPT", label(""), label("\0"), label(" \n\0")])
def test_an_unreadable_label_is_only_logged_even_in_enforce(run, raw):
    out = run(raw, conf=conf("enforce"))
    assert plain(out)[1] == ALL
    assert [l.rsplit(", ", 1)[1] for l in binds(out)] == ["label (unreadable)"] * 3


# The decision table


def test_log_lets_everyone_bind_and_lists_only_those_not_on_the_list(run):
    out = run(label("plinius.phosh (enforce)\0"), label("unconfined\0"),
              label("plinius.stevia (enforce)\0"), conf=conf("log"))
    assert "client 1 sees wl_harness_plain " + " ".join(PRIVILEGED) in out
    assert "client 2 sees wl_harness_plain " + " ".join(PRIVILEGED) in out
    assert "client 3 sees wl_harness_plain " + " ".join(PRIVILEGED) in out
    assert len(binds(out)) == 3
    assert all(l.endswith("label unconfined") for l in binds(out))


def test_enforce_hides_them_from_clients_not_on_the_list(run):
    out = run(label("plinius.phosh (enforce)\0"), label("org.example.app (enforce)\0"),
              label("unconfined\0") + "+force", conf=conf("enforce"))
    assert "client 1 sees wl_harness_plain " + " ".join(PRIVILEGED) in out
    assert "client 2 sees wl_harness_plain" in out
    assert "client 3 sees wl_harness_plain" in out
    # Hidden means not bindable either: phoc's filter is asked again on bind
    assert "client 3 bound 0, then a protocol error" in out
    assert binds(out) == []
    hidden = [l for l in logs(out) if "hidden" in l]
    assert len(hidden) == 2                              # once per client, at debug level
    assert hidden[0].startswith("LOG debug phoc-privileged: Privileged globals hidden from pid ")
    assert hidden[0].endswith("label org.example.app (enforce)")


def test_off_is_phoc_as_before(run):
    out = run(label("unconfined\0"), "!ENOPROTOOPT", conf=conf("off"))
    assert plain(out)[0] == "mode 0 apparmor 1"
    assert "client 1 sees wl_harness_plain " + " ".join(PRIVILEGED) in out
    assert logs(out)[1:] == []                           # only the line about the configuration
    assert "client 1 label read 0 times" in out          # nothing is looked up


def test_without_apparmor_enforce_only_logs(run):
    out = run(label("unconfined\0"), conf=conf("enforce"), apparmor=False)
    assert plain(out)[0] == "mode 2 apparmor 0"
    assert "LOG warning phoc-privileged: AppArmor is not active, privileged globals are only " \
           "logged" in out
    assert plain(out)[1] == ALL
    assert len(binds(out)) == 3


def test_an_unreadable_lsm_list_counts_as_without_apparmor(run):
    out = run(label("unconfined\0"), conf=conf("enforce"), apparmor=None)
    assert plain(out)[0] == "mode 2 apparmor 0"


# The session phoc spawned itself


def test_the_session_phoc_spawned_always_passes(run):
    out = run(label("unconfined\0") + "+session", label("unconfined\0"), conf=conf("enforce"))
    assert "client 1 sees wl_harness_plain " + " ".join(PRIVILEGED) in out
    assert "client 2 sees wl_harness_plain" in out
    out = run(label("unconfined\0") + "+session", conf=conf("log"))
    assert binds(out) == []


# The configuration


def test_the_shipped_file_logs_and_lists_the_four_profiles(run):
    out = run(label("plinius.wayvnc (enforce)\0"), label("plinius.screenshot (enforce)\0"),
              label("unconfined\0"), confs=[CONF])
    assert plain(out)[0] == "mode 1 apparmor 1"
    assert f"LOG message phoc-privileged: Privileged globals: mode log from {CONF}, " \
           "4 profiles allowed" in out
    assert len(binds(out)) == 3                          # only client 3
    text = CONF.read_text()
    allow = re.search(r"^allow=(.*)$", text, re.M).group(1)
    assert allow.rstrip(";").split(";") == ["plinius.phosh", "plinius.stevia",
                                            "plinius.wayvnc", "plinius.screenshot"]
    for name in allow.rstrip(";").split(";"):
        assert re.search(rf"^#\s+{re.escape(name)}\s+- \S", text, re.M), name


def test_the_file_in_etc_counts_instead(run, tmp_path):
    etc = tmp_path / "etc.conf"
    etc.write_text(conf("enforce", allow="org.example.app"))
    out = run(label("plinius.phosh (enforce)\0"), confs=[etc, CONF])
    assert plain(out)[0] == "mode 2 apparmor 1"
    assert NONE in out                                    # the shipped list does not add up


@pytest.mark.parametrize("content", [None, "not a key file", "[Privileged\n"])
def test_a_missing_or_broken_file_leaves_the_next_one(run, tmp_path, content):
    etc = tmp_path / "etc.conf"
    if content is not None:
        etc.write_text(content)
    out = run(label("unconfined\0"), confs=[etc, CONF])
    assert plain(out)[0] == "mode 1 apparmor 1"
    warnings = [l for l in out if l.startswith("LOG warning")]
    assert len(warnings) == (0 if content is None else 1)
    if content:
        assert warnings[0].startswith(f"LOG warning phoc-privileged: Ignoring {etc}: ")


@pytest.mark.parametrize("text, mode, warn", [
    ("[Privileged]\nmode = enforce \n", 2, False),
    ("[Privileged]\nmode=off\n", 0, False),
    ("[Privileged]\nmode=strict\n", 1, True),
    ("[Privileged]\n", 1, False),
    ("[Other]\nmode=enforce\n", 1, False),
])
def test_modes(run, text, mode, warn):
    out = run(conf=text)
    assert plain(out)[0] == f"mode {mode} apparmor 1"
    assert any("unknown mode 'strict', using 'log'" in l for l in out) == warn


def test_no_file_at_all_logs_with_an_empty_list(run):
    out = run(label("plinius.phosh (enforce)\0"))
    assert plain(out)[0] == "mode 1 apparmor 1"
    assert len(binds(out)) == 3


def test_list_entries_are_trimmed_and_empty_ones_skipped(run):
    out = run(label("plinius.stevia (enforce)\0"),
              conf="[Privileged]\nmode=enforce\nallow= ; plinius.stevia ;;\n")
    assert plain(out)[1] == ALL
    assert "1 profiles allowed" in "\n".join(out)


# Into phoc


def test_phoc_s_filter_asks_it_after_the_security_context():
    server = "\n".join(added_lines("src/server.c"))
    assert re.search(
        r"if \(phoc_server_is_privileged_protocol \(self, global\)\) \{\n"
        r".*\n    if \(phoc_server_client_has_security_context \(self, client\)\)\n"
        r"      return false;\n\n.*\n"
        r"    return phoc_privileged_clients_filter \(self->privileged_clients, client, global\);",
        server)
    assert "phoc_privileged_clients_set_session_pid (self->privileged_clients, pid);" in server
    assert 'PHOC_SYSCONFDIR "/phoc/plinius-privileged.conf",\n  PHOC_PKGDATADIR ' \
           '"/plinius-privileged.conf",' in server
    assert '"/sys/kernel/security/lsm"' in server
    # The output capture source joins phoc's privileged globals (with image-copy-capture)
    assert "    global == self->ext_output_image_capture_source_manager_v1->global;" in server
    assert "  'privileged-clients.c'," in added_lines("src/meson.build")


def test_pkgbuild_applies_it_after_0051_and_installs_the_file():
    pkgbuild = (PHOC / "PKGBUILD").read_text()
    applied = re.findall(r'patch -d phoc -Np1 -i "\$srcdir/(\d{4})-', pkgbuild)
    assert applied[applied.index("0051") + 1] == "0052"
    assert pkgbuild.count(PATCH.name) == 2
    assert "plinius-privileged.conf" in re.search(r"^source=\((.*?)^\)", pkgbuild,
                                                  re.M | re.S).group(1)
    assert 'install -Dm644 plinius-privileged.conf "$pkgdir/usr/share/phoc/' \
           'plinius-privileged.conf"' in pkgbuild
    assert int(re.search(r"^pkgrel=(\d+)$", pkgbuild, re.M).group(1)) >= 24
    assert "Co-Authored-By" in PATCH.read_text()


@pytest.fixture(scope="module")
def prepared(tmp_path_factory):
    work = tmp_path_factory.mktemp("phoc-privileged-prepare")
    try:
        r = run_prepare("phoc-plinius", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src" / "phoc"


def test_the_prepared_tree_has_the_filter(prepared):
    assert (prepared / "src" / "privileged-clients.c").read_text() == \
        new_file("src/privileged-clients.c")
    assert "phoc_privileged_clients_filter" in (prepared / "src" / "server.c").read_text()
    assert "config_h.set_quoted('PHOC_SYSCONFDIR'" in (prepared / "meson.build").read_text()

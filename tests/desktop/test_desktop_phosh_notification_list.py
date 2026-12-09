# phosh-plinius 0143: Phosh's notification list on org.plinius.Notifications1 for the voice assistant
# ("Gibt's was Neues?"). plinius_reader_allowed() runs here as it is in the patch, compiled against GLib
# with /proc/PID/cgroup moved to tmp_path (a pidfd's fdinfo stays the real one); the rest is checked in
# the patch text.

import os
import subprocess

import pytest

from conftest import PKG, compile_c

PHOSH_PATCH = next((PKG / "phosh-plinius").glob("0143-notify-manager-*.patch"))

HARNESS = r"""
#define _GNU_SOURCE
#include <glib.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/syscall.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>

@CODE@

/* pid UID PID: the caller by its pid; fork UID CGROUP: a child with CGROUP as its cgroup file,
 * by its pidfd (a wrong pid besides), then once more after it is gone and reaped; fd UID N: an fd
 * that is no pidfd */
int
main (int argc, char **argv)
{
  uid_t uid = (uid_t) strtoul (argv[2], NULL, 10);

  if (g_str_equal (argv[1], "pid")) {
    printf ("%d\n", plinius_reader_allowed ((pid_t) atoi (argv[3]), -1, uid));
  } else if (g_str_equal (argv[1], "fd")) {
    printf ("%d\n", plinius_reader_allowed (0, atoi (argv[3]), uid));
  } else {
    pid_t child = fork ();
    g_autofree char *dir = NULL;
    g_autofree char *file = NULL;
    int pidfd;

    if (child == 0) {
      pause ();
      _exit (0);
    }
    pidfd = (int) syscall (SYS_pidfd_open, child, 0);
    if (pidfd < 0)
      return 2;
    dir = g_strdup_printf ("%s/%d", g_getenv ("FAKE_PROC"), (int) child);
    file = g_build_filename (dir, "cgroup", NULL);
    g_mkdir_with_parents (dir, 0700);
    g_file_set_contents (file, argv[3], -1, NULL);
    printf ("%d\n", plinius_reader_allowed (getpid (), pidfd, uid));
    kill (child, SIGKILL);
    waitpid (child, NULL, 0);
    /* The cgroup file of the pid still says the assistant: the pidfd's process is gone */
    printf ("%d\n", plinius_reader_allowed (child, pidfd, uid));
  }
  return 0;
}
"""


def patch_added():
    text = PHOSH_PATCH.read_text()
    return "\n".join(line[1:] for line in text.splitlines() if line.startswith("+") and not line.startswith("+++"))


@pytest.fixture(scope="module")
def harness(tmp_path_factory):
    added = patch_added()
    start = added.index("#define PLINIUS_NOTIFICATIONS_READER")
    end = added.index("/**\n * plinius_notifications_list:")
    code = added[start:end]
    assert code.count('"/proc/%d/cgroup", (int) pid') == 1
    code = code.replace('"/proc/%d/cgroup", (int) pid', '"%s/%d/cgroup", g_getenv ("FAKE_PROC"), (int) pid')
    build = tmp_path_factory.mktemp("reader")
    (build / "harness.c").write_text(HARNESS.replace("@CODE@", code))
    program = compile_c(build / "harness", [build / "harness.c"], pkgs=["glib-2.0"])
    proc = tmp_path_factory.mktemp("proc")
    count = iter(range(1, 1000))

    def run(*args):
        r = subprocess.run([str(program), *map(str, args)], capture_output=True, text=True, check=True,
                           env={"FAKE_PROC": str(proc)})
        return [line == "1" for line in r.stdout.split()]

    def by_pid(cgroup, uid=None):
        pid = next(count)
        if cgroup is not None:
            (proc / str(pid)).mkdir()
            (proc / str(pid) / "cgroup").write_text(cgroup)
        return run("pid", os.getuid() if uid is None else uid, pid)[0]

    by_pid.run = run
    return by_pid


UID = os.getuid()


def unit_cgroup(uid=UID, unit="plinius-ai-assistant.service", slice_="app.slice"):
    return f"0::/user.slice/user-{uid}.slice/user@{uid}.service/{slice_}/{unit}\n"


def test_phosh_lists_only_for_the_assistants_unit(harness):
    assert harness(unit_cgroup())
    assert harness(unit_cgroup() + "1:name=x:/other\n")  # the first line counts


@pytest.mark.parametrize("cgroup", [
    unit_cgroup(unit="plinius-ai-llm.service"),
    unit_cgroup(unit="app-gnome-org.gnome.Console-4711.scope"),
    unit_cgroup(unit="plinius-ai-assistant.service.d"),
    unit_cgroup(unit="xplinius-ai-assistant.service"),
    # The unit's name below another place: the whole path counts, not its last part
    unit_cgroup(unit="app-gnome-x-1.scope/plinius-ai-assistant.service"),
    unit_cgroup(slice_="session.slice"),
    unit_cgroup(uid=UID + 1),
    f"0::/user.slice/user-{UID}.slice/plinius-ai-assistant.service\n",
    "0::/plinius-ai-assistant.service\n",
    "1:name=systemd:/plinius-ai-assistant.service\n",  # not cgroup v2
    "plinius-ai-assistant.service\n",
    "",
    None,  # the process is gone
])
def test_phosh_refuses_everyone_else(harness, cgroup):
    assert not harness(cgroup)


def test_phosh_refuses_another_user(harness):
    # Its own unit of that name, but not Phosh's user
    assert not harness(unit_cgroup(uid=UID + 1), uid=UID + 1)


def test_phosh_refuses_pid_zero(harness):
    # GetConnectionUnixProcessID gave no pid: /proc/0 is never read
    assert "if (pid <= 0)" in patch_added()
    assert not harness.run("pid", UID, 0)[0]


def test_phosh_takes_the_process_from_its_pidfd(harness):
    # The pidfd's process, whatever pid is given besides; once it is gone (its pid free for
    # another process), the same cgroup file no longer counts
    assert harness.run("fork", UID, unit_cgroup()) == [True, False]
    assert harness.run("fork", UID, unit_cgroup(unit="plinius-ai-llm.service")) == [False, False]
    assert harness.run("fork", UID + 1, unit_cgroup(uid=UID + 1)) == [False, False]


def test_phosh_refuses_an_fd_that_is_no_pidfd(harness):
    # No fdinfo with Pid: (stdin's), or no fd at all
    assert harness.run("fd", UID, 0) == [False]
    assert harness.run("fd", UID, 999) == [False]


def test_phosh_asks_the_bus_who_calls():
    added = patch_added()
    # Only the connection that owns the assistant's name
    assert '"GetNameOwner"' in added and '#define PLINIUS_NOTIFICATIONS_READER_NAME "org.plinius.Assistant1"' in added
    assert "g_strcmp0 (owner, sender) != 0" in added
    # Its credentials with the pidfd (dbus-broker's ProcessFD), the fd list received
    assert '"GetConnectionCredentials"' in added and "g_dbus_connection_call_with_unix_fd_list (" in added
    assert 'g_variant_lookup (credentials, "ProcessFD", "h", &index)' in added
    # A pidfd announced but not received is no pid to fall back to
    assert "allowed = pidfd >= 0 && plinius_reader_allowed (0, pidfd, (uid_t) uid);" in added
    assert "GetConnectionUnixProcessID" not in added


def test_phosh_lists_nothing_while_locked_and_no_bodies():
    added = patch_added()
    assert "phosh_shell_get_locked (phosh_shell_get_default ())" in added
    assert "phosh_notification_get_body" not in added
    assert "type='a(sssx)'" in added and '"(a(sssx))"' in added
    # unexported with the manager
    assert "g_dbus_connection_unregister_object (self->plinius_connection, self->plinius_id);" in added


def test_phosh_pkgbuild_applies_0143():
    pkgbuild = (PKG / "phosh-plinius" / "PKGBUILD").read_text()
    assert pkgbuild.count(PHOSH_PATCH.name) == 2
    assert f'patch -d phosh -Np1 -i "$srcdir/{PHOSH_PATCH.name}"' in pkgbuild

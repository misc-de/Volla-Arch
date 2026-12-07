# phosh-plinius 0143: Phosh's notification list on org.plinius.Notifications1 for the voice assistant
# ("Gibt's was Neues?"). plinius_reader_allowed() runs here as it is in the patch, compiled against GLib
# with /proc moved to tmp_path; the rest is checked in the patch text.

import subprocess

import pytest

from conftest import PKG, compile_c

PHOSH_PATCH = next((PKG / "phosh-plinius").glob("0143-notify-manager-*.patch"))

HARNESS = r"""
#include <glib.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/types.h>

@CODE@

int
main (int argc, char **argv)
{
  for (int i = 1; i < argc; i++)
    printf ("%d\n", plinius_reader_allowed ((pid_t) atoi (argv[i])));
  return 0;
}
"""


def patch_added():
    text = PHOSH_PATCH.read_text()
    return "\n".join(line[1:] for line in text.splitlines() if line.startswith("+") and not line.startswith("+++"))


@pytest.fixture(scope="module")
def reader_allowed(tmp_path_factory):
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

    def run(cgroup):
        pid = next(count)
        if cgroup is not None:
            (proc / str(pid)).mkdir()
            (proc / str(pid) / "cgroup").write_text(cgroup)
        r = subprocess.run([str(program), str(pid)], capture_output=True, text=True, check=True,
                           env={"FAKE_PROC": str(proc)})
        return r.stdout.strip() == "1"
    return run


APP = "0::/user.slice/user-32011.slice/user@32011.service/app.slice/"


def test_phosh_lists_only_for_the_assistants_unit(reader_allowed):
    assert reader_allowed(APP + "plinius-ai-assistant.service\n")
    assert reader_allowed(APP + "plinius-ai-assistant.service\n1:name=x:/other\n")  # the first line counts


@pytest.mark.parametrize("cgroup", [
    APP + "plinius-ai-llm.service\n",
    APP + "app-gnome-org.gnome.Console-4711.scope\n",
    APP + "plinius-ai-assistant.service.d\n",
    APP + "xplinius-ai-assistant.service\n",
    "1:name=systemd:/plinius-ai-assistant.service\n",  # not cgroup v2
    "plinius-ai-assistant.service\n",
    "",
    None,  # the process is gone
])
def test_phosh_refuses_everyone_else(reader_allowed, cgroup):
    assert not reader_allowed(cgroup)


def test_phosh_refuses_pid_zero(reader_allowed, tmp_path):
    # GetConnectionUnixProcessID failed: pid stays 0, and /proc/0 is never read
    assert "if (pid <= 0 ||" in patch_added()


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

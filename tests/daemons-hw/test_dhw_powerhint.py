# plinius-powerhint: app starts to the power HAL as Mode::LAUNCH. libgbinder is the scripted
# fakes/gbinder.h, what the daemon sends shows in its log; the users' cgroup tree is a directory
# in tmp, watched by the real inotify. main() runs for real: the harness schedules what happens in
# the tree and at the HAL on the main loop, printing the binder log before each step.

import os
import re

import pytest

from dhw_harness import PKG, build_harness, run, sandboxed_source

SRC = PKG / "plinius-powerhint" / "plinius-powerhint.c"
UNIT = PKG / "plinius-powerhint" / "plinius-powerhint.service"
PKGBUILD = PKG / "plinius-powerhint" / "PKGBUILD"
LAUNCH_MS = 300
LAUNCH_MAX_MS = 1000

HARNESS = r"""
#define _GNU_SOURCE
#include <glib.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/stat.h>
#include <unistd.h>
#include <gbinder.h>

static GBinderRemoteObjectNotifyFunc death_fn;
static gulong my_add_death(GBinderRemoteObject *o, GBinderRemoteObjectNotifyFunc fn, void *user)
{
	death_fn = fn;
	fake_gb_logf("death-handler\n");
	return 7;
}
#define gbinder_remote_object_add_death_handler my_add_death
static void my_remove_handler(GBinderRemoteObject *o, gulong id)
{
	fake_gb_logf("remove-death-handler %lu\n", id);
}
#define gbinder_remote_object_remove_handler my_remove_handler
static GBinderClient *my_client_new(GBinderRemoteObject *o, const char *iface)
{
	fake_gb_logf("client %s\n", iface);
	return gbinder_client_new(o, iface);
}
#define gbinder_client_new my_client_new
static gboolean no_binder;
static GBinderServiceManager *my_sm_new(const char *dev)
{
	return no_binder ? NULL : gbinder_servicemanager_new(dev);
}
#define gbinder_servicemanager_new my_sm_new
static gboolean no_reply;
static GBinderRemoteReply *my_transact(GBinderClient *c, guint32 code, GBinderLocalRequest *req, int *status)
{
	GBinderRemoteReply *r = gbinder_client_transact_sync_reply(c, code, req, status);
	return no_reply ? NULL : r;
}

#define main real_main
#define gbinder_client_transact_sync_reply my_transact
#include "plinius-powerhint.c"
#undef gbinder_client_transact_sync_reply
#undef main

static void flush_log(void)
{
	if (fake_gb_log && fake_gb_log->len) {
		printf("gb=%s\n", g_strdelimit(fake_gb_log->str, "\n", ';'));
		g_string_truncate(fake_gb_log, 0);
	} else {
		printf("gb=\n");
	}
	fflush(stdout);
}

/* One step: cmd|arg at a time after the start */
static gboolean step(gpointer data)
{
	char **a = data;
	flush_log();
	if (!strcmp(a[1], "mkdir")) {
		printf("mkdir %s %d\n", a[2], g_mkdir_with_parents(a[2], 0755));
	} else if (!strcmp(a[1], "rmdir")) {
		printf("rmdir %s %d\n", a[2], rmdir(a[2]));
	} else if (!strcmp(a[1], "status")) {
		fake_gb_status = atoi(a[2]);
	} else if (!strcmp(a[1], "noservice")) {
		fake_gb_no_service = atoi(a[2]);
	} else if (!strcmp(a[1], "nobinder")) {
		no_binder = atoi(a[2]);
	} else if (!strcmp(a[1], "noreply")) {
		no_reply = atoi(a[2]);
	} else if (!strcmp(a[1], "die")) {
		death_fn(NULL, NULL);
	} else if (!strcmp(a[1], "watches")) {
		printf("watches %u\n", g_hash_table_size(self.watches));
	} else if (!strcmp(a[1], "quit")) {
		raise(SIGTERM);
	}
	fflush(stdout);
	return G_SOURCE_REMOVE;
}

int main(int argc, char **argv)
{
	/* ms|cmd|arg ... */
	for (int i = 1; i < argc; i++) {
		char **a = g_strsplit(argv[i], "|", 3);
		g_timeout_add(atoi(a[0]), step, a);
	}
	int rc = real_main(1, argv);
	printf("rc=%d\n", rc);
	flush_log();
	return 0;
}
"""


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    d = tmp_path_factory.mktemp("powerhint")
    sandboxed_source(SRC, d, [("/sys/fs/cgroup/user.slice", d / "cg" / "user.slice")],
                     allow=("/dev/binder",))
    exe = build_harness(d, "powerhint", HARNESS,
                        flags=[f"-DLAUNCH_MS={LAUNCH_MS}", f"-DLAUNCH_MAX_MS={LAUNCH_MAX_MS}"])
    return d, exe


@pytest.fixture
def tree(built):
    """The users' cgroups as on the phone: one user, their manager, an app already running"""
    import shutil
    d, _ = built
    shutil.rmtree(d / "cg", ignore_errors=True)
    apps = d / "cg/user.slice/user-32011.slice/user@32011.service/app.slice"
    (apps / "app-gnome-plinius\\x2dudfps-5524.scope").mkdir(parents=True)
    (apps.parent / "init.scope").mkdir()
    (d / "cg/user.slice/user-32011.slice/session-1.scope").mkdir()
    return d


APPS = "cg/user.slice/user-32011.slice/user@32011.service/app.slice"
LAUNCH_ON = "request;i32 5;i32 1;tx 1;"
LAUNCH_OFF = "request;i32 5;i32 0;tx 1;"


def daemon(built, *steps):
    d, exe = built
    out = run(exe, *[f"{t}|{c}" for t, c in steps], cwd=d, timeout=30).stdout
    return out.splitlines()


def gb(lines):
    """The binder log before each step and at the end: logs[k] is what happened before step k"""
    return [line[3:] for line in lines if line.startswith("gb=")]


def test_an_app_start_turns_launch_on_and_off_after_the_time(built, tree):
    lines = daemon(built, (100, f"mkdir|{APPS}/app-gnome-org.gnome.Calculator-900.scope"),
                   (100 + LAUNCH_MS // 2, "watches|"), (100 + LAUNCH_MS + 150, "quit|"))
    logs = gb(lines)
    # Nothing at the start: the app running already is no start
    assert logs[0] == ""
    # Looked up at the first start, then LAUNCH on; off after LAUNCH_MS
    assert logs[1] == ("servicemanager /dev/binder;get-service android.hardware.power.IPower/default;"
                       "client android.hardware.power.IPower;death-handler;" + LAUNCH_ON)
    assert logs[2] == LAUNCH_OFF
    # The users, the user, the manager, its app.slice
    assert "watches 4" in lines
    # At the end the HAL is let go
    assert lines[-2] == "rc=0" and logs[-1] == "remove-death-handler 7;"


@pytest.mark.parametrize("name,starts", [
    ("app-gnome-firefox-1200.scope", True),
    ("app-dbus\\x2d:1.2\\x2dorg.gnome.Contacts.slice", True),
    ("app-flatpak-org.gnome.Maps-77.scope", True),
    ("dbus-:1.2-org.gnome.Contacts@0.service", False),
    ("app-gnome-firefox-1200.mount", False),
    ("background.slice", False),
])
def test_what_counts_as_an_app_start(built, tree, name, starts):
    logs = gb(daemon(built, (100, f"mkdir|{APPS}/{name}"), (100 + LAUNCH_MS + 150, "quit|")))
    assert (LAUNCH_ON in logs[1]) == starts


def test_starts_in_a_row_keep_it_on_until_the_last_one_is_old(built, tree):
    t = [100, 100 + LAUNCH_MS // 2, 100 + LAUNCH_MS]
    lines = daemon(built, *[(x, f"mkdir|{APPS}/app-gnome-a{i}-{i}.scope") for i, x in enumerate(t)],
                   (t[-1] + LAUNCH_MS - 120, "watches|"), (t[-1] + LAUNCH_MS + 150, "quit|"))
    logs = gb(lines)
    assert logs[1].endswith(LAUNCH_ON)
    # Still on after the second and third start, and LAUNCH_MS after the first; off after the last
    assert logs[2:4] == ["", ""]
    assert logs[4] == LAUNCH_OFF


def test_starts_in_a_loop_end_at_the_limit_and_are_ignored_as_long_again(built, tree):
    every = LAUNCH_MS // 3
    times = list(range(100, 100 + LAUNCH_MAX_MS + 2 * every, every))
    steps = [(x, f"mkdir|{APPS}/app-gnome-loop-{x}.scope") for x in times]
    # Off at the limit (100 + LAUNCH_MAX_MS), starts ignored for LAUNCH_MAX_MS, then taken again
    quiet_end = 100 + 2 * LAUNCH_MAX_MS
    steps += [(quiet_end - 100, f"mkdir|{APPS}/app-gnome-ignored-1.scope"),
              (quiet_end + 100, f"mkdir|{APPS}/app-gnome-again-1.scope"), (quiet_end + LAUNCH_MS + 250, "quit|")]
    logs = "".join(gb(daemon(built, *steps)))
    # On once, off at the limit, on again only after the quiet time
    assert logs.count(LAUNCH_ON) == 2 and logs.count(LAUNCH_OFF) == 2
    assert logs.index(LAUNCH_OFF) < logs.rindex(LAUNCH_ON)


def test_a_user_who_logs_in_later_is_watched_down_to_their_apps(built, tree):
    user = "cg/user.slice/user-1000.slice"
    lines = daemon(built, (100, f"mkdir|{user}"), (150, f"mkdir|{user}/user@1000.service"),
                   (200, f"mkdir|{user}/user@1000.service/app.slice"),
                   (250, f"mkdir|{user}/user@1000.service/app.slice/app-gnome-x-1.scope"),
                   (300, "watches|"), (250 + LAUNCH_MS + 150, "quit|"))
    assert "watches 7" in lines
    assert LAUNCH_ON in "".join(gb(lines))


def test_a_manager_that_comes_with_its_app_slice_at_once(built, tree):
    # Created before the watch on it: the scan finds the app.slice (and starts nothing for apps)
    user = "cg/user.slice/user-1000.slice"
    lines = daemon(built, (100, f"mkdir|{user}/user@1000.service/app.slice/app-gnome-y-1.scope"),
                   (200, "watches|"), (300, f"mkdir|{user}/user@1000.service/app.slice/app-gnome-z-2.scope"),
                   (300 + LAUNCH_MS + 150, "quit|"))
    assert "watches 7" in lines
    assert "".join(gb(lines)).count(LAUNCH_ON) == 1


def test_a_user_who_logs_out_is_forgotten(built, tree):
    user = "cg/user.slice/user-1000.slice"
    lines = daemon(built, (100, f"mkdir|{user}/other.slice"), (150, "watches|"),
                   (200, f"rmdir|{user}/other.slice"), (220, f"rmdir|{user}"), (300, "watches|"),
                   (350, "quit|"))
    assert lines.count("watches 5") == 1 and lines.count("watches 4") == 1


def test_without_the_hal_nothing_is_sent_and_the_next_start_looks_again(built, tree):
    logs = gb(daemon(built, (50, "noservice|1"), (100, f"mkdir|{APPS}/app-gnome-a-1.scope"),
                     (100 + LAUNCH_MS + 100, "noservice|0"),
                     (100 + LAUNCH_MS + 150, f"mkdir|{APPS}/app-gnome-b-2.scope"),
                     (100 + 2 * LAUNCH_MS + 300, "quit|")))
    joined = "".join(logs)
    # Looked up at each start; the first one's end has nothing to turn off
    assert joined.count("get-service") == 2
    assert joined.count(LAUNCH_ON) == 1 and joined.count(LAUNCH_OFF) == 1


def test_without_binder_nothing_is_sent(built, tree):
    logs = gb(daemon(built, (50, "nobinder|1"), (100, f"mkdir|{APPS}/app-gnome-a-1.scope"),
                     (100 + LAUNCH_MS + 150, "quit|")))
    assert "tx" not in "".join(logs)


def test_a_call_that_fails_drops_the_hal(built, tree):
    logs = gb(daemon(built, (50, "status|-32"), (100, f"mkdir|{APPS}/app-gnome-a-1.scope"),
                     (150, "status|0"), (200, f"mkdir|{APPS}/app-gnome-b-2.scope"),
                     (200 + LAUNCH_MS + 150, "quit|")))
    lookup = ("get-service android.hardware.power.IPower/default;client android.hardware.power.IPower;"
              "death-handler;")
    # Failed: dropped (death handler off), looked up again at the next start, on and off again
    assert logs[2] == "servicemanager /dev/binder;" + lookup + LAUNCH_ON + "remove-death-handler 7;"
    assert logs[4] == lookup + LAUNCH_ON + LAUNCH_OFF


def test_a_reply_that_never_comes_is_fine(built, tree):
    logs = gb(daemon(built, (50, "noreply|1"), (100, f"mkdir|{APPS}/app-gnome-a-1.scope"),
                     (100 + LAUNCH_MS + 150, "quit|")))
    assert logs[2].endswith(LAUNCH_ON + LAUNCH_OFF)


def test_a_hal_that_dies_starts_over(built, tree):
    logs = gb(daemon(built, (100, f"mkdir|{APPS}/app-gnome-a-1.scope"), (130, "die|"),
                     (100 + LAUNCH_MS + 100, f"mkdir|{APPS}/app-gnome-b-2.scope"),
                     (100 + 2 * LAUNCH_MS + 300, "quit|")))
    # Died while on: the new HAL has it off, so the end sends nothing; the next start looks it up
    assert logs[2] == "remove-death-handler 7;"
    assert logs[3].startswith("get-service") and logs[3].endswith(LAUNCH_ON + LAUNCH_OFF)


def test_quitting_while_on_leaves_it_off(built, tree):
    lines = daemon(built, (100, f"mkdir|{APPS}/app-gnome-a-1.scope"), (130, "quit|"))
    assert lines[-2] == "rc=0"
    assert gb(lines)[-1] == LAUNCH_OFF + "remove-death-handler 7;"


def test_without_the_cgroup_tree_it_does_not_start(built):
    import shutil
    d, _ = built
    shutil.rmtree(d / "cg", ignore_errors=True)
    lines = daemon(built)
    assert lines[0] == "rc=1"


def test_the_unit_runs_without_root_and_reaches_only_binder():
    unit = UNIT.read_text()
    assert "DynamicUser=yes" in unit and "CapabilityBoundingSet=\n" in unit
    assert re.findall(r"^DeviceAllow=(.*)$", unit, re.M) == ["/dev/binder rw"]
    assert "PrivateNetwork=yes" in unit and "ProtectControlGroups=yes" in unit
    assert "ExecStart=/usr/lib/plinius-powerhint/plinius-powerhint\n" in unit
    pkgbuild = PKGBUILD.read_text()
    assert 'install -Dm755 plinius-powerhint -t "$pkgdir/usr/lib/plinius-powerhint"' in pkgbuild
    assert "multi-user.target.wants" in pkgbuild


def test_the_mode_is_the_one_the_vendor_has_a_scenario_for():
    src = SRC.read_text()
    # android.hardware.power Mode::LAUNCH = 5, IPower.setMode the first method
    assert "#define MODE_LAUNCH    5" in src and "#define POWER_SET_MODE 1" in src
    assert '#define POWER_INSTANCE POWER_IFACE "/default"' in src

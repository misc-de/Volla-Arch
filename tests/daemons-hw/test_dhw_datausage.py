# plinius-datausage and plinius-datausage-notify on a scripted D-Bus (the fake bus of the satellite
# tests): NetworkManager with a modem device carrying mobile data, ModemManager naming its SIM, the
# interface counters as files in tmp, the wall clock and the monotonic clock set by the test.
# Checked are the totals per SIM and billing period, what goes to disk, the calls that pause and
# resume mobile data, the Alert signal, the methods and who may call them, and the notifications
# the session part shows for an alert.

import hashlib
import os
import shutil

import pytest

from dhw_harness import PKG, build_harness, run, sandboxed_source
from test_dhw_satellite_bus import FAKEBUS, HARNESS_MAIN

DU = PKG / "plinius-datausage"

# Real GLib keeps a source that returns G_SOURCE_CONTINUE; the shared fake fires every timer once
FAKEBUS_REPEATING = FAKEBUS.replace("\t\tt->fn(t->data);\n",
                                    "\t\tif (t->fn(t->data))\n\t\t\tg_array_append_val(timers, *t);\n")
assert FAKEBUS_REPEATING != FAKEBUS

DAEMON = FAKEBUS_REPEATING + r"""
static const GDBusInterfaceVTable *vtable_registered;
static guint fake_register(GDBusConnection *c, const char *path, GDBusInterfaceInfo *info,
			   const GDBusInterfaceVTable *vt, gpointer data, GDestroyNotify free_data, GError **error)
{
	printf("register %s %s", path, info->name);
	for (GDBusMethodInfo **m = info->methods; m && *m; m++)
		printf(" method:%s", (*m)->name);
	for (GDBusSignalInfo **s = info->signals; s && *s; s++)
		printf(" signal:%s", (*s)->name);
	printf("\n");
	vtable_registered = vt;
	return 1;
}
#define g_dbus_connection_register_object fake_register

static GBusNameAppearedCallback nm_appeared;
static GBusNameVanishedCallback nm_vanished;
static guint fake_watch(GDBusConnection *c, const char *name, GBusNameWatcherFlags flags,
			GBusNameAppearedCallback appeared, GBusNameVanishedCallback vanished, gpointer data,
			GDestroyNotify free_data)
{
	printf("watch %s\n", name);
	nm_appeared = appeared;
	nm_vanished = vanished;
	return 1;
}
#define g_bus_watch_name_on_connection fake_watch
static GBusNameLostCallback name_lost;
static guint fake_own(GDBusConnection *c, const char *name, GBusNameOwnerFlags flags, GBusNameAcquiredCallback acq,
		      GBusNameLostCallback lost, gpointer data, GDestroyNotify free_data)
{
	printf("own %s\n", name);
	name_lost = lost;
	return 1;
}
#define g_bus_own_name_on_connection fake_own

/* The clocks the daemon reads, set by the test in seconds */
static gint64 fake_real = 1800000000;
static gint64 fake_mono = 1000;
#define g_get_real_time() (fake_real * G_USEC_PER_SEC)
#define g_get_monotonic_time() (fake_mono * G_USEC_PER_SEC)

/* ---- libbpf: an object with two programs and the maps "mobile" and "usage" in memory;
 * FAKE_BPF_FAIL names what fails: open, load, maps, attach, update ---- */
#include <errno.h>
#include <bpf/bpf.h>
#include <bpf/libbpf.h>
#define FD_MOBILE 9001
#define FD_USAGE 9002
static GHashTable *fake_mobile; /* guint32 -> 1 */
static GHashTable *fake_usage;	/* guint64 -> guint64[2] */
static int fake_obj, fake_progs[2];
static gboolean bpf_fails(const char *what)
{
	const char *f = getenv("FAKE_BPF_FAIL");
	g_auto(GStrv) parts = f ? g_strsplit(f, ",", -1) : NULL;
	return parts && g_strv_contains((const char *const *)parts, what);
}
static struct bpf_object *fake_open_file(const char *path, const struct bpf_object_open_opts *opts)
{
	printf("bpf open %s\n", g_str_has_suffix(path, "/usr/lib/plinius-datausage/datausage.bpf.o") ? "bpf.o" : path);
	if (bpf_fails("open")) {
		errno = ENOENT;
		return NULL;
	}
	fake_mobile = g_hash_table_new_full(g_int_hash, g_int_equal, g_free, NULL);
	fake_usage = g_hash_table_new_full(g_int64_hash, g_int64_equal, g_free, g_free);
	return (struct bpf_object *)&fake_obj;
}
static int fake_load(struct bpf_object *o)
{
	return bpf_fails("load") ? -EINVAL : 0;
}
static int fake_find_map(const struct bpf_object *o, const char *name)
{
	if (bpf_fails("maps"))
		return -ENOENT;
	return !strcmp(name, "mobile") ? FD_MOBILE : !strcmp(name, "usage") ? FD_USAGE : -ENOENT;
}
static struct bpf_program *fake_next_program(const struct bpf_object *o, struct bpf_program *p)
{
	if (!p)
		return (struct bpf_program *)&fake_progs[0];
	return (int *)p == &fake_progs[0] ? (struct bpf_program *)&fake_progs[1] : NULL;
}
static const char *fake_program_name(const struct bpf_program *p)
{
	return (const int *)p == &fake_progs[0] ? "datausage_in" : "datausage_out";
}
static struct bpf_link *fake_attach_cgroup(const struct bpf_program *p, int fd)
{
	if (bpf_fails("attach")) {
		errno = EPERM;
		return NULL;
	}
	printf("bpf attach %s\n", fake_program_name(p));
	return (struct bpf_link *)g_strdup(fake_program_name(p));
}
static int fake_link_destroy(struct bpf_link *l)
{
	printf("bpf detach %s\n", (char *)l);
	g_free(l);
	return 0;
}
static void fake_object_close(struct bpf_object *o)
{
	printf("bpf close\n");
	g_clear_pointer(&fake_mobile, g_hash_table_destroy);
	g_clear_pointer(&fake_usage, g_hash_table_destroy);
}
static gint cmp_u64(gconstpointer a, gconstpointer b)
{
	guint64 x = **(guint64 *const *)a, y = **(guint64 *const *)b;
	return x < y ? -1 : x > y;
}
static int fake_next_key(int fd, const void *key, void *next)
{
	GHashTable *t = fd == FD_MOBILE ? fake_mobile : fake_usage;
	g_autoptr(GPtrArray) keys = g_hash_table_get_keys_as_ptr_array(t);
	guint64 k = 0, cur;

	if (key)
		k = fd == FD_MOBILE ? *(const guint32 *)key : *(const guint64 *)key;
	if (fd == FD_MOBILE) {
		/* the mobile map has 32-bit keys: compare through a copy */
		for (guint i = 0; i < keys->len; i++) {
			cur = *(guint32 *)keys->pdata[i];
			if (!key || cur > k) {
				guint64 best = cur;
				for (guint j = 0; j < keys->len; j++) {
					guint64 c = *(guint32 *)keys->pdata[j];
					if ((!key || c > k) && c < best)
						best = c;
				}
				*(guint32 *)next = best;
				return 0;
			}
		}
		errno = ENOENT;
		return -ENOENT;
	}
	g_ptr_array_sort(keys, cmp_u64);
	for (guint i = 0; i < keys->len; i++)
		if (!key || *(guint64 *)keys->pdata[i] > k) {
			*(guint64 *)next = *(guint64 *)keys->pdata[i];
			return 0;
		}
	errno = ENOENT;
	return -ENOENT;
}
static int fake_lookup(int fd, const void *key, void *value)
{
	guint64 *v = g_hash_table_lookup(fake_usage, key);
	if (!v || getenv("FAKE_BPF_LOOKUP_FAIL"))
		return -ENOENT;
	memcpy(value, v, 2 * sizeof(guint64));
	return 0;
}
static int fake_update(int fd, const void *key, const void *value, __u64 flags)
{
	if (bpf_fails("update")) {
		errno = E2BIG;
		return -E2BIG;
	}
	printf("bpf mobile+ %u\n", *(const guint32 *)key);
	g_hash_table_replace(fake_mobile, g_memdup2(key, sizeof(guint32)), GINT_TO_POINTER(1));
	return 0;
}
static int fake_delete(int fd, const void *key)
{
	if (fd == FD_MOBILE) {
		printf("bpf mobile- %u\n", *(const guint32 *)key);
		g_hash_table_remove(fake_mobile, key);
	} else {
		printf("bpf usage- %" G_GUINT64_FORMAT "\n", *(const guint64 *)key);
		g_hash_table_remove(fake_usage, key);
	}
	return 0;
}
#define bpf_object__open_file fake_open_file
#define bpf_object__load fake_load
#define bpf_object__find_map_fd_by_name fake_find_map
#define bpf_object__next_program fake_next_program
#define bpf_program__name fake_program_name
#define bpf_program__attach_cgroup fake_attach_cgroup
#define bpf_link__destroy fake_link_destroy
#define bpf_object__close fake_object_close
#define bpf_map_get_next_key fake_next_key
#define bpf_map_lookup_elem fake_lookup
#define bpf_map_update_elem fake_update
#define bpf_map_delete_elem fake_delete

/* An Alert that cannot be sent (FAKE_EMIT_FAIL) */
static gboolean fake_emit_or_fail(GDBusConnection *c, const char *dest, const char *path, const char *iface,
				  const char *name, GVariant *params, GError **error)
{
	if (getenv("FAKE_EMIT_FAIL")) {
		g_variant_unref(g_variant_ref_sink(params));
		g_set_error(error, G_IO_ERROR, G_IO_ERROR_CLOSED, "fake: bus closed");
		return FALSE;
	}
	return fake_emit_signal(c, dest, path, iface, name, params, error);
}
#undef g_dbus_connection_emit_signal
#define g_dbus_connection_emit_signal fake_emit_or_fail

#define main real_main
#include "plinius-datausage.c"
#undef main
""" + HARNESS_MAIN + r"""
static gint sim_cmp(gconstpointer a, gconstpointer b)
{
	return strcmp(*(const char **)a, *(const char **)b);
}

static gboolean command(char **a)
{
	if (!strcmp(a[0], "reply")) {
		set_response(a[1], a[2]);
	} else if (!strcmp(a[0], "nm-up")) {
		nm_appeared(NULL, NM, ":1.3", NULL);
	} else if (!strcmp(a[0], "nm-down")) {
		nm_vanished(NULL, NM, NULL);
	} else if (!strcmp(a[0], "devstate")) {
		/* devstate|device: NetworkManager says a device changed its state */
		deliver(NM, a[1], NM_DEVICE, "StateChanged", "(uint32 100, uint32 0, uint32 0)");
	} else if (!strcmp(a[0], "fire")) {
		fire_timers(a[1] ? atoi(a[1]) : 0);
	} else if (!strcmp(a[0], "counters")) {
		/* counters|iface|rx|tx: the interface's counters in sysfs */
		g_autofree char *dir = g_build_filename(SYS_NET, a[1], "statistics", NULL);
		g_autofree char *rx = g_build_filename(dir, "rx_bytes", NULL), *tx = g_build_filename(dir, "tx_bytes", NULL);
		g_mkdir_with_parents(dir, 0755);
		g_file_set_contents(rx, a[2], -1, NULL);
		g_file_set_contents(tx, a[3], -1, NULL);
	} else if (!strcmp(a[0], "usage")) {
		/* usage|cgroup id|rx|tx: what the BPF programs counted for a cgroup */
		guint64 id = g_ascii_strtoull(a[1], NULL, 10), *v = g_new(guint64, 2);
		v[0] = g_ascii_strtoull(a[2], NULL, 10);
		v[1] = g_ascii_strtoull(a[3], NULL, 10);
		g_hash_table_replace(fake_usage, g_memdup2(&id, sizeof id), v);
	} else if (!strcmp(a[0], "usage-gone")) {
		/* usage-gone|cgroup id: the LRU map dropped a cgroup */
		guint64 id = g_ascii_strtoull(a[1], NULL, 10);
		g_hash_table_remove(fake_usage, &id);
	} else if (!strcmp(a[0], "key")) {
		/* key|path below the cgroup root: what the cgroup is in the list */
		g_autofree char *k = cgroup_key(a[1] ? a[1] : "");
		printf("key %s=%s\n", a[1] ? a[1] : "", k);
	} else if (!strcmp(a[0], "cache")) {
		printf("cache keys=%u last=%u\n", g_hash_table_size(self.cgroup_keys), g_hash_table_size(self.cgroup_last));
	} else if (!strcmp(a[0], "mobile")) {
		/* mobile: the interface indexes in the BPF map */
		g_autoptr(GPtrArray) keys = g_hash_table_get_keys_as_ptr_array(fake_mobile);
		printf("mobile map:");
		for (guint i = 0; i < keys->len; i++)
			printf(" %u", *(guint32 *)keys->pdata[i]);
		printf("\n");
	} else if (!strcmp(a[0], "now")) {
		fake_real = g_ascii_strtoll(a[1], NULL, 10);
	} else if (!strcmp(a[0], "mono")) {
		fake_mono = g_ascii_strtoll(a[1], NULL, 10);
	} else if (!strcmp(a[0], "method")) {
		/* method|id|sender|name|params */
		FakeInv *inv = g_new0(FakeInv, 1);
		GVariant *p = g_variant_ref_sink(g_variant_parse(NULL, a[4], NULL, NULL, NULL));
		inv->id = atoi(a[1]);
		inv->sender = g_strdup(a[2]);
		vtable_registered->method_call(NULL, a[2], OBJECT_PATH, INTERFACE, a[3], p,
					       (GDBusMethodInvocation *)inv, NULL);
		g_variant_unref(p);
	} else if (!strcmp(a[0], "dump")) {
		g_autoptr(GPtrArray) keys = g_hash_table_get_keys_as_ptr_array(self.sims);
		g_ptr_array_sort(keys, sim_cmp);
		printf("now iface=%s device=%s sim=%s sampling=%d cycle-check=%d\n", self.iface ? self.iface : "-",
		       self.device ? self.device : "-", self.sim ? self.sim : "-", self.sample_id != 0,
		       self.cycle_check_id != 0);
		for (guint i = 0; i < keys->len; i++) {
			Sim *s = g_hash_table_lookup(self.sims, keys->pdata[i]);
			printf("sim %s day=%u warning=%" G_GUINT64_FORMAT " limit=%" G_GUINT64_FORMAT " start=%" G_GINT64_FORMAT
			       " rx=%" G_GUINT64_FORMAT " tx=%" G_GUINT64_FORMAT " prev=%" G_GINT64_FORMAT "/%" G_GUINT64_FORMAT
			       "/%" G_GUINT64_FORMAT " warned=%d cut=%d paused=%s/%s\n",
			       s->key, s->cycle_day, s->warning, s->limit, s->cycle_start, s->rx, s->tx, s->prev_start,
			       s->prev_rx, s->prev_tx, s->warned, s->cut, s->paused_connection ? s->paused_connection : "-",
			       s->paused_device ? s->paused_device : "-");
			g_autoptr(GPtrArray) apps = g_hash_table_get_keys_as_ptr_array(s->apps);
			g_ptr_array_sort(apps, sim_cmp);
			for (guint j = 0; j < apps->len; j++) {
				guint64 *v = g_hash_table_lookup(s->apps, apps->pdata[j]);
				printf("app %s %s %" G_GUINT64_FORMAT " %" G_GUINT64_FORMAT "\n", s->key,
				       (char *)apps->pdata[j], v[0], v[1]);
			}
		}
	} else if (!strcmp(a[0], "statefile-mark")) {
		/* statefile-mark: the counters line of the state file as it is on disk now */
		g_autoptr(GKeyFile) kf = g_key_file_new();
		g_autofree char *v = NULL;
		if (g_key_file_load_from_file(kf, STATE_FILE, G_KEY_FILE_NONE, NULL))
			v = g_key_file_get_string(kf, "counters", "ccmni1", NULL);
		printf("statefile ccmni1=%s\n", v ? v : "-");
	} else if (!strcmp(a[0], "name-lost")) {
		name_lost(NULL, BUS_NAME, NULL);
	} else if (!strcmp(a[0], "sigterm")) {
		unix_handlers[SIGTERM](NULL);
	} else {
		return FALSE;
	}
	return TRUE;
}
"""

NOTIFY = FAKEBUS + r"""
#define main real_main
#include "plinius-datausage-notify.c"
#undef main
""" + HARNESS_MAIN.replace("real_main(end - start, argv + start)", "real_main()") + r"""
static gboolean command(char **a)
{
	if (!strcmp(a[0], "reply")) {
		set_response(a[1], a[2]);
	} else if (!strcmp(a[0], "alert")) {
		/* alert|params, from plinius-datausage */
		deliver(DU_NAME, DU_PATH, DU_INTERFACE, "Alert", a[1]);
	} else if (!strcmp(a[0], "action")) {
		/* action|id|key */
		g_autofree char *p = g_strdup_printf("(uint32 %s, '%s')", a[1], a[2]);
		deliver(NOTIFY_NAME, NOTIFY_PATH, NOTIFY_INTERFACE, "ActionInvoked", p);
	} else if (!strcmp(a[0], "closed")) {
		g_autofree char *p = g_strdup_printf("(uint32 %s, uint32 2)", a[1]);
		deliver(NOTIFY_NAME, NOTIFY_PATH, NOTIFY_INTERFACE, "NotificationClosed", p);
	} else if (!strcmp(a[0], "rawnotify")) {
		/* rawnotify|member|params: any signal of the notification server */
		deliver(NOTIFY_NAME, NOTIFY_PATH, NOTIFY_INTERFACE, a[1], a[2]);
	} else if (!strcmp(a[0], "async-done")) {
		set_response("async", a[1]);
		async_cb(NULL, NULL, async_data);
	} else if (!strcmp(a[0], "state")) {
		printf("state warning=%u limit=%u sim=%s\n", self.warning_id, self.limit_id,
		       self.limit_sim ? self.limit_sim : "-");
	} else if (!strcmp(a[0], "sigterm")) {
		unix_handlers[SIGTERM](NULL);
	} else {
		return FALSE;
	}
	return TRUE;
}
"""

BOOT = "1b7f0e3c-0000-4000-8000-000000000001"
ICCID = "8949000000000000001"
KEY = "sim-" + hashlib.sha256(ICCID.encode()).hexdigest()[:16]
OTHER_ICCID = "8949000000000000002"
OTHER_KEY = "sim-" + hashlib.sha256(OTHER_ICCID.encode()).hexdigest()[:16]
NMI = "org.freedesktop.NetworkManager"
DEV = NMI + ".Device"
SETCONN = NMI + ".Settings.Connection"
# 2027-01-15 12:00 UTC, in the middle of a month
JAN15 = 1800014400

# NetworkManager: a Wi-Fi device and a modem carrying mobile data on ccmni1, ModemManager its SIM
MOBILE = [
    f"reply|GetDevices /org/freedesktop/NetworkManager {NMI}|(@ao ['/nm/1', '/nm/2'],)",
    f"reply|Get /nm/1 {DEV} DeviceType|(<uint32 2>,)",
    f"reply|Get /nm/2 {DEV} DeviceType|(<uint32 8>,)",
    f"reply|Get /nm/2 {DEV} State|(<uint32 100>,)",
    f"reply|Get /nm/2 {DEV} IpInterface|(<'ccmni1'>,)",
    f"reply|Get /nm/2 {DEV} Udi|(<'/mm/0'>,)",
    "reply|Get /mm/0 org.freedesktop.ModemManager1.Modem Sim|(<objectpath '/mm/sim/0'>,)",
    f"reply|Get /mm/sim/0 org.freedesktop.ModemManager1.Sim SimIdentifier|(<'{ICCID}'>,)",
]
# What pausing and resuming need from NetworkManager
CONNECTION = [
    f"reply|Get /nm/2 {DEV} ActiveConnection|(<objectpath '/nm/ac/2'>,)",
    f"reply|Get /nm/ac/2 {NMI}.Connection.Active Connection|(<objectpath '/nm/set/5'>,)",
    f"reply|GetSettings /nm/set/5 {SETCONN}|({{'connection': {{'id': <'mobile'>, 'autoconnect': <true>, "
    f"'type': <'gsm'>}}, 'gsm': {{'apn': <'internet'>}}}},)",
    f"reply|Update2 /nm/set/5 {SETCONN}|(@a{{sv}} {{}},)",
    f"reply|DeactivateConnection /org/freedesktop/NetworkManager {NMI}|()",
    f"reply|ActivateConnection /org/freedesktop/NetworkManager {NMI}|(objectpath '/nm/ac/3',)",
]
ROOT = ["reply|GetConnectionUnixUser /org/freedesktop/DBus org.freedesktop.DBus|(uint32 0,)"]


def owner(locked=False, uid=1000, owner_uid=1000):
    return [f"reply|GetConnectionUnixUser /org/freedesktop/DBus org.freedesktop.DBus|(uint32 {uid},)",
            "reply|Get /org/freedesktop/login1/seat/seat0 org.freedesktop.login1.Seat ActiveSession|"
            "(<('2', objectpath '/s/2')>,)",
            f"reply|Get /s/2 org.freedesktop.login1.Session User|(<(uint32 {owner_uid}, objectpath '/u')>,)",
            f"reply|Get /s/2 org.freedesktop.login1.Session LockedHint|(<{'true' if locked else 'false'}>,)"]


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    d = tmp_path_factory.mktemp("datausage")
    sandboxed_source(DU / "plinius-datausage.c", d, [
        ("/sys/class/net", d / "net"),
        ("/proc/sys/kernel/random/boot_id", d / "boot_id"),
        ("/var/lib/plinius-datausage/usage.conf", d / "state" / "usage.conf"),
        ("/sys/fs/cgroup", d / "cgroup"),
        ("#define MAX_APPS 300", "#define MAX_APPS 6"),
        ("/usr/lib/plinius-datausage/datausage.bpf.o", d / "usr/lib/plinius-datausage/datausage.bpf.o"),
    ])
    shutil.copy(DU / "datausage.h", d / "datausage.h")
    sandboxed_source(DU / "plinius-datausage-notify.c", d, [])
    daemon = build_harness(d, "datausage", DAEMON, pkgs=("gio-unix-2.0",))
    notify = build_harness(d, "datausage_notify", NOTIFY, pkgs=("gio-unix-2.0",))
    return d, daemon, notify


class Daemon:
    def __init__(self, d, exe):
        self.dir, self.exe = d, exe
        self.state = d / "state" / "usage.conf"

    def counters(self, iface, rx, tx):
        s = self.dir / "net" / iface / "statistics"
        s.mkdir(parents=True, exist_ok=True)
        (s / "rx_bytes").write_text(f"{rx}\n")
        (s / "tx_bytes").write_text(f"{tx}\n")

    def __call__(self, *events, pre=(), args=(), env=None, check=True, tz="UTC", now=JAN15):
        e = dict(os.environ)
        e["TZ"] = tz
        e.update(env or {})
        return run(self.exe, f"now|{now}", *pre, "main", *args, "--", *events, env=e, check=check)


@pytest.fixture
def du(built):
    d, exe, _ = built
    for sub in ("net", "state", "cgroup"):
        shutil.rmtree(d / sub, ignore_errors=True)
    (d / "state").mkdir()
    (d / "cgroup").mkdir()
    (d / "boot_id").write_text(BOOT + "\n")
    return Daemon(d, exe)


def lines(out, prefix):
    return [line[len(prefix):] for line in out.splitlines() if line.startswith(prefix)]


def sims(out):
    """The last dump: {key: {field: value}}"""
    result = {}
    for line in out.splitlines():
        if line.startswith("now "):
            result = {"now": dict(f.split("=", 1) for f in line[4:].split())}
        elif line.startswith("sim "):
            key, *fields = line[4:].split()
            result[key] = dict(f.split("=", 1) for f in fields)
    return result


def alerts(out):
    return lines(out, "signal=/org/plinius/DataUsage org.plinius.DataUsage.Alert")


def state_file(du):
    import configparser
    cp = configparser.ConfigParser(interpolation=None)
    cp.optionxform = str
    cp.read_string(du.state.read_text())
    return cp


def write_state(du, text):
    du.state.write_text(text)


# ---- wiring ----

def test_main_wiring_and_clean_exit(du):
    out = du("sigterm").stdout
    assert ("register /org/plinius/DataUsage org.plinius.DataUsage method:GetUsage method:SetPlan "
            "method:Resume signal:Alert") in out
    assert lines(out, "subscribe ") == [
        "sender=org.freedesktop.NetworkManager iface=org.freedesktop.NetworkManager.Device "
        "member=StateChanged path=*"]
    assert "watch org.freedesktop.NetworkManager" in out and "own org.plinius.DataUsage" in out
    assert "unix-signal 15" in out and "unix-signal 2" in out
    assert lines(out, "bpf ")[:3] == ["open bpf.o", "attach datausage_in", "attach datausage_out"]
    tail = out.split("loop\n", 1)[1].splitlines()
    # The programs go with the service
    assert tail == ["quit", "flushed", "bpf detach datausage_in", "bpf detach datausage_out", "bpf close", "rc=0"]
    # Written at the end, with the boot the counters belong to
    assert state_file(du)["counters"]["boot-id"] == BOOT


def test_main_usage(du):
    r = du(args=("--bogus",))
    assert "rc=2" in r.stdout and "Usage:" in r.stderr


def test_main_without_system_bus(du):
    r = du(env={"FAKE_NO_SYSTEM_BUS": "1"})
    assert "rc=1" in r.stdout and "No system bus: fake: no bus" in r.stderr


def test_name_lost_ends_the_loop(du):
    r = du("name-lost")
    assert "quit" in r.stdout.split("loop\n", 1)[1]
    assert "Lost the bus name org.plinius.DataUsage" in r.stderr


# ---- counting ----

def test_mobile_data_is_counted_for_its_sim(du):
    du.counters("ccmni1", 1000, 500)
    du.counters("wlan0", 9999999, 9999999)
    r = du("nm-up", "dump", "counters|ccmni1|1800|650", "fire|10000", "dump", "devstate|/nm/1", pre=MOBILE)
    first, second = r.stdout.split("fire 10000ms")
    s = sims(first)
    assert s["now"] == {"iface": "ccmni1", "device": "/nm/2", "sim": KEY, "sampling": "1", "cycle-check": "0"}
    # The counters started at 0 when the phone started: all of it counts
    assert s[KEY]["rx"] == "1000" and s[KEY]["tx"] == "500"
    assert "timer+ 10000ms" in first
    # The timer reads them again: only the growth is added
    assert sims(second)[KEY]["rx"] == "1800" and sims(second)[KEY]["tx"] == "650"
    # The device type is asked once per device, also when NetworkManager reports a change again
    assert r.stdout.count(f"Get('{DEV}', 'DeviceType')") == 2
    assert f"Mobile data on ccmni1, {KEY}" in r.stderr


def test_counting_goes_on_after_a_restart_in_the_same_boot(du):
    du.counters("ccmni1", 1000, 500)
    out = du("nm-up", "dump", pre=MOBILE).stdout
    assert sims(out)[KEY]["rx"] == "1000"
    st = state_file(du)
    assert st["counters"]["ccmni1"] == "1000 500"
    assert st[KEY]["received"] == "1000" and st[KEY]["sent"] == "500"
    # Next run, same boot: only what came since the last reading is added
    du.counters("ccmni1", 4000, 900)
    out = du("nm-up", "dump", pre=MOBILE).stdout
    assert sims(out)[KEY]["rx"] == "4000" and sims(out)[KEY]["tx"] == "900"
    # Lower than before: the interface was made anew, all of it is new
    du.counters("ccmni1", 300, 100)
    out = du("nm-up", "dump", pre=MOBILE).stdout
    assert sims(out)[KEY]["rx"] == "4300" and sims(out)[KEY]["tx"] == "1000"


def test_a_new_boot_counts_from_zero(du):
    du.counters("ccmni1", 1000, 500)
    du("nm-up", pre=MOBILE)
    (du.dir / "boot_id").write_text("another-boot\n")
    du.counters("ccmni1", 200, 100)
    out = du("nm-up", "dump", pre=MOBILE).stdout
    assert sims(out)[KEY]["rx"] == "1200" and sims(out)[KEY]["tx"] == "600"


def test_counters_of_another_boot_or_broken_are_ignored(du):
    write_state(du, f"[counters]\nboot-id=old\nccmni1=5000 5000\n")
    du.counters("ccmni1", 100, 50)
    assert sims(du("nm-up", "dump", pre=MOBILE).stdout)[KEY]["rx"] == "100"
    write_state(du, f"[counters]\nboot-id={BOOT}\nccmni1=5000\nccmni2=x 1\nccmni3=1 y\n")
    du.counters("ccmni1", 100, 50)
    assert sims(du("nm-up", "dump", pre=MOBILE).stdout)[KEY]["rx"] == "100"


def test_unreadable_state_file_is_reported(du):
    write_state(du, "this is [not a key file\n")
    r = du()
    assert "Cannot read" in r.stderr


def test_state_file_that_cannot_be_written_is_reported(du):
    shutil.rmtree(du.dir / "state")
    r = du("sigterm")
    assert "Cannot write" in r.stderr
    (du.dir / "state").mkdir()


def test_saved_at_most_every_five_minutes_while_counting(du):
    du.counters("ccmni1", 100, 50)
    # Mobile data coming up is an event: written at once
    out = du("nm-up", "counters|ccmni1|200|60", "mono|1299", "fire|10000", "statefile-mark",
             "mono|1300", "fire|10000", "statefile-mark", "counters|ccmni1|300|70", "mono|1301", "fire|10000",
             "statefile-mark", "mono|1302", "fire|10000", "statefile-mark", pre=MOBILE).stdout
    assert lines(out, "statefile ") == ["ccmni1=100 50", "ccmni1=200 60", "ccmni1=200 60", "ccmni1=200 60"]


def test_missing_counters_count_nothing(du):
    r = du("nm-up", "dump", pre=MOBILE)
    s = sims(r.stdout)
    assert s["now"]["iface"] == "ccmni1" and KEY not in s


def test_no_mobile_data_no_sampling(du):
    out = du("nm-up", "dump", pre=MOBILE[:3] + [f"reply|Get /nm/2 {DEV} State|(<uint32 30>,)"]).stdout
    assert sims(out)["now"]["iface"] == "-" and sims(out)["now"]["sampling"] == "0"
    assert "timer+" not in out


def test_without_devices_nothing_is_counted(du):
    out = du("nm-up", "dump").stdout
    assert sims(out)["now"]["iface"] == "-"


@pytest.mark.parametrize("ip", ["", "../x", ".hidden", "a/b"])
def test_odd_interface_names_are_not_read(du, ip):
    pre = [r for r in MOBILE if "IpInterface" not in r] + [f"reply|Get /nm/2 {DEV} IpInterface|(<'{ip}'>,)"]
    out = du("nm-up", "dump", pre=pre).stdout
    assert sims(out)["now"]["iface"] == "-"


@pytest.mark.parametrize("drop, key", [
    ("SimIdentifier", "sim-unknown"),
    ("Modem Sim", "sim-unknown"),
    ("Udi", "sim-unknown"),
])
def test_a_sim_that_cannot_be_named_counts_as_unknown(du, drop, key):
    du.counters("ccmni1", 7, 3)
    pre = [r for r in MOBILE if drop not in r]
    out = du("nm-up", "dump", pre=pre).stdout
    assert sims(out)["now"]["sim"] == key and sims(out)[key]["rx"] == "7"


def test_no_sim_in_the_modem_counts_as_unknown(du):
    du.counters("ccmni1", 7, 3)
    pre = [r for r in MOBILE if "Modem Sim" not in r] + [
        "reply|Get /mm/0 org.freedesktop.ModemManager1.Modem Sim|(<objectpath '/'>,)"]
    assert sims(du("nm-up", "dump", pre=pre).stdout)["now"]["sim"] == "sim-unknown"


def test_device_state_change_follows_mobile_data(du):
    du.counters("ccmni1", 100, 50)
    off = f"reply|Get /nm/2 {DEV} State|(<uint32 30>,)"
    r = du("nm-up", "dump", off, "devstate|/nm/2", "dump", "devstate|/nm/2", pre=MOBILE)
    out = r.stdout
    assert "Mobile data off" in r.stderr
    assert sims(out)["now"] == {"iface": "-", "device": "-", "sim": "-", "sampling": "0", "cycle-check": "0"}
    assert "timer- 10000ms" in out


def test_networkmanager_going_away_stops_counting(du):
    du.counters("ccmni1", 100, 50)
    out = du("nm-up", "nm-down", "dump", pre=MOBILE).stdout
    assert sims(out)["now"]["iface"] == "-" and sims(out)["now"]["sampling"] == "0"
    assert "timer- 10000ms" in out
    # Asked again when it comes back
    out = du("nm-up", "nm-down", "nm-up", pre=MOBILE).stdout
    assert out.count(f"Get('{DEV}', 'DeviceType')") == 4


def test_networkmanager_going_away_saves_what_was_counted(du):
    du.counters("ccmni1", 100, 50)
    out = du("nm-up", "counters|ccmni1|900|80", "statefile-mark", "nm-down", "statefile-mark", pre=MOBILE).stdout
    assert lines(out, "statefile ") == ["ccmni1=100 50", "ccmni1=900 80"]


def test_a_device_type_of_the_wrong_kind_is_no_modem(du):
    pre = [r for r in MOBILE if "/nm/2 org.freedesktop.NetworkManager.Device DeviceType" not in r] + [
        f"reply|Get /nm/2 {DEV} DeviceType|(<'modem'>,)"]
    assert sims(du("nm-up", "dump", pre=pre).stdout)["now"]["iface"] == "-"


def test_getdevices_failing_means_no_mobile_data(du):
    out = du("nm-up", "dump", pre=[f"reply|GetDevices /org/freedesktop/NetworkManager {NMI}|!no"]).stdout
    assert sims(out)["now"]["iface"] == "-"


# ---- billing periods ----

def get_usage(du, iccid=ICCID, *events, pre=(), now=JAN15, tz="UTC"):
    out = du(*events, f"method|1|:1.9|GetUsage|('{iccid}',)", pre=list(pre), now=now, tz=tz).stdout
    reply = lines(out, "reply[1]=")[0]
    return out, reply


def usage_value(reply, name):
    import re
    m = re.search(rf"'{name}': <(?:uint64 |int64 |uint32 )?([^>]*)>", reply)
    return m.group(1)


def test_get_usage_of_an_unknown_sim_gives_the_defaults(du):
    _, reply = get_usage(du)
    assert usage_value(reply, "cycle-day") == "1"
    # 2027-01-01 00:00 UTC to 2027-02-01
    assert usage_value(reply, "cycle-start") == "1798761600"
    assert usage_value(reply, "cycle-end") == "1801440000"
    for name in ("received", "sent", "warning", "limit", "previous-start", "previous-received", "previous-sent"):
        assert usage_value(reply, name) == "0", name
    for name in ("limit-reached", "paused", "active"):
        assert usage_value(reply, name) == "false", name
    # Nothing is kept for it: any ICCID a caller makes up would fill memory and the state file
    assert "'apps'" not in reply


def test_get_usage_never_makes_an_entry(du):
    out = du(*(f"method|{i}|:1.9|GetUsage|('89490000000000{i:05}',)" for i in range(40)), "dump", "sigterm").stdout
    assert len(lines(out, "reply[")) == 40
    assert [k for k in sims(out) if k != "now"] == []
    assert not [g for g in state_file(du).sections() if g.startswith("sim-")]


def test_get_usage_counts_up_to_now_for_the_sim_with_data(du):
    du.counters("ccmni1", 1000, 500)
    _, reply = get_usage(du, ICCID, "nm-up", pre=MOBILE)
    assert usage_value(reply, "received") == "1000" and usage_value(reply, "active") == "true"


@pytest.mark.parametrize("day, now, start, end", [
    # the cycle day still to come this month: the period began last month
    (20, JAN15, "2026-12-20", "2027-01-20"),
    (15, JAN15, "2027-01-15", "2027-02-15"),
    # 31 in February: its last day; and back to the 31st in March
    (31, 1801483200, "2027-01-31", "2027-02-28"),   # 2027-02-01 12:00
    (31, 1803988800, "2027-02-28", "2027-03-31"),   # 2027-03-02 12:00
    # December to January
    (10, 1796904000, "2026-12-10", "2027-01-10"),   # 2026-12-24 12:00
    (28, 1798545600, "2026-12-28", "2027-01-28"),   # 2026-12-29 12:00
    (2, 1798761600 + 3600, "2026-12-02", "2027-01-02"),  # 2027-01-01 01:00
])
def test_billing_period_from_the_cycle_day(du, day, now, start, end):
    import datetime as dt
    out = du(f"method|1|:1.9|SetPlan|('{ICCID}', uint32 {day}, uint64 0, uint64 0)",
             f"method|2|:1.9|GetUsage|('{ICCID}',)", pre=ROOT, now=now).stdout
    reply = lines(out, "reply[2]=")[0]

    def day_of(ts):
        return dt.datetime.fromtimestamp(int(ts), dt.timezone.utc).strftime("%Y-%m-%d")
    assert day_of(usage_value(reply, "cycle-start")) == start
    assert day_of(usage_value(reply, "cycle-end")) == end
    assert usage_value(reply, "cycle-day") == str(day)


def test_period_starts_at_local_midnight(du):
    # Europe/Berlin: 2027-01-01 00:00 is 2026-12-31 23:00 UTC
    _, reply = get_usage(du, tz="Europe/Berlin")
    assert usage_value(reply, "cycle-start") == str(1798761600 - 3600)


def test_new_period_keeps_the_old_total_as_previous(du):
    du.counters("ccmni1", 1000, 500)
    du("nm-up", pre=MOBILE)
    write = du.state.read_text().replace("warned=false", "warned=true")
    du.state.write_text(write)
    # A month later: the old total is "previous", the new period starts at 0
    feb = JAN15 + 31 * 86400
    du.counters("ccmni1", 1100, 520)
    r = du("nm-up", "dump", pre=MOBILE, now=feb)
    s = sims(r.stdout)[KEY]
    assert (s["prev"], s["rx"], s["tx"], s["warned"]) == ("1798761600/1000/500", "100", "20", "0")
    assert s["start"] == "1801440000"
    assert f"{KEY}: new billing period, 1500 bytes in the last one" in r.stderr


# ---- warning and limit ----

def plan(day=1, warning=0, limit=0, iccid=ICCID, mid=7):
    return f"method|{mid}|:1.9|SetPlan|('{iccid}', uint32 {day}, uint64 {warning}, uint64 {limit})"


def test_warning_is_sent_once_per_period(du):
    du.counters("ccmni1", 600, 500)
    out = du("nm-up", plan(warning=1000), "fire|10000", "dump", pre=MOBILE + ROOT).stdout
    assert alerts(out) == [f"('{ICCID}', 'warning', uint64 1100, uint64 1000, int64 1801440000)"]
    assert sims(out)[KEY]["warned"] == "1"
    assert lines(out, "reply[7]=") == ["()"]


def test_warning_below_usage_waits_for_the_sim_to_carry_data(du):
    du.counters("ccmni1", 600, 500)
    # The plan of another SIM: nothing to warn about now
    out = du("nm-up", plan(warning=10, iccid=OTHER_ICCID), "dump", pre=MOBILE + ROOT).stdout
    assert alerts(out) == []
    assert sims(out)[OTHER_KEY]["warning"] == "10"


def test_limit_pauses_mobile_data_like_phosh(du):
    du.counters("ccmni1", 1500, 500)
    r = du("nm-up", plan(limit=2000), "dump", pre=MOBILE + ROOT + CONNECTION)
    out = r.stdout
    calls = lines(out, "call=")
    i = calls.index(f"org.freedesktop.NetworkManager /nm/set/5 {SETCONN} GetSettings")
    update = calls[i + 1]
    assert update.startswith(f"org.freedesktop.NetworkManager /nm/set/5 {SETCONN} Update2(")
    # The other settings as they were, autoconnect off, written to disk
    assert "'gsm': {'apn': <'internet'>}" in update
    assert "'autoconnect': <false>" in update and "'autoconnect': <true>" not in update
    assert update.endswith(", uint32 1, @a{sv} {})")
    assert calls[i + 2] == f"org.freedesktop.NetworkManager /org/freedesktop/NetworkManager {NMI} " \
                           "DeactivateConnection(objectpath '/nm/ac/2',)"
    assert alerts(out) == [f"('{ICCID}', 'limit', uint64 2000, uint64 2000, int64 1801440000)"]
    s = sims(out)
    assert s[KEY]["cut"] == "1" and s[KEY]["paused"] == "/nm/set/5//nm/2"
    assert s["now"]["cycle-check"] == "1" and "timer+ 3600000ms" in out
    st = state_file(du)[KEY]
    assert st["limit-reached"] == "true" and st["paused-connection"] == "/nm/set/5"
    assert f"{KEY}: data limit reached, mobile data paused" in r.stderr


def test_an_alert_that_cannot_be_sent_is_logged(du):
    du.counters("ccmni1", 2500, 0)
    r = du("nm-up", plan(warning=1000), pre=MOBILE + ROOT, env={"FAKE_EMIT_FAIL": "1"})
    assert "Cannot send the warning alert: fake: bus closed" in r.stderr


def test_limit_reached_twice_pauses_once(du):
    du.counters("ccmni1", 2500, 0)
    out = du("nm-up", plan(limit=2000), "fire|10000", "fire|10000", pre=MOBILE + ROOT + CONNECTION).stdout
    assert len(alerts(out)) == 1
    assert sum(" DeactivateConnection(" in c for c in lines(out, "call=")) == 1


def test_limit_without_an_active_connection_is_logged(du):
    du.counters("ccmni1", 2500, 0)
    r = du("nm-up", plan(limit=2000), "dump",
           pre=MOBILE + ROOT + [f"reply|Get /nm/2 {DEV} ActiveConnection|(<objectpath '/'>,)"])
    assert "limit reached, but /nm/2 carries no connection" in r.stderr
    assert sims(r.stdout)[KEY]["paused"] == "-/-"
    # The alert still tells the user
    assert len(alerts(r.stdout)) == 1


def test_limit_with_an_unknown_connection_is_logged(du):
    du.counters("ccmni1", 2500, 0)
    r = du("nm-up", plan(limit=2000), pre=MOBILE + ROOT + [CONNECTION[0]])
    assert "the connection of /nm/ac/2 is unknown" in r.stderr


def test_limit_when_autoconnect_cannot_be_changed_still_pauses(du):
    du.counters("ccmni1", 2500, 0)
    pre = MOBILE + ROOT + [c for c in CONNECTION if "Update2" not in c] + [
        f"reply|Update2 /nm/set/5 {SETCONN}|!not allowed"]
    r = du("nm-up", plan(limit=2000), "dump", pre=pre)
    assert "cannot switch autoconnect off: not allowed" in r.stderr
    assert sims(r.stdout)[KEY]["paused"] == "/nm/set/5//nm/2"


def test_limit_when_getsettings_fails(du):
    du.counters("ccmni1", 2500, 0)
    pre = MOBILE + ROOT + [c for c in CONNECTION if "GetSettings" not in c]
    r = du("nm-up", plan(limit=2000), pre=pre)
    assert "cannot switch autoconnect off: fake: nothing at GetSettings" in r.stderr


def test_limit_when_deactivating_fails_pauses_nothing(du):
    du.counters("ccmni1", 2500, 0)
    pre = MOBILE + ROOT + [c for c in CONNECTION if "Deactivate" not in c] + [
        f"reply|DeactivateConnection /org/freedesktop/NetworkManager {NMI}|!busy"]
    r = du("nm-up", plan(limit=2000), "dump", pre=pre)
    assert "cannot pause mobile data: busy" in r.stderr
    assert sims(r.stdout)[KEY]["paused"] == "-/-" and sims(r.stdout)["now"]["cycle-check"] == "0"


def test_resume_turns_data_back_on(du):
    du.counters("ccmni1", 2500, 0)
    du("nm-up", plan(limit=2000), pre=MOBILE + ROOT + CONNECTION)
    # Data is off now: the modem carries nothing
    off = [r for r in MOBILE if " State|" not in r] + [f"reply|Get /nm/2 {DEV} State|(<uint32 30>,)"]
    out = du("nm-up", f"method|3|:1.9|Resume|('{ICCID}',)", "dump",
             pre=off + ROOT + [c for c in CONNECTION if "ActiveConnection|" not in c] +
             [f"reply|Get /nm/2 {DEV} ActiveConnection|(<objectpath '/'>,)"]).stdout
    calls = lines(out, "call=")
    assert any("Update2(" in c and "'autoconnect': <true>" in c for c in calls)
    assert f"org.freedesktop.NetworkManager /org/freedesktop/NetworkManager {NMI} " \
           "ActivateConnection(objectpath '/nm/set/5', objectpath '/nm/2', objectpath '/')" in calls
    assert lines(out, "reply[3]=") == ["()"]
    s = sims(out)
    # Not paused any more, but the limit stays reached: it does not pause again this period
    assert s[KEY]["paused"] == "-/-" and s[KEY]["cut"] == "1" and s["now"]["cycle-check"] == "0"
    assert "paused-connection" not in du.state.read_text()


def test_resume_when_phosh_turned_data_on_already(du):
    du.counters("ccmni1", 2500, 0)
    du("nm-up", plan(limit=2000), pre=MOBILE + ROOT + CONNECTION)
    out = du("nm-up", f"method|3|:1.9|Resume|('{ICCID}',)", pre=MOBILE + ROOT + CONNECTION).stdout
    assert not any(" ActivateConnection(" in c for c in lines(out, "call="))
    assert lines(out, "reply[3]=") == ["()"]


def test_resume_when_activation_fails(du):
    du.counters("ccmni1", 2500, 0)
    du("nm-up", plan(limit=2000), pre=MOBILE + ROOT + CONNECTION)
    pre = ROOT + [f"reply|Get /nm/2 {DEV} ActiveConnection|(<objectpath '/'>,)",
                  f"reply|ActivateConnection /org/freedesktop/NetworkManager {NMI}|!no modem"]
    r = du(f"method|3|:1.9|Resume|('{ICCID}',)", pre=pre)
    assert "cannot switch autoconnect on" in r.stderr
    assert "cannot turn mobile data back on: no modem" in r.stderr
    assert lines(r.stdout, "reply[3]=") == ["()"]


def test_resume_without_a_pause_is_refused(du):
    out = du(f"method|3|:1.9|Resume|('{ICCID}',)", pre=ROOT).stdout
    assert lines(out, "error[3]=") == [
        "org.freedesktop.DBus.Error.Failed: Mobile data of this SIM is not paused by its limit"]


def test_paused_data_comes_back_in_the_new_period(du):
    du.counters("ccmni1", 2500, 0)
    du("nm-up", plan(limit=2000), pre=MOBILE + ROOT + CONNECTION)
    feb = JAN15 + 31 * 86400
    pre = [f"reply|Get /nm/2 {DEV} ActiveConnection|(<objectpath '/'>,)"] + CONNECTION[2:]
    # Still January: the hourly check finds the same period
    out = du("fire|3600000", "dump", f"now|{feb}", "fire|3600000", "dump", pre=pre).stdout
    jan, after = out.split(f"fire 3600000ms", 2)[1:]
    assert " ActivateConnection(" not in jan
    assert "ActivateConnection(objectpath '/nm/set/5', objectpath '/nm/2', objectpath '/')" in after
    s = sims(out)
    assert s[KEY]["paused"] == "-/-" and s[KEY]["cut"] == "0" and s[KEY]["prev"].endswith("/2500/0")
    # Nothing paused any more: the hourly check ends
    assert s["now"]["cycle-check"] == "0"


def test_hourly_check_goes_on_while_another_sim_stays_paused(du):
    write_state(du, f"[{KEY}]\ncycle-day=1\ncycle-start=1798761600\nlimit-reached=true\n"
                    "paused-connection=/nm/set/5\npaused-device=/nm/2\n"
                    f"[{OTHER_KEY}]\ncycle-day=20\ncycle-start=1797724800\nlimit-reached=true\n"
                    "paused-connection=/nm/set/6\npaused-device=/nm/3\n")
    pre = [f"reply|Get /nm/2 {DEV} ActiveConnection|(<objectpath '/'>,)",
           f"reply|Get /nm/3 {DEV} ActiveConnection|(<objectpath '/'>,)"] + CONNECTION[2:] + [
        "reply|GetSettings /nm/set/6 org.freedesktop.NetworkManager.Settings.Connection|"
        "({'connection': {'autoconnect': <false>}},)",
        "reply|Update2 /nm/set/6 org.freedesktop.NetworkManager.Settings.Connection|(@a{sv} {},)"]
    # 2027-01-25: the second SIM's period (from the 20th) is new, the first one's is not
    out = du("dump", "fire|3600000", "dump", "fire|3600000", "dump", pre=pre, now=JAN15 + 10 * 86400).stdout
    s = sims(out)
    assert s[KEY]["paused"] == "/nm/set/5//nm/2" and s[OTHER_KEY]["paused"] == "-/-"
    assert s["now"]["cycle-check"] == "1"
    assert out.count("fire 3600000ms") == 2


def test_broken_pause_in_the_state_file_is_dropped(du):
    write_state(du, f"[{KEY}]\ncycle-day=40\nlimit-reached=true\npaused-connection=/nm/set/5\n[other]\nx=1\n")
    out = du("dump").stdout
    s = sims(out)[KEY]
    assert s["paused"] == "-/-" and s["day"] == "31"
    assert "other" not in sims(out)


# ---- SetPlan ----

def test_set_plan_raising_the_limit_resumes(du):
    du.counters("ccmni1", 2500, 0)
    du("nm-up", plan(limit=2000), pre=MOBILE + ROOT + CONNECTION)
    off = [f"reply|Get /nm/2 {DEV} ActiveConnection|(<objectpath '/'>,)"] + CONNECTION[2:]
    out = du(plan(limit=5000), "dump", pre=ROOT + off).stdout
    assert any(" ActivateConnection(" in c for c in lines(out, "call="))
    s = sims(out)[KEY]
    assert s["cut"] == "0" and s["paused"] == "-/-" and s["limit"] == "5000"


def test_set_plan_switching_limit_and_warning_off(du):
    du.counters("ccmni1", 2500, 0)
    du("nm-up", plan(warning=100, limit=2000), pre=MOBILE + ROOT + CONNECTION)
    off = [f"reply|Get /nm/2 {DEV} ActiveConnection|(<objectpath '/'>,)"] + CONNECTION[2:]
    s = sims(du(plan(), "dump", pre=ROOT + off).stdout)[KEY]
    assert (s["warned"], s["cut"], s["paused"], s["warning"], s["limit"]) == ("0", "0", "-/-", "0", "0")


def test_set_plan_keeps_the_totals_when_the_day_changes(du):
    du.counters("ccmni1", 300, 200)
    out = du("nm-up", plan(day=20), "dump", pre=MOBILE + ROOT).stdout
    s = sims(out)[KEY]
    assert (s["day"], s["rx"], s["tx"], s["start"]) == ("20", "300", "200", "1797724800")


@pytest.mark.parametrize("day", [0, 32])
def test_set_plan_refuses_a_wrong_day(du, day):
    out = du(plan(day=day), pre=ROOT).stdout
    assert lines(out, "error[7]=") == [
        f"org.freedesktop.DBus.Error.InvalidArgs: The cycle day is 1 to 31, not {day}"]


@pytest.mark.parametrize("who, allowed", [
    (owner(), True),
    (owner(locked=True), False),
    (owner(uid=1001), False),
    (["reply|GetConnectionUnixUser /org/freedesktop/DBus org.freedesktop.DBus|(uint32 1000,)"], False),
    ([], False),
])
def test_who_may_set_the_plan_and_resume(du, who, allowed):
    out = du(plan(warning=5), f"method|8|:1.9|Resume|('{ICCID}',)", pre=who).stdout
    if allowed:
        assert lines(out, "reply[7]=") == ["()"]
        assert lines(out, "error[8]=")[0].endswith("not paused by its limit")
    else:
        assert lines(out, "reply[7]=") == []
        for mid in (7, 8):
            assert lines(out, f"error[{mid}]=")[0].startswith("org.freedesktop.DBus.Error.")


def test_get_usage_needs_no_permission(du):
    out = du(f"method|1|:1.9|GetUsage|('{ICCID}',)").stdout
    assert lines(out, "reply[1]=")[0].startswith("({'cycle-day': <uint32 1>")


def test_resume_of_an_unknown_sim_makes_no_entry(du):
    out = du(f"method|8|:1.9|Resume|('{OTHER_ICCID}',)", "dump", pre=ROOT).stdout
    assert lines(out, "error[8]=")[0].endswith("not paused by its limit")
    assert [k for k in sims(out) if k != "now"] == []


def iccid(n):
    return f"894900000000001{n:04}"


def sim_key_of(n):
    return "sim-" + hashlib.sha256(iccid(n).encode()).hexdigest()[:16]


def test_at_most_sixteen_sims_the_one_used_longest_ago_goes(du):
    # Seventeen plans one hour apart: the first SIM is the one used longest ago
    events = []
    for n in range(17):
        events += [f"now|{JAN15 + n * 3600}", plan(warning=n + 1, iccid=iccid(n), mid=100 + n)]
    r = du(*events, "dump", "sigterm", pre=ROOT)
    kept = [k for k in sims(r.stdout) if k != "now"]
    assert len(kept) == 16
    assert sim_key_of(0) not in kept and sim_key_of(1) in kept and sim_key_of(16) in kept
    assert f"{sim_key_of(0)}: forgotten, more than 16 SIM cards" in r.stderr
    st = state_file(du)
    assert sim_key_of(0) not in st and st[sim_key_of(16)]["last-used"] == str(JAN15 + 16 * 3600)


def test_the_sim_with_data_and_a_paused_one_are_never_forgotten(du):
    # Fifteen older SIMs from the state file, one of them paused by its limit, the oldest of all
    # the one that carries data now
    text = f"[{KEY}]\nlast-used=1\n[{sim_key_of(0)}]\nlast-used=2\npaused-connection=/nm/set/5\npaused-device=/nm/2\n"
    text += "".join(f"[{sim_key_of(n)}]\nlast-used={100 + n}\n" for n in range(1, 15))
    write_state(du, text)
    du.counters("ccmni1", 0, 0)
    out = du("nm-up", plan(iccid=iccid(20), mid=7), plan(iccid=iccid(21), mid=8), "dump",
             pre=MOBILE + ROOT).stdout
    kept = [k for k in sims(out) if k != "now"]
    assert len(kept) == 16
    assert KEY in kept and sim_key_of(0) in kept
    # The two used longest ago of the others made room, the new ones stay
    assert sim_key_of(1) not in kept and sim_key_of(2) not in kept
    assert sim_key_of(3) in kept and sim_key_of(20) in kept and sim_key_of(21) in kept


def test_no_room_to_make_when_every_sim_is_paused(du):
    text = "".join(f"[{sim_key_of(n)}]\npaused-connection=/nm/set/{n}\npaused-device=/nm/2\n" for n in range(16))
    write_state(du, text)
    out = du(plan(iccid=iccid(30)), "dump", pre=ROOT).stdout
    assert len([k for k in sims(out) if k != "now"]) == 17


def test_the_apps_only_for_the_user_of_the_unlocked_phone(du):
    app, = cgroups(du, APP)
    du.counters("ccmni1", 0, 0)
    du("nm-up", f"usage|{app}|100|100", "counters|ccmni1|100|100", "fire|10000", pre=MOBILE + [PRIMARY_GSM])
    for who, shown in ((ROOT, True), (owner(), True), (owner(locked=True), False), (owner(uid=1001), False),
                       ([], False)):
        _, reply = get_usage(du, ICCID, pre=who)
        # The totals for everybody, which app went online only for those who may set the plan
        assert usage_value(reply, "received") == "100"
        assert ("'apps': <[('app/org.gnome.Epiphany', uint64 100, uint64 100)]>" in reply) == shown, who


def test_sigterm_counts_the_last_bytes(du):
    du.counters("ccmni1", 100, 0)
    out = du("nm-up", "sigterm", pre=MOBILE).stdout
    assert state_file(du)[KEY]["received"] == "100"


# ---- the session part ----

@pytest.fixture
def notify(built):
    _, _, exe = built

    def go(*events, pre=(), env=None):
        e = dict(os.environ)
        e["TZ"] = "UTC"
        e.update(env or {})
        return run(exe, *pre, "main", "--", *events, env=e)
    return go


NOTE = "reply|Notify /org/freedesktop/Notifications org.freedesktop.Notifications|(uint32 7,)"
WARNING = f"alert|('{ICCID}', 'warning', uint64 2000000000, uint64 2000000000, int64 1801440000)"
LIMIT = f"alert|('{ICCID}', 'limit', uint64 5000000000, uint64 5000000000, int64 1801440000)"


def test_notify_wiring_and_clean_exit(notify):
    out = notify("sigterm").stdout
    assert out.splitlines()[:2] == ["bus session", "bus system"]
    assert lines(out, "subscribe ") == [
        "sender=org.plinius.DataUsage iface=org.plinius.DataUsage member=Alert path=/org/plinius/DataUsage",
        "sender=org.freedesktop.Notifications iface=org.freedesktop.Notifications member=* "
        "path=/org/freedesktop/Notifications"]
    assert out.splitlines()[-3:] == ["quit", "flushed", "rc=0"]


@pytest.mark.parametrize("missing, message", [
    ("FAKE_NO_SESSION_BUS", "No session bus"),
    ("FAKE_NO_SYSTEM_BUS", "No system bus"),
])
def test_notify_without_a_bus(notify, missing, message):
    r = notify(env={missing: "1"})
    assert "rc=1" in r.stdout and message in r.stderr


def test_notify_shows_the_warning(notify):
    out = notify(WARNING, "state", pre=[NOTE]).stdout
    call = lines(out, "call=org.freedesktop.Notifications /org/freedesktop/Notifications "
                      "org.freedesktop.Notifications Notify")[0]
    assert call.startswith("('Mobile Network', uint32 0, 'network-cellular-connected-symbolic', 'Data Warning', "
                           "'2.0\u00a0GB of mobile data used in this billing period.', ['default', 'Mobile Network'], ")
    assert "'desktop-entry': <'org.gnome.Settings'>" in call
    assert "state warning=7 limit=0 sim=-" in out


def test_notify_shows_the_limit_with_turn_on_again(notify):
    out = notify(LIMIT, "state", pre=[NOTE]).stdout
    call = lines(out, "call=org.freedesktop.Notifications /org/freedesktop/Notifications "
                      "org.freedesktop.Notifications Notify")[0]
    assert ("'Mobile Data Paused', 'The data limit of 5.0\u00a0GB is reached. Mobile data stays off until 02/01/27.', "
            "['default', 'Mobile Network', 'resume', 'Turn On Again']") in call
    assert f"state warning=0 limit=7 sim={ICCID}" in out


def test_notify_a_second_alert_replaces_the_first(notify):
    out = notify(WARNING, WARNING, pre=[NOTE]).stdout
    calls = lines(out, "call=org.freedesktop.Notifications /org/freedesktop/Notifications "
                       "org.freedesktop.Notifications Notify")
    assert calls[0].startswith("('Mobile Network', uint32 0,") and calls[1].startswith("('Mobile Network', uint32 7,")


def test_notify_turn_on_again_resumes(notify):
    out = notify(LIMIT, "action|7|resume", "async-done|()", pre=[NOTE]).stdout
    assert (f"async=org.plinius.DataUsage /org/plinius/DataUsage org.plinius.DataUsage Resume('{ICCID}',) "
            "timeout=30000") in out


def test_notify_resume_that_fails_is_logged(notify):
    r = notify(LIMIT, "action|7|resume", "async-done|!not paused", pre=[NOTE])
    assert "Cannot turn mobile data back on: not paused" in r.stderr


def test_notify_tap_opens_mobile_network(notify):
    out = notify(WARNING, "action|7|default", pre=[NOTE]).stdout
    assert ("async=org.gnome.Settings /org/gnome/Settings org.freedesktop.Application ActivateAction("
            "'launch-panel', [<('wwan', @av [])>], @a{sv} {}) timeout=30000") in out


def test_notify_ignores_actions_of_other_notifications(notify):
    out = notify(WARNING, "action|8|default", "action|0|default", "action|7|resume", "rawnotify|ActionInvoked|(7,)",
                 pre=[NOTE]).stdout
    assert "async=" not in out


def test_notify_closed_forgets_the_notification(notify):
    out = notify(WARNING, LIMIT, "closed|7", "state", "closed|9", "rawnotify|NotificationClosed|(uint32 1,)",
                 "state", pre=[NOTE]).stdout
    assert lines(out, "state ") == [f"warning=0 limit=0 sim={ICCID}", f"warning=0 limit=0 sim={ICCID}"]


def test_notify_ignores_odd_alerts(notify):
    out = notify("alert|('x',)", f"alert|('{ICCID}', 'other', uint64 1, uint64 1, int64 1)", pre=[NOTE]).stdout
    assert " Notify(" not in out


def test_notify_without_a_notification_server(notify):
    r = notify(WARNING, "state")
    assert "Cannot show the notification" in r.stderr
    assert "state warning=0 limit=0 sim=-" in r.stdout


# ---- per app ----

PRIMARY_GSM = f"reply|Get /org/freedesktop/NetworkManager {NMI} PrimaryConnectionType|(<'gsm'>,)"
PRIMARY_WIFI = f"reply|Get /org/freedesktop/NetworkManager {NMI} PrimaryConnectionType|(<'802-11-wireless'>,)"
APP = "user.slice/user-1000.slice/user@1000.service/app.slice/app-gnome-org.gnome.Epiphany-1234.scope"
RESOLVED = "system.slice/systemd-resolved.service"
ANDROID = "lxc.payload.waydroid2/uid_10050"


def cgroups(du, *paths):
    ids = []
    for p in paths:
        d = du.dir / "cgroup" / p
        d.mkdir(parents=True, exist_ok=True)
        ids.append(d.stat().st_ino)
    return ids


def apps_of(out, key=KEY):
    """The apps of a SIM in the last dump: {app: (rx, tx)}"""
    last = out.rsplit("now iface=", 1)[-1]
    result = {}
    for line in last.splitlines():
        f = line.split(" ")
        if f[0] == "app" and f[1] == key:
            result[f[2]] = (int(f[3]), int(f[4]))
    return result


def test_mobile_interface_goes_into_the_bpf_map(du):
    du.counters("ccmni1", 0, 0)
    (du.dir / "net" / "ccmni1" / "ifindex").write_text("23\n")
    off = f"reply|Get /nm/2 {DEV} State|(<uint32 30>,)"
    out = du("nm-up", "mobile", off, "devstate|/nm/2", "mobile", pre=MOBILE).stdout
    assert lines(out, "bpf mobile") == ["+ 23", "- 23"]
    assert lines(out, "mobile map:") == [" 23", ""]


def test_mobile_interface_without_an_index_is_logged(du):
    du.counters("ccmni1", 0, 0)
    r = du("nm-up", pre=MOBILE)
    assert "No interface index of ccmni1, its apps are not counted" in r.stderr


def test_mobile_interface_the_map_refuses_is_logged(du):
    du.counters("ccmni1", 0, 0)
    (du.dir / "net" / "ccmni1" / "ifindex").write_text("23\n")
    r = du("nm-up", pre=MOBILE, env={"FAKE_BPF_FAIL": "update"})
    assert "Cannot count the apps on ccmni1: Argument list too long" in r.stderr


def test_each_cgroup_s_bytes_go_to_its_app(du):
    app, resolved = cgroups(du, APP, RESOLVED)
    du.counters("ccmni1", 0, 0)
    out = du("nm-up", f"usage|{app}|7000|1000", f"usage|{resolved}|300|200", "counters|ccmni1|9000|1500",
             "fire|10000", "dump", f"usage|{app}|7500|1100", "counters|ccmni1|9600|1600", "fire|10000", "dump",
             pre=MOBILE + [PRIMARY_GSM]).stdout
    first = out.split("fire 10000ms")[1]
    assert apps_of(first) == {"app/org.gnome.Epiphany": (7000, 1000),
                              "system/systemd-resolved.service": (300, 200),
                              "other": (1700, 300)}
    # Only what came since the last reading
    assert apps_of(out) == {"app/org.gnome.Epiphany": (7500, 1100),
                            "system/systemd-resolved.service": (300, 200),
                            "other": (1800, 300)}


def test_apps_are_kept_and_given_out_largest_first(du):
    app, resolved = cgroups(du, APP, RESOLVED)
    du.counters("ccmni1", 0, 0)
    du("nm-up", f"usage|{app}|100|100", f"usage|{resolved}|5000|0", "counters|ccmni1|5100|100", "fire|10000",
       pre=MOBILE + [PRIMARY_GSM])
    st = state_file(du)
    assert dict(st[f"{KEY} apps"]) == {"app/org.gnome.Epiphany": "100 100",
                                       "system/systemd-resolved.service": "5000 0"}
    out, reply = get_usage(du, ICCID, pre=ROOT)
    assert ("'apps': <[('system/systemd-resolved.service', uint64 5000, uint64 0), "
            "('app/org.gnome.Epiphany', 100, 100)]>") in reply
    assert apps_of(du("dump").stdout) == {"app/org.gnome.Epiphany": (100, 100),
                                          "system/systemd-resolved.service": (5000, 0)}


def test_broken_app_lines_in_the_state_file_are_skipped(du):
    write_state(du, f"[{KEY}]\ncycle-start=1798761600\n[{KEY} apps]\napp/a=1 2\napp/b=x\napp/c=1\n")
    assert apps_of(du("dump").stdout) == {"app/a": (1, 2)}


def test_a_new_period_starts_without_apps(du):
    write_state(du, f"[{KEY}]\ncycle-start=1798761600\n[{KEY} apps]\napp/a=1 2\n")
    out = du(f"method|1|:1.9|GetUsage|('{ICCID}',)", "dump", now=JAN15 + 31 * 86400).stdout
    assert apps_of(out) == {}


def test_forwarded_traffic_counts_for_android_and_tethering(du):
    du.counters("ccmni1", 0, 0)
    for i in ("waydroid0", "ap0", "usb0"):
        du.counters(i, 50, 50)
    # Clients sent (rx of their interface) what went out over mobile data (tx), and the reverse
    out = du("nm-up", "counters|waydroid0|550|3050", "counters|ap0|150|1050", "counters|usb0|50|50",
             "counters|ccmni1|4100|700", "fire|10000", "dump", pre=MOBILE + [PRIMARY_GSM]).stdout
    assert apps_of(out) == {"android": (3000, 500), "tethering": (1000, 100), "other": (100, 100)}


def test_forwarded_traffic_is_capped_at_what_the_interface_carried(du):
    du.counters("ccmni1", 0, 0)
    du.counters("waydroid0", 0, 0)
    du.counters("ap0", 0, 0)
    # The clients also talked to the phone itself: more than mobile data carried
    out = du("nm-up", "counters|waydroid0|6000|6000", "counters|ap0|2000|2000", "counters|ccmni1|4000|4000",
             "fire|10000", "dump", pre=MOBILE + [PRIMARY_GSM]).stdout
    assert apps_of(out) == {"android": (3000, 3000), "tethering": (1000, 1000)}


def test_forwarded_traffic_on_wifi_is_no_mobile_data(du):
    du.counters("ccmni1", 0, 0)
    du.counters("waydroid0", 0, 0)
    out = du("nm-up", "counters|waydroid0|0|6000", "counters|ccmni1|300|0", "fire|10000", "dump",
             pre=MOBILE + [PRIMARY_WIFI]).stdout
    assert apps_of(out) == {"other": (300, 0)}


def test_forwarded_traffic_before_mobile_data_came_up_is_left_out(du):
    du.counters("ccmni1", 0, 0)
    du.counters("waydroid0", 0, 0)
    off = [r for r in MOBILE if " State|" not in r] + [f"reply|Get /nm/2 {DEV} State|(<uint32 30>,)"]
    on = f"reply|Get /nm/2 {DEV} State|(<uint32 100>,)"
    out = du("nm-up", "counters|waydroid0|0|9000", on, "devstate|/nm/2", "counters|waydroid0|0|9500",
             "counters|ccmni1|600|0", "fire|10000", "dump", pre=off + [PRIMARY_GSM]).stdout
    assert apps_of(out) == {"android": (500, 0), "other": (100, 0)}


def test_android_s_own_cgroups_are_counted_on_its_interface(du):
    android, = cgroups(du, ANDROID)
    du.counters("ccmni1", 0, 0)
    out = du("nm-up", f"usage|{android}|5000|5000", "counters|ccmni1|200|0", "fire|10000", "dump",
             pre=MOBILE + [PRIMARY_GSM]).stdout
    assert apps_of(out) == {"other": (200, 0)}


def test_a_cgroup_gone_before_it_was_named(du):
    du.counters("ccmni1", 0, 0)
    out = du("nm-up", "usage|987654321|400|0", "counters|ccmni1|500|0", "fire|10000", "dump", "cache",
             "counters|ccmni1|510|0", "fire|10000", "cache", pre=MOBILE + [PRIMARY_GSM]).stdout
    assert apps_of(out) == {"other": (500, 0)}
    assert "bpf usage- 987654321" in out
    assert lines(out, "cache ") == ["keys=1 last=0", "keys=0 last=0"]


def test_cgroups_the_map_dropped_are_forgotten(du):
    app, = cgroups(du, APP)
    du.counters("ccmni1", 0, 0)
    out = du("nm-up", f"usage|{app}|10|0", "counters|ccmni1|10|0", "fire|10000", "cache", f"usage-gone|{app}",
             "counters|ccmni1|20|0", "fire|10000", "cache", pre=MOBILE + [PRIMARY_GSM]).stdout
    assert lines(out, "cache ") == ["keys=1 last=1", "keys=0 last=0"]


def test_unreadable_map_entries_are_skipped(du):
    app, = cgroups(du, APP)
    du.counters("ccmni1", 0, 0)
    out = du("nm-up", f"usage|{app}|10|0", "counters|ccmni1|10|0", "fire|10000", "dump",
             pre=MOBILE + [PRIMARY_GSM], env={"FAKE_BPF_LOOKUP_FAIL": "1"}).stdout
    assert apps_of(out) == {"other": (10, 0)}


def test_apps_beyond_the_limit_count_as_other(du):
    # MAX_APPS is 6 in the test copy
    paths = [f"system.slice/s{i}.service" for i in range(8)]
    ids = cgroups(du, *paths)
    du.counters("ccmni1", 0, 0)
    events = ["nm-up"] + [f"usage|{i}|1|0" for i in ids] + ["counters|ccmni1|8|0", "fire|10000", "dump"]
    out = du(*events, pre=MOBILE + [PRIMARY_GSM]).stdout
    a = apps_of(out)
    assert len(a) == 7 and a["other"] == (2, 0)
    assert sum(v[0] for v in a.values()) == 8


def test_odd_unit_names_are_kept_as_keys_the_state_file_holds(du):
    weird, = cgroups(du, "system.slice/odd=[x].service")
    du.counters("ccmni1", 0, 0)
    out = du("nm-up", f"usage|{weird}|5|0", "counters|ccmni1|5|0", "fire|10000", "dump",
             pre=MOBILE + [PRIMARY_GSM]).stdout
    assert apps_of(out) == {"system/odd__x_.service": (5, 0)}
    assert state_file(du)[f"{KEY} apps"]["system/odd__x_.service"] == "5 0"


def test_a_symlink_in_the_cgroup_tree_is_not_followed(du):
    app, = cgroups(du, APP)
    (du.dir / "cgroup" / "loop").symlink_to(du.dir / "cgroup")
    du.counters("ccmni1", 0, 0)
    out = du("nm-up", f"usage|{app}|5|0", "counters|ccmni1|5|0", "fire|10000", "dump",
             pre=MOBILE + [PRIMARY_GSM]).stdout
    assert apps_of(out) == {"app/org.gnome.Epiphany": (5, 0)}


@pytest.mark.parametrize("fail, message", [
    ("open", "Cannot open "),
    ("load", "Cannot load the BPF programs, no usage per app"),
    ("maps", "Cannot count per app: maps missing"),
    ("attach", "Cannot attach datausage_in: Operation not permitted"),
])
def test_without_the_bpf_programs_everything_is_other(du, fail, message):
    du.counters("ccmni1", 0, 0)
    r = du("nm-up", "counters|ccmni1|50|5", "fire|10000", "dump", "sigterm", pre=MOBILE + [PRIMARY_GSM],
           env={"FAKE_BPF_FAIL": fail})
    assert message in r.stderr
    assert "Counting mobile data per app" not in r.stderr
    assert apps_of(r.stdout) == {"other": (50, 5)}
    assert sims(r.stdout)[KEY]["rx"] == "50"
    # Nothing is left attached
    assert "bpf attach datausage_out" not in r.stdout


def test_without_the_cgroup_tree(du):
    shutil.rmtree(du.dir / "cgroup")
    r = du()
    assert "Cannot count per app: No such file or directory" in r.stderr
    (du.dir / "cgroup").mkdir()


@pytest.mark.parametrize("rel, key", [
    ("", "kernel"),
    ("lxc.payload.waydroid2/uid_10050/pid_7", "android"),
    ("lxc.monitor.waydroid2", "android"),
    (APP, "app/org.gnome.Epiphany"),
    ("user.slice/user-1000.slice/user@1000.service/app.slice/app-flatpak-org.mozilla.firefox-77.scope",
     "app/org.mozilla.firefox"),
    ("user.slice/user-1000.slice/user@1000.service/app.slice/dbus-:1.2-org.gnome.Settings@3.service",
     "app/org.gnome.Settings"),
    ("user.slice/user-1000.slice/user@1000.service/app.slice/dbus-:1.2-org.gnome.Clocks.service",
     "app/org.gnome.Clocks"),
    ("user.slice/user-1000.slice/user@1000.service/app.slice/app-dbus-:1.9-org.gnome.Maps.slice/x",
     "app/org.gnome.Maps"),
    ("user.slice/user-1000.slice/user@1000.service/app.slice/app-org.foo.Bar@abc.service", "app/org.foo.Bar"),
    ("user.slice/user-1000.slice/user@1000.service/app.slice/app-xyz-42.scope", "app/xyz"),
    ("user.slice/user-1000.slice/session-2.scope", "user/session.scope"),
    ("user.slice/user-1000.slice/user@1000.service/init.scope", "user/systemd"),
    ("user.slice/user-1000.slice/user@1000.service/session.slice/pipewire.service", "user/pipewire.service"),
    ("user.slice/user-1000.slice/user@1000.service/app.slice/app-gnome-foo.scope", "user/app-gnome-foo.scope"),
    ("user.slice/user-1000.slice/user@1000.service/app.slice/dbus-:1.2-@x.service", "user/dbus-:1.2-@x.service"),
    ("user.slice/user-1000.slice/user@1000.service/app.slice/dbus-:1.2-.service", "user/dbus-:1.2-.service"),
    ("system.slice/systemd-udevd.service/udev-worker", "system/systemd-udevd.service"),
    ("system.slice/systemd-fsck@dev-disk-by\\x2dlabel-root.service", "system/systemd-fsck@dev-disk-by-label-root.service"),
    ("system.slice/a\\x2", "system/system.slice"),
])
def test_what_a_cgroup_is(du, rel, key):
    out = du(f"key|{rel}").stdout
    assert lines(out, "key ") == [f"{rel}={key}"]

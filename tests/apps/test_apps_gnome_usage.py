# gnome-usage-plinius: which processes Usage lists as an app of their own. The patches are Vala and
# only built in the package; these tests check that each one replaces what it must and that the
# PKGBUILD applies them in order with matching checksums.

import hashlib
import re
import shutil
import subprocess

import pytest

from conftest import PKG

DIR = PKG / "gnome-usage-plinius"
WAYDROID = DIR / "0005-app-item-Count-Waydroid-s-nested-cgroups-as-Waydroid.patch"
HIDDEN = DIR / "0006-app-item-Keep-services-with-a-hidden-launcher-under-.patch"
NO_USER = DIR / "0007-app-item-Show-no-user-for-Waydroid-s-items.patch"
CACHED = DIR / "0008-app-item-Count-the-processes-Android-only-caches-as-.patch"
MEMORY = DIR / "0009-memory-Charge-apps-their-GPU-memory-list-the-rest-un.patch"
SERVICES = DIR / "0010-app-item-Count-the-services-an-app-s-launcher-names-.patch"
ASSISTANT = PKG / "plinius-ai" / "org.plinius.Assistant.desktop"


def lines(patch, sign):
    # The diff only: up to the signature line ("-- ") of git format-patch, without file headers
    diff = patch.read_text().split("\n-- \n")[0].split("\n---\n", 1)[1]
    return [l[1:] for l in diff.splitlines() if l.startswith(sign) and not l.startswith(sign * 3)]


def test_android_16_cgroups_count_as_waydroid():
    # Android 16 runs its processes below the container's cgroup (/lxc.payload.waydroid/apps/
    # uid_N/pid_N). Every exact comparison with the container's cgroup goes, the helper matches the
    # cgroup itself and what lies below it, not a container whose name only starts the same.
    removed = [l for l in lines(WAYDROID, "-") if '"/lxc.payload.waydroid"' in l]
    assert len(removed) == 3
    added = lines(WAYDROID, "+")
    assert [l.strip() for l in added if '"/lxc.payload.waydroid"' in l] == [
        '(cgroup == "/lxc.payload.waydroid" || ((!) cgroup).has_prefix ("/lxc.payload.waydroid/"));']
    assert sum("in_waydroid_cgroup (" in l for l in added) == 4  # definition + three callers


def test_hidden_launchers_make_no_app_of_a_service():
    added = "\n".join(lines(HIDDEN, "+"))
    assert not lines(HIDDEN, "-")  # only adds to the lookup
    # The check comes last in app_info_for_process, after unit, command line and Flatpak ID
    assert re.search(r"get_nodisplay \(\) \?\? false\) &&\s+!started_as_app \(cgroup\)\)\s+return null;",
                     added)
    # Started as an app: a scope of a launcher in the user's session, not a service, not the
    # session's own scope (session-N.scope, where phoc runs)
    body = added[added.index("private static bool started_as_app"):]
    assert 'has_prefix ("/user.slice/")' in body
    assert 'unit.has_suffix (".scope")' in body
    assert 'unit.has_prefix ("app-") || unit.has_prefix ("gnome-launched-")' in body


def test_waydroid_items_show_no_host_user():
    # Android's user IDs (0 init, 1000 system apps, 10000+ apps) mean nothing on the host: no
    # account lookup for Waydroid's items, and the row hides the tag before it looks at the user
    added = "\n".join(lines(NO_USER, "+"))
    assert re.search(r"if \(!this\.in_waydroid \(\)\)\s+load_user_account\.begin \(\);", added)
    assert "public bool in_waydroid ()" in added
    # In the row, ahead of the user comparison (a context line of the hunk)
    assert re.search(r"\n\+\s+if \(app\.in_waydroid \(\)\)\n\+\s+return false;\n \s+return app\.user == null",
                     NO_USER.read_text())
    assert [l.strip() for l in lines(NO_USER, "-")] == ["load_user_account.begin ();",
                                                       "private bool in_waydroid () {"]


def test_processes_android_only_caches_count_as_waydroid():
    # Android keeps the process of an app it no longer shows (Settings after every start, its
    # FallbackHome): from oom_score_adj 900 on (CACHED_APP_MIN_ADJ) it is no running app
    text = CACHED.read_text()
    added = "\n".join(lines(CACHED, "+"))
    assert "private const int ANDROID_CACHED_APP_MIN_ADJ = 900;" in added
    assert '"/proc/%d/oom_score_adj".printf ((int) pid)' in added
    assert "return int.parse (contents.strip ()) >= ANDROID_CACHED_APP_MIN_ADJ;" in added
    # An unreadable file (the process is gone) leaves the process where it is
    assert re.search(r"catch \(FileError e\) \{\s+return false;", added)
    # In the Waydroid branch of the lookup: a cached process of an app falls back to Waydroid
    assert [l.strip() for l in lines(CACHED, "-")] == [
        'return appid_map[p.cmdline] ?? appid_map["system_waydroid"];']
    assert re.search(r"AppInfo\? app = appid_map\[p\.cmdline\];\s+if \(app != null && android_cached \(p\.pid\)\)"
                     r"\s+app = null;\s+return app \?\? appid_map\[\"system_waydroid\"\];", added)
    # Android brings the same process to the front again: Waydroid's processes are looked at
    # at every update of a known process and move when their item is no longer the right one
    assert re.search(r"\n \s+update_process \(ref p\);\n\+\s+if \(AppItem\.in_waydroid_cgroup \(p\.cgroup\)\)"
                     r"\n\+\s+refile_android_process \(p\);\n \n \s+i\+\+; j\+\+;", text)
    body = added[added.index("private void refile_android_process"):]
    assert "item == app_table[get_app_id_for_process (p)]" in body
    assert body.index("item.remove_process (p);") < body.index("process_added (p);")


def new_file(patch, path):
    # A file the patch creates: every line of its hunk is an added one
    text = patch.read_text().split("\n-- \n")[0]
    part = text.split(f"diff --git a/{path} b/{path}\n", 1)[1].split("\ndiff --git ", 1)[0]
    assert "new file mode" in part.split("@@", 1)[0]
    body = part.split("\n@@", 1)[1].split("\n", 1)[1]
    return "".join(l[1:] + "\n" for l in body.splitlines())


# /proc/mtk_mali/gpu_memory as the driver writes it: the device total, then one line per GPU
# context with its pages and the process that opened it
GPU_MEMORY = """mali0                 121136
  kctx-0x0000000094603dd8       6154     172471
  kctx-0x00000000d104bd4c      45623     136968
  kctx-0x00000000dfb8d5a7      53617       3275
  kctx-0x00000000dfb8d5a8        100       3275
\tkctx-0x00000000dfb8d5a9\t7\t42
  kctx-0x0000000000000001        abc       4242
  kctx-0x0000000000000002         12          0
  kctx-0x0000000000000003         12 9999999999
  kctx-0x0000000000000004         12
  kctx-0x0000000000000005         12        077
"""

HARNESS = """
int main (string[] args) {
    var bytes = args.length > 2 ? Usage.GpuMemory.read (args[1])
                                : Usage.GpuMemory.parse (args[1], 4096);
    var pids = bytes.get_keys ();
    pids.sort ((a, b) => a - b);
    foreach (int pid in pids)
        print ("%d %s\\n", pid, bytes[pid].to_string ());
    return 0;
}
"""


@pytest.fixture(scope="module")
def gpu_memory(tmp_path_factory):
    # The parser of the patch, built with a small main: parse(contents) or read(path)
    if not shutil.which("valac"):
        pytest.skip("valac is not installed")
    d = tmp_path_factory.mktemp("gpu-memory")
    (d / "gpu-memory.vala").write_text(new_file(MEMORY, "src/gpu-memory.vala"))
    (d / "main.vala").write_text(HARNESS)
    subprocess.run(["valac", "-q", "-d", str(d), "-o", str(d / "gpu"), "--pkg", "posix",
                    str(d / "gpu-memory.vala"), str(d / "main.vala")],
                   check=True, capture_output=True, cwd=d)

    def run(*args):
        out = subprocess.run([str(d / "gpu"), *map(str, args)], check=True, capture_output=True,
                             text=True).stdout
        return {int(pid): int(b) for pid, b in (l.split() for l in out.splitlines())}
    return run


def test_gpu_memory_is_charged_to_the_process_that_opened_the_context(gpu_memory):
    # Pages times the page size; a process with two contexts gets both, tabs count as spaces.
    # The total line, unreadable numbers, PID 0, a PID beyond int, a short line are left out;
    # numbers are decimal ("077" is 77, not octal)
    assert gpu_memory(GPU_MEMORY) == {
        42: 7 * 4096,
        77: 12 * 4096,
        3275: (53617 + 100) * 4096,
        136968: 45623 * 4096,
        172471: 6154 * 4096,
    }
    assert gpu_memory("") == {}


def test_gpu_memory_is_read_with_the_page_size_and_empty_without_the_driver(gpu_memory, tmp_path):
    import os
    f = tmp_path / "gpu_memory"
    f.write_text(GPU_MEMORY)
    page = os.sysconf("SC_PAGESIZE")
    assert gpu_memory(f, "read")[136968] == 45623 * page
    assert gpu_memory(tmp_path / "missing", "read") == {}
    assert 'public const string MTK_MALI_GPU_MEMORY = "/proc/mtk_mali/gpu_memory";' in \
        new_file(MEMORY, "src/gpu-memory.vala")


def test_apps_carry_their_gpu_memory_and_system_the_rest():
    text = MEMORY.read_text()
    added = "\n".join(lines(MEMORY, "+"))
    # The table is read once per update, before the processes are looked at
    assert re.search(r"swap_total = swap\.total;\n\+\n\+\s+/\* GPU \*/\n\+\s+gpu_memory = GpuMemory\.read \(\);",
                     text)
    assert [l.strip() for l in lines(MEMORY, "-")] == [
        "process.mem_usage = proc_mem.resident - proc_mem.share;"]
    assert "process.mem_usage = proc_mem.resident - proc_mem.share + (gpu ?? 0);" in added
    # After every item has summed up its processes, System gets what none of them accounts for,
    # never less than its own processes
    assert re.search(r"\n \s+app\.remove_processes \(\);\n\+\s+add_unaccounted_memory_to_system \(\);", text)
    body = added[added.index("private void add_unaccounted_memory_to_system"):]
    assert 'AppItem? system = app_table["system"];' in body
    assert re.search(r"if \(system == null\)\s+return;", body)  # "Group system processes" off
    assert re.search(r"foreach \(var app in app_table\.get_values \(\)\)\s+listed \+= app\.mem_usage;", body)
    assert re.search(r"if \(ram_usage > listed\)\s+system\.add_unaccounted_memory \(ram_usage - listed\);",
                     body)
    assert re.search(r"public void add_unaccounted_memory \(uint64 bytes\) \{\s+this\.mem_usage \+= bytes;", added)
    assert "+  'gpu-memory.vala',\n   'graph-box.vala'," in text


SERVICES_HARNESS = """
int main (string[] args) {
    var services = new Usage.AppServices ();
    int i = 1;
    for (; i < args.length && args[i] != "--"; i++) {
        var info = new DesktopAppInfo.from_filename (args[i]);
        if (info != null)
            services.add ((!) info);
    }
    for (i++; i < args.length; i++) {
        AppInfo? app = services.lookup (args[i] == "null" ? null : args[i]);
        print ("%s\\n", app != null ? Path.get_basename (((DesktopAppInfo) app).get_filename ()) : "-");
    }
    return 0;
}
"""

USER_APP_SLICE = "/user.slice/user-32011.slice/user@32011.service/app.slice/"


@pytest.fixture(scope="module")
def app_services(tmp_path_factory):
    # The lookup of the patch, built with a small main: launchers, "--", then cgroups; prints the
    # launcher a cgroup counts for, "-" for none
    if not shutil.which("valac"):
        pytest.skip("valac is not installed")
    d = tmp_path_factory.mktemp("app-services")
    (d / "app-services.vala").write_text(new_file(SERVICES, "src/app-services.vala"))
    (d / "main.vala").write_text(SERVICES_HARNESS)
    subprocess.run(["valac", "-q", "-X", "-w", "-d", str(d), "-o", str(d / "services"), "--pkg", "gio-unix-2.0",
                    str(d / "app-services.vala"), str(d / "main.vala")],
                   check=True, capture_output=True, cwd=d)

    def run(launchers, cgroups):
        out = subprocess.run([str(d / "services"), *map(str, launchers), "--", *cgroups],
                             check=True, capture_output=True, text=True).stdout
        return out.splitlines()
    return run


def launcher(path, services, hidden=False):
    path.write_text("[Desktop Entry]\nName=App\nExec=true\nType=Application\n"
                    + ("NoDisplay=true\n" if hidden else "")
                    + (f"X-Usage-Services={services}\n" if services is not None else ""))
    return path


def test_services_a_launcher_names_count_for_its_app(app_services, tmp_path):
    a = launcher(tmp_path / "a.desktop", "one.service; two.service ;x.scope;.service;a/b.service;")
    b = launcher(tmp_path / "b.desktop", "two.service;three.service", hidden=True)
    c = launcher(tmp_path / "c.desktop", None)
    assert app_services([a, b, c], [
        USER_APP_SLICE + "one.service",
        USER_APP_SLICE + "two.service",      # a named it first
        USER_APP_SLICE + "three.service",    # a hidden launcher keeps what it names
        USER_APP_SLICE + "x.scope",          # only services
        USER_APP_SLICE + ".service",
        USER_APP_SLICE + "b.service",        # no paths in the list
        USER_APP_SLICE + "four.service",
        "/system.slice/one.service",         # a system service of the same name
        "/user.slice/user-32011.slice/one.service",  # not below the user's manager
        "null",
    ]) == ["a.desktop", "a.desktop", "b.desktop", "-", "-", "-", "-", "-", "-", "-"]


def test_the_assistant_and_its_services_are_one_entry(app_services, tmp_path):
    # The real launcher: the assistant, its language model and its wake word, each a user service
    # of their packages, count for "Assistant" with its icon
    units = {"plinius-ai-assistant.service": PKG / "plinius-ai",
             "plinius-ai-llm.service": PKG / "plinius-ai",
             "plinius-wakeword.service": PKG / "plinius-wakeword"}
    for unit, pkg in units.items():
        assert (pkg / unit).is_file(), unit
        assert unit in (pkg / "PKGBUILD").read_text()
    # GLib skips a launcher whose program is not installed: the host has no plinius-ai-conversations
    entry = ASSISTANT.read_text()
    copy = tmp_path / ASSISTANT.name
    copy.write_text(entry.replace("\nExec=plinius-ai-conversations\n", "\nExec=true\n"))
    assert app_services([copy], [USER_APP_SLICE + u for u in units]) == [ASSISTANT.name] * 3
    assert "\nIcon=org.plinius.Assistant\n" in entry and "\nNoDisplay" not in entry


def test_services_are_looked_up_before_unit_names_and_launchers():
    text = SERVICES.read_text()
    added = "\n".join(lines(SERVICES, "+"))
    assert not lines(SERVICES, "-")  # only adds
    # Each launcher is offered, hidden ones too; the lookup comes right after Waydroid's, ahead of
    # the unit name, the command line and the hidden-launcher rule
    assert re.search(r"if \(dai != null\)\s+services\.add \(\(!\) dai\);", added)
    assert re.search(r'return app \?\? appid_map\["system_waydroid"\];\n \s+\}\n \n(\+.*\n)*?'
                     r'\+\s+info = services\.lookup \(cgroup\);\n\+\s+if \(info != null\)\n\+\s+return info;', text)
    assert "+  'app-services.vala'," in text
    assert 'public const string KEY = "X-Usage-Services";' in new_file(SERVICES, "src/app-services.vala")


def test_pkgbuild_applies_every_patch_in_order_with_its_checksum():
    pkgbuild = (DIR / "PKGBUILD").read_text()
    patches = sorted(p.name for p in DIR.glob("*.patch"))
    assert [n for n in patches] == [f"{i:04d}-" + n[5:] for i, n in enumerate(patches, 1)]
    applied = re.findall(r'patch -d gnome-usage -Np1 -i "\$srcdir/([^"]+)"', pkgbuild)
    assert applied == patches
    source = re.search(r"source=\((.*?)\)", pkgbuild, re.S).group(1).split()
    sums = re.findall(r"'([0-9a-f]{64}|SKIP)'", pkgbuild)
    assert [s for s in source if s.endswith(".patch")] == patches
    assert len(sums) == len(source)
    for name, digest in zip(source[1:], sums[1:]):
        assert hashlib.sha256((DIR / name).read_bytes()).hexdigest() == digest, name

# File Sharing on the Sharing page (cc-plinius-file-sharing.c, hooked in by patch 0106): the
# address row shows dav://<Avahi's name>:<port> while gnome-user-share's Apache runs (its pid in
# ~/.config/user-share/pid, "Listen N" on that process's command line, read from a stand-in /proc
# in the program's root), a hint and an unusable copy button while it does not, checked again
# every 2 seconds while the row is shown. The password goes to ~/.config/user-share/passwd in
# Apache's htdigest format, 0600, its directory made when missing; an empty one removes the file;
# the entry shows dots only when a password is set. Avahi is a fake on the test's system bus.

import hashlib
import shutil
import socket
import stat

import pytest

from gcc_harness import build_panel, call, dump, gcc_session, gcc_world, settle, wait_for  # noqa: F401

AVAHI = "org.freedesktop.Avahi"
AVAHI_XML = """<node><interface name='org.freedesktop.Avahi.Server'>
<method name='GetHostNameFqdn'><arg type='s' direction='out'/></method>
</interface></node>"""
HINT = "Shown while File Sharing is on"
REALM = "Please log in as the user guest"

GLUE = r'''
#include "gcc_driver.h"
#include "cc-plinius-file-sharing.h"

#include <glib/gstdio.h>

static GtkWidget *entry;

void
gcc_test_setup (GccTest *t)
{
    GtkWidget *group = adw_preferences_group_new ();
    GtkWidget *row = adw_action_row_new ();
    GtkWidget *copy = gtk_button_new_from_icon_name ("edit-copy-symbolic");

    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (row), "File Sharing Address");
    gtk_widget_set_tooltip_text (copy, "Copy");
    adw_action_row_add_suffix (ADW_ACTION_ROW (row), copy);
    entry = adw_password_entry_row_new ();
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (entry), "Password");
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (group), row);
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (group), entry);
    adw_preferences_page_add (t->page, ADW_PREFERENCES_GROUP (group));
    cc_plinius_file_sharing_setup (ADW_ACTION_ROW (row), copy, GTK_EDITABLE (entry));
}

gboolean
gcc_test_call (GccTest *t, const char *name, JsonArray *args, JsonBuilder *result)
{
    if (g_str_equal (name, "entry_text")) {
        json_builder_add_string_value (result, gtk_editable_get_text (GTK_EDITABLE (entry)));
        return TRUE;
    }
    if (g_str_equal (name, "write")) {
        cc_plinius_file_sharing_write_password (json_array_get_string_element (args, 0));
        json_builder_add_null_value (result);
        return TRUE;
    }
    if (g_str_equal (name, "rename")) {
        g_assert (g_rename (json_array_get_string_element (args, 0), json_array_get_string_element (args, 1)) == 0);
        json_builder_add_null_value (result);
        return TRUE;
    }
    if (g_str_equal (name, "write_null")) {
        cc_plinius_file_sharing_write_password (NULL);
        json_builder_add_null_value (result);
        return TRUE;
    }
    return FALSE;
}
'''


@pytest.fixture(scope="module")
def program(gcc_session, tmp_path_factory):
    return build_panel(gcc_session, tmp_path_factory.mktemp("file-sharing"), "file-sharing",
                       ["cc-plinius-file-sharing.c"], GLUE,
                       replacements={"cc-plinius-file-sharing.c": [('"/proc"', '"{root}/proc"')]})


class Share:
    def __init__(self, program, world):
        self.root = program.root
        for d in list(self.root.iterdir()):
            shutil.rmtree(d) if d.is_dir() else d.unlink()
        self.world = world
        self.dir = world.home / ".config" / "user-share"

    def server(self, pid=4242, args=("/usr/bin/httpd", "-f", "/usr/share/gnome-user-share/dav_user_2.4.conf",
                                     "-C", "Listen 4711", "-D", "RequirePasswordAlways"), pid_text=None):
        """gnome-user-share's Apache: its pid file and the process's command line"""
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.dir / "pid").write_text(pid_text if pid_text is not None else f"{pid}\n")
        if args is not None:
            proc = self.root / "proc" / str(pid)
            proc.mkdir(parents=True, exist_ok=True)
            (proc / "cmdline").write_bytes(b"".join(a.encode() + b"\0" for a in args))

    def avahi(self, name="plinius-2.local", **kw):
        self.world.service("system", AVAHI, "/", AVAHI_XML, replies={"GetHostNameFqdn": f"({name!r},)"}, **kw)

    def passwd(self):
        return self.dir / "passwd"


@pytest.fixture
def share(program, gcc_world):
    return Share(program, gcc_world)


def fallback_host():
    name = socket.gethostname()
    return name if "." in name else f"{name}.local"


def address(screen):
    return screen.one(type="AdwActionRow", text="File Sharing Address")["subtitle"]


def copy_usable(screen):
    return screen.one(type="GtkButton", tooltip="Copy").get("sensitive", True)


def test_address_with_avahis_name_and_the_port(program, gcc_world, share):
    share.server()
    share.avahi()
    r = gcc_world.run(program, [wait_for(type="AdwActionRow", subtitle="dav://plinius-2.local:4711"),
                                dump("main")])
    s = r.dump("main")
    assert address(s) == "dav://plinius-2.local:4711"
    assert copy_usable(s) is True
    assert not r.warnings()


@pytest.mark.parametrize("kw", [{}, {"own": False}])
def test_without_avahi_the_host_name_with_local(program, gcc_world, share, kw):
    share.server()
    if kw:
        share.avahi(**kw)
    r = gcc_world.run(program, [settle(300), dump("main")])
    assert address(r.dump("main")) == f"dav://{fallback_host()}:4711"
    assert not r.warnings()


def test_an_empty_name_from_avahi_keeps_the_host_name(program, gcc_world, share):
    share.server()
    share.avahi(name="")
    r = gcc_world.run(program, [settle(300), dump("main")])
    assert address(r.dump("main")) == f"dav://{fallback_host()}:4711"


def test_no_system_bus(program, gcc_world, share):
    share.server()
    r = gcc_world.run(program, [settle(200), dump("main")], system_bus=False)
    assert address(r.dump("main")) == f"dav://{fallback_host()}:4711"
    assert not r.warnings()


@pytest.mark.parametrize("server", [
    None,                                                     # never started: no pid file
    {"args": None},                                           # stale pid file: no such process
    {"args": ("/usr/bin/sleep", "60")},                       # the pid now belongs to another process
    {"args": ("/usr/bin/httpd", "-C", "Listen 0")},           # no port
    {"args": ("/usr/bin/httpd", "-C", "Listen 70000")},
    {"args": ("/usr/bin/httpd", "-C", "Listen http")},
    {"pid_text": "not a pid\n"},
    {"pid_text": "0\n"},
    {"pid_text": ""},
])
def test_hint_while_the_server_does_not_run(program, gcc_world, share, server):
    if server is not None:
        share.server(**server)
    share.avahi()
    r = gcc_world.run(program, [settle(200), dump("main")])
    s = r.dump("main")
    assert address(s) == HINT
    assert copy_usable(s) is False
    assert not r.warnings()


def test_follows_the_server(program, gcc_world, share, tmp_path):
    """The server starts while the row is shown and stops again: the row follows (every 2 s)."""
    share.avahi()
    share.server()
    pid_file = share.dir / "pid"
    parked = tmp_path / "pid"
    pid_file.rename(parked)
    r = gcc_world.run(program, [
        settle(200), dump("before"),
        call("rename", str(parked), str(pid_file)),
        wait_for(type="AdwActionRow", subtitle="dav://plinius-2.local:4711", timeout=3000), dump("running"),
        call("rename", str(pid_file), str(parked)),
        wait_for(type="AdwActionRow", subtitle=HINT, timeout=3000), dump("stopped")])
    assert address(r.dump("before")) == HINT
    assert copy_usable(r.dump("running")) is True
    assert copy_usable(r.dump("stopped")) is False
    assert not r.warnings()


@pytest.mark.parametrize("content, shown", [(None, ""), ("", ""), ("guest:realm:0123\n", "password")])
def test_the_entry_shows_dots_only_with_a_password(program, gcc_world, share, content, shown):
    if content is not None:
        share.dir.mkdir(parents=True)
        share.passwd().write_text(content)
    r = gcc_world.run(program, [call("entry_text")])
    assert r.value("entry_text") == shown


def test_the_password_is_written_also_before_the_first_start(program, gcc_world, share):
    assert not share.dir.exists()
    r = gcc_world.run(program, [call("write", "s3cret äöü")])
    assert not r.warnings()
    digest = hashlib.md5(f"guest:{REALM}:s3cret äöü".encode()).hexdigest()
    assert share.passwd().read_text() == f"guest:{REALM}:{digest}\n"
    assert stat.S_IMODE(share.passwd().stat().st_mode) == 0o600
    assert stat.S_IMODE(share.dir.stat().st_mode) == 0o700


def test_a_new_password_replaces_the_old_one_and_keeps_the_directory(program, gcc_world, share):
    share.dir.mkdir(mode=0o755, parents=True)
    share.dir.chmod(0o755)  # as gnome-user-share makes it
    share.passwd().write_text("old\n")
    share.passwd().chmod(0o644)
    gcc_world.run(program, [call("write", "new")])
    digest = hashlib.md5(f"guest:{REALM}:new".encode()).hexdigest()
    assert share.passwd().read_text() == f"guest:{REALM}:{digest}\n"
    assert stat.S_IMODE(share.passwd().stat().st_mode) == 0o600
    assert stat.S_IMODE(share.dir.stat().st_mode) == 0o755


@pytest.mark.parametrize("op", [("write", ""), ("write_null",)])
@pytest.mark.parametrize("there", [True, False])
def test_an_empty_password_removes_the_file(program, gcc_world, share, op, there):
    if there:
        share.dir.mkdir(parents=True)
        share.passwd().write_text("guest:x:y\n")
    r = gcc_world.run(program, [call(*op)])
    assert not share.passwd().exists()
    assert not r.warnings()


def test_failures_are_warnings(program, gcc_world, share):
    # The directory is a file
    share.dir.parent.mkdir(parents=True, exist_ok=True)
    share.dir.write_text("")
    r = gcc_world.run(program, [call("write", "pw")])
    assert [m["message"] for m in r.warnings()] == [f"Could not create {share.dir}: Not a directory"]
    share.dir.unlink()
    # The directory cannot be written
    share.dir.mkdir()
    share.dir.chmod(0o500)
    try:
        r = gcc_world.run(program, [call("write", "pw")])
        msgs = [m["message"] for m in r.warnings()]
        assert len(msgs) == 1 and msgs[0].startswith(f"Could not write {share.passwd()}: "), msgs
    finally:
        share.dir.chmod(0o700)
    # The password file is a directory that is not empty: it cannot be removed
    (share.passwd() / "x").mkdir(parents=True)
    r = gcc_world.run(program, [call("write", "")])
    msgs = [m["message"] for m in r.warnings()]
    assert len(msgs) == 1 and msgs[0].startswith(f"Could not remove {share.passwd()}: "), msgs

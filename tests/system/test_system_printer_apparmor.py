# plinius-pdf-printer (keeps a PDF queue that is never the default next to a real printer) and
# plinius-apparmor-load (loads only the phone's own profiles), with their install scripts and
# the "expected" list GNOME Settings compares against. lpstat/lpadmin/apparmor_parser are stubs.

import re
import subprocess

import pytest

from conftest import PKG
from system_helpers import call_scriptlet, rewritten_copy, run, scriptlet

PDF = PKG / "plinius-pdf-printer"
AA = PKG / "plinius-apparmor"


# --- plinius-pdf-printer ---

def printer(fake_bin, *, running=True, pdf=True, default=None, dests=("PDF",)):
    fake_bin.stub("lpstat", f'''
[ "$LC_ALL" = C ] || exit 9
case $1 in
-r) exit {0 if running else 1} ;;
-p) [ "$2" = PDF ] && exit {0 if pdf else 1}; exit 1 ;;
-d) {f'echo "system default destination: {default}"' if default else 'echo "no system default destination"'} ;;
-e) printf "%s\\n" {" ".join(dests)} ;;
esac''')
    fake_bin.stub("lpadmin")
    r = run(["sh", PDF / "plinius-pdf-printer"], fake_bin.env(isolated=True, LC_ALL="de_DE.UTF-8"))
    assert r.returncode == 0, r.stderr
    return fake_bin.calls("lpadmin")


def test_pdf_nothing_without_scheduler(fake_bin):
    assert printer(fake_bin, running=False, pdf=False) == []


def test_pdf_queue_created_and_made_default_when_alone(fake_bin):
    calls = printer(fake_bin, pdf=False, dests=())
    assert calls[0][:6] == ["-p", "PDF", "-E", "-v", "cups-pdf:/", "-m"]
    assert "printer-is-shared=false" in calls[0]
    assert calls[1:] == [["-d", "PDF"]]


def test_pdf_real_printer_replaces_pdf_as_default(fake_bin):
    assert printer(fake_bin, default="PDF", dests=("PDF", "Laser")) == [["-d", "Laser"]]


def test_pdf_real_printer_becomes_default_when_none_is_set(fake_bin):
    assert printer(fake_bin, dests=("PDF", "Office")) == [["-d", "Office"]]


def test_pdf_users_choice_of_a_real_printer_stays(fake_bin):
    assert printer(fake_bin, default="Office", dests=("PDF", "Laser", "Office")) == []


def test_pdf_stays_default_when_alone(fake_bin):
    # Nothing to change: no lpadmin, so its own write does not start the path unit again
    assert printer(fake_bin, default="PDF", dests=("PDF",)) == []


def test_pdf_similar_name_is_a_real_printer(fake_bin):
    assert printer(fake_bin, default="PDF", dests=("PDF", "PDF-Office")) == [["-d", "PDF-Office"]]


def test_pdf_install_enables_and_starts_only_on_running_system(tmp_path, fake_bin):
    fake_bin.stub("systemctl")
    run_dir = tmp_path / "run-systemd"
    script = scriptlet("plinius-pdf-printer", tmp_path, {"/run/systemd/system": run_dir})
    env = fake_bin.env(isolated=True)
    assert call_scriptlet(script, "post_install", env).returncode == 0
    assert fake_bin.calls("systemctl") == [
        ["enable", "plinius-pdf-printer.service", "plinius-pdf-printer.path"]]
    run_dir.mkdir()
    assert call_scriptlet(script, "post_install", env).returncode == 0
    assert fake_bin.calls("systemctl")[1:] == [
        ["enable", "plinius-pdf-printer.service", "plinius-pdf-printer.path"],
        ["start", "plinius-pdf-printer.path"], ["start", "plinius-pdf-printer.service"]]
    assert call_scriptlet(script, "pre_remove", env).returncode == 0
    assert fake_bin.calls("systemctl")[-1] == [
        "disable", "--now", "plinius-pdf-printer.path", "plinius-pdf-printer.service"]


# --- plinius-apparmor-load ---

class Loader:
    def __init__(self, tmp_path, fake_bin):
        self.tmp = tmp_path
        self.bin = fake_bin
        self.profiles = tmp_path / "profiles"
        self.profiles.mkdir()
        for name in ("plinius.a", "plinius.b", "plinius.c"):
            (self.profiles / name).write_text(f"profile {name} {{}}\n")
        (self.profiles / "subdir").mkdir()  # only files are profiles
        self.conf = tmp_path / "etc"
        self.conf.mkdir()
        self.cache = tmp_path / "cache"
        self.sec = tmp_path / "security"
        (self.sec / "apparmor").mkdir(parents=True)
        (self.sec / "lsm").write_text("capability,landlock,lockdown,yama,apparmor,bpf\n")
        (self.sec / "apparmor/profiles").write_text(
            "plinius.a (complain)\nlsb_release (enforce)\nplinius.b (enforce)\n")
        self.script = rewritten_copy(AA / "plinius-apparmor-load", tmp_path / "load", {
            "/usr/share/plinius-apparmor/profiles": self.profiles,
            "conf=/etc/plinius-apparmor": f"conf={self.conf}",
            "/var/cache/plinius-apparmor": self.cache,
            "/sys/kernel/security": self.sec,
        }, check_left=("/sys/", "=/etc", "=/var/", "=/usr/"))
        fake_bin.stub("apparmor_parser", 'case "${@: -1}" in *plinius.b) exit 1 ;; esac')

    def run(self, *args):
        return run(["sh", self.script, *args], self.bin.env(isolated=True))

    def loaded(self):
        return [c[-1].rsplit("/", 1)[-1] for c in self.bin.calls("apparmor_parser")]


@pytest.fixture
def loader(tmp_path, fake_bin):
    return Loader(tmp_path, fake_bin)


def test_apparmor_loads_each_profile_and_survives_a_bad_one(loader):
    r = loader.run()
    assert r.returncode == 0  # never fails the boot
    assert loader.loaded() == ["plinius.a", "plinius.b", "plinius.c"]
    assert loader.bin.calls("apparmor_parser")[0] == [
        "--replace", "--write-cache", f"--cache-loc={loader.cache}",
        str(loader.profiles / "plinius.a")]
    assert "plinius.b could not be loaded" in r.stderr and "1 profile(s) not loaded" in r.stderr
    assert loader.cache.is_dir()


def test_apparmor_complain_switch(loader):
    (loader.conf / "complain").touch()
    assert loader.run().returncode == 0
    assert all("--Complain" in c for c in loader.bin.calls("apparmor_parser"))


def test_apparmor_off_switch(loader):
    (loader.conf / "off").touch()
    r = loader.run()
    assert r.returncode == 0 and "nothing loaded" in r.stdout
    assert loader.bin.calls("apparmor_parser") == []


def test_apparmor_inactive_kernel(loader):
    (loader.sec / "lsm").write_text("capability,landlock,yama\n")
    r = loader.run()
    assert r.returncode == 0 and "not active" in r.stdout
    assert loader.bin.calls("apparmor_parser") == []


def test_apparmor_lsm_word_match(loader):
    # "apparmor" has to be a whole entry of the list, not part of a longer name
    (loader.sec / "lsm").write_text("capability,notapparmorx\n")
    loader.run()
    assert loader.bin.calls("apparmor_parser") == []


def test_apparmor_status_lists_only_plinius_profiles(loader):
    r = loader.run("--status")
    assert r.returncode == 0
    assert r.stdout == "plinius.a (complain)\nplinius.b (enforce)\n"
    assert loader.bin.calls("apparmor_parser") == []


def test_apparmor_pre_remove_unloads_every_profile(tmp_path, fake_bin):
    profiles = tmp_path / "profiles"
    profiles.mkdir()
    (profiles / "plinius.x").write_text("")
    (profiles / "plinius.y").write_text("")
    fake_bin.stub("apparmor_parser", "exit 1")  # not loaded: still no failure
    script = scriptlet("plinius-apparmor", tmp_path, {
        "/usr/share/plinius-apparmor/profiles": profiles,
        "/usr/lib/plinius-apparmor/plinius-apparmor-load": fake_bin.stub("load"),
        "/run/systemd/system": tmp_path / "no-systemd",
    })
    env = fake_bin.env(isolated=True)
    assert call_scriptlet(script, "pre_remove", env).returncode == 0
    assert fake_bin.calls("apparmor_parser") == [["--remove", str(profiles / "plinius.x")],
                                                 ["--remove", str(profiles / "plinius.y")]]


def install_script(tmp_path, fake_bin, *, systemd):
    run_dir = tmp_path / "run-systemd"
    if systemd:
        run_dir.mkdir()
    return scriptlet("plinius-apparmor", tmp_path, {
        "/usr/lib/plinius-apparmor/plinius-apparmor-load": fake_bin.stub("load", "exit 1"),
        "/run/systemd/system": run_dir,
    })


def test_apparmor_upgrade_loads_through_systemd(tmp_path, fake_bin):
    # pacman may run in an SSH session (profile plinius.ssh), which may not load policy itself
    fake_bin.stub("systemctl")
    script = install_script(tmp_path, fake_bin, systemd=True)
    assert call_scriptlet(script, "post_upgrade", fake_bin.env(isolated=True)).returncode == 0
    assert fake_bin.calls("systemctl") == [["daemon-reload"], ["restart", "plinius-apparmor.service"]]
    assert fake_bin.calls("load") == []


def test_apparmor_install_loads_directly_when_systemd_fails(tmp_path, fake_bin):
    fake_bin.stub("systemctl", '[ "$1" = restart ] && exit 1; exit 0')
    script = install_script(tmp_path, fake_bin, systemd=True)
    assert call_scriptlet(script, "post_install", fake_bin.env(isolated=True)).returncode == 0
    assert fake_bin.calls("load") == [[]]


def test_apparmor_install_without_systemd_loads_directly(tmp_path, fake_bin):
    # The image build's chroot: no service manager, a failing loader does not fail the install
    fake_bin.stub("systemctl", "exit 1")
    script = install_script(tmp_path, fake_bin, systemd=False)
    assert call_scriptlet(script, "post_install", fake_bin.env(isolated=True)).returncode == 0
    assert fake_bin.calls("systemctl") == [["daemon-reload"]]
    assert fake_bin.calls("load") == [[]]


# --- the expected list and the profiles of the package ---

def pkgbuild_arrays(*names):
    # Sourcing a PKGBUILD only sets variables and defines functions
    code = f'source "{AA / "PKGBUILD"}"; ' + "; ".join(
        f'printf "%s " "${{{n}[@]}}"; echo' for n in names)
    out = subprocess.run(["bash", "-c", code], capture_output=True, text=True, check=True,
                         env={"PATH": "/usr/bin:/bin"}).stdout
    return [line.split() for line in out.splitlines()]


def test_expected_lists_exactly_the_packaged_profiles():
    profiles, = pkgbuild_arrays("_profiles")
    expected = (AA / "expected").read_text().split()
    assert expected == sorted(expected) and len(set(expected)) == len(expected)
    assert expected == sorted(f"plinius.{p}" for p in profiles)


@pytest.mark.parametrize("name", (AA / "expected").read_text().split())
def test_profile_file_declares_its_own_name(name):
    text = (AA / name).read_text()
    declared = re.findall(r"^profile\s+(\S+)", text, re.M)
    assert declared[:1] == [name]


def test_every_dropin_points_at_a_packaged_profile():
    profiles, units = pkgbuild_arrays("_profiles", "_units")
    for entry in units:
        unit, profile = entry.split(":")
        assert profile in profiles, entry


def profile_head(name):
    m = re.search(r"^profile\s+(\S+)(?:\s+(/\S+))?\s+flags=\(([^)]*)\)\s*\{$",
                  (AA / name).read_text(), re.M)
    assert m, name
    return m.group(2), [f.strip() for f in m.group(3).split(",")]


def rules(name):
    body = (AA / name).read_text().split("{", 1)[1].rsplit("}", 1)[0]
    return [l.strip() for l in body.splitlines() if l.strip() and not l.strip().startswith("#")]


@pytest.mark.parametrize("name,path", [
    ("plinius.mmsd", "/usr/lib/mmsd/main.py"),        # /usr/bin/mmsd links to it
    ("plinius.obexd", "/usr/lib/bluetooth/obexd"),
    ("plinius.chatty", "/usr/bin/chatty"),
    ("plinius.calls", "/usr/bin/gnome-calls"),
    ("plinius.ai", "/usr/lib/plinius-ai/plinius-ai-assistant"),
])
def test_programs_of_the_user_attach_by_path(name, path):
    # A user's service manager or Phosh may not put a process into a profile (plinius-kernel
    # 0013): these profiles must find their program by its path
    assert profile_head(name)[0] == path


@pytest.mark.parametrize("name", ["plinius.chatty", "plinius.calls", "plinius.ai"])
def test_trusted_app_labels_keep_foreign_code_out(name):
    attach, flags = profile_head(name)
    r = rules(name)
    # Enforced from the start: the deny rules are the point, everything else is allowed
    assert "complain" not in flags
    for place in ("@{HOME}/**", "/tmp/**", "/var/tmp/**", "/dev/shm/**", "@{run}/user/**"):
        assert f"deny {place} m," in r
    # Programs they start never carry the label; the label never changes
    assert "/** pux," in r
    assert not [l for l in r if l.startswith("change_profile")]
    assert not [l for l in r if re.search(r"\b(ix|pix|Ix|PIx)\b", l)]


def test_ssh_sessions_keep_their_label_and_may_only_drop_it():
    attach, flags = profile_head("plinius.ssh")
    r = rules("plinius.ssh")
    assert attach is None and "complain" in flags
    assert "/** pix," in r
    assert [l for l in r if l.startswith("change_profile")] == [
        "change_profile -> unconfined,", "change_profile -> plinius.waydroid,"]


def test_package_puts_sshd_and_no_user_unit_into_a_profile(tmp_path):
    subprocess.run(["bash", "-c", f'set -e; cd "{AA}"; source PKGBUILD; pkgdir="{tmp_path}"; package'],
                   check=True, capture_output=True, env={"PATH": "/usr/bin:/bin"})
    dropin = tmp_path / "usr/lib/systemd/system/sshd.service.d/80-plinius-apparmor.conf"
    assert "AppArmorProfile=-plinius.ssh" in dropin.read_text().splitlines()
    assert not (tmp_path / "usr/lib/systemd/user").exists()


def test_package_takes_the_messages_whole_through_the_audit_socket(tmp_path):
    # package() run for real into a temporary pkgdir, from the package's own directory
    subprocess.run(["bash", "-c", f'set -e; cd "{AA}"; source PKGBUILD; pkgdir="{tmp_path}"; package'],
                   check=True, capture_output=True, env={"PATH": "/usr/bin:/bin"})
    system = tmp_path / "usr/lib/systemd/system"
    for wants in ("sockets.target.wants", "systemd-journald.service.wants"):
        link = system / wants / "systemd-journald-audit.socket"
        assert link.is_symlink() and str(link.readlink()) == "../systemd-journald-audit.socket"
    conf = (tmp_path / "usr/lib/systemd/journald.conf.d/60-plinius-apparmor-audit.conf").read_text()
    settings = [l for l in conf.splitlines() if l and not l.startswith("#")]
    # keep, not yes: journald must not switch the kernel's syscall auditing on
    assert settings == ["[Journal]", "Audit=keep"]
    assert sorted(p.name for p in (tmp_path / "usr/share/plinius-apparmor/profiles").iterdir()) \
        == (AA / "expected").read_text().split()

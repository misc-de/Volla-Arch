# plinius-bootcheck: what raises the alarm about a changed boot chain, what is recorded silently,
# and what "accept" takes as the new reference. Also its session notification (notify).
#
# Both run as copies with /usr/lib/plinius-bootcheck.d, /var/lib/plinius-bootcheck,
# /run/plinius-bootcheck and /proc/bootconfig below tmp_path; partitions are files, the boot menu
# card is a directory read through a debugfs stand-in.

import json
import shutil
import subprocess

import pytest

from conftest import PKG
from release_sim import DEBUGFS, bootcheck_copy, copy_script

SRC = PKG / "plinius-bootcheck" / "plinius-bootcheck"
NOTIFY = PKG / "plinius-bootcheck" / "notify"


class Check:
    def __init__(self, tmp_path, fake_bin):
        self.root = tmp_path / "root"
        self.fake_bin = fake_bin
        self.lists = self.root / "usr/lib/plinius-bootcheck.d"
        self.state = self.root / "var/lib/plinius-bootcheck"
        self.run_dir = self.root / "run/plinius-bootcheck"
        self.parts = self.root / "dev/disk/by-partlabel"
        self.card_dev = self.root / "dev/mmcblk0p1"
        self.card = tmp_path / "card"
        for d in (self.lists, self.parts, self.root / "proc"):
            d.mkdir(parents=True)
        self.script = bootcheck_copy(SRC, tmp_path / "plinius-bootcheck", self.root)
        self.slot("_b")
        for name in ("lk_a", "lk_b", "boot_a", "boot_b", "vendor_boot_b", "dtbo_b"):
            (self.parts / name).write_bytes(name.encode() * 10)
        self.write_list([f"{self.parts}/lk@slot", f"{self.parts}/boot@slot",
                         f"{self.parts}/vendor_boot@slot", f"abm {self.card_dev}"])
        fake_bin.stub("debugfs", DEBUGFS)
        fake_bin.stub("id", '[[ $1 == -u ]] && echo "${FAKE_UID:-0}"')

    def slot(self, s):
        text = f'androidboot.slot_suffix = "{s}"\n' if s else ""
        (self.root / "proc/bootconfig").write_text("androidboot.hardware = mt6789\n" + text)

    def write_list(self, lines, name="device.list"):
        (self.lists / name).write_text("# boot chain\n\n" + "\n".join(lines) + "\n")

    def boot_menu(self):
        e = self.card / "db/entries"
        e.mkdir(parents=True)
        (e / "real.conf").write_text("title Arch Linux\nlinux real/zImage\ninitrd real/initrd\n"
                                     "logo real/logo.bin\n")
        (e / "plinius-previous.conf").write_text(
            "title previous\nlinux plinius-previous/zImage\ninitrd plinius-previous/initrd.cpio.gz\n"
            "dtb plinius-previous/dtb.dtb\nlogo real/logo.bin\nxpart real\n")
        (e / "arch-sd.conf").write_text("title Arch on SD\nlinux sd/zImage\nxpart 1:3\n")
        for f in ("real/zImage", "real/initrd", "real/logo.bin", "plinius-previous/zImage",
                  "plinius-previous/initrd.cpio.gz", "plinius-previous/dtb.dtb", "sd/zImage"):
            (self.card / f).parent.mkdir(parents=True, exist_ok=True)
            (self.card / f).write_bytes(f.encode())
        self.card_dev.write_text(str(self.card))

    def run(self, *args, uid=0):
        env = self.fake_bin.env(isolated=True, FAKE_UID=uid)
        return subprocess.run(["bash", str(self.script), *args], env=env, capture_output=True,
                              text=True, timeout=60)

    def reference(self):
        ref = self.state / "reference"
        if not ref.exists():
            return {}
        return {line.split("  ", 1)[1]: line.split("  ", 1)[0]
                for line in ref.read_text().splitlines()}

    def changed(self):
        p = self.run_dir / "changed"
        return p.read_text().split() if p.exists() else []


@pytest.fixture
def check(tmp_path, fake_bin):
    return Check(tmp_path, fake_bin)


def code(r, expected):
    assert r.returncode == expected, f"exit {r.returncode}\n{r.stdout}\n{r.stderr}"
    return r


def test_first_check_records_the_reference(check):
    check.boot_menu()
    r = code(check.run("check"), 0)
    assert "no reference yet" in r.stdout
    ref = check.reference()
    p = str(check.parts)
    # Only the active slot, and only the card's own entries with the files they name
    assert set(ref) == {
        f"{p}/lk_b", f"{p}/boot_b", f"{p}/vendor_boot_b",
        "abm:/db/entries/real.conf", "abm:/real/zImage", "abm:/real/initrd", "abm:/real/logo.bin",
        "abm:/db/entries/plinius-previous.conf", "abm:/plinius-previous/zImage",
        "abm:/plinius-previous/initrd.cpio.gz", "abm:/plinius-previous/dtb.dtb"}
    import hashlib
    assert ref[f"{p}/boot_b"] == hashlib.sha256(b"boot_b" * 10).hexdigest()
    assert ref["abm:/real/zImage"] == hashlib.sha256(b"real/zImage").hexdigest()
    assert (check.run_dir / "done").exists() and check.changed() == []
    # Sorted by path, so the file stays stable
    lines = (check.state / "reference").read_text().splitlines()
    assert [l.split("  ", 1)[1] for l in lines] == sorted(ref)


def test_unchanged_boot_chain(check):
    check.boot_menu()
    code(check.run("check"), 0)
    r = code(check.run("check"), 0)
    assert "unchanged (11 entries)" in r.stdout
    assert code(check.run("status"), 0).stdout.strip() == "unchanged"


def test_changed_partition_raises_the_alarm_until_accepted(check):
    code(check.run("check"), 0)
    before = check.reference()
    boot = f"{check.parts}/boot_b"
    (check.parts / "boot_b").write_bytes(b"evil kernel")
    r = code(check.run("check"), 2)
    assert boot in r.stderr
    assert check.changed() == [boot]
    # The reference keeps the old value: the alarm comes again at every start
    assert check.reference() == before
    code(check.run("check"), 2)
    s = code(check.run("status"), 2)
    assert boot in s.stdout
    # Accepting it ends the alarm
    code(check.run("accept", boot), 0)
    assert check.changed() == []
    code(check.run("check"), 0)


def test_other_slot_is_not_judged(check):
    code(check.run("check"), 0)
    (check.parts / "boot_a").write_bytes(b"Volla OS update")
    code(check.run("check"), 0)


def test_new_list_entry_is_recorded_without_alarm(check):
    code(check.run("check"), 0)
    check.write_list([f"{check.parts}/dtbo@slot"], name="more.list")
    r = code(check.run("check"), 0)
    assert "new entries recorded" in r.stdout
    assert f"{check.parts}/dtbo_b" in check.reference()


def test_dropped_list_entry_goes_away_silently(check):
    code(check.run("check"), 0)
    check.write_list([f"{check.parts}/boot@slot"])
    code(check.run("check"), 0)
    assert list(check.reference()) == [f"{check.parts}/boot_b"]


def test_missing_path_and_glob_without_match(check):
    check.write_list([f"{check.parts}/boot@slot", f"{check.parts}/preloader_?",
                      f"{check.parts}/lk_?"])
    code(check.run("check"), 0)
    ref = check.reference()
    # A glob without matches stays as a literal path, recorded as missing
    assert ref[f"{check.parts}/preloader_?"] == "-"
    # A glob expands: both slots of lk here, as the line says
    assert f"{check.parts}/lk_a" in ref and f"{check.parts}/lk_b" in ref
    # The missing partition showing up is a change
    (check.parts / "preloader_b").write_bytes(b"x")
    check.write_list([f"{check.parts}/boot@slot", f"{check.parts}/preloader_b",
                      f"{check.parts}/lk_?"])
    code(check.run("check"), 0)  # a new path: recorded
    (check.parts / "boot_b").unlink()
    r = code(check.run("check"), 2)  # a partition gone is a change
    assert f"{check.parts}/boot_b" in r.stderr


def test_slot_unknown_stops_without_touching_the_reference(check):
    code(check.run("check"), 0)
    before = (check.state / "reference").read_text()
    (check.state / "slot").unlink()
    check.slot(None)
    r = code(check.run("check"), 1)
    assert "active slot unknown" in r.stderr
    assert (check.state / "reference").read_text() == before


def test_slot_is_remembered_for_starts_without_bootconfig(check):
    code(check.run("check"), 0)
    assert (check.state / "slot").read_text().strip() == "_b"
    check.slot(None)
    code(check.run("check"), 0)


def test_slot_is_not_written_by_a_user(check):
    r = code(check.run("status", uid=1000), 0)
    assert r.stdout.strip() == "not checked yet"
    check.run("check", uid=1000)
    assert not (check.state / "slot").exists()


def test_new_own_card_entry_raises_the_alarm(check):
    check.boot_menu()
    code(check.run("check"), 0)
    e = check.card / "db/entries/evil.conf"
    e.write_text("title Arch Linux\nlinux evil/zImage\n")
    (check.card / "evil").mkdir()
    (check.card / "evil/zImage").write_bytes(b"keylogger")
    r = code(check.run("check"), 2)
    assert set(check.changed()) == {"abm:/db/entries/evil.conf", "abm:/evil/zImage"}
    # It stays out of the reference, so the alarm stays until it is accepted
    assert "abm:/db/entries/evil.conf" not in check.reference()
    code(check.run("check"), 2)
    assert "abm:/evil/zImage" in r.stderr


def test_entries_for_card_systems_are_left_alone(check):
    check.boot_menu()
    code(check.run("check"), 0)
    (check.card / "sd/zImage").write_bytes(b"new sd kernel")
    (check.card / "db/entries/other-sd.conf").write_text("linux x/zImage\nxpart 1:5\n")
    code(check.run("check"), 0)


def card_system(check, entry="plinius", parts="datapart=/dev/mmcblk0p3", xpart="2:3"):
    """An Arch on card partitions as Plinius Boot sets it up, next to the others of boot_menu, and the
    command line of a start from it."""
    (check.card / entry).mkdir()
    for f in ("zImage", "initrd.cpio.gz", "dtb.dtb"):
        (check.card / entry / f).write_bytes(f"{entry}/{f}".encode())
    options = f"bootopt=64S3,32N2,64N2 androidboot.selinux=permissive rootdelay=10 {parts}"
    (check.card / f"db/entries/{entry}.conf").write_text(
        f"title Arch Linux\nlinux {entry}/zImage\ninitrd {entry}/initrd.cpio.gz\ndtb {entry}/dtb.dtb\n"
        f"options {options}\nxtype UT\nxpart {xpart}\n")
    (check.root / "proc/cmdline").write_text(options + "\n")


OWN_CARD_ENTRY = {"abm:/db/entries/plinius.conf", "abm:/plinius/zImage", "abm:/plinius/initrd.cpio.gz",
                  "abm:/plinius/dtb.dtb"}


@pytest.mark.parametrize("parts", ["datapart=/dev/mmcblk0p3", "systempart=/dev/mmcblk0p2 datapart=/dev/mmcblk0p3"])
def test_a_card_system_judges_its_own_entry(check, parts):
    """Its system in rootfs.img on the data partition (datapart= alone) or on a system partition of its own:
    the entry the start came from is judged, the other card systems still are not."""
    check.boot_menu()
    card_system(check, parts=parts)
    code(check.run("check"), 0)
    ref = check.reference()
    assert OWN_CARD_ENTRY <= set(ref) and "abm:/sd/zImage" not in ref
    (check.card / "sd/zImage").write_bytes(b"new sd kernel")
    code(check.run("check"), 0)
    (check.card / "plinius/initrd.cpio.gz").write_bytes(b"prompt that keeps the password")
    r = code(check.run("check"), 2)
    assert check.changed() == ["abm:/plinius/initrd.cpio.gz"] and "abm:/plinius/initrd.cpio.gz" in r.stderr


def test_a_card_system_on_the_same_data_partition_only_by_the_whole_word(check):
    """datapart=/dev/mmcblk0p3 is not datapart=/dev/mmcblk0p31, nor a system partition of that name."""
    check.boot_menu()
    card_system(check, entry="other", parts="datapart=/dev/mmcblk0p31", xpart="30:31")
    card_system(check, entry="third", parts="systempart=/dev/mmcblk0p3", xpart="3:4")
    card_system(check)
    code(check.run("check"), 0)
    ref = set(check.reference())
    assert OWN_CARD_ENTRY <= ref and not any(p.startswith(("abm:/other/", "abm:/third/")) for p in ref)


def test_a_new_entry_starting_the_card_system_raises_the_alarm(check):
    """An entry that starts this system with a kernel and ramdisk of its own, as plinius-kernel-install's
    trial does: until it is accepted (which plinius-kernel-install does for its own)."""
    check.boot_menu()
    card_system(check)
    code(check.run("check"), 0)
    (check.card / "evil").mkdir()
    (check.card / "evil/zImage").write_bytes(b"keylogger")
    (check.card / "db/entries/plinius-kernel-trial.conf").write_text(
        "title Arch Linux (trial)\nlinux evil/zImage\ninitrd plinius/initrd.cpio.gz\n"
        "options bootopt=64S3 datapart=/dev/mmcblk0p3 plinius.kernel=trial\nxpart 2:3\n")
    code(check.run("check"), 2)
    assert set(check.changed()) == {"abm:/db/entries/plinius-kernel-trial.conf", "abm:/evil/zImage"}
    code(check.run("accept", "--written", "abm-entry:plinius-kernel-trial"), 0)
    assert set(check.changed()) == {"abm:/db/entries/plinius-kernel-trial.conf", "abm:/evil/zImage"}
    code(check.run("accept", "abm-entry:plinius-kernel-trial"), 0)
    code(check.run("check"), 0)


def test_accept_of_a_rewritten_card_ramdisk(check):
    """halium-rebuild names the ramdisk it wrote into the card system's entry; on a system on the phone's
    storage that path is not in the lists, and nothing changes."""
    check.boot_menu()
    card_system(check)
    code(check.run("check"), 0)
    (check.card / "plinius/initrd.cpio.gz").write_bytes(b"new prompt")
    code(check.run("accept", "--written", "abm:/plinius/initrd.cpio.gz"), 0)
    code(check.run("check"), 0)
    (check.root / "proc/cmdline").write_text("bootopt=64S3,32N2,64N2\n")
    before = check.reference()
    r = code(check.run("accept", "--written", "abm:/plinius/initrd.cpio.gz"), 1)
    assert "not in the lists" in r.stderr and check.reference() == before


def test_changed_kernel_of_a_card_entry_raises_the_alarm(check):
    check.boot_menu()
    code(check.run("check"), 0)
    (check.card / "plinius-previous/zImage").write_bytes(b"swapped")
    code(check.run("check"), 2)
    assert check.changed() == ["abm:/plinius-previous/zImage"]


def test_card_taken_out_is_no_change(check):
    check.boot_menu()
    code(check.run("check"), 0)
    before = check.reference()
    check.card_dev.unlink()
    code(check.run("check"), 0)
    assert check.reference() == before  # the card entries keep their reference
    check.card_dev.write_text(str(check.card))
    code(check.run("check"), 0)


def test_card_back_with_a_changed_entry_raises_the_alarm(check):
    check.boot_menu()
    code(check.run("check"), 0)
    check.card_dev.unlink()
    code(check.run("check"), 0)
    (check.card / "real/initrd").write_bytes(b"swapped while out")
    check.card_dev.write_text(str(check.card))
    code(check.run("check"), 2)
    assert check.changed() == ["abm:/real/initrd"]


def test_first_card_seen_after_the_reference_is_recorded(check):
    # The reference had no card yet: its entries are new list entries, not an alarm
    code(check.run("check"), 0)
    check.boot_menu()
    code(check.run("check"), 0)
    assert "abm:/db/entries/real.conf" in check.reference()


def test_accept_needs_root(check):
    code(check.run("check"), 0)
    r = code(check.run("accept", uid=1000), 1)
    assert "must run as root" in r.stderr


def test_accept_without_paths_takes_everything(check):
    check.boot_menu()
    code(check.run("check"), 0)
    (check.parts / "lk_b").write_bytes(b"new lk")
    (check.card / "real/zImage").write_bytes(b"new")
    code(check.run("check"), 2)
    r = code(check.run("accept"), 0)
    assert "accepted 11 entries" in r.stdout
    assert check.changed() == []
    code(check.run("check"), 0)


def test_accept_of_a_path_outside_the_lists_stops(check):
    code(check.run("check"), 0)
    r = code(check.run("accept", "/etc/passwd"), 1)
    assert "not in the lists" in r.stderr


def test_accept_of_a_card_entry_takes_its_files(check):
    check.boot_menu()
    code(check.run("check"), 0)
    (check.card / "plinius-previous/zImage").write_bytes(b"kernel 2")
    (check.card / "plinius-previous/dtb.dtb").write_bytes(b"dtb 2")
    (check.parts / "boot_b").write_bytes(b"boot 2")
    code(check.run("check"), 2)
    code(check.run("accept", "abm-entry:plinius-previous"), 0)
    # Only boot_b is left as an alarm
    assert check.changed() == [f"{check.parts}/boot_b"]
    r = code(check.run("check"), 2)
    assert "plinius-previous" not in r.stderr


def test_accept_of_a_missing_card_entry_stops(check):
    check.boot_menu()
    code(check.run("check"), 0)
    r = code(check.run("accept", "abm-entry:nope"), 1)
    assert "no entry nope" in r.stderr
    check.card_dev.unlink()
    r = code(check.run("accept", "abm-entry:real"), 1)
    assert "no boot menu card" in r.stderr


def test_accept_written_leaves_an_already_reported_change_to_the_user(check):
    code(check.run("check"), 0)
    boot = f"{check.parts}/boot_b"
    lk = f"{check.parts}/lk_b"
    (check.parts / "boot_b").write_bytes(b"swapped before this start")
    code(check.run("check"), 2)
    # A package now writes both: boot_b was reported at this start, so the change that ran
    # stays for the user to confirm; lk_b is taken
    old_boot = check.reference()[boot]
    (check.parts / "lk_b").write_bytes(b"lk from a package")
    r = code(check.run("accept", "--written", boot, lk), 0)
    assert "left for the user" in r.stderr
    assert check.reference()[boot] == old_boot
    assert check.changed() == [boot]
    code(check.run("check"), 2)


def test_accept_written_of_only_reported_paths_changes_nothing(check):
    code(check.run("check"), 0)
    boot = f"{check.parts}/boot_b"
    (check.parts / "boot_b").write_bytes(b"x")
    code(check.run("check"), 2)
    before = (check.state / "reference").read_text()
    code(check.run("accept", "--written", boot), 0)
    assert (check.state / "reference").read_text() == before


def test_no_lists_nothing_to_check(check):
    (check.lists / "device.list").unlink()
    r = code(check.run("check"), 0)
    assert "nothing to check" in r.stdout
    assert (check.run_dir / "done").exists()


@pytest.mark.parametrize("args", [["check", "extra"], ["status", "x"], ["frob"], []])
def test_usage(check, args):
    r = code(check.run(*args), 1)
    assert "usage" in r.stderr


# --- the copy of the reference in the LUKS2 header, for the password prompt ---------------------

CRYPTSETUP = shutil.which("cryptsetup")


class Luks:
    """A real LUKS2 header in a file (cryptsetup needs no root for it); "cryptsetup status" of the
    mapping names that file, everything else goes to the real cryptsetup."""

    def __init__(self, check, name="plinius-data"):
        if not CRYPTSETUP:
            pytest.skip("cryptsetup is not installed")
        self.check = check
        self.dev = check.root.parent / "userdata.img"
        with open(self.dev, "wb") as f:
            f.truncate(20 << 20)
        key = check.root.parent / "key"
        key.write_text("pw")
        subprocess.run([CRYPTSETUP, "luksFormat", "--type", "luks2", "--batch-mode", "--pbkdf",
                        "pbkdf2", "--pbkdf-force-iterations", "1000", "--key-file", str(key),
                        str(self.dev)], check=True, capture_output=True)
        check.fake_bin.stub("cryptsetup", f"""
if [[ $1 == status ]]; then
	[[ $2 == {name} ]] || exit 4
	echo "/dev/mapper/$2 is active."
	echo "  type:    LUKS2"
	echo "  device:  {self.dev}"
	exit 0
fi
exec {CRYPTSETUP} "$@"
""")

    def cryptsetup(self, *args, input=None):
        return subprocess.run([CRYPTSETUP, *args], input=input, capture_output=True, text=True)

    def token(self):
        r = self.cryptsetup("token", "export", "--token-id", "31", str(self.dev))
        return json.loads(r.stdout) if r.returncode == 0 else None

    def put(self, token):
        r = self.cryptsetup("token", "import", "--token-id", "31", "--token-replace",
                            "--json-file", "-", str(self.dev), input=json.dumps(token))
        assert r.returncode == 0, r.stderr

    def imports(self):
        return [c for c in self.check.fake_bin.calls("cryptsetup") if c[:2] == ["token", "import"]]


@pytest.fixture
def luks(check):
    check.boot_menu()
    return Luks(check)


def mark(check, text="unchanged"):
    m = check.root / "run/plinius-crypt/prompt-check"
    m.parent.mkdir(parents=True, exist_ok=True)
    m.write_text(text + "\n")


def test_reference_goes_into_the_luks_header(check, luks):
    code(check.run("check"), 0)
    token = luks.token()
    assert token["type"] == "plinius-bootcheck" and token["keyslots"] == []
    assert token["card"] == str(check.card_dev)
    ref = check.reference()
    assert sorted(token["entries"]) == sorted(f"{h} {p}" for p, h in ref.items())
    assert (check.state / "token-written").exists() and not (check.state / "token-pending").exists()
    # Unchanged: the header is not written again at every start
    r = code(check.run("check"), 0)
    assert len(luks.imports()) == 1 and "LUKS2" not in r.stdout


def test_a_system_without_encryption_has_no_copy(check):
    check.boot_menu()
    check.fake_bin.stub("cryptsetup", "exit 4")
    code(check.run("check"), 0)
    code(check.run("check"), 0)
    assert [c[0] for c in check.fake_bin.calls("cryptsetup")] == ["status"] * 4
    assert not (check.state / "token-written").exists()


def test_the_vm_maps_its_root(check):
    check.boot_menu()
    luks = Luks(check, name="plinius-root")
    code(check.run("check"), 0)
    assert luks.token()["type"] == "plinius-bootcheck"


def test_accepted_change_updates_the_copy(check, luks):
    code(check.run("check"), 0)
    boot = f"{check.parts}/boot_b"
    (check.parts / "boot_b").write_bytes(b"new kernel")
    code(check.run("check"), 2)
    # Until accepted the copy keeps the old value: the prompt warns at every start
    assert f"{check.reference()[boot]} {boot}" in luks.token()["entries"]
    code(check.run("accept", boot), 0)
    assert f"{check.reference()[boot]} {boot}" in luks.token()["entries"]
    code(check.run("check"), 0)


def test_changed_copy_raises_the_alarm_until_accepted(check, luks):
    code(check.run("check"), 0)
    forged = luks.token()
    forged["entries"] = [e for e in forged["entries"] if "boot_b" not in e]
    luks.put(forged)
    r = code(check.run("check"), 2)
    assert "the copy of the reference in the LUKS2 header" in r.stderr
    assert check.changed() == ["luks:token"]
    # The copy is right again at once, the alarm stays until the user accepts it
    assert len(luks.token()["entries"]) == len(check.reference())
    code(check.run("check"), 2)
    assert code(check.run("status"), 2).stdout.split()[-1] == "luks:token"
    r = code(check.run("accept", "luks:token"), 0)
    assert "accepted luks:token" in r.stdout
    assert check.changed() == [] and not (check.state / "alarms").exists()
    code(check.run("check"), 0)


def test_copy_gone_after_it_was_written(check, luks):
    code(check.run("check"), 0)
    assert luks.cryptsetup("token", "remove", "--token-id", "31", str(luks.dev)).returncode == 0
    r = code(check.run("check"), 2)
    assert "is gone" in r.stderr and check.changed() == ["luks:token"]
    assert luks.token() is not None
    # Accepting everything ends it too
    code(check.run("accept"), 0)
    code(check.run("check"), 0)


def test_copy_never_written_is_no_alarm(check):
    check.boot_menu()
    code(check.run("check"), 0)
    # Encrypted after the reference was made: the copy comes with the next start
    luks = Luks(check)
    r = code(check.run("check"), 0)
    assert "copied into the LUKS2 header" in r.stdout and luks.token() is not None


def test_unfinished_write_is_no_alarm(check, luks):
    code(check.run("check"), 0)
    forged = luks.token()
    forged["entries"] = []
    luks.put(forged)
    (check.state / "token-pending").touch()
    r = code(check.run("check"), 0)
    assert "did not finish" in r.stdout
    assert len(luks.token()["entries"]) == len(check.reference())
    assert not (check.state / "token-pending").exists()


def test_failed_write_is_tried_again(check, luks):
    real = check.fake_bin.path / "cryptsetup"
    text = real.read_text()
    real.write_text(text.replace('exec ', '[[ $1 == token && $2 == import ]] && exit 1\nexec ', 1))
    r = code(check.run("check"), 0)
    assert "could not copy the reference" in r.stderr
    assert (check.state / "token-pending").exists() and luks.token() is None
    real.write_text(text)
    code(check.run("check"), 0)
    assert luks.token() is not None and not (check.state / "token-pending").exists()


def test_token_of_another_program_is_left_alone(check, luks):
    other = {"type": "another-program", "keyslots": []}
    luks.put(other)
    code(check.run("check"), 0)
    r = code(check.run("check"), 0)
    assert "belongs to another program" in r.stderr
    assert luks.token() == other and luks.imports() == []


def test_copy_leaves_out_what_the_prompt_cannot_parse(check, luks):
    odd = check.parts / 'bo"ot_b'
    odd.write_bytes(b"x")
    check.write_list([f"{check.parts}/boot@slot", str(odd), f"abm {check.card_dev}"])
    code(check.run("check"), 0)
    entries = luks.token()["entries"]
    assert not any("bo" + '"' in e for e in entries) and any("boot_b" in e for e in entries)
    assert str(odd) in check.reference()
    # Not an alarm at the next start either
    code(check.run("check"), 0)


def test_card_device_outside_the_plain_characters(check, luks):
    weird = check.root / "dev/mmc blk"
    weird.write_text(str(check.card))
    check.write_list([f"{check.parts}/boot@slot", f'abm {check.root}/dev/"mmc'])
    code(check.run("check"), 0)
    assert luks.token()["card"] == ""


def test_prompt_mark(check, luks):
    # Before a prompt of this version ever ran: no alarm (older ramdisks leave no mark)
    code(check.run("check"), 0)
    code(check.run("check"), 0)
    mark(check)
    r = code(check.run("check"), 0)
    assert "password prompt: unchanged" in r.stdout and (check.state / "prompt-seen").exists()
    # From now on a start without it ran another prompt
    (check.root / "run/plinius-crypt/prompt-check").unlink()
    r = code(check.run("check"), 2)
    assert "without the boot chain check of the password prompt" in r.stderr
    assert check.changed() == ["ramdisk:prompt"]
    # The alarm stays, also at a start with the mark again, until accepted
    mark(check, "changed")
    code(check.run("check"), 2)
    code(check.run("accept"), 0)
    assert check.changed() == []
    code(check.run("check"), 0)


def test_prompt_mark_on_the_first_check(check, luks):
    mark(check)
    code(check.run("check"), 0)
    assert (check.state / "prompt-seen").exists()


def test_findings_come_with_changed_paths(check, luks):
    code(check.run("check"), 0)
    mark(check)
    code(check.run("check"), 0)
    (check.root / "run/plinius-crypt/prompt-check").unlink()
    (check.parts / "boot_b").write_bytes(b"evil")
    code(check.run("check"), 2)
    boot = f"{check.parts}/boot_b"
    assert check.changed() == [boot, "ramdisk:prompt"]
    # Accepting one keeps the other
    code(check.run("accept", "ramdisk:prompt"), 0)
    assert check.changed() == [boot]
    code(check.run("accept", boot, "ramdisk:prompt"), 0)
    assert check.changed() == []


def test_a_package_cannot_accept_a_finding(check, luks):
    code(check.run("check"), 0)
    r = code(check.run("accept", "--written", "luks:token"), 1)
    assert "luks:token is not a path a package writes" in r.stderr


def test_service_may_lock_for_cryptsetup():
    unit = (PKG / "plinius-bootcheck" / "plinius-bootcheck.service").read_text()
    assert "ProtectSystem=strict" in unit and "ReadWritePaths=-/run/cryptsetup" in unit


def test_prompt_and_bootcheck_agree():
    # The same token place and mark on both sides
    hook = (PKG / "plinius-crypt" / "hook").read_text()
    tool = SRC.read_text()
    assert "PLINIUS_BOOTCHECK_TOKEN=31" in hook and "TOKEN_ID=31" in tool
    assert "PLINIUS_BOOTCHECK_MARK=/run/plinius-crypt/prompt-check" in hook
    assert "PROMPT_MARK=/run/plinius-crypt/prompt-check" in tool


# --- notify: the session notification ----------------------------------------------------------

class Notify:
    def __init__(self, tmp_path, fake_bin, timeout="0.2"):
        self.run_dir = tmp_path / "run"
        self.run_dir.mkdir()
        self.fake_bin = fake_bin
        # The wait for a tap: 5 s on the phone, a fraction here
        self.script = copy_script(NOTIFY, tmp_path / "notify", {
            "RUN=/run/plinius-bootcheck": "RUN=@ROOT@",
            "read -r -t 5 line": f"read -r -t {timeout} line",
        }, self.run_dir)

    def stub_gdbus(self, monitor_lines, reply="(uint32 7,)", stay=True, close_removes=None):
        # monitor: prints the signal lines, then stays (like the real one) or ends
        lines = "".join(f"printf '%s\\n' {sh(l)}\n" for l in monitor_lines)
        end = "exec sleep 30" if stay else "exit 0"
        self.fake_bin.stub("gdbus", f'''
if [[ $1 == monitor ]]; then
{lines}{end}
fi
case "$*" in
*Notifications.Notify*) echo {sh(reply)} ;;
esac
exit 0''')

    def run(self):
        env = self.fake_bin.env(isolated=True)
        return subprocess.run(["bash", str(self.script)], env=env, capture_output=True, text=True,
                              timeout=30)

    def calls(self):
        return [c for c in self.fake_bin.calls("gdbus") if c[0] != "monitor"]


def sh(s):
    return "'" + s.replace("'", "'\\''") + "'"


SIG = "/org/freedesktop/Notifications: org.freedesktop.Notifications."


def test_notify_without_changes_shows_nothing(tmp_path, fake_bin):
    n = Notify(tmp_path, fake_bin)
    (n.run_dir / "done").touch()
    n.stub_gdbus([])
    r = n.run()
    assert r.returncode == 0
    assert fake_bin.calls("gdbus") == []


def test_notify_tap_opens_the_boot_chain_page(tmp_path, fake_bin):
    n = Notify(tmp_path, fake_bin)
    (n.run_dir / "done").touch()
    (n.run_dir / "changed").write_text("/dev/disk/by-partlabel/boot_b\nabm:/real/zImage\n")
    n.stub_gdbus([SIG + "ActionInvoked (uint32 8, 'default')",
                  SIG + "ActionInvoked (uint32 7, 'default')"])
    r = n.run()
    assert r.returncode == 0, r.stderr
    notify, activate = n.calls()
    assert "org.freedesktop.Notifications.Notify" in notify
    body = notify[notify.index("dialog-warning-symbolic") + 2]
    assert "boot_b, zImage." in body
    assert "{'urgency': <byte 2>, 'desktop-entry': <'org.gnome.Settings'>}" in notify
    assert "org.freedesktop.Application.ActivateAction" in activate
    assert "[<('security', [<'plinius-boot-chain'>])>]" in activate


def test_notify_names_the_findings_without_a_path(tmp_path, fake_bin):
    n = Notify(tmp_path, fake_bin)
    (n.run_dir / "done").touch()
    (n.run_dir / "changed").write_text("/dev/disk/by-partlabel/boot_b\n\nluks:token\nramdisk:prompt\n")
    n.stub_gdbus([SIG + "NotificationClosed (uint32 7, uint32 2)"])
    r = n.run()
    assert r.returncode == 0, r.stderr
    notify = n.calls()[0]
    body = notify[notify.index("dialog-warning-symbolic") + 2]
    assert "changed: boot_b, check data of the password prompt, password prompt. If" in body


def test_notify_closed_by_the_user_ends_quietly(tmp_path, fake_bin):
    n = Notify(tmp_path, fake_bin)
    (n.run_dir / "done").touch()
    (n.run_dir / "changed").write_text("/dev/disk/by-partlabel/boot_b\n")
    n.stub_gdbus([SIG + "NotificationClosed (uint32 7, uint32 2)"])
    assert n.run().returncode == 0
    assert len(n.calls()) == 1  # only Notify


def test_notify_removed_once_the_change_is_accepted(tmp_path, fake_bin):
    n = Notify(tmp_path, fake_bin)
    (n.run_dir / "done").touch()
    changed = n.run_dir / "changed"
    changed.write_text("/dev/disk/by-partlabel/boot_b\n")
    # Accepted in Settings right after the notification went out
    fake_bin.stub("gdbus", f'''
if [[ $1 == monitor ]]; then exec sleep 30; fi
case "$*" in
*Notifications.Notify*) : > {sh(str(changed))}; echo '(uint32 7,)' ;;
esac
exit 0''')
    r = n.run()
    assert r.returncode == 0, r.stderr
    close = n.calls()[-1]
    assert "org.freedesktop.Notifications.CloseNotification" in close and close[-1] == "7"


def test_notify_ends_when_the_monitor_ends_during_the_wait(tmp_path, fake_bin):
    n = Notify(tmp_path, fake_bin, timeout="5")
    (n.run_dir / "done").touch()
    (n.run_dir / "changed").write_text("x\n")
    # The bus goes while the script waits in "read" for a signal line: the monitor ends once
    # the script sleeps in poll/select (its wchan), after the notification went out
    sent = tmp_path / "sent"
    fake_bin.stub("gdbus", f'''
if [[ $1 == monitor ]]; then
	for _ in $(seq 500); do
		[[ -e {sh(str(sent))} ]] && grep -qE "poll|select" /proc/$PPID/wchan 2>/dev/null && break
		sleep 0.01
	done
	exit 0
fi
case "$*" in
*Notifications.Notify*) touch {sh(str(sent))}; echo '(uint32 7,)' ;;
esac
exit 0''')
    r = n.run()
    assert r.returncode == 0, r.stderr


def test_notify_ends_quietly_when_the_monitor_is_already_gone(tmp_path, fake_bin):
    n = Notify(tmp_path, fake_bin)
    (n.run_dir / "done").touch()
    (n.run_dir / "changed").write_text("x\n")
    pid = tmp_path / "monitor.pid"
    # Notify answers only once the monitor has ended and was reaped
    fake_bin.stub("gdbus", f'''
if [[ $1 == monitor ]]; then echo $$ > {sh(str(pid))}; exit 0; fi
case "$*" in
*Notifications.Notify*)
	for _ in $(seq 300); do
		[[ -s {sh(str(pid))} ]] && ! kill -0 "$(cat {sh(str(pid))})" 2>/dev/null && break
		sleep 0.01
	done
	echo '(uint32 7,)' ;;
esac
exit 0''')
    r = n.run()
    assert r.returncode == 0, r.stderr


def test_notify_stops_without_a_notification_id(tmp_path, fake_bin):
    n = Notify(tmp_path, fake_bin)
    (n.run_dir / "done").touch()
    (n.run_dir / "changed").write_text("x\n")
    n.stub_gdbus([], reply="Error: no server")
    assert n.run().returncode == 1


# --- removed own entries: accept and forget drop them, the copy in the header follows at once ---

PREVIOUS = ("abm:/db/entries/plinius-previous.conf", "abm:/plinius-previous/zImage",
            "abm:/plinius-previous/initrd.cpio.gz", "abm:/plinius-previous/dtb.dtb")


def drop_previous(check):
    """A package removes its card entry, as halium-rebuild its trial entry once confirmed."""
    (check.card / "db/entries/plinius-previous.conf").unlink()
    shutil.rmtree(check.card / "plinius-previous")


def test_accept_drops_entries_no_longer_there(check, luks):
    code(check.run("check"), 0)
    drop_previous(check)
    boot = f"{check.parts}/boot_b"
    (check.parts / "boot_b").write_bytes(b"new kernel")
    code(check.run("accept", "--written", boot), 0)
    ref = check.reference()
    assert not set(PREVIOUS) & set(ref) and boot in ref
    # The prompt of the next start compares the copy in the header: it follows at once
    assert sorted(luks.token()["entries"]) == sorted(f"{h} {p}" for p, h in ref.items())


def test_forget_drops_removed_entries_and_updates_the_copy(check, luks):
    code(check.run("check"), 0)
    assert set(PREVIOUS) <= set(check.reference())
    drop_previous(check)
    r = code(check.run("forget"), 0)
    assert "forgot 4 entries no longer there" in r.stdout
    ref = check.reference()
    assert not set(PREVIOUS) & set(ref) and len(ref) == 7
    assert sorted(luks.token()["entries"]) == sorted(f"{h} {p}" for p, h in ref.items())
    # The next start finds nothing changed
    code(check.run("check"), 0)


def test_forget_with_nothing_removed_leaves_the_header_alone(check, luks):
    code(check.run("check"), 0)
    # Not even a forged copy is set right by it: that is for "check" to judge at the next start
    forged = luks.token()
    forged["entries"] = forged["entries"][1:]
    luks.put(forged)
    imports = len(luks.imports())
    r = code(check.run("forget"), 0)
    assert r.stdout == "" and len(luks.imports()) == imports
    assert code(check.run("check"), 2).stderr.count("LUKS2 header") == 1


def test_forget_keeps_card_entries_while_the_card_is_out(check):
    check.boot_menu()
    code(check.run("check"), 0)
    before = check.reference()
    check.card_dev.unlink()
    code(check.run("forget"), 0)
    assert check.reference() == before


def test_forget_takes_a_removed_entry_out_of_the_reported_changes(check):
    check.boot_menu()
    code(check.run("check"), 0)
    (check.card / "plinius-previous/zImage").write_bytes(b"changed")
    code(check.run("check"), 2)
    assert check.changed() == ["abm:/plinius-previous/zImage"]
    drop_previous(check)
    code(check.run("forget"), 0)
    assert check.changed() == []


def test_forget_without_a_reference_or_as_a_user(check):
    assert code(check.run("forget"), 0).stdout == ""
    code(check.run("check"), 0)
    r = code(check.run("forget", uid=1000), 1)
    assert "must run as root" in r.stderr
    assert "usage" in code(check.run("forget", "extra"), 1).stderr

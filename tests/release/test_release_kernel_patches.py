# The patches plinius-kernel's prepare() applies on top of its source commit, against the real
# files of that commit: they apply without fuzz, change no struct/union/enum/typedef definition
# (as genksyms sees it: a changed type the vendor modules reach changes the CRCs they import, and
# build() fails), and change header inline functions only where the config never compiles them.
# The files come from the commit's tarball next to the PKGBUILD (tools/kernel-source.sh) or from
# build/kernel-trial; without either the tests are skipped.
#
# CVE-2025-68304 (0001): the Bluetooth receive path must look up hci_conn and take what it needs
# from it in one hdev->lock section, never with the lock dropped in between.
# 0002: l2cap_recv_acldata() must put the l2cap_conn reference it holds on every way out.
# 0003: a PCM without a buffer (MediaTek's hostless PCMs, whose driver copies into it all the same)
# must refuse every read and write and get no silence filled in.

import re
import shutil
import subprocess
import tarfile

import pytest

from conftest import PKG, REPO, TOOLS, load_script

KPKG = PKG / "plinius-kernel"
KMI = load_script(TOOLS / "kernel-kmi.py")

# Header inline functions a patch may change: stubs for a configuration this kernel does not use,
# with the option that must be on so they are never compiled
DISABLED_STUBS = {
    ("inline", "sco_recv_scodata"): "BT_BREDR",
    ("inline", "iso_recv"): "BT_LE",
}

pytestmark = pytest.mark.slow


def pkgbuild_var(name):
    m = re.search(rf"^{name}=(\S+)$", (KPKG / "PKGBUILD").read_text(), re.M)
    assert m, name
    return m.group(1)


def patches():
    r = subprocess.run(["bash", "-c", '. ./PKGBUILD; printf "%s\\n" "${source[@]}"'], cwd=KPKG,
                       check=True, capture_output=True, text=True)
    return [KPKG / s for s in r.stdout.splitlines() if s.endswith(".patch")]


def touched(patch):
    return re.findall(r"^\+\+\+ b/(\S+)$", patch.read_text(), re.M)


def fetch(commit, files, dest):
    """The files of the commit below dest, from its tarball or from build/kernel-trial."""
    tarball = KPKG / f"plinius-kernel-{commit}.tar.gz"
    repo = REPO / "build" / "kernel-trial"
    if tarball.is_file():
        prefix = f"plinius-kernel-{commit}/"
        with tarfile.open(tarball) as tar:
            for member in tar:
                rel = member.name.removeprefix(prefix)
                if member.isfile() and rel in files:
                    out = dest / rel
                    out.parent.mkdir(parents=True, exist_ok=True)
                    out.write_bytes(tar.extractfile(member).read())
        return
    if not (repo / ".git").exists():
        pytest.skip("no kernel source: neither the tarball of tools/kernel-source.sh nor build/kernel-trial")
    for rel in files:
        r = subprocess.run(["git", "-C", str(repo), "show", f"{commit}:{rel}"], capture_output=True)
        if r.returncode:
            pytest.skip(f"{commit} not in build/kernel-trial")
        out = dest / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(r.stdout)


@pytest.fixture(scope="module")
def trees(tmp_path_factory):
    """(original, patched) trees of the files the patches touch; patched is None without patches."""
    commit = pkgbuild_var("_kcommit")
    files = sorted({f for p in patches() for f in touched(p)} | {
        "net/bluetooth/hci_core.c", "net/bluetooth/l2cap_core.c", "net/bluetooth/sco.c",
        "net/bluetooth/iso.c"})
    base = tmp_path_factory.mktemp("kernel-patches")
    orig, new = base / "orig", base / "new"
    fetch(commit, set(files), orig)
    missing = [f for f in files if not (orig / f).is_file()]
    assert not missing, f"not in {commit}: {missing}"
    shutil.copytree(orig, new)
    results = []
    for p in patches():
        r = subprocess.run(["patch", "-d", str(new), "-Np1", "-F0", "--no-backup-if-mismatch",
                            "-i", str(p)], capture_output=True, text=True)
        results.append((p.name, r.returncode, r.stdout + r.stderr))
    return orig, new, results


def test_patches_apply_without_fuzz(trees):
    _, new, results = trees
    failed = [(name, out) for name, rc, out in results if rc]
    assert not failed, failed
    assert not list(new.rglob("*.rej"))


def changed_files(trees):
    orig, new, _ = trees
    return [p.relative_to(new) for p in new.rglob("*") if p.is_file()
            and p.read_bytes() != (orig / p.relative_to(new)).read_bytes()]


def test_patches_change_no_type_definitions(trees):
    orig, new, _ = trees
    changed = []
    for rel in changed_files(trees):
        old = KMI.definitions((orig / rel).read_text(errors="replace"), genksyms=True)
        now = KMI.definitions((new / rel).read_text(errors="replace"), genksyms=True)
        changed += [f"{rel}: {k[0]} {k[1]}" for k in sorted(set(old) | set(now))
                    if old.get(k) != now.get(k)]
    assert not changed, f"KMI types changed by a patch: {changed}"


def test_header_inlines_change_only_in_unused_stubs(trees):
    orig, new, _ = trees
    config = (KPKG / "config").read_text()
    for rel in changed_files(trees):
        if rel.suffix != ".h":
            continue
        old = KMI.inline_items((orig / rel).read_text(errors="replace"))
        now = KMI.inline_items((new / rel).read_text(errors="replace"))
        for key in sorted(set(old) | set(now)):
            if old.get(key) == now.get(key):
                continue
            assert key in DISABLED_STUBS, f"{rel}: inline {key} changed, compiled into modules"
            assert f"\nCONFIG_{DISABLED_STUBS[key]}=y\n" in config, (
                f"{key[1]}: its stub is compiled without CONFIG_{DISABLED_STUBS[key]}")


def function(src, name):
    """The body of the (non-static-inline) function definition name in src."""
    m = re.search(rf"^[a-z][\w ]*\b{name}\([^;{{]*\)\n\{{\n", src, re.M)
    assert m, f"no definition of {name}"
    end = src.index("\n}\n", m.end())
    return src[m.end():end]


def under_lock(body, *steps):
    """True when every step is in body between the first hci_dev_lock and the last hci_dev_unlock,
    and the lookup comes before the first unlock."""
    lock, unlock = body.find("hci_dev_lock(hdev)"), body.rfind("hci_dev_unlock(hdev)")
    lookup = body.find("hci_conn_hash_lookup_handle(hdev, handle)")
    return (0 <= lock < lookup < body.find("hci_dev_unlock(hdev)")
            and all(lock < body.find(s) < unlock for s in steps))


def test_hci_core_rx_leaves_the_lookup_to_the_protocols(trees):
    _, new, _ = trees
    src = (new / "net/bluetooth/hci_core.c").read_text()
    for name in ("hci_acldata_packet", "hci_scodata_packet", "hci_isodata_packet"):
        body = function(src, name)
        assert "hci_conn_hash_lookup_handle" not in body, f"{name} looks up hci_conn itself"
        assert "struct hci_conn" not in body, name


def test_l2cap_rx_holds_conn_before_the_lock_is_dropped(trees):
    _, new, _ = trees
    body = function((new / "net/bluetooth/l2cap_core.c").read_text(), "l2cap_recv_acldata")
    assert under_lock(body, "hci_conn_enter_active_mode(hcon", "hcon->l2cap_data",
                      "l2cap_conn_hold_unless_zero(conn)")
    # After the unlock nothing touches hcon any more
    assert "hcon" not in body[body.rfind("hci_dev_unlock(hdev)"):]


@pytest.mark.parametrize("path,name,data,use", [
    ("net/bluetooth/sco.c", "sco_recv_scodata", "hcon->sco_data", "sco_recv_frame(conn"),
    ("net/bluetooth/iso.c", "iso_recv", "hcon->iso_data", "iso_recv_conn(conn"),
])
def test_sco_iso_rx_use_conn_only_under_the_lock(trees, path, name, data, use):
    # 6.1's sco_conn and iso_conn have no reference count: the lock covers every use of conn,
    # as sco_conn_del() and iso_conn_del() free it under hdev->lock
    _, new, _ = trees
    body = function((new / path).read_text(), name)
    assert under_lock(body, data, use)
    assert "hcon" not in body[body.rfind("hci_dev_unlock(hdev)"):]


def test_l2cap_rx_puts_its_conn_reference_on_every_exit(trees):
    # Past the hold (and its "if (!conn)" exit) every way out passes l2cap_conn_put(conn):
    # one return at the very end, behind the put, and every goto to a label before that put
    _, new, _ = trees
    body = function((new / "net/bluetooth/l2cap_core.c").read_text(), "l2cap_recv_acldata")
    after = body[body.rfind("hci_dev_unlock("):]
    start = after.index("if (!conn)")
    tail = after[after.index("\n\t}\n", start) + 3:]
    put = tail.rfind("l2cap_conn_put(conn);")
    assert put >= 0, "no put of the reference"
    returns = [m.start() for m in re.finditer(r"\breturn\b", tail)]
    assert len(returns) == 1 and returns[0] > put, "a return skips l2cap_conn_put()"
    assert re.fullmatch(r"l2cap_conn_put\(conn\);\s*return 0;\s*", tail[put:]), (
        "the put is not the last step before the return")
    for label in set(re.findall(r"\bgoto (\w+);", tail)):
        m = re.search(rf"^{label}:$", tail, re.M)
        assert m and m.start() < put, f"goto {label} skips l2cap_conn_put()"


def test_pcm_without_a_buffer_refuses_every_transfer(trees):
    # Whatever copy ops the driver has: MediaTek's copy_user writes to the NULL dma_area of a
    # hostless PCM, and hardened usercopy restarts the phone
    _, new, _ = trees
    src = (new / "sound/core/pcm_lib.c").read_text()
    body = function(src, "pcm_sanity_check")
    assert re.search(r"\tif \(!runtime->dma_area\)\n\t\treturn -EINVAL;", body), body
    assert "copy_user" not in body, "the check still depends on the driver's copy ops"
    # Every transfer of __snd_pcm_lib_xfer comes after the check
    xfer = function(src, "__snd_pcm_lib_xfer")
    check = xfer.index("err = pcm_sanity_check(substream);")
    assert check < xfer.index("transfer =") and check < xfer.index("writer(")


def test_pcm_without_a_buffer_gets_no_silence(trees):
    # sw_params silence_size makes snd_pcm_playback_silence() fill the same missing dma_area
    _, new, _ = trees
    body = function((new / "sound/core/pcm_lib.c").read_text(), "snd_pcm_playback_silence")
    guard = re.search(r"\tif \(!runtime->dma_area\)\n\t\treturn;", body)
    assert guard, "no early return without a buffer"
    assert guard.start() < body.index("fill_silence_frames(")
    assert guard.start() < body.index("runtime->silence_size")

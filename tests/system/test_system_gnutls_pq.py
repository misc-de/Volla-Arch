# plinius-gnutls-pq (plinius-security): default-priority-string in /etc/gnutls/config, so GnuTLS's
# default priority (the one of glib-networking and every GNOME program) offers the hybrid ML-KEM
# groups first. Imported with its configuration path moved into tmp_path; one test runs a copy as
# a program, one makes a real handshake between the host's gnutls-cli (default priority) and a
# local openssl s_server.

import os
import shutil
import socket
import stat
import subprocess
import time

import pytest

from conftest import PKG, load_script
from system_helpers import rewritten_copy

# /etc/gnutls/config as gnutls 3.8 ships it in Arch Linux (ARM)
ARCH = ("# https://gnutls.org/manual/html_node/Enabling_002fDisabling-system_002facceleration-protocols"
        ".html#Enabling-KTLS\n"
        "#\n"
        "# GnuTLS is built with -–enable-ktls configuration, KTLS is disabled by default.\n"
        "# This can be enabled by setting ktls = true in [global] section.\n"
        "#\n"
        "\n"
        "[global]\n"
        "ktls = false\n"
        "#ktls = true\n")
MARK = "# plinius-security: ML-KEM key exchange first (plinius-gnutls-pq), removed with the package"
SECTION_MARK = "# plinius-security: section added for the line below"
LINE = ("default-priority-string = NORMAL:-GROUP-ALL:+GROUP-X25519-MLKEM768:+GROUP-SECP256R1-MLKEM768:"
        "+GROUP-SECP384R1-MLKEM1024:+GROUP-X25519:+GROUP-SECP256R1:+GROUP-SECP384R1:+GROUP-SECP521R1:"
        "+GROUP-X448:+GROUP-FFDHE2048:+GROUP-FFDHE3072:+GROUP-FFDHE4096:+GROUP-FFDHE6144:"
        "+GROUP-FFDHE8192")


SCRIPT = PKG / "plinius-security" / "plinius-gnutls-pq"


class Result:
    def __init__(self, returncode, stderr):
        self.returncode, self.stderr = returncode, stderr


@pytest.fixture
def pq(tmp_path, monkeypatch, capsys):
    conf = tmp_path / "gnutls" / "config"
    conf.parent.mkdir()
    mod = load_script(SCRIPT)
    monkeypatch.setattr(mod, "CONF", str(conf))

    def run(*args, ok=True):
        capsys.readouterr()
        r = Result(mod.main(["plinius-gnutls-pq", *args]), capsys.readouterr().err)
        if ok:
            assert r.returncode == 0, r.stderr
        return r
    run.conf = conf
    run.mod = mod
    return run


def test_runs_as_a_program(tmp_path):
    conf = tmp_path / "config"
    conf.write_text(ARCH)
    script = rewritten_copy(SCRIPT, tmp_path / "plinius-gnutls-pq", {"/etc/gnutls/config": conf})
    r = subprocess.run([str(script), "add"], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    assert conf.read_text().endswith(f"{MARK}\n{LINE}\n")
    r = subprocess.run([str(script)], capture_output=True, text=True, timeout=30)
    assert r.returncode == 2


def test_arch_configuration_gets_the_section_and_loses_it_again(pq):
    pq.conf.write_text(ARCH)
    pq("add")
    assert pq.conf.read_text() == f"{ARCH}\n{SECTION_MARK}\n[overrides]\n{MARK}\n{LINE}\n"
    pq("remove")
    assert pq.conf.read_text() == ARCH


def test_add_twice_changes_nothing_more(pq):
    pq.conf.write_text(ARCH)
    pq("add")
    once = pq.conf.read_text()
    inode = pq.conf.stat().st_ino
    pq("add")
    assert pq.conf.read_text() == once
    assert pq.conf.stat().st_ino == inode  # not even written again


def test_existing_overrides_section_gets_the_line_first_and_keeps_the_rest(pq):
    own = "[global]\nktls = false\n\n[overrides]\ninsecure-hash = SHA1\nmin-verification-profile = medium\n"
    pq.conf.write_text(own)
    pq("add")
    assert pq.conf.read_text() == own.replace("[overrides]\n", f"[overrides]\n{MARK}\n{LINE}\n")
    pq("remove")
    assert pq.conf.read_text() == own


def test_a_default_priority_of_the_administrator_is_left_alone(pq):
    own = "[global]\nktls = false\n\n[overrides]\ndefault-priority-string = SECURE256\n"
    pq.conf.write_text(own)
    r = pq("add")
    assert pq.conf.read_text() == own
    assert "has a default-priority-string of its own" in r.stderr
    pq("remove")
    assert pq.conf.read_text() == own


def test_an_older_line_of_ours_is_brought_up_to_date(pq):
    pq.conf.write_text(f"[global]\nktls = false\n\n[overrides]\n{MARK}\n"
                       "default-priority-string = NORMAL:-GROUP-ALL:+GROUP-X25519-MLKEM768\n")
    pq("add")
    assert pq.conf.read_text() == f"[global]\nktls = false\n\n[overrides]\n{MARK}\n{LINE}\n"


def test_a_mark_without_its_line_gets_the_line(pq):
    pq.conf.write_text(f"[overrides]\n{MARK}\n")
    pq("add")
    assert pq.conf.read_text() == f"[overrides]\n{MARK}\n{LINE}\n"
    pq.conf.write_text(f"[overrides]\n{MARK}\nmin-verification-profile = medium\n")
    pq("add")
    assert pq.conf.read_text() == f"[overrides]\n{MARK}\n{LINE}\nmin-verification-profile = medium\n"


def test_remove_takes_a_mark_without_its_line(pq):
    pq.conf.write_text(f"[overrides]\nmin-verification-profile = medium\n{MARK}\n")
    pq("remove")
    assert pq.conf.read_text() == "[overrides]\nmin-verification-profile = medium\n"


def test_settings_added_to_our_section_keep_the_section(pq):
    pq.conf.write_text(ARCH)
    pq("add")
    with pq.conf.open("a") as f:
        f.write("insecure-hash = SHA1\n")
    pq("remove")
    assert pq.conf.read_text() == f"{ARCH}\n[overrides]\ninsecure-hash = SHA1\n"


def test_our_section_before_another_one_goes_without_the_empty_line_before_it(pq):
    # The administrator added a section after ours: the empty line before ours stays
    pq.conf.write_text(f"[global]\nktls = false\n\n{SECTION_MARK}\n[overrides]\n{MARK}\n{LINE}\n"
                       "[priorities]\nMINE = NORMAL\n")
    pq("remove")
    assert pq.conf.read_text() == "[global]\nktls = false\n\n[priorities]\nMINE = NORMAL\n"


def test_empty_or_unterminated_file(pq):
    pq.conf.write_text("")
    pq("add")
    assert pq.conf.read_text() == f"{SECTION_MARK}\n[overrides]\n{MARK}\n{LINE}\n"
    pq("remove")
    assert pq.conf.read_text() == ""
    pq.conf.write_text("[global]\nktls = false")
    pq("add")
    assert pq.conf.read_text().startswith("[global]\nktls = false\n\n" + SECTION_MARK)


def test_mode_is_kept_and_no_temporary_file_stays(pq):
    pq.conf.write_text(ARCH)
    os.chmod(pq.conf, 0o640)
    pq("add")
    assert stat.S_IMODE(pq.conf.stat().st_mode) == 0o640
    pq("remove")
    assert stat.S_IMODE(pq.conf.stat().st_mode) == 0o640
    assert sorted(p.name for p in pq.conf.parent.iterdir()) == ["config"]


def test_a_failed_write_leaves_the_file_and_no_temporary_file(pq, monkeypatch):
    pq.conf.write_text(ARCH)

    def full(fd):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(pq.mod.os, "fsync", full)
    with pytest.raises(OSError, match="No space left"):
        pq("add")
    assert pq.conf.read_text() == ARCH
    assert sorted(p.name for p in pq.conf.parent.iterdir()) == ["config"]


def test_without_gnutls_nothing_is_created(pq):
    pq("add")
    pq("remove")
    assert list(pq.conf.parent.iterdir()) == []


@pytest.mark.parametrize("args", [(), ("enable",), ("add", "remove")])
def test_usage(pq, args):
    r = pq(*args, ok=False)
    assert r.returncode == 2
    assert "Usage: plinius-gnutls-pq add|remove" in r.stderr


def test_hook_runs_after_gnutls_changes():
    hook = (PKG / "plinius-security" / "plinius-gnutls-pq.hook").read_text()
    assert "Type = Package\nTarget = gnutls\n" in hook
    assert "Operation = Install\nOperation = Upgrade\n" in hook
    assert "Exec = /usr/lib/plinius-security/plinius-gnutls-pq add\n" in hook
    pkgbuild = (PKG / "plinius-security" / "PKGBUILD").read_text()
    assert "plinius-gnutls-pq -t \"$pkgdir/usr/lib/plinius-security\"" in pkgbuild
    assert "plinius-gnutls-pq.hook -t \"$pkgdir/usr/share/libalpm/hooks\"" in pkgbuild


# --- The real effect: GnuTLS's default priority with and without the line ---

def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def handshake(tmp_path, conf):
    """The key exchange gnutls-cli agrees on with its default priority and conf as the
    system-wide configuration, against an openssl s_server that offers every group it has."""
    port = free_port()
    key, cert = tmp_path / "key.pem", tmp_path / "cert.pem"
    if not cert.exists():
        subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",
                        "-nodes", "-keyout", str(key), "-out", str(cert), "-subj", "/CN=localhost",
                        "-days", "1"], check=True, capture_output=True, timeout=30)
    server = subprocess.Popen(["openssl", "s_server", "-quiet", "-accept", f"127.0.0.1:{port}",
                               "-cert", str(cert), "-key", str(key)],
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", port), timeout=1).close()
                break
            except OSError:
                time.sleep(0.05)
        env = dict(os.environ, GNUTLS_SYSTEM_PRIORITY_FILE=str(conf))
        r = subprocess.run(["gnutls-cli", "--insecure", "--port", str(port), "127.0.0.1"],
                           input="", capture_output=True, text=True, timeout=30, env=env)
    finally:
        server.kill()
        server.wait()
    line = next((l for l in r.stdout.splitlines() if "Description:" in l), "")
    assert line, r.stdout + r.stderr
    return line


def hybrid_capable():
    if not (shutil.which("gnutls-cli") and shutil.which("openssl")):
        return False
    groups = subprocess.run(["gnutls-cli", "--list"], capture_output=True, text=True, timeout=30).stdout
    return "GROUP-X25519-MLKEM768" in groups


@pytest.mark.skipif(not hybrid_capable(), reason="gnutls-cli/openssl without X25519-MLKEM768")
def test_default_priority_agrees_on_ml_kem_only_with_the_line(pq, tmp_path):
    pq.conf.write_text(ARCH)
    assert "MLKEM" not in handshake(tmp_path, pq.conf)
    pq("add")
    assert "(HYBRID-X25519-MLKEM768)" in handshake(tmp_path, pq.conf)
    pq("remove")
    assert "MLKEM" not in handshake(tmp_path, pq.conf)

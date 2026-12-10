# The kernel settings of device-volla-ansuz (/usr/lib/sysctl.d): systemd-sysctl skips a line it
# cannot parse with only a warning in the journal, so a typo would silently leave the kernel's
# default. Every line is "key = value" (or a comment), no key is set twice, and the hardening the
# phone relies on is there.

import re

import pytest

from conftest import PKG

DEVICE = PKG / "device-volla-ansuz"
FILES = [DEVICE / "60-plinius-hardening.conf", DEVICE / "60-plinius-memory.conf"]


def settings(path):
    out = {}
    for n, line in enumerate(path.read_text().splitlines(), 1):
        line = line.strip()
        if not line or line.startswith(("#", ";")):
            continue
        m = re.fullmatch(r"-?([a-z0-9_]+(?:[./][a-z0-9_*-]+)+)\s*=\s*(\S+)", line)
        assert m, f"{path.name}:{n}: not 'key = value': {line!r}"
        key = m.group(1).replace("/", ".")
        assert key not in out, f"{path.name}:{n}: {key} set twice"
        out[key] = m.group(2)
    return out


def test_both_files_are_installed():
    pkgbuild = (DEVICE / "PKGBUILD").read_text()
    assert all(f.is_file() for f in FILES)
    assert "install -Dm644 60-plinius-hardening.conf 60-plinius-memory.conf -t \"$pkgdir/usr/lib/sysctl.d\"" in pkgbuild


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_every_line_parses(path):
    assert settings(path)


def test_no_key_in_both_files():
    hardening, memory = (settings(f) for f in FILES)
    assert not set(hardening) & set(memory)


def test_ptrace_only_for_root():
    # Yama 2: a program the person runs cannot start Messages or Phone as its child and take it
    # over with their AppArmor label (docs/PLAN-SANDBOX.md B0)
    assert settings(DEVICE / "60-plinius-hardening.conf")["kernel.yama.ptrace_scope"] == "2"


def test_hardening_kept():
    s = settings(DEVICE / "60-plinius-hardening.conf")
    assert s["kernel.dmesg_restrict"] == "1"
    assert s["kernel.unprivileged_bpf_disabled"] == "2"
    assert s["fs.suid_dumpable"] == "0"

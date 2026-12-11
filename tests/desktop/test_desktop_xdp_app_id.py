# xdg-desktop-portal-plinius 0001: an app Phosh starts by D-Bus activation runs in the unit
# dbus-broker has systemd start for it (dbus-:1.2-org.gnome.Fractal@0.service); the portal reads
# its app id from there instead of giving it "" (then every app without an id shared one entry of
# the permission store, e.g. the camera). The pattern is taken from the patch and run with GLib's
# own GRegex (as the portal runs it), the unit names of the cases the patch adds to upstream's
# unit test (tests/test-xdp-utils.c) through it, the unit's \x escapes undone as cunescape does.

import re

import pytest

from conftest import PKG

DIR = PKG / "xdg-desktop-portal-plinius"
PATCH = DIR / "0001-app-info-host-Take-the-app-id-of-an-app-started-by-D-Bus-activation.patch"


def added(path):
    """The lines the patch adds to PATH"""
    part = PATCH.read_text().split("\n-- \n")[0].split(f"+++ b/{path}\n", 1)[1].split("\ndiff --git", 1)[0]
    return [line[1:] for line in part.splitlines() if line.startswith("+")]


def c_string(literal):
    """The value of a C string literal (only the escapes these lines use)"""
    return re.sub(r"\\(.)", r"\1", literal)


def pattern():
    (line,) = [l for l in added("src/xdp-app-info-host.c") if "regex3 = g_regex_new" in l]
    return c_string(re.search(r'g_regex_new \("(.*)", 0, 0, &error\)', line).group(1))


def unescape(escaped):
    """systemd's \\xHH escapes, as cunescape (UNESCAPE_RELAX) undoes them"""
    return re.sub(r"\\x([0-9a-fA-F]{2})", lambda m: chr(int(m.group(1), 16)), escaped)


def app_id(unit):
    """The patched _xdp_app_info_host_parse_app_id_from_unit_name for a dbus-: unit"""
    from gi.repository import GLib
    # match_simple and replace keep the string on their side (a MatchInfo would point into a
    # Python string already gone); the pattern spans the whole name, so \1 is what is left
    if not GLib.Regex.match_simple(pattern(), unit, 0, 0):
        return ""
    return unescape(GLib.Regex.new(pattern(), 0, 0).replace(unit, -1, 0, "\\1", 0))


@pytest.fixture(autouse=True)
def glib():
    pytest.importorskip("gi")


@pytest.mark.parametrize("unit,expected", [
    ("dbus-:1.2-org.gnome.Fractal@0.service", "org.gnome.Fractal"),        # measured on the phone
    ("dbus-:1.17-org.gnome.TextEditor@12.service", "org.gnome.TextEditor"),
    ("dbus-:1.2-org.gnome.Calculator.service", "org.gnome.Calculator"),    # no instance
    ("dbus-:1.2-org.gnome.Evolution\\x2dalarm\\x2dnotify@3.service", "org.gnome.Evolution-alarm-notify"),
    ("dbus-:1.2-.service", ""),                                            # no app id
    ("dbus-:1.2.service", ""),
    ("dbus-:1.2-org.gnome.Fractal@0.scope", ""),                           # not a service
    ("dbus-:1.2-org.gnome.Fractal@0.service.d", ""),
])
def test_the_app_id_of_a_unit_of_d_bus_activation(unit, expected):
    assert app_id(unit) == expected


def test_the_cases_added_to_upstream_s_unit_test_hold():
    # Each host_parse_app_id ("…") the patch adds, with the g_assert_cmpstr that follows it
    lines = added("tests/test-xdp-utils.c")
    cases = []
    for i, line in enumerate(lines):
        m = re.search(r'host_parse_app_id \("(.*)"\);', line)
        if m:
            want = re.search(r'g_assert_cmpstr \(app_id, ==, "(.*)"\);', lines[i + 1]).group(1)
            cases.append((c_string(m.group(1)), c_string(want)))
    assert len(cases) == 6 and all(u.startswith("dbus-:") for u, _ in cases)
    for unit, want in cases:
        assert app_id(unit) == want, unit


def test_only_dbus_units_take_the_new_pattern_and_app_units_stay_as_they_were():
    lines = added("src/xdp-app-info-host.c")
    text = "\n".join(lines)
    # The dbus-: branch first, upstream's two patterns for app-* units unchanged in the other
    assert 'if (g_str_has_prefix (unit, "dbus-:"))' in text
    assert "if (!g_regex_match (regex3, unit, 0, &match))" in text
    assert "if (!g_regex_match (regex1, unit, 0, &match))" in text
    assert "if (match == NULL && !g_regex_match (regex2, unit, 0, &match))" in text
    # get_app_from_pid lets dbus-: units through; the desktop file check after it stays upstream's
    assert '!(g_str_has_prefix (unit, "app-") || g_str_has_prefix (unit, "dbus-:")))' in text
    removed = [l for l in PATCH.read_text().splitlines() if l.startswith("-") and not l.startswith("---")]
    assert not any("g_desktop_app_info_new" in l for l in removed)


def test_pkgbuild_replaces_xdg_desktop_portal_and_applies_its_patches():
    pkgbuild = (DIR / "PKGBUILD").read_text()
    source = re.search(r"\nsource=\((.*?)\n\)", pkgbuild, re.S).group(1).split()
    sums = re.findall(r"'([0-9a-f]{128})'", re.search(r"\nb2sums=\((.*?)\)", pkgbuild, re.S).group(1))
    assert len(source) == len(sums) == 6
    patches = sorted(p.name for p in DIR.glob("*.patch"))
    assert sorted(s for s in source if s.endswith(".patch")) == patches
    applied = re.findall(r"git apply -3 \.\./(\S+\.patch)", pkgbuild)
    assert applied == ["allow-no-graphical-session-target.patch", PATCH.name,
                       "0002-open-uri-Open-files-with-the-default-app-for-their-t.patch"]
    import hashlib
    for name, digest in zip(source, sums):
        if name.endswith(".patch"):
            assert hashlib.blake2b((DIR / name).read_bytes()).hexdigest() == digest, name
    # An update swaps the package in by itself (--noconfirm answers a bare conflict with no)
    assert 'provides=("xdg-desktop-portal=$pkgver")' in pkgbuild
    assert "conflicts=(xdg-desktop-portal)" in pkgbuild
    assert "replaces=(xdg-desktop-portal)" in pkgbuild
    assert '"git+https://github.com/flatpak/xdg-desktop-portal#tag=$pkgver"' in pkgbuild

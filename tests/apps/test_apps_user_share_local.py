# gnome-user-share-plinius 0002: gnome-user-share's Apache takes requests only from local networks.
# The <If> it adds to <Location /> refuses everything from anywhere but the local addresses, with or
# without a password (it is merged after the section and replaces its Require lines). Local means
# what Secure Shell's firewall takes (plinius-ssh-set: private IPv4, IPv6 link-local and unique
# local) and the phone itself. 0003 gives Apache a ServerName, so it does not look up the phone's
# name at every start (5 s each on the phone). The image installs this package, not Arch's
# gnome-user-share.

import ipaddress
import re

from conftest import PKG

PACKAGE = PKG / "gnome-user-share-plinius"
PATCH = PACKAGE / "0002-data-Only-computers-on-local-networks.patch"
NAME_PATCH = PACKAGE / "0003-data-A-server-name-no-lookup-of-the-phone-s-name-at-the-start.patch"
ROOT = PKG.parent


def added_lines(patch=PATCH):
    text = patch.read_text()
    assert "+++ b/data/dav_user_2.4.conf" in text
    return [line[1:] for line in text.splitlines() if line.startswith("+") and not line.startswith("+++")]


def if_block():
    lines = [line.strip() for line in added_lines() if line.strip() and not line.strip().startswith("#")]
    assert lines[0].startswith("<If ") and lines[-1] == "</If>"
    return lines


def ranges():
    return re.findall(r"! -R '([^']+)'", if_block()[0])


def ssh_ranges():
    text = (PKG / "plinius-ssh" / "plinius-ssh-set").read_text()
    out = []
    for name in ("local_v4", "local_v6"):
        out += re.search(rf"^{name}=\((.*)\)$", text, re.M).group(1).split()
    return out


def test_everything_from_elsewhere_is_refused():
    block = if_block()
    assert block[1:] == ["Require all denied", "</If>"]
    # One condition: none of the local ranges matches the client
    condition = re.fullmatch(r'<If "(.*)">', block[0]).group(1)
    assert condition == " && ".join(f"! -R '{r}'" for r in ranges())


def test_local_is_what_secure_shell_takes_and_the_phone_itself():
    assert set(ranges()) == set(ssh_ranges()) | {"127.0.0.0/8", "::1/128"}
    for r in ranges():
        net = ipaddress.ip_network(r)
        assert net.is_private or net.is_link_local or net.is_loopback, r


def test_the_internet_is_not_local():
    nets = [ipaddress.ip_network(r) for r in ranges()]
    for address in ("8.8.8.8", "100.64.1.1", "2001:db8::1", "2a00:1450::1", "::ffff:8.8.8.8"):
        ip = ipaddress.ip_address(address)
        if ip.version == 6 and ip.ipv4_mapped:
            ip = ip.ipv4_mapped                             # Apache compares those as IPv4
        assert not any(ip in n for n in nets if n.version == ip.version), address
    for address in ("192.168.1.20", "10.15.19.100", "172.20.0.5", "fe80::1", "fd00::5"):
        ip = ipaddress.ip_address(address)
        assert any(ip in n for n in nets if n.version == ip.version), address


def test_inside_the_shared_location_before_the_password():
    text = PATCH.read_text()
    hunk = text.split("@@", 2)[2]
    assert "   <Location />\n     DAV On\n" in hunk
    assert hunk.index("+    <If ") < hunk.index("<IfDefine RequirePasswordAlways>")


def test_the_package_takes_gnome_user_shares_place():
    pkgbuild = (PACKAGE / "PKGBUILD").read_text()
    assert re.search(r"^provides=\(\"gnome-user-share=\$pkgver\"\)$", pkgbuild, re.M)
    assert re.search(r"^conflicts=\(gnome-user-share\)$", pkgbuild, re.M)
    assert "0002-data-Only-computers-on-local-networks.patch" in pkgbuild
    image = (ROOT / "image" / "mkimage.sh").read_text()
    assert re.search(r"\sgnome-user-share-plinius\s", image)
    assert not re.search(r"\sgnome-user-share\s", image)


def test_a_server_name_of_its_own():
    lines = [line for line in added_lines(NAME_PATCH) if line and not line.startswith("#")]
    assert lines == ["ServerName localhost"]
    # Globally, right after the pid file, not in the shared location
    hunk = NAME_PATCH.read_text().split("@@", 2)[2]
    assert " PidFile pid\n+" in hunk
    assert "<Location" not in hunk.split("+ServerName localhost")[0]
    pkgbuild = (PACKAGE / "PKGBUILD").read_text()
    assert pkgbuild.index("0002-data-") < pkgbuild.index(NAME_PATCH.name)

# phosh-plinius 0133: the emergency menu's way back in the top left corner.
#
# From the prepared tree (source cache): both "go-back" buttons of emergency-menu.ui sit the same
# distance from the left edge, the menu's padding puts them right below the top bar
# (PHOSH_TOP_BAR_HEIGHT of top-panel.h), and what comes below them starts below the camera of
# device-volla-ansuz's display-panel.json at the phone's scale.

import json
import re
import xml.etree.ElementTree as ET

import pytest

from conftest import PKG
from prepare_helper import SRCDEST, Unavailable, run_prepare

PHOSH = PKG / "phosh-plinius"
PATCH = next(PHOSH.glob("0133-emergency-menu-*.patch"))
PANEL = PKG / "device-volla-ansuz" / "display-panel.json"
# phoc's scale on the phone (150 % in Settings), as /etc/phosh/phoc.ini has it for DSI-1
SCALE = 2.265625
# The arrow's icon (go-previous-symbolic) is 16px; the button is at least that tall
ICON = 16


@pytest.fixture(scope="module")
def prepared(tmp_path_factory):
    if not SRCDEST.is_dir():
        pytest.skip("no source cache (build/cache/sources)")
    work = tmp_path_factory.mktemp("prepared")
    try:
        r = run_prepare("phosh-plinius", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src" / "phosh"


def test_pkgbuild_applies_the_patch_after_the_file_sharing_words():
    pkgbuild = (PHOSH / "PKGBUILD").read_text()
    applied = re.findall(r'patch -d phosh -Np1 -i "\$srcdir/(\d{4})-', pkgbuild)
    assert applied[applied.index("0132") + 1] == "0133"
    assert PATCH.name in pkgbuild


def prop(obj, name, default=None):
    for p in obj.findall("property"):
        if p.get("name") == name:
            return p.text
    return default


def back_buttons(ui):
    """{action-target: distance from the page's left edge} of the go-back buttons"""
    root = ET.parse(ui).getroot()
    parents = {child: parent for parent in root.iter() for child in parent}
    carousel = next(o for o in root.iter("object") if o.get("id") == "emergency_carousel")
    found = {}
    for button in root.iter("object"):
        if prop(button, "action-name") != "emergency-menu.go-back":
            continue
        assert prop(button, "halign") == "start"
        left, node = 0, button
        while node is not carousel:
            if node.tag == "object":
                left += int(prop(node, "margin-start", "0"))
            node = parents[node]
        found[prop(button, "action-target")] = left
    return found


def test_the_way_back_is_16px_from_the_left_on_both_pages(prepared):
    assert back_buttons(prepared / "src/ui/emergency-menu.ui") == {"true": 16, "false": 16}


def padding_top(css):
    rule = re.search(r"^phosh-emergency-menu \.phosh-system-modal-dialog\.fullscreen \{(.*?)\}",
                     css, re.S | re.M)
    assert rule, "no rule for the emergency menu's padding"
    return int(re.search(r"padding-top:\s*(\d+)px;", rule.group(1)).group(1))


def test_the_way_back_sits_right_below_the_top_bar(prepared):
    top_bar = int(re.search(r"#define PHOSH_TOP_BAR_HEIGHT (\d+)",
                            (prepared / "src/top-panel.h").read_text()).group(1))
    padding = padding_top((prepared / "src/stylesheet/common.css").read_text())
    assert top_bar <= padding <= top_bar + 8


def test_the_rule_comes_after_the_one_of_all_full_screen_dialogs(prepared):
    # Same specificity would not be enough; it is higher (an element more) and comes later
    css = (prepared / "src/stylesheet/common.css").read_text()
    general = css.index(".phosh-system-modal-dialog.fullscreen {")
    assert css.index("phosh-emergency-menu .phosh-system-modal-dialog.fullscreen {") > general


def test_below_the_way_back_the_camera_is_passed(prepared):
    panel = json.loads(PANEL.read_text())
    camera = next(c for c in panel["cutouts"] if c["name"] == "camera")
    bottom = max(float(v) for v in re.findall(r"V (\d+)", camera["path"])) / SCALE
    left = min(float(v) for v in re.findall(r"M (\d+)", camera["path"])) / SCALE
    padding = padding_top((prepared / "src/stylesheet/common.css").read_text())
    # The button beside the camera, what follows it below the camera
    assert 16 + 2 * ICON < left
    assert padding + ICON > bottom

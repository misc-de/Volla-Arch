# The USB quick setting of Phosh speaks the phone's languages.
#
# phosh-plinius 0141: every string of the USB tile (plugins/usb-quick-setting: its state, the rows
# and notices of its page, "USB Settings", the plugin's name) is translated in every language of
# the phone and not fuzzy; 0082 had already brought the webcam and power texts. "USB" stays as it
# is. Without the source cache only the patch is checked; with it prepare() runs on the pinned
# commit and the prepared tree is checked as it would be built.

import shutil
import subprocess

import pytest

from conftest import PKG
from prepare_helper import SRCDEST, Unavailable, run_prepare
from test_desktop_app_menu_languages import LANGS, XGETTEXT, added_to, applied, entries, translations

PHOSH = PKG / "phosh-plinius"
TILE = next(PHOSH.glob("0141-po-*.patch"))
OFF = next(PHOSH.glob("0140-plugins-USB-*.patch"))
PLUGIN = "plugins/usb-quick-setting"
SOURCES = [f"{PLUGIN}/usb-quick-setting.c", f"{PLUGIN}/qs.ui", f"{PLUGIN}/usb-quick-setting.desktop.in.in"]
# A name, the same in every language
SAME = {"USB"}
needs_cache = pytest.mark.skipif(not SRCDEST.is_dir(),
                                 reason="no source cache (build/cache/sources)")
needs_gettext = pytest.mark.skipif(not shutil.which("xgettext"), reason="gettext missing")


def test_phosh_applies_the_tile_s_words_after_the_tile():
    order = applied(PHOSH, r"patch -d phosh")
    assert order.index("0141") > max(order.index(n) for n in ("0022", "0082", "0140"))


@pytest.mark.parametrize("lang", LANGS)
def test_patch_adds_the_tile_s_words_translated(lang):
    added = entries(added_to(TILE, f"po/{lang}.po"))
    # The state "USB Off" and its notice come with 0140
    assert {"USB Off", "Charging Only", "USB Settings",
            "USB is switched off in Settings, the phone only charges"} <= added.keys()
    for msgid, (msgstr, fuzzy) in added.items():
        assert msgstr and not fuzzy, (lang, msgid)
        assert msgstr != msgid or msgid in SAME, (lang, msgid)


def test_the_new_notice_is_the_one_0140_shows():
    assert "USB is switched off in Settings, the phone only charges" in OFF.read_text()
    assert '_("USB Off")' in OFF.read_text()


# --- with the source cache: the prepared tree -------------------------------------------------

@pytest.fixture(scope="module")
def phosh(tmp_path_factory):
    work = tmp_path_factory.mktemp("phosh-usb-tile")
    try:
        r = run_prepare("phosh-plinius", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src" / "phosh"


@needs_cache
@needs_gettext
@pytest.mark.parametrize("lang", LANGS)
def test_prepared_tile_is_translated_completely(phosh, lang):
    r = subprocess.run(XGETTEXT + SOURCES, cwd=phosh, capture_output=True, text=True, check=True)
    strings = set(entries(r.stdout)) - SAME
    assert {"USB Off", "Webcam + More", "Power the Device", "USB Quick Setting"} <= strings
    have = translations(phosh / "po" / f"{lang}.po")
    missing = sorted(s for s in strings if s not in have or not have[s][0] or have[s][1])
    assert not missing, (lang, missing)
    subprocess.run(["msgfmt", "-c", "-o", "/dev/null", str(phosh / "po" / f"{lang}.po")],
                   check=True, capture_output=True)

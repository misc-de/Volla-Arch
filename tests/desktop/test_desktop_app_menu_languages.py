# The long-press menu of an app or folder in the app grid speaks one language.
#
# phosh-plinius 0139: every string of the menu (app-grid-button.ui, app-grid-folder-button.ui)
# and of what it says around it (app-grid-button.c: the folder submenu, the notices after hiding
# or failing to uninstall) is translated in every language of the phone, not fuzzy, and keeps
# its mnemonic. waydroid-plinius 0013: the actions of Waydroid's launcher, which Phosh puts at
# the top of that menu, and its generic name and comment come in the same languages.
# Without the source cache only the patches themselves are checked; with it prepare() runs on
# the pinned commits and the prepared trees are checked as they would be built.

import configparser
import re
import shutil
import subprocess

import pytest

from conftest import PKG
from prepare_helper import SRCDEST, Unavailable, run_prepare

PHOSH = PKG / "phosh-plinius"
WAYDROID = PKG / "waydroid-plinius"
MENU = next(PHOSH.glob("0139-po-*.patch"))
LAUNCHER = next(WAYDROID.glob("0013-data-*.patch"))
LANGS = ["de", "es", "fr", "it", "nl", "pl", "pt", "pt_BR", "ru"]
# Desktop files fall back from pt_BR to pt
DESKTOP_LANGS = [lang for lang in LANGS if lang != "pt_BR"]
SOURCES = ["src/ui/app-grid-button.ui", "src/ui/app-grid-folder-button.ui",
           "src/app-grid-button.c"]
XGETTEXT = ["xgettext", "--from-code=UTF-8", "-k_", "-kN_", "-o", "-"]
needs_cache = pytest.mark.skipif(not SRCDEST.is_dir(),
                                 reason="no source cache (build/cache/sources)")
needs_gettext = pytest.mark.skipif(not shutil.which("xgettext"), reason="gettext missing")


def applied(pkg, prefix):
    pkgbuild = (pkg / "PKGBUILD").read_text()
    return re.findall(prefix + r' -Np1 -i "\$srcdir/(\d{4})-', pkgbuild)


def entries(po_text):
    """{msgid: (msgstr, fuzzy)} of po text in msgcat --no-wrap form, without the header."""
    out = {}
    for block in po_text.split("\n\n"):
        mid = re.search(r'^msgid "(.*)"$', block, re.M)
        mstr = re.search(r'^msgstr "(.*)"$', block, re.M)
        if mid and mid.group(1) and mstr:
            fuzzy = re.search(r"^#,.*\bfuzzy\b", block, re.M) is not None
            out[mid.group(1).replace('\\"', '"')] = (mstr.group(1).replace('\\"', '"'), fuzzy)
    return out


def translations(po):
    r = subprocess.run(["msgcat", "--no-wrap", "--no-location", str(po)], capture_output=True,
                       text=True, check=True)
    return entries(r.stdout)


def added_to(patch, path):
    """The text of the lines patch adds to path."""
    part = patch.read_text().split(f"+++ b/{path}\n", 1)[1].split("\ndiff --git", 1)[0]
    return "\n".join(line[1:] for line in part.splitlines()
                     if line.startswith("+") or line == "")


def desktop(path):
    cp = configparser.ConfigParser(interpolation=None, strict=False)
    cp.optionxform = str
    cp.read(path)
    return cp


def keeps_mnemonic(msgid, msgstr):
    return ("_" in msgid) == (msgstr.count("_") == 1) and msgstr.count("_") <= 1


# --- without the source cache: the patches ---------------------------------------------------

def test_phosh_applies_the_menu_s_words_last():
    order = applied(PHOSH, r"patch -d phosh")
    assert order[order.index("0138") + 1] == "0139"
    assert MENU.name in (PHOSH / "PKGBUILD").read_text()
    # What comes after neither changes the menu nor gives its words other translations
    menu = set(entries(added_to(MENU, "po/de.po")))
    for number in order[order.index("0139") + 1:]:
        later = next(PHOSH.glob(f"{number}-*.patch"))
        text = later.read_text()
        assert not any(f"+++ b/{source}\n" in text for source in SOURCES), later.name
        for lang in LANGS:
            if f"+++ b/po/{lang}.po\n" in text:
                assert not menu & set(entries(added_to(later, f"po/{lang}.po"))), (later.name, lang)


def test_waydroid_applies_the_launcher_s_words_after_the_freeze():
    order = applied(WAYDROID, r'patch -d "\$_pkgname"')
    assert order[order.index("0012") + 1] == "0013"
    assert LAUNCHER.name in (WAYDROID / "PKGBUILD").read_text()


@pytest.mark.parametrize("lang", LANGS)
def test_patch_adds_only_translated_entries(lang):
    added = entries(added_to(MENU, f"po/{lang}.po"))
    assert added
    for msgid, (msgstr, fuzzy) in added.items():
        assert msgstr and not fuzzy, (lang, msgid)
        assert msgstr != msgid, (lang, msgid)
        assert keeps_mnemonic(msgid, msgstr), (lang, msgid, msgstr)


def test_patch_fills_the_gaps_upstream_left():
    # Hiding apps is new in 0.59: German, Spanish, French and Italian lacked it
    for lang in ["de", "es", "fr", "it"]:
        added = entries(added_to(MENU, f"po/{lang}.po"))
        assert {"Hide Application", "Manage Hidden Apps", "Undo"} <= added.keys(), lang
    # The folder's own menu (0085) in every language that lacked it
    for lang in ["es", "fr", "it", "nl", "pl", "pt", "pt_BR", "ru"]:
        assert "_Dissolve Folder" in entries(added_to(MENU, f"po/{lang}.po")), lang


def test_launcher_patch_names_both_actions_in_every_language():
    added = added_to(LAUNCHER, "data/Waydroid.desktop")
    for lang in DESKTOP_LANGS:
        names = re.findall(rf"^Name\[{lang}\]=(.+)$", added, re.M)
        # One for "Stop Waydroid", one for "Initialize Waydroid"
        assert len(names) == 2 and all("Waydroid" in n for n in names), (lang, names)
        assert re.search(rf"^GenericName\[{lang}\]=.+$", added, re.M), lang
        assert re.search(rf"^Comment\[{lang}\]=.+$", added, re.M), lang


@pytest.mark.parametrize("msgid,msgstr,ok", [
    ("_Dissolve Folder", "Ordner _auflösen", True),
    ("_Dissolve Folder", "Ordner auflösen", False),
    ("_Dissolve Folder", "_Ordner _auflösen", False),
    ("Uninstall", "Deinstallieren", True),
    ("Uninstall", "_Deinstallieren", False),
])
def test_mnemonic_rule(msgid, msgstr, ok):
    assert keeps_mnemonic(msgid, msgstr) is ok


def test_entries_sees_fuzzy_and_skips_the_header():
    po = ('msgid ""\nmsgstr "Language: de\\n"\n\n'
          '#, fuzzy\nmsgid "Undo"\nmsgstr "Rückgängig"\n\n'
          'msgid "Say \\"hi\\""\nmsgstr "Sag \\"hallo\\""\n')
    assert entries(po) == {"Undo": ("Rückgängig", True), 'Say "hi"': ('Sag "hallo"', False)}


# --- with the source cache: the prepared trees -----------------------------------------------

@pytest.fixture(scope="module")
def phosh(tmp_path_factory):
    work = tmp_path_factory.mktemp("phosh-menu")
    try:
        r = run_prepare("phosh-plinius", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src" / "phosh"


@pytest.fixture(scope="module")
def waydroid(tmp_path_factory):
    work = tmp_path_factory.mktemp("waydroid-menu")
    try:
        r = run_prepare("waydroid-plinius", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src" / "waydroid"


@pytest.fixture(scope="module")
def menu_strings(phosh):
    r = subprocess.run(XGETTEXT + SOURCES, cwd=phosh, capture_output=True, text=True, check=True)
    strings = set(entries(r.stdout))
    # The menu as the user sees it, and what the patches added to it
    assert {"Hide Application", "Manage Hidden Apps", "_Dissolve Folder", "Add to Folder",
            "Undo"} <= strings
    return strings


@needs_cache
@needs_gettext
def test_the_menu_s_files_are_in_potfiles(phosh):
    listed = (phosh / "po/POTFILES.in").read_text().split()
    assert set(SOURCES) <= set(listed)


@needs_cache
@needs_gettext
@pytest.mark.parametrize("lang", LANGS)
def test_prepared_menu_is_translated_completely(phosh, menu_strings, lang):
    have = translations(phosh / "po" / f"{lang}.po")
    missing = sorted(s for s in menu_strings if s not in have or not have[s][0] or have[s][1])
    assert not missing, (lang, missing)
    for msgid in menu_strings:
        assert keeps_mnemonic(msgid, have[msgid][0]), (lang, msgid, have[msgid][0])
    subprocess.run(["msgfmt", "-c", "-o", "/dev/null", str(phosh / "po" / f"{lang}.po")],
                   check=True, capture_output=True)


@needs_cache
def test_prepared_launcher_speaks_every_language(waydroid):
    cp = desktop(waydroid / "data/Waydroid.desktop")
    entry = cp["Desktop Entry"]
    actions = [a for a in entry["Actions"].split(";") if a]
    assert actions == ["stop", "initialize"]
    for lang in DESKTOP_LANGS:
        for key in ["GenericName", "Comment"]:
            assert entry.get(f"{key}[{lang}]"), (lang, key)
        names = [cp[f"Desktop Action {a}"].get(f"Name[{lang}]") for a in actions]
        assert all(names) and len(set(names)) == 2, (lang, names)
    if shutil.which("desktop-file-validate"):
        r = subprocess.run(["desktop-file-validate", str(waydroid / "data/Waydroid.desktop")],
                           capture_output=True, text=True)
        assert r.returncode == 0, r.stdout + r.stderr

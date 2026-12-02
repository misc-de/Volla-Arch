# The on-screen keyboard of unl0kr as built (pinned buffybox + our patches, from the source cache):
# a copy of Phosh's keyboard Stevia. prepare() writes its layouts with stevia2lv.py from Stevia's,
# at the commit stevia-plinius builds. Checked here on that tree: Stevia's keys of every layout and
# layer with their popups, no character the earlier keyboard could type lost (a password made with
# it still opens the disk), every character and pictogram in the fonts of the keys, and the C of
# unl0kr, buffyboard and f0rmz still compiles (syntax only, against the pinned LVGL).

import gettext
import json
import re
import shutil
import subprocess

import pytest

from conftest import PKG, load_script
from prepare_helper import SRCDEST, Unavailable, run_prepare

pytestmark = pytest.mark.skipif(not SRCDEST.is_dir(), reason="no source cache")

S = load_script(PKG / "buffybox/stevia2lv.py")
LAYERS = ("lower", "upper", "numbers", "symbols")
# Everything the keyboard of buffybox 3.6.0-18 (squeekboard's layouts us de es fr ru) could type
OLD = (' !"#$%&\'()*+,-./0123456789:;<=>?@ABCDEFGHIJKLMNOPQRSTUVWXYZ[\\]^_`abcdefghijklmnopqrstuvwxyz'
       '{|}~¡£¥§©«®°²³´µ¶·»¿ÀÁÂÄÇÈÉÊÌÍÎÏÑÒÓÔÖ×ÙÚÛÜßàáâäæçèéêëìíîïñòóôö÷ùúûüœπτЁАБВГДЕЖЗИЙКЛМНОПРСТУФХ'
       'ЦЧШЩЪЫЬЭЮЯабвгдежзийклмнопрстуфхцчшщъыьэюяё“„€√')


def pkgbuild_var(name, var):
    return re.search(rf"^{var}=(\S+)", (PKG / name / "PKGBUILD").read_text(), re.M).group(1)


def test_stevia_of_the_keyboard_is_the_one_of_the_session():
    assert pkgbuild_var("buffybox", "_stevia_commit") == pkgbuild_var("stevia-plinius", "_commit")


@pytest.fixture(scope="module")
def tree(tmp_path_factory):
    work = tmp_path_factory.mktemp("buffybox")
    try:
        r = run_prepare("buffybox", work)
    except Unavailable as e:
        shutil.rmtree(work, ignore_errors=True)
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout + r.stderr
    yield work / "src"
    shutil.rmtree(work, ignore_errors=True)


@pytest.fixture(scope="module")
def source(tree):
    return (tree / "buffybox/unl0kr/sq2lv_layouts.c").read_text(encoding="utf-8")


def stevia(tree, name):
    data = json.loads((tree / f"stevia/src/layouts/{name}.json").read_text(encoding="utf-8"))
    return {lv.get("level", ""): lv["rows"] for lv in data["levels"]}


def array(source, name):
    return re.search(r"%s\[\] = \{ \\\n(.*?)\};" % re.escape(name), source, re.S).group(1)


def literal(text):
    return re.sub(r"\\(.)", lambda m: "\n" if m.group(1) == "n" else m.group(1), text)


def keys(source, layer, name):
    return [b or literal(a) for a, b in
            re.findall(r'"((?:[^"\\]|\\.)*)"|(SQ2LV_SYMBOL_\w+)', array(source, f"keycaps_{layer}_{name}"))
            if (b or literal(a)) not in ("\n", "")]


def popups(source, layer, name):
    out = []
    for ref in array(source, f"popups_{layer}_{name}").replace("\\", "").split(","):
        ref = ref.strip()
        if not ref:
            continue
        if ref == "NULL":
            out.append([])
            continue
        body = re.search(r"%s\[\] = \{ (.*?) \};" % re.escape(ref), source).group(1)
        out.append([literal(c) for c in re.findall(r'"((?:[^"\\]|\\.)*)"', body) if literal(c) not in ("\n", "")])
    return out


def test_the_generated_layouts_are_written_by_stevia2lv(tree, source):
    assert (source, (tree / "buffybox/unl0kr/sq2lv_layouts.h").read_text(encoding="utf-8")) == \
        S.generate(tree / "stevia/src/layouts")


@pytest.mark.parametrize("name", S.LAYOUTS)
def test_stevias_keys_and_popups(tree, source, name):
    levels = stevia(tree, name)
    for layer, level in zip(LAYERS, S.LEVELS):
        got = list(zip(keys(source, layer, name), popups(source, layer, name)))
        assert len(got) == len(keys(source, layer, name)) == \
            int(re.search(rf"num_keys_{layer}_{name} = (\d+);", source).group(1))
        # Stevia's characters in Stevia's order, its popups with the additions at their end
        typed = [(k, p) for k, p in got if not k.startswith("SQ2LV_") and k not in ("123", "={<", "A\nB\nC")]
        typed = [(k, p) for k, p in typed if k != " " or p]
        want = [(key[0], key[1:]) for row in levels[level] for key in row if key[0] != " " or key[1:]]
        assert len(typed) == len(want), (layer, typed, want)
        for (k, p), (wk, wp) in zip(typed, want):
            assert k == wk
            assert p[:len(wp)] == wp and set(p[len(wp):]) <= {"´", "µ", "τ"}, (layer, k, p)


def test_the_german_letters(source):
    assert keys(source, "lower", "de") == [
        *"qwertzuiop", " ", *"asdfghjkl", " ", "SQ2LV_SYMBOL_SHIFT", *"yxcvbnm",
        "SQ2LV_SYMBOL_BACKSPACE", "123", "SQ2LV_SYMBOL_MENU", ",", " ", ".", "SQ2LV_SYMBOL_ENTER"]
    pops = dict(zip(keys(source, "lower", "de"), popups(source, "lower", "de")))
    assert pops["a"][0] == "ä" and pops["o"][0] == "ö" and pops["u"][0] == "ü" and pops["s"][0] == "ß"


def typable(source):
    chars = set()
    for name in S.LAYOUTS:
        for layer in LAYERS:
            for k, p in zip(keys(source, layer, name), popups(source, layer, name)):
                chars.update(c for c in [k] + p if len(c) == 1)
    return chars


def test_nothing_the_old_keyboard_typed_is_lost(source):
    assert set(OLD) - typable(source) == set()


def test_keycaps_for_plinius_encrypt(tree, source):
    # The list plinius-encrypt checks new passwords against: every key and popup
    r = subprocess.run(["python3", "-I", str(PKG / "buffybox/unl0kr-keycaps.py"),
                        str(tree / "buffybox/unl0kr/sq2lv_layouts.c")],
                       capture_output=True, text=True, check=True)
    assert set(r.stdout.split("\n")) - {""} == typable(source)


def glyphs(tree, font):
    text = (tree / f"buffybox/shared/fonts/font_key_{font}.c").read_text(encoding="utf-8")
    return {int(c, 16) for c in re.findall(r"/\* U\+([0-9A-F]+) ", text)}


def test_the_fonts_have_every_key(tree, source):
    big = typable(source) | {"", "", "", ""}
    # The names of the layouts on the space bar, translated as look-files writes them
    names = [S.NAMES[n] for n in S.LAYOUTS]
    big.update("".join(names))
    for lang in ("de", "es", "fr", "it", "nl", "pl", "pt", "ru"):
        try:
            t = gettext.translation("xkeyboard-config", "/usr/share/locale", [lang])
        except OSError:
            continue
        big.update("".join(t.gettext(n) for n in names))
    big.discard(" ")
    for font in ("regular", "bold"):
        assert {chr(c) for c in big if ord(c) not in glyphs(tree, font)} == set(), font
    hints = {p[0] for name in S.LAYOUTS for layer in LAYERS for p in popups(source, layer, name) if p}
    assert {c for c in hints | set("ABC") if ord(c) not in glyphs(tree, "small")} == set()


CFLAGS = ["-std=gnu11", "-fsyntax-only", "-Werror=implicit-function-declaration",
          "-Werror=incompatible-pointer-types", "-Werror=int-conversion", "-I.",
          "-DLV_BIG_ENDIAN_SYSTEM=0", "-DLV_USE_DRAW_SW_ASM=LV_DRAW_SW_ASM_NONE",
          "-DLV_USE_LINUX_FBDEV=1", "-DLV_USE_LINUX_DRM=0", "-DLV_USE_SDL=0",
          '-DPROJECT_VERSION="3.6.0"']


@pytest.mark.skipif(not shutil.which("gcc"), reason="no gcc")
@pytest.mark.parametrize("program,files", [
    ("unl0kr", ["unl0kr/main.c", "unl0kr/config.c", "unl0kr/sq2lv_layouts.c"]),
    # squeekboard's layouts without popups: the parts for Stevia's are left out
    ("buffyboard", ["buffyboard/main.c"]),
    ("f0rmz", ["f0rmz/main.c"]),
])
def test_the_programs_still_compile(tree, program, files):
    for f in files + ["squeek2lvgl/sq2lv.c", "shared/theme.c", "shared/themes.c",
                      "shared/keyboard.c"]:
        r = subprocess.run(["gcc", *CFLAGS, f"-I{program}", f], cwd=tree / "buffybox",
                           capture_output=True, text=True)
        assert r.returncode == 0, (f, r.stderr[-3000:])

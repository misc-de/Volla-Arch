# The on-screen keyboard of unl0kr as built (pinned buffybox + our patches, from the source cache):
# the layouts of the password prompt. Patch 0016 puts "! @ # $ % ^ & * ( )" below the digits on the
# page behind "?!#"; every layer must still agree with itself (keys, attributes, switching keys),
# or a tap types something else than the key shows.

import re
import shutil

import pytest

from prepare_helper import SRCDEST, Unavailable, run_prepare

pytestmark = pytest.mark.skipif(not SRCDEST.is_dir(), reason="no source cache")

LAYOUTS = ("us", "de", "es", "fr", "ru")
SHIFTED = ["!", "@", "#", "$", "%", "^", "&", "*", "(", ")"]
# What a switching key may show: other layers of letters, digits, symbols and accented letters
SWITCHES = {"SQ2LV_SYMBOL_SHIFT", "?!#", "*/=", "abc", "ABC", "АБВ", "äÄ", "áÁ", "âÂ"}


@pytest.fixture(scope="module")
def layouts(tmp_path_factory):
    work = tmp_path_factory.mktemp("buffybox")
    try:
        r = run_prepare("buffybox", work)
    except Unavailable as e:
        shutil.rmtree(work, ignore_errors=True)
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout + r.stderr
    yield (work / "src" / "buffybox" / "unl0kr" / "sq2lv_layouts.c").read_text(encoding="utf-8")
    shutil.rmtree(work, ignore_errors=True)


def array(source, name):
    return re.search(r"%s\[\] = \{ \\\n(.*?)\};" % re.escape(name), source, re.S).group(1)


def rows(source, layer, layout):
    """The keycaps of a layer, row by row, as the C source has them (symbols by their name)."""
    caps = [a or b for a, b in re.findall(r'"((?:[^"\\]|\\.)*)"|((?:LV|SQ2LV)_SYMBOL_\w+)',
                                          array(source, f"keycaps_{layer}_{layout}"))]
    out, row = [], []
    for cap in caps:
        if cap in ("\\n", ""):
            out.append(row)
            row = []
        else:
            row.append(cap)
    return out


def layers(source, layout):
    return re.findall(r"keycaps_(\w+)_%s\[\] = " % layout, source)


@pytest.mark.parametrize("layout", LAYOUTS)
def test_shifted_symbols_below_the_digits(layouts, layout):
    numbers = rows(layouts, "numbers", layout)
    assert numbers[0][:10] == list("1234567890")
    assert numbers[1] == SHIFTED
    # In place of the hidden top row: as high as the pages of letters, nothing hidden left
    assert len(numbers) == len(rows(layouts, "lower", layout)) == 5
    assert "<hidden>" not in sum(numbers, [])
    assert "CTRL_HIDDEN" not in array(layouts, f"attributes_numbers_{layout}")
    # The same row as on the page of the capital letters
    assert rows(layouts, "upper", layout)[0] == SHIFTED


@pytest.mark.parametrize("layout", LAYOUTS)
def test_every_layer_agrees_with_itself(layouts, layout):
    for layer in layers(layouts, layout):
        keys = sum(rows(layouts, layer, layout), [])
        attrs = [a for a in array(layouts, f"attributes_{layer}_{layout}").replace("\\\n", "").split(",")
                 if a.strip()]
        count = int(re.search(r"num_keys_%s_%s = (\d+);" % (layer, layout), layouts).group(1))
        assert len(keys) == len(attrs) == count, (layer, len(keys), len(attrs), count)
        idx = re.search(r"switcher_idxs_%s_%s\[\] = \{ \\\n    ([\d, ]+)" % (layer, layout), layouts)
        switches = [keys[int(i)] for i in idx.group(1).split(", ")]
        assert set(switches) <= SWITCHES, (layer, switches)

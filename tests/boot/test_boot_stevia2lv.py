# stevia2lv.py (pkgbuilds/buffybox) makes unl0kr's on-screen keyboard from the layouts of Phosh's
# keyboard Stevia. These tests feed it small layouts of their own and read back the C it writes:
# Stevia's keys around each row and their widths, the stagger of the letter rows, the switching
# keys and where they lead, the popups of the long presses and the characters added to them.
# test_boot_unl0kr_layouts.py checks the result for Stevia's real layouts in the prepared tree.

import json
import re

import pytest

from conftest import PKG, load_script

S = load_script(PKG / "buffybox/stevia2lv.py")

# A layout as Stevia has them: rows of keys, a key a list of its character and its popup
LETTERS = [[["q"], ["w"], ["e", "é", "è"], ["r"], ["t"], ["y"], ["u"], ["i"], ["o"]],
           [["a", "ä", "à", "á", "â", "æ"], ["s"], ["d"], ["f"], ["g"], ["h"], ["j"], ["k"]],
           [["z"], ["x"], ["c"], ["v"], ["b"], ["n"]],
           [[","], [" "], ["."]]]
SYMBOLS = [[["1"], ["2"], ["3"], ["4"], ["5"]],
           [["@"], ["#"], ["%"], ["&"]],
           [["*"], ['"'], ["\\"]],
           [["_"], ["/"], [" "], [","], ["."]]]


def upper(rows):
    return [[[c.upper() for c in key] if key[0] != " " else key for key in row] for row in rows]


def layout(letters=LETTERS, symbols=SYMBOLS, shift_mode="latched"):
    return {"name": "Test", "locale": "xx", "levels": [
        {"level": "", "mode": "default", "rows": letters},
        {"level": "shift", "mode": shift_mode, "rows": upper(letters)},
        {"level": "opt", "mode": "locked", "rows": symbols},
        {"level": "opt+shift", "mode": "locked", "rows": symbols},
    ]}


@pytest.fixture
def layouts(tmp_path):
    """Every layout of the prompt as the test layout, ru with Cyrillic letters."""
    for name in S.LAYOUTS:
        data = layout()
        if name == "ru":
            cyr = [[["й"], ["ц"], ["у"], ["т"], ["е"], ["н"], ["г"], ["ш"], ["щ"]],
                   [["ф"], ["ы"], ["в"], ["м"], ["п"], ["р"], ["о"], ["л"]],
                   [["я"], ["ч"], ["с"], ["и"], ["ь"], ["б"]], [[","], [" "], ["."]]]
            data = layout(letters=cyr)
        (tmp_path / f"{name}.json").write_text(json.dumps(data), encoding="utf-8")
    return tmp_path


def array(source, name):
    return re.search(r"%s\[\] = \{ \\\n(.*?)\};" % re.escape(name), source, re.S).group(1)


def caps(source, layer, name):
    """Rows of keycaps as the C source has them (pictograms by their name)."""
    items = re.findall(r'"((?:[^"\\]|\\.)*)"|(SQ2LV_SYMBOL_\w+)', array(source, f"keycaps_{layer}_{name}"))
    rows, row = [], []
    for a, b in items:
        cap = b or re.sub(r"\\(.)", lambda m: "\n" if m.group(1) == "n" else m.group(1), a)
        if cap in ("\n", ""):
            rows.append(row)
            row = []
        else:
            row.append(cap)
    return rows


def attrs(source, layer, name):
    rows = array(source, f"attributes_{layer}_{name}").split("\\\n")
    return [[a.strip() for a in row.split(",") if a.strip()] for row in rows if row.strip(" ,")]


def widths(source, layer, name):
    return [[int(a.rsplit("|", 1)[1]) for a in row] for row in attrs(source, layer, name)]


def ints(source, name):
    return [int(i) for i in array(source, name).replace("\\", "").split(",") if i.strip()]


def popups(source, layer, name):
    refs = [r.strip() for r in array(source, f"popups_{layer}_{name}").replace("\\", "").split(",")
            if r.strip()]
    out = []
    for ref in refs:
        if ref == "NULL":
            out.append(None)
            continue
        body = re.search(r"%s\[\] = \{ (.*?) \};" % re.escape(ref), source).group(1)
        out.append([re.sub(r"\\(.)", lambda m: "\n" if m.group(1) == "n" else m.group(1), c)
                    for c in re.findall(r'"((?:[^"\\]|\\.)*)"', body)])
    return out


@pytest.fixture
def out(layouts):
    return S.generate(layouts)


def test_letter_rows_get_stevias_keys_and_stagger(out):
    source, _ = out
    assert caps(source, "lower", "de") == [
        list("qwertyuio"),
        [" "] + list("asdfghjk") + [" "],
        ["SQ2LV_SYMBOL_SHIFT"] + list("zxcvbn") + ["SQ2LV_SYMBOL_BACKSPACE"],
        ["123", "SQ2LV_SYMBOL_MENU", ",", " ", ".", "SQ2LV_SYMBOL_ENTER"],
    ]
    # In half keys: 9 keys; 8 keys centered by half a key on each side; shift and backspace 1.5;
    # the space bar takes the rest of the bottom row (2 + 1), enter 2
    assert widths(source, "lower", "de") == [[2] * 9, [1] + [2] * 8 + [1], [3] + [2] * 6 + [3],
                                             [2, 2, 2, 6, 2, 4]]
    row = attrs(source, "lower", "de")
    assert row[1][0].startswith(S.HIDDEN) and row[1][-1].startswith(S.HIDDEN)
    assert row[2][0].startswith(S.MOD_INACTIVE) and row[2][-1].startswith(S.REPEAT + " |")
    assert row[3][3].startswith(S.SPACE) and row[3][-1].startswith(S.NON_CHAR)
    assert caps(source, "upper", "de")[2][0] == "SQ2LV_SYMBOL_SHIFT"
    assert attrs(source, "upper", "de")[2][0].startswith(S.MOD_ACTIVE)
    assert caps(source, "upper", "de")[3][0] == "={<"


def test_every_row_of_letters_is_as_wide_as_its_layer(out):
    source, _ = out
    for name in S.LAYOUTS:
        for layer in ("lower", "upper"):
            assert len({sum(r) for r in widths(source, layer, name)}) == 1, (name, layer)


def test_symbol_rows_fill_the_width(out):
    source, _ = out
    assert caps(source, "numbers", "de") == [
        ["1", "2", "3", "4", "5"],
        ["@", "#", "%", "&"],
        ["={<", "*", '"', "\\", "SQ2LV_SYMBOL_BACKSPACE"],
        ["A\nB\nC", "SQ2LV_SYMBOL_MENU", "_", "/", " ", ",", ".", "SQ2LV_SYMBOL_ENTER"],
    ]
    # No hidden keys at the sides: LVGL stretches the shorter rows (stevia-plinius 0004)
    assert S.HIDDEN not in array(source, "attributes_numbers_de")
    assert caps(source, "symbols", "de")[2][0] == "123"


def test_switching_keys_lead_where_stevias_do(out):
    source, _ = out
    expect = {"lower": {"SQ2LV_SYMBOL_SHIFT": 1, "123": 2},
              "upper": {"SQ2LV_SYMBOL_SHIFT": 0, "={<": 3},
              "numbers": {"={<": 3, "A\nB\nC": 0},
              "symbols": {"123": 2, "A\nB\nC": 0}}
    for layer, dests in expect.items():
        keys = sum(caps(source, layer, "de"), [])
        idxs = ints(source, f"switcher_idxs_{layer}_de")
        got = dict(zip([keys[i] for i in idxs], ints(source, f"switcher_dests_{layer}_de")))
        assert got == dests, layer
        assert f"num_switchers_{layer}_de = {len(dests)};" in source
        assert f"num_keys_{layer}_de = {len(keys)};" in source
    # Only the capitals go back after a character
    assert re.findall(r"\.latched = (\w+)", source)[:4] == ["false", "true", "false", "false"]


def test_popups_in_stevias_rows(out):
    source, _ = out
    pops = popups(source, "lower", "de")
    keys = sum(caps(source, "lower", "de"), [])
    assert len(pops) == len(keys)
    by_key = {k: p for k, p in zip(keys, pops) if p}
    # Up to 4 in a row, up to 10 in two; ´ and τ added to e and t, which the layout lacks
    assert by_key["e"] == ["é", "è", "´", ""]
    assert by_key["t"] == ["τ", ""]
    assert by_key["a"] == ["ä", "à", "á", "\n", "â", "æ", ""]
    # µ has no m here; the capitals get the additions as well
    assert "µ" not in source.split("Layout: German")[1].split("Layout:")[0]
    assert dict(zip(sum(caps(source, "upper", "de"), []), popups(source, "upper", "de")))["T"] == ["τ", ""]
    # Cyrillic: т and м
    ru = dict(zip(sum(caps(source, "lower", "ru"), []), popups(source, "lower", "ru")))
    assert ru["т"] == ["τ", ""] and ru["м"] == ["µ", ""] and ru["е"] == ["´", ""]


def test_additions_only_where_missing(layouts):
    data = layout()
    data["levels"][2]["rows"][0][0] = ["1", "´", "µ", "τ"]
    (layouts / "de.json").write_text(json.dumps(data), encoding="utf-8")
    source, _ = S.generate(layouts)
    de = source.split("Layout: German")[1].split("Layout:")[0]
    # Only where the layout has them, on both pages of symbols
    assert de.count('"´"') == de.count('"µ"') == de.count('"τ"') == 2


@pytest.mark.parametrize("n,per_row", [(1, 1), (4, 4), (5, 3), (10, 5), (11, 2), (15, 3)])
def test_popup_rows_as_stevia(n, per_row):
    assert S.popup_rows(n) == per_row


def test_header(out):
    _, header = out
    assert "#define SQ2LV_STEVIA 1" in header
    assert f"#define SQ2LV_NUM_LAYOUTS {len(S.LAYOUTS)}" in header
    for i, name in enumerate(S.LAYOUTS):
        assert f"SQ2LV_LAYOUT_{name.upper()} = {i}" in header
    # The pictograms in the private use area, as UTF-8
    for name, char in S.SYMBOLS_UTF8.items():
        octets = "".join("\\x%02x" % b for b in char.encode())
        assert f'#define {name} "{octets}"' in header
    assert "const char * const * const * const popups;" in header
    assert "const bool latched;" in header


def test_names_and_lists(out):
    source, _ = out
    assert 'sq2lv_layout_short_names = "' + "\\n".join(S.LAYOUTS) + '";' in source
    assert 'sq2lv_layout_names = "' + "\\n".join(S.NAMES[n] for n in S.LAYOUTS) + '";' in source
    assert 'static const char * const name_us = "English (US)";' in source
    assert f"sq2lv_num_layouts = {len(S.LAYOUTS)};" in source


def test_c_strings():
    assert S.c_string('a"b\\c\nd') == '"a\\"b\\\\c\\nd"'
    assert S.c_string(S.SYMBOL_ENTER) == "SQ2LV_SYMBOL_ENTER"


@pytest.mark.parametrize("key", [[], "a", [1], None, {"strings": ["a"]}])
def test_unexpected_keys(key):
    with pytest.raises(ValueError, match="unexpected key"):
        S.json_key(key)


def test_wrong_levels(layouts):
    data = layout()
    del data["levels"][3]
    (layouts / "fr.json").write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="fr: levels"):
        S.generate(layouts)


def test_capitals_must_be_latched(layouts):
    (layouts / "es.json").write_text(json.dumps(layout(shift_mode="locked")), encoding="utf-8")
    with pytest.raises(ValueError, match="es: the capitals are not latched"):
        S.generate(layouts)


def test_widths_lvgl_cannot_show(layouts):
    # 13 keys in a row: the space bar would take 8 keys, 16 half keys
    letters = [[["q"]] * 13, [["a"]], [["z"]], [[" "]]]
    (layouts / "it.json").write_text(json.dumps(layout(letters=letters)), encoding="utf-8")
    with pytest.raises(ValueError, match="cannot be shown by LVGL"):
        S.generate(layouts)


def test_main_writes_both_files(layouts, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    S.main(["stevia2lv.py", str(layouts), str(out)])
    source, header = S.generate(layouts)
    assert (out / "sq2lv_layouts.c").read_text(encoding="utf-8") == source
    assert (out / "sq2lv_layouts.h").read_text(encoding="utf-8") == header


def test_main_usage():
    with pytest.raises(SystemExit, match="usage"):
        S.main(["stevia2lv.py"])

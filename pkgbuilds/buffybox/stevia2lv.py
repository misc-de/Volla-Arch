#!/usr/bin/env python3
# The on-screen keyboard of unl0kr as a copy of Phosh's keyboard Stevia: reads Stevia's layouts
# (src/layouts/*.json of the Stevia commit that stevia-plinius builds) and writes
# unl0kr/sq2lv_layouts.c and .h in place of the ones squeek2lvgl made from squeekboard.
#
# Stevia's keys and their order: four layers (letters, capitals, "123" and "={<"), the shift key
# and backspace 1.5 keys wide beside the third row, the bottom row with the layer key, the menu
# key, the space bar (it takes the rest of the row) and the enter key 2 keys wide. Rows shorter
# than the layer are centered on the letter layers (the stagger of a real keyboard) and stretched
# on the symbol layers (stevia-plinius 0004). The keys that Stevia types with a long press come
# along as popups. The microphone key and the word completion are left out: there is no session
# behind the password prompt.
#
# Usage: stevia2lv.py STEVIA_LAYOUTS_DIR OUTPUT_DIR

import json
import sys
from pathlib import Path

# Layouts of the prompt, in the order of its layout list; their ids are the indexes. US first:
# unl0kr's default layout is the first one.
LAYOUTS = ("us", "de", "es", "fr", "it", "nl", "pl", "pt", "ru")

# Names as GnomeXkbInfo gives them to Stevia (descriptions in xkeyboard-config's evdev.xml); the
# prompt shows them translated if its configuration has the names (layout_names), else these
NAMES = {
    "us": "English (US)",
    "de": "German",
    "es": "Spanish",
    "fr": "French",
    "it": "Italian",
    "nl": "Dutch",
    "pl": "Polish",
    "pt": "Portuguese",
    "ru": "Russian",
}

# Characters the keyboard of unl0kr could type before, but Stevia's layouts do not have: added to
# the popup of the key with the same letter (latin or cyrillic, both cases) in every layout that
# lacks them. A password made with the old keyboard can still be typed.
EXTRAS = (
    ("´", ("e", "е")),
    ("µ", ("m", "м")),
    ("τ", ("t", "т")),
)

# Stevia's levels, in the order of unl0kr's layers
LEVELS = ("", "shift", "opt", "opt+shift")
LOWER, UPPER, SYMBOLS, SYMBOLS2 = range(4)

# Pictograms of Stevia's keys, in the private use area of the key fonts (shared/fonts)
SYMBOL_SHIFT = "SQ2LV_SYMBOL_SHIFT"
SYMBOL_BACKSPACE = "SQ2LV_SYMBOL_BACKSPACE"
SYMBOL_ENTER = "SQ2LV_SYMBOL_ENTER"
SYMBOL_MENU = "SQ2LV_SYMBOL_MENU"
SYMBOLS_UTF8 = {
    SYMBOL_SHIFT: "\ue000",
    SYMBOL_BACKSPACE: "\ue001",
    SYMBOL_ENTER: "\ue002",
    SYMBOL_MENU: "\ue003",
}

# Key attributes: sq2lv's classes (squeek2lvgl/sq2lv.h) and LVGL's flags
CHAR = "LV_BUTTONMATRIX_CTRL_POPOVER | LV_BUTTONMATRIX_CTRL_NO_REPEAT"
SPACE = "LV_BUTTONMATRIX_CTRL_CLICK_TRIG | LV_BUTTONMATRIX_CTRL_NO_REPEAT"
NON_CHAR = "SQ2LV_CTRL_NON_CHAR | LV_BUTTONMATRIX_CTRL_NO_REPEAT"
REPEAT = "SQ2LV_CTRL_NON_CHAR"
MOD_ACTIVE = "SQ2LV_CTRL_MOD_ACTIVE | LV_BUTTONMATRIX_CTRL_NO_REPEAT"
MOD_INACTIVE = "SQ2LV_CTRL_MOD_INACTIVE | LV_BUTTONMATRIX_CTRL_NO_REPEAT"
HIDDEN = "LV_BUTTONMATRIX_CTRL_HIDDEN"

# LVGL takes widths of 1 to 15 relative to the row: half a key is the unit
UNIT = 2
MAX_WIDTH = 15


class Key:
    def __init__(self, cap, width=1.0, attr=CHAR, popup=None, dest=None, expand=False):
        self.cap = cap          # text of the key, or one of the SYMBOL_* names
        self.width = width      # in Stevia's key units
        self.attr = attr
        self.popup = popup or []
        self.dest = dest        # layer a switching key leads to
        self.expand = expand


def common_keys(layer, rownum, rows):
    """The keys Stevia puts before and after the keys of a row (pos-osk-widget.c,
    add_common_keys_pre/post): (keys before, keys after)."""
    if rownum == rows - 2:
        if layer in (LOWER, UPPER):
            # Stevia: style "toggle", pressing it on capitals goes back to the letters
            shift = Key(SYMBOL_SHIFT, 1.5, MOD_INACTIVE if layer == LOWER else MOD_ACTIVE,
                        dest=UPPER if layer == LOWER else LOWER)
        elif layer == SYMBOLS:
            shift = Key("={<", 1.5, NON_CHAR, dest=SYMBOLS2)
        else:
            shift = Key("123", 1.5, NON_CHAR, dest=SYMBOLS)
        return [shift], [Key(SYMBOL_BACKSPACE, 1.5, REPEAT)]
    if rownum == rows - 1:
        if layer == LOWER:
            toggle = Key("123", 1.0, NON_CHAR, dest=SYMBOLS)
        elif layer == UPPER:
            toggle = Key("={<", 1.0, NON_CHAR, dest=SYMBOLS2)
        else:
            # stevia-plinius 0005: one letter per line on the key one unit wide
            toggle = Key("A\nB\nC", 1.0, NON_CHAR, dest=LOWER)
        return [toggle, Key(SYMBOL_MENU, 1.0, NON_CHAR)], [Key(SYMBOL_ENTER, 2.0, NON_CHAR)]
    return [], []


def json_key(strings):
    if not isinstance(strings, list) or not strings or not all(isinstance(s, str) for s in strings):
        raise ValueError(f"unexpected key {strings!r}")
    if strings[0] == " ":
        return Key(" ", 2.0, SPACE, popup=strings[1:], expand=True)
    return Key(strings[0], popup=strings[1:])


def build_layer(layer, rows):
    """Rows of keys with Stevia's widths and the offset of each row: [(offset, [Key])]."""
    out = []
    for r, row in enumerate(rows):
        before, after = common_keys(layer, r, len(rows))
        out.append(before + [json_key(k) for k in row] + after)
    width = max(sum(k.width for k in row) for row in out)
    # The space bar takes what its row lacks of the widest one
    for row in out:
        expand = next((k for k in row if k.expand), None)
        if expand:
            expand.width += width - sum(k.width for k in row)
    placed = []
    for row in out:
        missing = width - sum(k.width for k in row)
        # Symbols: the shorter rows fill the width (LVGL stretches every row to the full width
        # anyway); letters: centered, the free space at the sides as hidden keys
        offset = 0.0 if layer in (SYMBOLS, SYMBOLS2) else missing / 2
        placed.append((offset, row))
    return placed


def units(width):
    n = width * UNIT
    if n != int(n) or not 1 <= n <= MAX_WIDTH:
        raise ValueError(f"width {width} cannot be shown by LVGL")
    return int(n)


def add_extras(layers):
    """EXTRAS on the popups of the keys with the same letter, unless the layout has them."""
    present = {c for layer in layers for _, row in layer for k in row for c in [k.cap] + k.popup}
    for char, bases in EXTRAS:
        if char in present:
            continue
        for layer in layers:
            for _, row in layer:
                for k in row:
                    if k.cap.lower() in bases and char not in k.popup:
                        k.popup.append(char)


def popup_rows(n):
    """Keys per row of a popup, as Stevia's PosCharPopup (elements_per_row)."""
    if n <= 4:
        return n
    if n <= 10:
        return (n + 1) // 2
    return n // 5


def c_string(text):
    if text in SYMBOLS_UTF8:
        return text
    escaped = text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    return f'"{escaped}"'


def load(layouts_dir, name):
    data = json.loads((Path(layouts_dir) / f"{name}.json").read_text(encoding="utf-8"))
    levels = {lv.get("level", ""): lv for lv in data["levels"]}
    if set(levels) != set(LEVELS):
        raise ValueError(f"{name}: levels {sorted(levels)}, expected {sorted(LEVELS)}")
    if levels["shift"].get("mode") != "latched":
        raise ValueError(f"{name}: the capitals are not latched")
    layers = [build_layer(i, levels[level]["rows"]) for i, level in enumerate(LEVELS)]
    add_extras(layers)
    return layers


def emit_layer(out, name, index, placed):
    keys, attrs, popups, switchers = [], [], [], []
    lines_caps, lines_attrs = [], []
    for offset, row in placed:
        caps_row, attrs_row = [], []
        cells = []
        if offset:
            cells.append(Key(" ", offset, HIDDEN))
        cells += row
        if offset:
            cells.append(Key(" ", offset, HIDDEN))
        for k in cells:
            if k.dest is not None:
                switchers.append((len(keys), k.dest))
            popups.append(k.popup)
            keys.append(k)
            caps_row.append(c_string(k.cap))
            attrs_row.append(f"{k.attr} | {units(k.width)}")
        lines_caps.append(", ".join(caps_row))
        lines_attrs.append(", ".join(attrs_row))
    suffix = f"{['lower', 'upper', 'numbers', 'symbols'][index]}_{name}"
    out.append(f"/* Layer: {['Lowercase letters', 'Uppercase letters', 'Numbers / symbols', 'Symbols'][index]}"
               f" - generated from {LEVELS[index] or 'default'} */\n")
    out.append(f"static const uint32_t num_keys_{suffix} = {len(keys)};\n")
    out.append(f"static const char * const keycaps_{suffix}[] = {{ \\\n    "
               + ', "\\n", \\\n    '.join(lines_caps) + ', "" \\\n};\n')
    out.append(f"static const lv_buttonmatrix_ctrl_t attributes_{suffix}[] = {{ \\\n    "
               + ", \\\n    ".join(lines_attrs) + " \\\n};\n")
    out.append(f"static const uint32_t num_modifiers_{suffix} = 0;\n")
    out.append(f"static const uint32_t * const modifier_idxs_{suffix} = NULL;\n")
    out.append(f"static const uint32_t num_switchers_{suffix} = {len(switchers)};\n")
    out.append(f"static const uint32_t switcher_idxs_{suffix}[] = {{ \\\n    "
               + ", ".join(str(i) for i, _ in switchers) + " \\\n};\n")
    out.append(f"static const int switcher_dests_{suffix}[] = {{ \\\n    "
               + ", ".join(str(d) for _, d in switchers) + " \\\n};\n")
    refs = []
    for i, popup in enumerate(popups):
        if not popup:
            refs.append("NULL")
            continue
        per_row = popup_rows(len(popup))
        caps = []
        for j, char in enumerate(popup):
            if j and j % per_row == 0:
                caps.append('"\\n"')
            caps.append(c_string(char))
        out.append(f"static const char * const keycaps_popup_{suffix}_{i}[] = {{ "
                   + ", ".join(caps) + ', "" };\n')
        refs.append(f"keycaps_popup_{suffix}_{i}")
    out.append(f"static const char * const * const popups_{suffix}[] = {{ \\\n    "
               + ", ".join(refs) + " \\\n};\n\n")
    return suffix


def generate(layouts_dir):
    """(sq2lv_layouts.c, sq2lv_layouts.h) as text."""
    c = ["/**\n * Generated by stevia2lv.py (pkgbuilds/buffybox) from the layouts of Phosh's"
         " on-screen keyboard Stevia\n **/\n\n",
         '#include "sq2lv_layouts.h"\n#include "../squeek2lvgl/sq2lv.h"\n\n']
    for name in LAYOUTS:
        layers = load(layouts_dir, name)
        c.append(f"/**\n * Layout: {NAMES[name]} - generated from {name}\n **/\n\n")
        c.append(f'static const char * const name_{name} = "{NAMES[name]}";\n')
        c.append(f'static const char * const short_name_{name} = "{name}";\n\n')
        suffixes = [emit_layer(c, name, i, placed) for i, placed in enumerate(layers)]
        c.append(f"static const sq2lv_layer_t layers_{name}[] = {{\n")
        for i, s in enumerate(suffixes):
            c.append("    {\n"
                     f"        .num_keys = num_keys_{s},\n"
                     f"        .keycaps = keycaps_{s},\n"
                     f"        .attributes = attributes_{s},\n"
                     f"        .num_modifiers = num_modifiers_{s},\n"
                     f"        .modifier_idxs = modifier_idxs_{s},\n"
                     f"        .num_switchers = num_switchers_{s},\n"
                     f"        .switcher_idxs = switcher_idxs_{s},\n"
                     f"        .switcher_dests = switcher_dests_{s},\n"
                     f"        .popups = popups_{s},\n"
                     f"        .latched = {'true' if i == UPPER else 'false'}\n"
                     "    }" + ("," if i < len(suffixes) - 1 else "") + "\n")
        c.append("};\n\n")
    c.append(f"const int sq2lv_num_layouts = {len(LAYOUTS)};\n\n")
    c.append("const sq2lv_layout_t sq2lv_layouts[] = {\n")
    for i, name in enumerate(LAYOUTS):
        c.append("    {\n"
                 f"        .name = name_{name},\n"
                 f"        .short_name = short_name_{name},\n"
                 f"        .num_layers = {len(LEVELS)},\n"
                 f"        .layers = layers_{name}\n"
                 "    }" + ("," if i < len(LAYOUTS) - 1 else "") + "\n")
    c.append("};\n\n")
    c.append('const char * const sq2lv_layout_names = "'
             + "\\n".join(NAMES[n] for n in LAYOUTS) + '";\n')
    c.append('const char * const sq2lv_layout_short_names = "'
             + "\\n".join(LAYOUTS) + '";\n')

    ids = ",\n".join(f"    SQ2LV_LAYOUT_{n.upper()} = {i}" for i, n in enumerate(LAYOUTS))
    symbols = ""
    for name, char in SYMBOLS_UTF8.items():
        octets = "".join("\\x%02x" % b for b in char.encode())
        symbols += f'#define {name} "{octets}"\n'
    h = f"""/**
 * Generated by stevia2lv.py (pkgbuilds/buffybox) from the layouts of Phosh's on-screen keyboard Stevia
 **/

#ifndef SQ2LV_LAYOUTS_H
#define SQ2LV_LAYOUTS_H

#include "lvgl/lvgl.h"

#define SQ2LV_SCANCODES_ENABLED 0

/* Layouts from Stevia: layers with popups and latching (sq2lv.h), Stevia's pictograms */
#define SQ2LV_STEVIA 1

/* Number of layouts */
#define SQ2LV_NUM_LAYOUTS {len(LAYOUTS)}

/* Pictograms of Stevia's keys in the key fonts: shift, backspace, enter, menu */
{symbols}
/* Layout IDs, values can be used as indexes into the sq2lv_layouts array */
typedef enum {{
    SQ2LV_LAYOUT_NONE = -1,
{ids}
}} sq2lv_layout_id_t;

/* Layer type */
typedef struct {{
    /* Number of keys */
    const uint32_t num_keys;
    /* Key caps */
    const char * const * const keycaps;
    /* Key attributes */
    const lv_buttonmatrix_ctrl_t * const attributes;
    /* Number of modifier keys */
    const uint32_t num_modifiers;
    /* Button indexes of modifier keys */
    const uint32_t * const modifier_idxs;
    /* Number of buttons that trigger a layer switch */
    const uint32_t num_switchers;
    /* Button indexes that trigger a layer switch */
    const uint32_t * const switcher_idxs;
    /* Indexes of layers to jump to when triggering layer switch buttons */
    const int * const switcher_dests;
    /* Per key: the characters of its long press as a button matrix map, or NULL */
    const char * const * const * const popups;
    /* Back to the first layer after one character (Stevia's capitals) */
    const bool latched;
}} sq2lv_layer_t;

/* Layout type */
typedef struct {{
    /* Layout name */
    const char * const name;
    /* Layout short name */
    const char * const short_name;
    /* Total number of layers */
    const int num_layers;
    /* Layers array */
    const sq2lv_layer_t * const layers;
}} sq2lv_layout_t;

/* Layouts */
extern const int sq2lv_num_layouts;
extern const sq2lv_layout_t sq2lv_layouts[];

/* Layout names (suitable for use in lv_dropdown_t) */
extern const char * const sq2lv_layout_names;
extern const char * const sq2lv_layout_short_names;

#endif /* SQ2LV_LAYOUTS_H */
"""
    return "".join(c), h


def main(argv):
    if len(argv) != 3:
        sys.exit("usage: stevia2lv.py STEVIA_LAYOUTS_DIR OUTPUT_DIR")
    source, header = generate(argv[1])
    out = Path(argv[2])
    (out / "sq2lv_layouts.c").write_text(source, encoding="utf-8")
    (out / "sq2lv_layouts.h").write_text(header, encoding="utf-8")


if __name__ == "__main__":
    main(sys.argv)

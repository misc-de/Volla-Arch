# mobile-config-firefox: plinius-prefs.js, our Firefox defaults. Every line is a comment or one
# pref() call, no pref twice (the later one would silently win), and the defaults that keep
# Firefox from calling home stay as they are.

import json
import re

from conftest import PKG

PREFS = PKG / "mobile-config-firefox" / "plinius-prefs.js"
CALL = re.compile(r'^pref\("([^"]+)",\s*(.+)\);$')


def prefs():
    found = {}
    for n, line in enumerate(PREFS.read_text().splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("//"):
            continue
        m = CALL.match(line)
        assert m, f"line {n} is no pref() call: {line}"
        name, value = m.group(1), json.loads(m.group(2))
        assert name not in found, f"{name} set twice (line {n})"
        found[name] = value
    return found


def test_every_line_is_one_pref_call():
    assert prefs()


def test_no_region_lookup_at_mozilla():
    p = prefs()
    assert p["browser.region.network.url"] == ""
    assert p["browser.region.update.enabled"] is False

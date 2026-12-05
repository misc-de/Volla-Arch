# phosh-plinius 0137: the apps of the overview on pages that swipe sideways (app-grid-pages).
# plinius-app-layout.c, the order of the apps on the pages, is compiled for the host as the patch
# adds it and driven by c/phosh_app_layout_harness.c; the grid's use of it (app-grid.c, the
# template, the settings) is checked in the patch.

import re
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from conftest import PKG, compile_c

PHOSH = PKG / "phosh-plinius"
PATCH = next(PHOSH.glob("0137-app-grid-Apps-on-pages-*.patch"))
SCHEMA = PHOSH / "org.plinius.display.gschema.xml"
C = Path(__file__).parent / "c"


def file_part(path):
    return PATCH.read_text().split(f"+++ b/{path}\n", 1)[1].split("\ndiff --git", 1)[0]


def new_file(path):
    """A file the patch adds, as it is"""
    lines = file_part(path).splitlines()
    return "\n".join(line[1:] for line in lines if line.startswith("+")) + "\n"


def added(path):
    return "\n".join(line[1:] for line in file_part(path).splitlines() if line.startswith("+"))


@pytest.fixture(scope="module")
def harness(tmp_path_factory):
    d = tmp_path_factory.mktemp("app-layout")
    for name in ("plinius-app-layout.c", "plinius-app-layout.h"):
        (d / name).write_text(new_file(f"src/{name}"))
    return compile_c(d / "harness", [C / "phosh_app_layout_harness.c", d / "plinius-app-layout.c"],
                     flags=[f"-I{d}", "-Wextra", "-Wno-unused-parameter", "-Werror"],
                     pkgs=["glib-2.0"])


def run(harness, *commands):
    r = subprocess.run([str(harness)], input="\n".join(commands) + "\n", capture_output=True,
                       text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    assert "CRITICAL" not in r.stderr and "WARNING" not in r.stderr, r.stderr
    return r.stdout.splitlines()


APPS = "a b c d e f g h i"


# --- the default order: by name, nothing stored ---

def test_default_order_cut_into_pages(harness):
    assert run(harness, f"shown {APPS}", "size 4", "pages", "custom", "save")[2:] == [
        "a b c d | e f g h | i", "0", "@aas []"]


def test_no_apps_no_pages(harness):
    assert run(harness, "pages")[-1] == "-"


@pytest.mark.parametrize("size,pages", [("0", "a | b | c"), ("1", "a | b | c"),
                                        ("3", "a b c"), ("10", "a b c")])
def test_page_size_at_least_one(harness, size, pages):
    assert run(harness, "shown a b c", f"size {size}", "pages")[-1] == pages


def test_sync_leaves_the_default_order_alone(harness):
    assert run(harness, "all a b c x", "sync", "custom")[-2:] == ["changed 0", "0"]


# --- moving apps ---

def test_first_move_stores_the_pages_as_shown(harness):
    out = run(harness, f"shown {APPS}", "size 4", "move a 0 3", "pages", "save", "custom")
    assert out[-4:] == ["changed 1", "b c d a | e f g h | i",
                        "[['b', 'c', 'd', 'a'], ['e', 'f', 'g', 'h'], ['i']]", "1"]


def test_moving_back_and_forth_on_a_page(harness):
    out = run(harness, "shown a b c d", "size 4", "move d 0 0", "pages", "move d 0 3", "pages")
    assert out[-4:] == ["changed 1", "d a b c", "changed 1", "a b c d"]


def test_full_page_pushes_its_last_app_on(harness):
    out = run(harness, f"shown {APPS}", "size 4", "move i 0 0", "pages")
    assert out[-2:] == ["changed 1", "i a b c | d e f g | h"]


def test_push_makes_a_new_page_at_the_end(harness):
    out = run(harness, "shown a b c d e f g h", "size 4", "move h 0 1", "pages", "save")
    assert out[-2] == "a h b c | d e f g"
    out = run(harness, "shown a b c d e f g h", "size 4", "move e 0 0", "pages")
    assert out[-1] == "e a b c | d f g h"


def test_move_past_the_last_page_makes_one(harness):
    # The pages keep their gaps, as on Android: nothing moves up into the hole b left
    out = run(harness, f"shown {APPS}", "size 4", "move b 9 0", "pages", "lookup b")
    assert out[-2:] == ["a c d | e f g h | i | b", "3 0"]


def test_page_left_empty_goes(harness):
    out = run(harness, "load [['a', 'b'], ['c']]", "shown a b c", "size 4", "move c 0 0", "save",
              "pages")
    assert out[-3:] == ["changed 1", "[['c', 'a', 'b']]", "c a b"]


def test_moving_onto_a_full_page_keeps_every_page_full_or_less(harness):
    out = run(harness, f"shown {APPS}", "size 4", "move i 1 4", "pages")
    assert out[-1] == "a b c d | e f g i | h"


def test_move_to_the_same_place_changes_nothing(harness):
    assert run(harness, f"shown {APPS}", "size 4", "move b 0 1", "custom")[-2:] == ["changed 0",
                                                                                   "0"]


def test_move_of_an_app_not_shown(harness):
    assert run(harness, "shown a b", "move z 0 0", "custom")[-2:] == ["changed 0", "0"]


def test_alone_on_its_page_and_dropped_there(harness):
    out = run(harness, "shown a b c d e", "size 4", "move e 1 3", "pages", "custom")
    assert out[-3:] == ["changed 0", "a b c d | e", "0"]


def test_position_past_the_end_puts_it_last(harness):
    # The dropped app stays on the full page, its last app moves on
    out = run(harness, f"shown {APPS}", "size 4", "move a 1 99", "pages")
    assert out[-1] == "b c d | e f g a | h i"


def test_lookup(harness):
    out = run(harness, f"shown {APPS}", "size 4", "lookup g", "lookup zz")
    assert out[-2:] == ["1 2", "none"]


# --- stored layout, hidden apps, installs and removals ---

def test_hidden_apps_keep_their_place(harness):
    # A favorite (c) is not shown, but stays stored where it was
    out = run(harness, "load [['a', 'b', 'c', 'd'], ['e']]", "shown a b d e", "size 4", "pages",
              "shown a b c d e", "pages")
    assert out[-3:] == ["a b d | e", "ok", "a b c d | e"]


def test_stored_page_larger_than_the_screen_goes_on_over_pages(harness):
    out = run(harness, "load [['a', 'b', 'c', 'd', 'e'], ['f']]", f"shown {APPS}", "size 2",
              "pages")
    # Shown but never stored (g h i: before the next sync) come last
    assert out[-1] == "a b | c d | e | f | g h | i"


def test_stored_page_without_shown_apps_gives_no_page(harness):
    out = run(harness, "load [['x'], ['a']]", "shown a", "pages")
    assert out[-1] == "a"


def test_sync_drops_removed_and_appends_new_apps(harness):
    out = run(harness, "load [['c', 'a'], ['b']]", "all a c d e", "sync", "save", "sync")
    assert out[-3:] == ["changed 1", "[['c', 'a', 'd', 'e']]", "changed 0"]


def test_sync_of_a_layout_whose_apps_all_went(harness):
    out = run(harness, "load [['x'], ['y']]", "all a b", "sync", "save")
    assert out[-2:] == ["changed 1", "[['a', 'b']]"]


def test_sync_without_apps_empties_but_needs_none(harness):
    out = run(harness, "load [['x']]", "sync-null", "save", "custom")
    assert out[-3:] == ["changed 1", "@aas []", "0"]


def test_move_with_a_stored_layout_takes_in_new_apps_first(harness):
    out = run(harness, "load [['a', 'b']]", "shown a b c", "size 4", "move c 0 0", "save")
    assert out[-2:] == ["changed 1", "[['c', 'a', 'b']]"]


def test_moves_count_only_the_apps_shown_against_the_page_size(harness):
    # x is stored on the first page but hidden: the page still fits a b and the moved c
    out = run(harness, "load [['a', 'x', 'b'], ['c', 'd']]", "shown a b c d", "size 3",
              "move c 0 2", "save", "pages")
    assert out[-2:] == ["[['a', 'x', 'b', 'c'], ['d']]", "a b c | d"]


def test_push_skips_hidden_apps(harness):
    out = run(harness, "load [['a', 'b', 'x'], ['c']]", "shown a b c", "size 2", "move c 0 0",
              "save")
    assert out[-1] == "[['c', 'a', 'x'], ['b']]"


# --- loading what is in the setting ---

@pytest.mark.parametrize("text,saved", [
    ("[['a', '', 'b'], [], ['a', 'c']]", "[['a', 'b'], ['c']]"),
    ("@aas []", "@aas []"),
    ("[[''], []]", "@aas []"),
])
def test_load_cleans_up(harness, text, saved):
    assert run(harness, f"load {text}", "save")[-1] == saved


def test_load_reports_changes(harness):
    out = run(harness, "load [['a']]", "load [['a']]", "load [['b']]", "load @aas []")
    assert out == ["changed 1", "changed 0", "changed 1", "changed 1"]


@pytest.mark.parametrize("text", ["['a', 'b']", "'a'", "[{'a': 1}]"])
def test_load_of_another_type_gives_the_default_order(harness, text):
    out = run(harness, "load [['a']]", f"load-raw {text}", "custom")
    assert out[-2:] == ["changed 1", "0"]


def test_load_null_gives_the_default_order(harness):
    assert run(harness, "load [['a']]", "load-null", "custom")[-2:] == ["changed 1", "0"]


def test_reset(harness):
    out = run(harness, "load [['b', 'a']]", "reset", "custom", "shown a b", "pages")
    assert out[-4:] == ["ok", "0", "ok", "a b"]


def test_unknown_command(harness):
    assert run(harness, "fly")[0] == "unknown command fly"


# --- the grid's use of it ---

def schema_keys():
    root = ET.parse(SCHEMA).getroot()
    return {k.get("name"): k for k in root.iter("key")}


def test_schema_keys():
    keys = schema_keys()
    assert keys["app-grid-pages"].get("type") == "b"
    assert keys["app-grid-pages"].findtext("default") == "false"
    assert keys["app-grid-layout"].get("type") == "aas"
    assert keys["app-grid-layout"].findtext("default") == "[]"


def test_grid_reads_and_writes_the_keys():
    code = added("src/app-grid.c")
    assert '"app-grid-pages"' in code and '"app-grid-layout"' in code
    assert "g_settings_set_value (priv->plinius_settings, \"app-grid-layout\"" in code


def test_folders_and_apps_without_id_get_ids():
    code = added("src/app-grid.c")
    assert 'g_strconcat ("folder:", path' in code
    assert 'g_strconcat ("name:"' in code


def test_template_has_what_the_code_binds():
    ui = added("src/ui/app-grid.ui")
    code = added("src/app-grid.c")
    for name in ("pages_box", "pages", "pages_dots"):
        assert f'id="{name}"' in ui
        assert f"PhoshAppGrid, {name})" in code
    assert '<property name="carousel">pages</property>' in ui


def test_pages_only_without_a_search():
    code = added("src/app-grid.c")
    body = code.split("plinius_pages_active (PhoshAppGrid *self)", 1)[1].split("\n}\n", 1)[0]
    assert "priv->pages_enabled && gm_str_is_null_or_empty (priv->search_string)" in body
    # do_search switches between pages and list
    assert re.search(r"\n   update_folder_dock \(self\);\n\+  plinius_update_pages_mode \(self\);\n"
                     r" \n   priv->debounce = 0;", file_part("src/app-grid.c"))


def test_pages_are_built_outside_the_allocation():
    code = added("src/app-grid.c")
    alloc = code.split("on_pages_size_allocate (PhoshAppGrid", 1)[1].split("\n}\n", 1)[0]
    assert "plinius_build_pages" not in alloc and "plinius_schedule_pages (self)" in alloc
    assert "g_idle_add (plinius_build_pages, self)" in code


def test_new_source_is_built():
    assert "+  'plinius-app-layout.c'," in PATCH.read_text()


def test_sources_cleaned_up_in_dispose():
    code = added("src/app-grid.c")
    for line in ("g_clear_handle_id (&priv->pages_id, g_source_remove);",
                 "g_clear_pointer (&priv->pages_built, g_variant_unref);",
                 "g_clear_pointer (&priv->layout, plinius_app_layout_free);"):
        assert line in code


def test_push_from_the_last_stored_page_makes_a_new_one(harness):
    # c is shown but not stored yet: taken in, dropped first, b pushed onto a page of its own
    out = run(harness, "load [['a', 'b']]", "shown a b c", "size 2", "pages", "move c 0 0", "save")
    assert out[-3:] == ["a b | c", "changed 1", "[['c', 'a'], ['b']]"]

# plinius-multimedia: the Firefox add-on itself. background.js runs in node against the stand-in
# for Firefox's API that Send to TV's tests use (send_to_tv_harness.js): menus, page action,
# native messaging, notifications. make-xpi.py builds the add-on from the sources and checks a
# signed copy; the files that name each other (IDs, paths, keys of the strings) must agree.

import json
import re
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

from conftest import PKG, load_script

PKGDIR = PKG / "plinius-multimedia"
BACKGROUND = PKGDIR / "background.js"
HARNESS = Path(__file__).with_name("send_to_tv_harness.js")
LANGS = ("de", "es", "fr", "it", "nl", "pl", "pt", "ru")
VIDEO = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
TAB = {"id": 7, "url": VIDEO}


def bg(scenario):
    if shutil.which("node") is None:
        pytest.skip("no node")
    r = subprocess.run(["node", str(HARNESS), str(BACKGROUND)], input=scenario, text=True,
                       capture_output=True, timeout=60)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


@pytest.fixture(scope="module")
def mkxpi():
    return load_script(PKGDIR / "make-xpi.py", "multimedia_make_xpi")


def manifest():
    return json.loads((PKGDIR / "manifest.json").read_text())


# ---- which links the player is given ----

@pytest.mark.parametrize("url,ok", [
    (VIDEO, True),
    ("http://192.0.2.7/clip.mp4", True),
    ("https://vimeo.com/76979871", True),
    ("ftp://files.example/a.mp4", False),
    ("javascript:alert(1)", False),
    ("blob:https://www.youtube.com/0a1b", False),
    ("data:video/mp4;base64,AAAA", False),
    ("https://example.org/a b", False),
    ("https://example.org/\u0007", False),
    ("https://example.org/" + "a" * 4096, False),
    ("not a url", False),
    ("", False),
    (None, False),
])
def test_which_links_go_to_the_player(url, ok):
    assert bg(f"return isWebUrl({json.dumps(url)});") is ok


@pytest.mark.parametrize("info,expected", [
    ({"srcUrl": "https://cdn.example/v.mp4", "pageUrl": "https://news.example/a"},
     "https://cdn.example/v.mp4"),
    # A stream the page assembles has no address of its own: the page goes, yt-dlp finds it
    ({"srcUrl": "blob:https://www.youtube.com/0a1b", "pageUrl": VIDEO}, VIDEO),
    ({"pageUrl": VIDEO}, VIDEO),
    ({}, "https://tab.example/"),
])
def test_a_long_press_on_a_video_plays_its_file_or_its_page(info, expected):
    assert bg(f'return videoTarget({json.dumps(info)}, {{url: "https://tab.example/"}});') == expected


def test_without_a_page_or_tab_there_is_nothing_to_play():
    assert bg("return videoTarget({}, undefined) === undefined;") is True


# ---- menus ----

@pytest.mark.parametrize("event", ["installed", "startup"])
def test_menus_are_made_on_install_and_start(event):
    fake = bg(f"await fake.listeners.{event}(); await fake.listeners.{event}();")
    assert fake["removed"] == 2
    link, video = fake["menus"]
    assert link["id"] == "multimedia-link" and link["contexts"] == ["link"]
    assert link["title"] == "openInPlayer" and video["title"] == "openInPlayer"
    assert video["id"] == "multimedia-video" and video["contexts"] == ["video"]
    assert "targetUrlPatterns" not in video     # every video in every page


def test_links_to_video_pages_and_video_files_get_the_menu():
    patterns = bg("return LINK_PATTERNS;")
    assert "*://www.youtube.com/watch*" in patterns and "*://youtu.be/*" in patterns
    assert {"*://*/*.mp4", "*://*/*.webm", "*://*/*.m3u8"} <= set(patterns)
    # Not every link: a menu entry on each would be noise
    assert "<all_urls>" not in patterns and "*://*/*" not in patterns


def test_the_address_bar_button_shows_where_the_link_menu_does():
    assert manifest()["page_action"]["show_matches"] == bg("return LINK_PATTERNS;")


# ---- clicks ----

@pytest.mark.parametrize("click,url", [
    (f'{{menuItemId: "multimedia-link", linkUrl: "{VIDEO}"}}', VIDEO),
    ('{menuItemId: "multimedia-video", srcUrl: "https://cdn.example/v.webm"}',
     "https://cdn.example/v.webm"),
])
def test_a_click_starts_the_player_and_pauses_the_page(click, url):
    fake = bg(f"""fake.replies.push({{result: "started"}});
        await fake.listeners.clicked({click}, {json.dumps(TAB)});""")
    assert fake["native"] == [["de.cais.multimedia", {"action": "play", "url": url}]]
    assert fake["scripts"] == [7]
    assert fake["notifications"] == []


def test_the_address_bar_button_plays_the_page():
    fake = bg(f"""fake.replies.push({{result: "started"}});
        await fake.listeners.pageAction({json.dumps(TAB)});""")
    assert fake["native"] == [["de.cais.multimedia", {"action": "play", "url": VIDEO}]]


def test_a_page_the_add_on_may_not_touch_still_plays():
    fake = bg(f"""fake.replies.push({{result: "started"}}); fake.scriptFails = true;
        await fake.listeners.pageAction({json.dumps(TAB)});""")
    assert fake["scripts"] == [7] and fake["notifications"] == []


@pytest.mark.parametrize("tab", ["undefined", "{id: -1}", "{}"])
def test_no_tab_to_pause(tab):
    fake = bg(f"""fake.replies.push({{result: "started"}});
        await fake.listeners.clicked({{menuItemId: "multimedia-link", linkUrl: "{VIDEO}"}}, {tab});""")
    assert fake["scripts"] == []


@pytest.mark.parametrize("reply,text", [
    ({"result": "error", "error": "no-player", "detail": ""}, "noPlayer"),
    ({"result": "error", "error": "bad-url", "detail": ""}, "notALink"),
    ({"result": "error", "error": "failed", "detail": "Permission denied"}, "failed(Permission denied)"),
    ({"result": "error", "error": "failed", "detail": ""}, "failed(unknownError)"),
    ({"result": "error", "error": "bad-request"}, "failed(unknownError)"),
])
def test_what_goes_wrong_is_said(reply, text):
    fake = bg(f"""fake.replies.push({json.dumps(reply)});
        await fake.listeners.pageAction({json.dumps(TAB)});""")
    assert fake["notifications"] == [text]
    assert fake["scripts"] == []


def test_without_the_host_the_package_is_named():
    fake = bg(f"await fake.listeners.pageAction({json.dumps(TAB)});")
    assert fake["notifications"] == ["noHost"]


def test_a_link_the_player_cannot_take_is_not_sent():
    fake = bg('await fake.listeners.clicked({menuItemId: "multimedia-link", '
              'linkUrl: "javascript:alert(1)"}, {id: 7});')
    assert fake["native"] == [] and fake["notifications"] == ["notALink"]


def test_clicks_on_other_menus_are_ignored():
    fake = bg(f"""const r = fake.listeners.clicked({{menuItemId: "other", linkUrl: "{VIDEO}"}}, {{}});
        return [r === undefined, fake.native.length];""")
    assert fake == [True, 0]


# ---- the files agree ----

def pkgbuild_var(name):
    m = re.search(rf"^{name}=(\S+)$", (PKGDIR / "PKGBUILD").read_text(), re.M)
    return m.group(1)


def test_versions_and_ids_agree():
    m = manifest()
    native = json.loads((PKGDIR / "de.cais.multimedia.json").read_text())
    addon_id = m["browser_specific_settings"]["gecko"]["id"]
    assert addon_id == "multimedia@de.cais"
    assert m["version"] == pkgbuild_var("_xpiver")
    assert native["allowed_extensions"] == [addon_id]
    assert f'const HOST = "{native["name"]}";' in BACKGROUND.read_text()
    assert native["name"] == "de.cais.multimedia" and native["type"] == "stdio"
    pkgbuild = (PKGDIR / "PKGBUILD").read_text()
    assert native["path"] == "/usr/lib/plinius-multimedia/multimedia-host"
    assert 'install -Dm755 multimedia-host -t "$pkgdir/usr/lib/plinius-multimedia"' in pkgbuild
    assert ('install -Dm644 de.cais.multimedia.json -t '
            '"$pkgdir/usr/lib/mozilla/native-messaging-hosts"') in pkgbuild
    assert f'"$pkgdir/usr/lib/firefox/browser/extensions/{addon_id}.xpi"' in pkgbuild
    # mobile-config-firefox forces it on from that very path, the image has the package
    policy = (PKG / "mobile-config-firefox" / "PKGBUILD").read_text()
    assert f'"{addon_id}": "/usr/lib/firefox/browser/extensions",' in policy
    assert re.search(r"\splinius-multimedia\s", (PKG.parent / "image" / "mkimage.sh").read_text())


def test_the_host_needs_the_muga_that_plays_links():
    out = subprocess.run(["bash", "-c", 'source PKGBUILD; printf "%s\\n" "${depends[@]}"'],
                         cwd=PKGDIR, capture_output=True, text=True, check=True).stdout.split()
    assert "muga>=0.5.24" in out and "yt-dlp" in out


def test_the_manifest_asks_for_no_more_than_it_uses():
    m = manifest()
    assert set(m["permissions"]) == {"menus", "nativeMessaging", "notifications", "activeTab",
                                     "scripting"}
    assert "host_permissions" not in m
    assert m["browser_specific_settings"]["gecko"]["data_collection_permissions"] == {
        "required": ["none"]}


def test_the_add_on_speaks_of_the_media_player_not_of_muga(mkxpi):
    for name in ("multimedia.pot", *(f"{lang}.po" for lang in LANGS)):
        for key, (en, translated) in mkxpi.read_po(PKGDIR / name).items():
            assert "Muga" not in en + translated, f"{name}: {key}"
    assert mkxpi.read_po(PKGDIR / "de.po")["openInPlayer"][1] == "Im Mediaplayer öffnen"


def test_every_string_is_there_and_used(mkxpi):
    template = mkxpi.read_po(PKGDIR / "multimedia.pot")
    text = BACKGROUND.read_text() + (PKGDIR / "manifest.json").read_text()
    used = set(re.findall(r'msg\("(\w+)"', text)) | set(re.findall(r"__MSG_(\w+)__", text))
    assert used == set(template)


@pytest.mark.parametrize("lang", LANGS)
def test_translations_are_complete(mkxpi, lang):
    template = mkxpi.read_po(PKGDIR / "multimedia.pot")
    po = mkxpi.read_po(PKGDIR / f"{lang}.po")
    assert set(po) == set(template)
    for key, (en, _) in template.items():
        have_en, translated = po[key]
        assert have_en == en, f"{lang}.po: {key} has an old English text"
        assert translated, f"{lang}.po: {key} untranslated"
        assert translated.count("$1") == en.count("$1"), f"{lang}.po: {key} loses $1"
    assert set(mkxpi.messages(PKGDIR)[lang]) == set(template)


def test_the_package_lists_every_translation_and_checks_the_signed_copy():
    pkgbuild = (PKGDIR / "PKGBUILD").read_text()
    assert "de.po es.po fr.po it.po nl.po pl.po pt.po ru.po" in pkgbuild
    assert 'python3 make-xpi.py --check . "multimedia-$_xpiver.xpi"' in pkgbuild


# ---- make-xpi.py ----

def sources(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    for name in ("manifest.json", "background.js", "multimedia.svg", "multimedia.pot",
                 *(f"{lang}.po" for lang in LANGS)):
        shutil.copy(PKGDIR / name, src / name)
    return src


def sign(unsigned, signed, change=None, extra=None, drop=None):
    """What AMO does: the same files plus META-INF/; optionally one changed, added or left out."""
    with zipfile.ZipFile(unsigned) as a, zipfile.ZipFile(signed, "w") as b:
        for name in a.namelist():
            if name == drop:
                continue
            data = a.read(name)
            b.writestr(name, data + b"//" if name == change else data)
        if extra:
            b.writestr(extra, b"x")
        b.writestr("META-INF/", b"")
        b.writestr("META-INF/cose.sig", b"sig")


def test_build_is_reproducible_and_complete(mkxpi, tmp_path):
    a, b = tmp_path / "a.xpi", tmp_path / "b.xpi"
    mkxpi.build(PKGDIR, a)
    mkxpi.build(PKGDIR, b)
    assert a.read_bytes() == b.read_bytes()
    with zipfile.ZipFile(a) as z:
        names = z.namelist()
        en = json.loads(z.read("_locales/en/messages.json"))
        de = json.loads(z.read("_locales/de/messages.json"))
    assert set(names) == {"manifest.json", "background.js", "multimedia.svg",
                          *(f"_locales/{lang}/messages.json" for lang in ("en", *LANGS))}
    assert en["name"] == {"message": "Multimedia"}
    assert de["openInPlayer"] == {"message": "Im Mediaplayer öffnen"}


def test_check_accepts_the_signed_copy_and_finds_every_difference(mkxpi, tmp_path, capsys):
    mkxpi.build(PKGDIR, tmp_path / "u.xpi")
    assert mkxpi.check(PKGDIR, tmp_path / "u.xpi") == ["no signature (META-INF/) in the add-on"]
    sign(tmp_path / "u.xpi", tmp_path / "s.xpi")
    assert mkxpi.main(["make-xpi.py", "--check", str(PKGDIR), str(tmp_path / "s.xpi")]) == 0
    sign(tmp_path / "u.xpi", tmp_path / "bad.xpi", change="background.js", extra="evil.js",
         drop="_locales/ru/messages.json")
    assert mkxpi.check(PKGDIR, tmp_path / "bad.xpi") == [
        "missing in the add-on: _locales/ru/messages.json",
        "differs from the sources: background.js",
        "not from the sources: evil.js"]
    assert mkxpi.main(["make-xpi.py", "--check", str(PKGDIR), str(tmp_path / "bad.xpi")]) == 1
    assert "differs from the sources: background.js" in capsys.readouterr().err


def test_check_takes_the_manifest_as_amo_writes_it(mkxpi, tmp_path):
    mkxpi.build(PKGDIR, tmp_path / "u.xpi")
    with zipfile.ZipFile(tmp_path / "u.xpi") as z:
        data = json.loads(z.read("manifest.json"))
    for name, text, ok in (
            ("same.xpi", json.dumps(data, indent=4), True),
            ("changed.xpi", json.dumps({**data, "version": "9.9"}), False),
            ("broken.xpi", "{", False)):
        with zipfile.ZipFile(tmp_path / "u.xpi") as a, \
                zipfile.ZipFile(tmp_path / name, "w") as b:
            for entry in a.namelist():
                b.writestr(entry, text if entry == "manifest.json" else a.read(entry))
            b.writestr("META-INF/cose.sig", b"sig")
        problems = mkxpi.check(PKGDIR, tmp_path / name)
        assert problems == ([] if ok else ["differs from the sources: manifest.json"])
    assert not mkxpi.same("background.js", b"a ", b"a")


def test_the_signed_copy_in_the_package_holds_these_sources(mkxpi):
    """The copy AMO signed, as the package installs it."""
    version = pkgbuild_var("_xpiver")
    signed = PKGDIR / f"multimedia-{version}.xpi"
    assert mkxpi.check(PKGDIR, signed) == []
    assert manifest()["version"] == version


def test_every_firefox_profile_gets_it_web_apps_too():
    """policies.json applies to every profile of the system Firefox, and Settings' web apps run
    it with a profile of their own (firefox --name ... --profile ...)."""
    policy = (PKG / "mobile-config-firefox" / "PKGBUILD").read_text()
    assert '"installation_mode": "force_installed"' in policy
    assert '"private_browsing": True' in policy
    webapps = (PKG / "gnome-control-center-plinius" / "cc-plinius-webapps.c").read_text()
    assert '{ "--name", app_id, "--profile", profile, app->url, NULL }' in webapps


def test_main_builds_and_explains_its_arguments(mkxpi, tmp_path, capsys):
    out = tmp_path / "o.xpi"
    assert mkxpi.main(["make-xpi.py", str(PKGDIR), str(out)]) == 0
    assert zipfile.is_zipfile(out)
    assert mkxpi.main(["make-xpi.py"]) == 2
    assert "usage" in capsys.readouterr().err


def test_too_long_texts_stop_the_build(mkxpi, tmp_path):
    src = sources(tmp_path)
    po = src / "de.po"
    po.write_text(po.read_text().replace('msgstr "Multimedia"', f'msgstr "{"A" * 46}"', 1))
    with pytest.raises(ValueError, match="de: name longer than 45"):
        mkxpi.build(src, tmp_path / "x.xpi")
    assert not (tmp_path / "x.xpi").exists()


def test_old_fuzzy_or_missing_translations_fall_back_to_english(mkxpi, tmp_path):
    src = sources(tmp_path)
    po = src / "fr.po"
    text = po.read_text()
    text = text.replace('msgctxt "name"', '#, fuzzy\nmsgctxt "name"')
    text = text.replace('msgid "Open in Media Player"', 'msgid "Open in the Media Player"')
    text = text.replace('msgstr "erreur inconnue"', 'msgstr ""')
    po.write_text(text)
    fr = mkxpi.messages(src)["fr"]
    assert "name" not in fr and "openInPlayer" not in fr and "unknownError" not in fr
    assert fr["notALink"] == {"message": "Ce n’est pas un lien vers une vidéo."}


def test_po_with_continued_lines_and_escapes(mkxpi, tmp_path):
    po = tmp_path / "x.po"
    po.write_text('msgid ""\nmsgstr ""\n"Language: x\\n"\n\n'
                  '# comment\nmsgctxt "a"\nmsgid "one "\n"two"\nmsgstr "eins \\"zwei\\"\\t"\n'
                  'msgctxt "b"\nmsgid "b"\nmsgstr "c\\\\"\n')
    assert mkxpi.read_po(po) == {"a": ("one two", 'eins "zwei"\t'), "b": ("b", "c\\")}


@pytest.mark.parametrize("text,error", [
    ('msgctxt "a"\nmsgid "a"\nmsgstr "a"\n\nmsgctxt "a"\nmsgid "a"\nmsgstr "b"\n', "key a twice"),
    ('"lost"\n', "continuation without a field"),
    ('msgid_plural "x"\n', "unknown line"),
    ("msgid x\n", "not a quoted string"),
])
def test_po_errors(mkxpi, tmp_path, text, error):
    po = tmp_path / "x.po"
    po.write_text(text)
    with pytest.raises(ValueError, match=error):
        mkxpi.read_po(po)


def test_keys_missing_from_the_template_are_refused(mkxpi, tmp_path):
    src = sources(tmp_path)
    with open(src / "it.po", "a") as f:
        f.write('\nmsgctxt "gone"\nmsgid "Gone"\nmsgstr "Andato"\n')
    with pytest.raises(ValueError, match=r"it.po: keys not in the template: \['gone'\]"):
        mkxpi.messages(src)

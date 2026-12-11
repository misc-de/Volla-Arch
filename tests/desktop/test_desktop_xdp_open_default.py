# xdg-desktop-portal-plinius 0002: a file opens with the default app for its type (a photo from
# Snapshot in the gallery) instead of the app chooser, which upstream shows for files until the
# same app was chosen three times. The patched should_use_default_app is taken from the patch,
# compiled with GLib and asked for files, Internet URIs and directories; the code that still
# shows the chooser (no default, the app's "ask", always-ask) stays as upstream has it.

import re
import shutil
import subprocess

import pytest

from conftest import PKG

PATCH = PKG / "xdg-desktop-portal-plinius" / "0002-open-uri-Open-files-with-the-default-app-for-their-t.patch"

MAIN = r"""
#include <stdio.h>
int main (int argc, char **argv)
{
  for (int i = 1; i + 1 < argc; i += 2)
    printf ("%s %s %d\n", argv[i], argv[i + 1], should_use_default_app (argv[i], argv[i + 1]));
  return 0;
}
"""


def patched_function():
    """should_use_default_app as the patch leaves it: the hunk's context and added lines"""
    diff = PATCH.read_text().split("\n-- \n")[0].split("+++ b/src/open-uri.c\n", 1)[1]
    hunk = diff.split("\n", 1)[1]
    new = "\n".join(line[1:] for line in hunk.splitlines() if line[:1] in (" ", "+"))
    start = new.index("static gboolean\nshould_use_default_app")
    return new[start:new.index("\n}\n", start) + 3]


@pytest.fixture(scope="module")
def decide(tmp_path_factory):
    if not shutil.which("cc") or subprocess.run(["pkg-config", "--exists", "glib-2.0"]).returncode:
        pytest.skip("no C compiler with GLib")
    tmp = tmp_path_factory.mktemp("xdp")
    (tmp / "t.c").write_text("#include <glib.h>\n" + patched_function() + MAIN)
    cflags = subprocess.run(["pkg-config", "--cflags", "--libs", "glib-2.0"], capture_output=True,
                            text=True, check=True).stdout.split()
    subprocess.run(["cc", "-Wall", "-Wextra", "-Werror", "-o", tmp / "t", tmp / "t.c", *cflags],
                   check=True)

    def run(*cases):
        args = [x for case in cases for x in case]
        out = subprocess.run([tmp / "t", *args], capture_output=True, text=True, check=True).stdout
        return {(s, t): d == "1" for s, t, d in (line.split() for line in out.splitlines())}
    return run


def test_files_take_the_default_app_like_internet_uris_and_directories(decide):
    cases = [("file", "image/jpeg"), ("file", "video/mp4"), ("file", "application/pdf"),
             ("file", "text/plain"), ("https", "x-scheme-handler/https"),
             ("mailto", "x-scheme-handler/mailto"), ("file", "inode/directory")]
    assert decide(*cases) == {case: True for case in cases}


def test_the_chooser_still_comes_where_upstream_lets_it_come():
    # The patch changes only should_use_default_app; without a default, with the app's "ask" and
    # with always-ask in the permission store the chooser comes as before
    diff = PATCH.read_text().split("\n-- \n")[0]
    assert re.findall(r"^@@ [^@]* @@", diff, re.M) == ["@@ -477,30 +477,17 @@"]  # one hunk
    changed = [l for l in diff.split("+++ b/src/open-uri.c\n", 1)[1].splitlines() if l[:1] in "+-"]
    assert not any("ask" in l and "app asks" not in l and "always-ask" not in l for l in changed)
    assert "if (default_app != NULL && use_default_app)" not in "\n".join(changed)

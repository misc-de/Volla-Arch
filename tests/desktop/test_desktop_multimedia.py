# plinius-multimedia: the native messaging host that starts the video player, Muga, with a link
# from Firefox. Firefox's side of the protocol (length-prefixed JSON on stdin/stdout) is driven
# in-process and, once, as a process, with a stand-in `muga` on PATH that writes down how it was
# started.

import io
import json
import os
import struct
import subprocess
import sys
import time

import pytest

from conftest import PKG, load_script

PKGDIR = PKG / "plinius-multimedia"
HOST = PKGDIR / "multimedia-host"
VIDEO = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"


@pytest.fixture(scope="module")
def mod():
    return load_script(HOST)


def frame(message):
    body = json.dumps(message).encode()
    return struct.pack("=I", len(body)) + body


def unframe(data):
    out = []
    while data:
        (n,) = struct.unpack("=I", data[:4])
        out.append(json.loads(data[4:4 + n]))
        data = data[4 + n:]
    return out


class Spawn:
    """Stands in for subprocess.Popen: writes down the call, or fails with `error`."""

    def __init__(self, error=None):
        self.calls, self.error = [], error

    def __call__(self, args, **kw):
        if self.error:
            raise self.error
        self.calls.append((args, kw))


def test_a_link_starts_the_player_in_a_session_of_its_own(mod):
    spawn = Spawn()
    reply = mod.play(VIDEO, which=lambda name: f"/usr/bin/{name}", spawn=spawn)
    assert reply == {"result": "started"}
    (args, kw), = spawn.calls
    assert args == ["/usr/bin/muga", VIDEO]
    # Closing Firefox ends the host, not the player; nothing of Firefox's pipes is passed on
    assert kw["start_new_session"] and kw["close_fds"]
    assert kw["stdin"] == kw["stdout"] == kw["stderr"] == subprocess.DEVNULL


@pytest.mark.parametrize("url", [
    None, "", 42, "ftp://files.example/a.mp4", "javascript:alert(1)", "/home/user/a.mp4",
    "-https://example.org", "https://example.org/a b", "https://example.org/\x00",
    "https://example.org/" + "a" * 4096,
])
def test_play_refuses_what_is_no_web_link(mod, url):
    spawn = Spawn()
    assert mod.play(url, which=lambda name: "/usr/bin/muga", spawn=spawn) == {
        "result": "error", "error": "bad-url", "detail": ""}
    assert spawn.calls == []


def test_play_accepts_plain_http_in_any_case(mod):
    assert mod.valid_url("http://192.0.2.7/clip.mp4")
    assert mod.valid_url("HTTPS://video.example/watch")


def test_without_muga_the_add_on_can_say_so(mod):
    assert mod.play(VIDEO, which=lambda name: None, spawn=Spawn())["error"] == "no-player"


def test_a_player_that_cannot_start_gives_the_reason(mod):
    spawn = Spawn(PermissionError(13, "Permission denied"))
    assert mod.play(VIDEO, which=lambda name: "/usr/bin/muga", spawn=spawn) == {
        "result": "error", "error": "failed", "detail": "Permission denied"}
    assert mod.play(VIDEO, which=lambda name: "/usr/bin/muga", spawn=Spawn(OSError("odd")))[
        "detail"] == "odd"


@pytest.mark.parametrize("request_", [[], "play", {"action": "status"}, {}])
def test_unknown_requests(mod, request_):
    assert mod.handle(request_) == {"result": "error", "error": "bad-request", "detail": ""}


def test_serve_answers_each_message_until_the_end(mod):
    spawn = Spawn()
    stdin = io.BytesIO(frame({"action": "play", "url": VIDEO}) + frame({"action": "nope"}))
    stdout = io.BytesIO()
    assert mod.serve(stdin, stdout, which=lambda name: "/usr/bin/muga", spawn=spawn) == 0
    assert unframe(stdout.getvalue()) == [
        {"result": "started"}, {"result": "error", "error": "bad-request", "detail": ""}]
    assert len(spawn.calls) == 1


@pytest.mark.parametrize("data", [
    b"\x01\x02",                                          # cut off in the length
    struct.pack("=I", 10) + b"{}",                       # cut off in the body
])
def test_serve_stops_quietly_on_cut_input(mod, data):
    stdout = io.BytesIO()
    assert mod.serve(io.BytesIO(data), stdout) == 0
    assert stdout.getvalue() == b""


@pytest.mark.parametrize("data", [
    struct.pack("=I", 2 * 1024 * 1024),                   # longer than Firefox may send
    struct.pack("=I", 3) + b"{x}",                        # no JSON
    struct.pack("=I", 2) + b"\xff\xfe",                   # no UTF-8
])
def test_serve_answers_once_and_stops_on_garbage(mod, data):
    stdout = io.BytesIO()
    assert mod.serve(io.BytesIO(data), stdout) == 1
    assert unframe(stdout.getvalue()) == [{"result": "error", "error": "bad-request", "detail": ""}]


def test_main_reads_firefox_s_pipes(mod, monkeypatch):
    stdin, stdout = io.BytesIO(frame({"action": "play", "url": "ftp://x"})), io.BytesIO()
    monkeypatch.setattr(sys, "stdin", type("In", (), {"buffer": stdin})())
    monkeypatch.setattr(sys, "stdout", type("Out", (), {"buffer": stdout})())
    assert mod.main() == 0
    assert unframe(stdout.getvalue())[0]["error"] == "bad-url"


def test_the_host_as_firefox_starts_it(tmp_path):
    # As Firefox does: the program with the manifest's name as argument; one message, then the
    # end of input. The stand-in player writes its arguments and its session.
    bindir = tmp_path / "bin"
    bindir.mkdir()
    record = tmp_path / "started"
    player = bindir / "muga"
    player.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" "$(ps -o sid= -p $$)" > {record}\n')
    player.chmod(0o755)
    r = subprocess.run([sys.executable, "-I", str(HOST), "/usr/lib/mozilla/native-messaging-hosts/"
                        "de.cais.multimedia.json", "multimedia@de.cais"],
                       input=frame({"action": "play", "url": VIDEO}), capture_output=True,
                       timeout=60, env={"PATH": f"{bindir}:/usr/bin:/bin", "HOME": str(tmp_path)})
    assert r.returncode == 0, r.stderr.decode()
    assert unframe(r.stdout) == [{"result": "started"}]
    for _ in range(100):
        if record.exists() and len(record.read_text().splitlines()) == 2:
            break
        time.sleep(0.05)
    url, sid = record.read_text().splitlines()
    assert url == VIDEO
    # A session of its own, not the one of the test (as Firefox's would be)
    assert int(sid) != os.getsid(0)


def test_shebang_isolates_python():
    first = HOST.read_text().splitlines()[0]
    assert first == "#!/usr/bin/python3 -I"

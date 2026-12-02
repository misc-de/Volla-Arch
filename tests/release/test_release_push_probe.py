# tools/push-probe.py: server and client talk over real sockets on 127.0.0.1 with short
# intervals; only SO_BINDTODEVICE (needs CAP_NET_RAW) is recorded instead of set, and the
# wake alarm falls back to CLOCK_BOOTTIME without CAP_WAKE_ALARM, as on the host.

import asyncio
import json
import socket
import time
import types

import pytest

from conftest import TOOLS, load_script

probe = load_script(TOOLS / "push-probe.py")


class RecordingSocket(socket.socket):
    bound = []

    def setsockopt(self, level, option, value, *rest):
        if level == socket.SOL_SOCKET and option == socket.SO_BINDTODEVICE:
            RecordingSocket.bound.append(value)
            return None
        return super().setsockopt(level, option, value, *rest)


@pytest.fixture(autouse=True)
def no_bind(monkeypatch):
    RecordingSocket.bound = []
    monkeypatch.setattr(probe.socket, "socket", RecordingSocket)
    monkeypatch.setattr(probe, "RETRY_S", 0.2)


class Events(list):
    """A Log that keeps the events."""

    def __call__(self, event, **fields):
        self.append({"t": time.time(), "event": event, **fields})

    def of(self, event, name=None):
        return [e for e in self if e["event"] == event and (name is None or e.get("name") == name)]


async def until(condition, timeout=5):
    end = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < end, "timed out"
        await asyncio.sleep(0.02)


async def start_server(log, ack_timeout=2, token="t0ken"):
    args = types.SimpleNamespace(token=token, ack_timeout=ack_timeout)

    async def handle(reader, writer):
        await probe.ServerConnection(reader, writer, args, log).run()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    return server, server.sockets[0].getsockname()[1]


def client_args(port, grace=1, token="t0ken"):
    return types.SimpleNamespace(server=f"127.0.0.1:{port}", ssh=None, token=token, grace=grace)


async def run_clients(specs, args, log, condition):
    loop = asyncio.get_running_loop()
    tasks = [asyncio.create_task(probe.ClientConnection(probe.parse_spec(s), args, log, loop).run())
             for s in specs]
    try:
        await until(condition)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def test_spec_names_connection_interface_and_mode():
    assert probe.parse_spec("mobile-30m:ccmni1:push=1800") == {
        "name": "mobile-30m", "iface": "ccmni1", "kind": "push", "interval": 1800}
    assert probe.parse_spec("w:wlan0:wake=60")["kind"] == "wake"
    for bad in ("x", "a:b:c", "a:b:poll=5", "a:b:push=0", "a:b:push=x", ":wlan0:push=5", "a::push=5"):
        with pytest.raises(probe.argparse.ArgumentTypeError):
            probe.parse_spec(bad)


def test_server_pushes_and_the_phone_answers_at_once():
    server_log, client_log = Events(), Events()

    async def main():
        server, port = await start_server(server_log)
        async with server:
            await run_clients(["wlan-1s:wlan0:push=1"], client_args(port), client_log,
                              lambda: len(server_log.of("ack")) >= 2)

    asyncio.run(main())
    assert RecordingSocket.bound == [b"wlan0"]
    connect = server_log.of("connect")[0]
    assert (connect["name"], connect["kind"], connect["interval"]) == ("wlan-1s", "push", 1)
    assert [e["seq"] for e in server_log.of("ack")][:2] == [1, 2]
    assert all(0 <= e["rtt"] < 0.5 for e in server_log.of("ack"))
    assert [e["seq"] for e in client_log.of("recv")][:2] == [1, 2]
    assert client_log.of("connect")[0]["iface"] == "wlan0"
    # The next message comes an interval after the answer, not before it
    sends = [e["t"] for e in server_log.of("send")]
    assert sends[1] - sends[0] >= 0.95


def test_phone_wakes_itself_and_pings(monkeypatch):
    server_log, client_log = Events(), Events()

    async def main():
        server, port = await start_server(server_log)
        async with server:
            await run_clients(["w:wlan0:wake=1"], client_args(port), client_log,
                              lambda: len(client_log.of("pong")) >= 2)

    asyncio.run(main())
    # Unprivileged: the alarm clock is refused, the run says so and goes on
    assert client_log.of("no-wake-alarm") == [{"t": client_log.of("no-wake-alarm")[0]["t"],
                                               "event": "no-wake-alarm", "name": "w"}]
    assert [e["seq"] for e in client_log.of("wake")][:2] == [1, 2]
    assert [e["seq"] for e in server_log.of("ping")][:2] == [1, 2]
    assert all(e["rtt"] < 0.5 for e in client_log.of("pong"))
    assert not server_log.of("send")


def test_wake_alarm_used_when_allowed(monkeypatch):
    monkeypatch.setattr(probe, "CLOCK_BOOTTIME_ALARM", time.CLOCK_BOOTTIME)
    client_log = Events()

    async def main():
        loop = asyncio.get_running_loop()
        conn = probe.ClientConnection(probe.parse_spec("w:wlan0:wake=5"), client_args(1), client_log, loop)
        assert conn.alarm is not None
        conn.alarm.close()
        conn.silence.close()

    asyncio.run(main())
    assert not client_log.of("no-wake-alarm")


def test_unanswered_message_is_lost_and_the_server_lets_go():
    server_log = Events()

    async def main():
        server, port = await start_server(server_log, ack_timeout=0.5)
        async with server:
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(json.dumps({"token": "t0ken", "name": "deaf", "kind": "push",
                                     "interval": 0.2}).encode() + b"\n")
            await writer.drain()
            await until(lambda: server_log.of("lost"))
            assert json.loads(await reader.readline())["seq"] == 1
            assert await reader.readline() == b""   # closed after the loss
            writer.close()

    asyncio.run(main())
    lost = server_log.of("lost")[0]
    assert (lost["name"], lost["seq"], lost["after"]) == ("deaf", 1, 0.2)


def test_wrong_token_and_garbage_are_turned_away():
    server_log = Events()

    async def main():
        server, port = await start_server(server_log)
        async with server:
            for line in (b'{"token": "nope", "name": "x", "kind": "push", "interval": 1}\n',
                         b"not json\n"):
                reader, writer = await asyncio.open_connection("127.0.0.1", port)
                writer.write(line)
                await writer.drain()
                assert await reader.readline() == b""
                writer.close()

    asyncio.run(main())
    assert len(server_log.of("rejected")) == 1
    assert "JSONDecodeError" in server_log.of("error")[0]["error"]


def test_server_notes_a_closed_connection_and_ignores_stray_answers():
    server_log = Events()

    async def main():
        server, port = await start_server(server_log)
        async with server:
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(b'{"token": "t0ken", "name": "c", "kind": "wake", "interval": 9}\n'
                         b'{"ack": 77}\n')
            await writer.drain()
            await until(lambda: server_log.of("connect"))
            writer.close()
            await until(lambda: server_log.of("closed"))

    asyncio.run(main())
    assert not server_log.of("ack")
    assert server_log.of("closed")[0]["name"] == "c"


def test_silence_ends_the_connection_and_the_phone_connects_again():
    client_log = Events()
    accepted = []

    async def main():
        async def mute(reader, writer):
            accepted.append(await reader.readline())
            await reader.read()

        server = await asyncio.start_server(mute, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        async with server:
            await run_clients(["m:ccmni1:push=1"], client_args(port, grace=0), client_log,
                              lambda: len(client_log.of("connect")) >= 2)

    asyncio.run(main())
    assert client_log.of("silent")[0]["after"] == 1
    assert json.loads(accepted[0]) == {"token": "t0ken", "name": "m", "kind": "push", "interval": 1}


def test_phone_retries_when_the_server_is_away_or_hangs_up():
    client_log = Events()
    free = socket.socket()
    free.bind(("127.0.0.1", 0))
    port = free.getsockname()[1]
    free.close()

    async def main():
        await run_clients(["x:wlan0:push=5"], client_args(port), client_log,
                          lambda: len(client_log.of("error")) >= 2)

        async def hang_up(reader, writer):
            await reader.readline()
            writer.close()

        server = await asyncio.start_server(hang_up, "127.0.0.1", 0)
        async with server:
            await run_clients(["y:wlan0:push=5", "z:wlan0:wake=5"],
                              client_args(server.sockets[0].getsockname()[1]), client_log,
                              lambda: len(client_log.of("closed", "y")) >= 2
                              and len(client_log.of("closed", "z")) >= 2)

    asyncio.run(main())
    assert "ConnectionRefusedError" in client_log.of("error")[0]["error"]
    assert {e["name"] for e in client_log.of("closed")} == {"y", "z"}


def test_stray_pong_and_late_timer_reads_are_ignored():
    client_log = Events()

    async def main():
        async def talk(reader, writer):
            await reader.readline()
            writer.write(b'{"pong": 42}\n')
            await writer.drain()
            await reader.read()

        server = await asyncio.start_server(talk, "127.0.0.1", 0)
        async with server:
            await run_clients(["s:wlan0:push=9"], client_args(server.sockets[0].getsockname()[1]),
                              client_log, lambda: client_log.of("connect"))
            await asyncio.sleep(0.2)
        loop = asyncio.get_running_loop()
        fired = []
        timer = probe.BootTimer(loop, lambda: fired.append(1))
        timer._fired()          # nothing to read yet: no callback
        timer.start(0)
        await until(lambda: fired)
        timer.stop()
        timer.close()

    asyncio.run(main())
    assert not client_log.of("pong")


def test_report_sums_up_each_connection(tmp_path):
    t = time.mktime((2026, 12, 3, 2, 15, 0, 0, 0, -1))
    server = [
        {"t": t, "event": "listening", "port": 1},
        {"t": t, "event": "connect", "name": "wlan-10m", "kind": "push", "interval": 600},
        {"t": t, "event": "send", "name": "wlan-10m", "seq": 1},
        {"t": t, "event": "ack", "name": "wlan-10m", "seq": 1, "rtt": 0.8},
        {"t": t, "event": "send", "name": "wlan-10m", "seq": 2},
        {"t": t, "event": "ack", "name": "wlan-10m", "seq": 2, "rtt": 2.4},
        {"t": t, "event": "send", "name": "wlan-10m", "seq": 3},
        {"t": t, "event": "lost", "name": "wlan-10m", "seq": 3, "after": 600},
        {"t": t, "event": "connect", "name": "mob-wake", "kind": "wake", "interval": 300},
        {"t": t, "event": "ping", "name": "mob-wake", "seq": 1},
    ]
    client = [{"t": t, "event": "silent", "name": "wlan-10m", "after": 900},
              {"t": t, "event": "silent", "name": "unknown", "after": 9}]
    (tmp_path / "s.log").write_text("".join(json.dumps(e) + "\n" for e in server) + "\n")
    (tmp_path / "c.log").write_text("".join(json.dumps(e) + "\n" for e in client))
    lines = probe.report(probe.read_log(tmp_path / "s.log"), probe.read_log(tmp_path / "c.log"))
    assert lines[0].split()[:3] == ["connection", "mode", "conn"]
    mob, wlan = lines[1].split(), lines[2].split()
    assert mob == ["mob-wake", "wake=300", "1", "0", "0", "1", "0", "-", "-", "-"]
    assert wlan == ["wlan-10m", "push=600", "1", "3", "2", "0", "1", "1.60", "2.40", "02:15"]


def test_main_runs_each_command(monkeypatch, tmp_path, capsys):
    ran = []
    monkeypatch.setattr(probe.asyncio, "run", lambda coro: (ran.append(coro.__name__), coro.close()))
    assert probe.main(["server", "--port", "47123", "--token", "x"]) == 0
    assert probe.main(["client", "--server", "192.0.2.1:47123", "--token", "x",
                       "a:wlan0:push=600", "b:ccmni1:wake=300"]) == 0
    assert ran == ["serve", "client"]
    (tmp_path / "s.log").write_text(json.dumps({"t": 0, "event": "connect", "name": "a",
                                                "kind": "push", "interval": 5}) + "\n")
    assert probe.main(["report", str(tmp_path / "s.log")]) == 0
    assert "push=5" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        probe.main(["client", "--server", "h:1", "--token", "x", "bad"])


def test_log_writes_json_lines(tmp_path, capsys):
    probe.Log(str(tmp_path / "x.log"))("send", name="a", seq=1)
    probe.Log(None)("start")
    line = json.loads((tmp_path / "x.log").read_text())
    assert (line["event"], line["name"], line["seq"]) == ("send", "a", 1)
    assert json.loads(capsys.readouterr().out)["event"] == "start"


def test_serve_and_client_entry_points(tmp_path):
    async def main():
        log = tmp_path / "s.log"
        args = types.SimpleNamespace(port=0, token="t", ack_timeout=1, log=str(log))
        task = asyncio.create_task(probe.serve(args))
        await until(lambda: log.exists() and "listening" in log.read_text())
        # Port 0 gives the IPv4 and the IPv6 socket a port each: localhost tries both
        port = json.loads(log.read_text().splitlines()[0])["port"]
        reader, writer = await asyncio.open_connection("localhost", port)
        writer.write(b'{"token": "wrong"}\n')
        assert await reader.readline() == b""
        writer.close()
        task.cancel()
        cargs = types.SimpleNamespace(server="127.0.0.1:9", ssh=None, token="t", grace=1,
                                      log=str(tmp_path / "c.log"),
                                      specs=[probe.parse_spec("a:lo:push=5")])
        task = asyncio.create_task(probe.client(cargs))
        clog = tmp_path / "c.log"
        await until(lambda: clog.exists() and "error" in clog.read_text())
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    asyncio.run(main())


# --- over ssh: stdio server, ssh client, fdpass -------------------------------------------------

def test_client_over_ssh_talks_to_the_stdio_server(monkeypatch, tmp_path):
    """ssh replaced by the stdio server itself: the same pipes the forced command gets."""
    server_log, client_log = tmp_path / "s.log", Events()
    args = types.SimpleNamespace(server=None, ssh="probe@192.0.2.7:42", ssh_key="/k",
                                 ssh_known_hosts="/kh", token="t0ken", grace=1)
    stdio = [probe.sys.executable, "-I", str(TOOLS / "push-probe.py"), "stdio", "--token",
             "t0ken", "--log", str(server_log), "--ack-timeout", "2"]
    monkeypatch.setattr(probe.ClientConnection, "ssh_command", lambda self: stdio)
    monkeypatch.setenv("SSH_CONNECTION", "192.0.2.9 5000 192.0.2.7 42")

    async def main():
        await run_clients(["mob-1s:ccmni1:push=1"], args, client_log,
                          lambda: len(client_log.of("recv")) >= 2)

    asyncio.run(main())
    events = probe.read_log(server_log)
    connect = [e for e in events if e["event"] == "connect"][0]
    assert (connect["name"], connect["peer"]) == ("mob-1s", "192.0.2.9 5000 192.0.2.7 42")
    assert [e["seq"] for e in events if e["event"] == "ack"][:2] == [1, 2]
    assert client_log.of("connect")[0]["local"] == "ssh"


def test_ssh_error_output_is_kept(monkeypatch):
    client_log = Events()
    args = types.SimpleNamespace(server=None, ssh="probe@192.0.2.7:42", ssh_key="/k",
                                 ssh_known_hosts="/kh", token="t", grace=1)
    monkeypatch.setattr(probe.ClientConnection, "ssh_command", lambda self: [
        "sh", "-c", "echo 'Permission denied (publickey).' >&2"])

    async def main():
        await run_clients(["m:ccmni1:push=5"], args, client_log, lambda: client_log.of("ssh"))

    asyncio.run(main())
    assert client_log.of("closed")[0]["name"] == "m"
    assert client_log.of("ssh")[0]["stderr"] == "Permission denied (publickey)."


def test_ssh_command_keeps_ssh_quiet_and_on_the_interface():
    args = types.SimpleNamespace(ssh="probe@192.0.2.7:42", ssh_key="/root/.ssh/k",
                                 ssh_known_hosts="/root/.ssh/kh")

    async def main():
        conn = probe.ClientConnection(probe.parse_spec("m:ccmni1:push=600"), args, Events(),
                                      asyncio.get_running_loop())
        command = conn.ssh_command()
        conn.silence.close()
        return command

    command = asyncio.run(main())
    assert command[:6] == ["ssh", "-T", "-p", "42", "-i", "/root/.ssh/k"]
    assert command[-1] == "probe@192.0.2.7"
    options = dict(o.split("=", 1) for o in command[6:-1] if o != "-o")
    assert options["ServerAliveInterval"] == "0" and options["TCPKeepAlive"] == "no"
    assert options["StrictHostKeyChecking"] == "yes" and options["BatchMode"] == "yes"
    assert options["UserKnownHostsFile"] == "/root/.ssh/kh"
    assert options["ProxyUseFdpass"] == "yes"
    assert options["ProxyCommand"].endswith("push-probe.py fdpass %h %p ccmni1")


def test_fdpass_hands_over_a_connected_socket():
    listener = socket.create_server(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    probe.fdpass("127.0.0.1", str(port), "lo", out=theirs.fileno())
    theirs.close()
    _, fds, _, _ = socket.recv_fds(ours, 1, 1)
    peer, _ = listener.accept()
    with socket.socket(fileno=fds[0]) as passed:
        passed.sendall(b"hello")
        assert peer.recv(5) == b"hello"
    assert RecordingSocket.bound == [b"lo"]
    peer.close()
    listener.close()
    ours.close()


def test_connect_failure_closes_the_socket():
    free = socket.socket()
    free.bind(("127.0.0.1", 0))
    port = free.getsockname()[1]
    free.close()
    with pytest.raises(ConnectionRefusedError):
        probe.connect_on("127.0.0.1", port, "lo")


def test_main_ssh_needs_key_and_known_hosts(monkeypatch):
    ran = []
    monkeypatch.setattr(probe.asyncio, "run", lambda coro: (ran.append(coro.__name__), coro.close()))
    monkeypatch.setattr(probe, "fdpass", lambda *a: ran.append(("fdpass",) + a))
    with pytest.raises(SystemExit):
        probe.main(["client", "--ssh", "p@h:42", "--token", "x", "a:wlan0:push=5"])
    assert probe.main(["client", "--ssh", "p@h:42", "--ssh-key", "k", "--ssh-known-hosts", "kh",
                       "--token", "x", "a:wlan0:push=5"]) == 0
    assert probe.main(["stdio", "--token", "x"]) == 0
    assert probe.main(["fdpass", "192.0.2.7", "42", "wlan0"]) == 0
    assert ran == ["client", "serve_stdio", ("fdpass", "192.0.2.7", "42", "wlan0")]


def test_mobile_is_the_ccmni_interface_with_a_default_route(tmp_path):
    table = tmp_path / "route"
    header = "Iface\tDestination\tGateway\tFlags\tRefCnt\tUse\tMetric\tMask\n"
    table.write_text(header + "wlan0\t00000000\t0100A8C0\t0003\t0\t0\t600\t00000000\n"
                     "ccmni2\t0000000A\t00000000\t0001\t0\t0\t1050\t000000FF\n"
                     "ccmni2\t00000000\t028B2D0A\t0003\t0\t0\t1050\t00000000\n")
    assert probe.resolve_iface("mobile", table) == "ccmni2"
    assert probe.resolve_iface("wlan0", table) == "wlan0"
    table.write_text(header + "wlan0\t00000000\t0100A8C0\t0003\t0\t0\t600\t00000000\n\n")
    with pytest.raises(OSError, match="no default route"):
        probe.resolve_iface("mobile", table)


def test_mobile_without_data_is_an_error_and_retried(monkeypatch):
    client_log = Events()
    monkeypatch.setattr(probe, "resolve_iface", lambda iface: (_ for _ in ()).throw(
        OSError("mobile data has no default route")))

    async def main():
        await run_clients(["m:mobile:push=5"], client_args(9), client_log,
                          lambda: len(client_log.of("error")) >= 2)

    asyncio.run(main())
    assert "no default route" in client_log.of("error")[0]["error"]

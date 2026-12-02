#!/usr/bin/env python3
"""Measures how long an idle TCP connection survives the phone's standby, and what keeping it
alive costs (docs/PLAN-PUSH.md, measurements M1 to M3).

A server somewhere on the internet holds several connections from the phone. Each connection
has a name, the phone's interface it goes out on (SO_BINDTODEVICE, so Wi-Fi and mobile data are
measured in the same night) and one of two ways to stay alive:

  push=N  the server sends a message every N seconds, the phone answers at once. Every message
          has to wake the phone from suspend (WoWLAN or the modem). Message and answer show
          whether the path was still open after N seconds of silence and how long the answer
          took (round trip on the server's clock, wake-up included).
  wake=N  the phone wakes itself every N seconds (timerfd on CLOCK_BOOTTIME_ALARM) and sends a
          ping, the server answers. This is the keepalive a distributor could send.

A connection is lost when the server gets no answer within --ack-timeout, or when the phone
hears nothing for its interval plus --grace (measured on CLOCK_BOOTTIME, which runs on in
suspend). Both sides log JSON lines; a lost connection is opened again.

Usage:
  push-probe.py server --port PORT --token TOKEN [--log FILE] [--ack-timeout S]
  push-probe.py stdio --token TOKEN [--log FILE] [--ack-timeout S]
  push-probe.py client (--server HOST:PORT | --ssh USER@HOST:PORT --ssh-key FILE
                        --ssh-known-hosts FILE) --token TOKEN [--log FILE] [--grace S] SPEC...
      SPEC is NAME:IFACE:push=N or NAME:IFACE:wake=N, e.g. wlan-10m:wlan0:push=600; IFACE
      "mobile" is the ccmni interface that has a default route when the connection is opened
      (the modem's data interface changes when mobile data reconnects)
  push-probe.py fdpass HOST PORT IFACE
  push-probe.py report SERVER-LOG [CLIENT-LOG]

Where only SSH reaches the server, `stdio` is the server for one connection, started by sshd as
the forced command of the phone's key (restrict,command="push-probe.py stdio ..."). The client
then runs ssh for every connection; ssh gets its TCP connection from `fdpass` (ProxyUseFdpass),
which opens it with SO_BINDTODEVICE on the connection's interface. The client turns off ssh's own
keepalives; whether the server's sshd sends some (ClientAliveInterval) has to be checked first.

The client needs root on the phone (SO_BINDTODEVICE, CAP_WAKE_ALARM). It takes no wake lock and
no sleep inhibitor: it measures what an app gets from the 2 s plinius-suspend stays awake.
"""
import argparse
import asyncio
import json
import os
import socket
import statistics
import sys
import time

CLOCK_BOOTTIME_ALARM = 9  # linux/time.h; not exported by the time module
RETRY_S = 60


def now():
    return round(time.time(), 3)


class Log:
    def __init__(self, path):
        self.file = open(path, "a", buffering=1) if path else sys.stdout

    def __call__(self, event, **fields):
        self.file.write(json.dumps({"t": now(), "event": event, **fields}) + "\n")


class BootTimer:
    """A one-shot timer on a clock that runs on in suspend; asyncio's own timers use
    CLOCK_MONOTONIC, which stops there."""

    def __init__(self, loop, callback, clock=time.CLOCK_BOOTTIME):
        self.fd = os.timerfd_create(clock, flags=os.TFD_NONBLOCK | os.TFD_CLOEXEC)
        self.loop, self.callback = loop, callback
        loop.add_reader(self.fd, self._fired)

    def start(self, seconds):
        os.timerfd_settime(self.fd, initial=max(seconds, 0.001))

    def stop(self):
        os.timerfd_settime(self.fd, initial=0)

    def close(self):
        self.loop.remove_reader(self.fd)
        os.close(self.fd)

    def _fired(self):
        try:
            os.read(self.fd, 8)
        except BlockingIOError:
            return
        self.callback()


def parse_spec(text):
    """NAME:IFACE:push=N or NAME:IFACE:wake=N → dict."""
    try:
        name, iface, mode = text.split(":")
        kind, seconds = mode.split("=")
        seconds = int(seconds)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text}: expected NAME:IFACE:push=N or NAME:IFACE:wake=N")
    if kind not in ("push", "wake") or seconds <= 0 or not name or not iface:
        raise argparse.ArgumentTypeError(f"{text}: expected NAME:IFACE:push=N or NAME:IFACE:wake=N")
    return {"name": name, "iface": iface, "kind": kind, "interval": seconds}


async def send(writer, **message):
    writer.write((json.dumps(message) + "\n").encode())
    await writer.drain()


# --- server -----------------------------------------------------------------------------------

class ServerConnection:
    def __init__(self, reader, writer, args, log, peer=None):
        self.reader, self.writer, self.args, self.log = reader, writer, args, log
        self.name, self.seq, self.pending = None, 0, {}
        self.peer = peer

    async def run(self):
        peer = self.peer or self.writer.get_extra_info("peername")
        try:
            hello = json.loads(await asyncio.wait_for(self.reader.readline(), 30))
            if hello.get("token") != self.args.token:
                self.log("rejected", peer=str(peer))
                return
            self.name = hello["name"]
            self.log("connect", name=self.name, peer=str(peer), kind=hello["kind"],
                     interval=hello["interval"])
            tasks = [asyncio.create_task(self.receive())]
            if hello["kind"] == "push":
                tasks.append(asyncio.create_task(self.push(hello["interval"])))
            done, rest = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in rest:
                task.cancel()
            for task in done:
                task.result()
        except (OSError, ValueError, KeyError, asyncio.TimeoutError, asyncio.IncompleteReadError) as e:
            self.log("error", name=self.name, peer=str(peer), error=repr(e))
        finally:
            self.writer.close()

    async def push(self, interval):
        """A message after every interval of silence: the next one waits for the answer."""
        while True:
            await asyncio.sleep(interval)
            self.seq += 1
            answered = asyncio.get_running_loop().create_future()
            self.pending[self.seq] = (time.monotonic(), answered)
            await send(self.writer, seq=self.seq, sent=now())
            self.log("send", name=self.name, seq=self.seq)
            try:
                await asyncio.wait_for(answered, self.args.ack_timeout)
            except asyncio.TimeoutError:
                self.log("lost", name=self.name, seq=self.seq, after=interval)
                return

    async def receive(self):
        while True:
            line = await self.reader.readline()
            if not line:
                self.log("closed", name=self.name)
                return
            message = json.loads(line)
            if "ack" in message:
                sent, answered = self.pending.pop(message["ack"], (None, None))
                if sent is not None:
                    self.log("ack", name=self.name, seq=message["ack"],
                             rtt=round(time.monotonic() - sent, 3))
                    answered.set_result(True)
            elif "ping" in message:
                await send(self.writer, pong=message["ping"])
                self.log("ping", name=self.name, seq=message["ping"])


async def serve_stdio(args):
    """One connection over stdin/stdout, as an ssh forced command."""
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader()
    await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin)
    transport, protocol = await loop.connect_write_pipe(asyncio.streams.FlowControlMixin,
                                                        sys.stdout)
    writer = asyncio.StreamWriter(transport, protocol, reader, loop)
    await ServerConnection(reader, writer, args, Log(args.log),
                           peer=os.environ.get("SSH_CONNECTION", "stdio")).run()


async def serve(args):
    log = Log(args.log)

    async def handle(reader, writer):
        await ServerConnection(reader, writer, args, log).run()

    server = await asyncio.start_server(handle, host=None, port=args.port)
    log("listening", port=server.sockets[0].getsockname()[1])
    async with server:
        await server.serve_forever()


# --- client -----------------------------------------------------------------------------------

class ClientConnection:
    def __init__(self, spec, args, log, loop):
        self.spec, self.args, self.log, self.loop = spec, args, log, loop
        self.writer, self.ping_seq, self.pings = None, 0, {}
        self.iface = spec["iface"]
        self.silence = BootTimer(loop, self.silent)
        self.alarm = None
        if spec["kind"] == "wake":
            try:
                self.alarm = BootTimer(loop, self.wake, CLOCK_BOOTTIME_ALARM)
            except PermissionError:
                # Without CAP_WAKE_ALARM the timer runs but does not wake the phone: say so
                log("no-wake-alarm", name=spec["name"])
                self.alarm = BootTimer(loop, self.wake)
        self.gone = asyncio.Event()

    def boottime(self):
        return time.clock_gettime(time.CLOCK_BOOTTIME)

    async def run(self):
        while True:
            try:
                await self.session()
            except (OSError, ValueError, asyncio.TimeoutError) as e:
                self.log("error", name=self.spec["name"], error=repr(e))
            self.silence.stop()
            if self.alarm:
                self.alarm.stop()
            # Waits on CLOCK_BOOTTIME too: without a network the phone may sleep for long
            retry = asyncio.Event()
            timer = BootTimer(self.loop, retry.set)
            timer.start(RETRY_S)
            await retry.wait()
            timer.close()

    def connect(self):
        sock = connect_on(*self.args.server.rsplit(":", 1), self.iface)
        sock.setblocking(False)
        return sock

    def ssh_command(self):
        dest, port = self.args.ssh.rsplit(":", 1)
        proxy = f"{sys.executable} -I {os.path.abspath(__file__)} fdpass %h %p {self.iface}"
        return ["ssh", "-T", "-p", port, "-i", self.args.ssh_key,
                "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes",
                "-o", f"UserKnownHostsFile={self.args.ssh_known_hosts}",
                "-o", "StrictHostKeyChecking=yes", "-o", "ServerAliveInterval=0",
                "-o", "TCPKeepAlive=no", "-o", "ProxyUseFdpass=yes",
                "-o", f"ProxyCommand={proxy}", dest]

    async def session(self):
        self.proc = None
        self.iface = resolve_iface(self.spec["iface"])
        if self.args.ssh:
            self.proc = await asyncio.create_subprocess_exec(
                *self.ssh_command(), stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            reader, self.writer, local = self.proc.stdout, self.proc.stdin, "ssh"
        else:
            sock = await self.loop.run_in_executor(None, self.connect)
            reader, self.writer = await asyncio.open_connection(sock=sock)
            local = str(sock.getsockname())
        self.gone.clear()
        name, interval = self.spec["name"], self.spec["interval"]
        await send(self.writer, token=self.args.token, name=name, kind=self.spec["kind"],
                   interval=interval)
        self.log("connect", name=name, iface=self.iface, local=local)
        self.silence.start(interval + self.args.grace)
        if self.alarm:
            self.alarm.start(interval)
        reading = asyncio.create_task(self.receive(reader))
        gone = asyncio.create_task(self.gone.wait())
        try:
            await asyncio.wait([reading, gone], return_when=asyncio.FIRST_COMPLETED)
        finally:
            reading.cancel()
            gone.cancel()
            self.writer.close()
            if self.proc:
                if self.proc.returncode is None:
                    self.proc.kill()
                await self.proc.wait()
                error = (await self.proc.stderr.read()).decode(errors="replace").strip()
                if error:
                    self.log("ssh", name=name, stderr=error[-500:])

    async def receive(self, reader):
        name, interval = self.spec["name"], self.spec["interval"]
        while True:
            line = await reader.readline()
            if not line:
                self.log("closed", name=name)
                return
            message = json.loads(line)
            if "seq" in message:
                await send(self.writer, ack=message["seq"])
                self.log("recv", name=name, seq=message["seq"],
                         delay=round(time.time() - message["sent"], 3))
            elif "pong" in message:
                sent = self.pings.pop(message["pong"], None)
                if sent is not None:
                    self.log("pong", name=name, seq=message["pong"],
                             rtt=round(self.boottime() - sent, 3))
            self.silence.start(interval + self.args.grace)

    def silent(self):
        self.log("silent", name=self.spec["name"], after=self.spec["interval"] + self.args.grace)
        self.gone.set()

    def wake(self):
        self.ping_seq += 1
        self.pings[self.ping_seq] = self.boottime()
        self.writer.write((json.dumps({"ping": self.ping_seq}) + "\n").encode())
        self.log("wake", name=self.spec["name"], seq=self.ping_seq)
        self.alarm.start(self.spec["interval"])


def resolve_iface(iface, route_file="/proc/net/route"):
    """IFACE itself, or for "mobile" the ccmni interface with a default route."""
    if iface != "mobile":
        return iface
    with open(route_file) as f:
        for line in f.readlines()[1:]:
            fields = line.split()
            if len(fields) > 1 and fields[0].startswith("ccmni") and fields[1] == "00000000":
                return fields[0]
    raise OSError("mobile data has no default route")


def connect_on(host, port, iface):
    """A TCP connection that leaves through IFACE, whatever the routing table prefers."""
    info = socket.getaddrinfo(host.strip("[]"), int(port), type=socket.SOCK_STREAM)[0]
    sock = socket.socket(info[0], socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, iface.encode())
    sock.settimeout(30)
    try:
        sock.connect(info[4])
    except OSError:
        sock.close()
        raise
    return sock


def fdpass(host, port, iface, out=1):
    """ProxyCommand for ssh with ProxyUseFdpass: hand ssh the connected socket over fd 1."""
    sock = connect_on(host, port, iface)
    channel = socket.socket(fileno=out)
    socket.send_fds(channel, [b"\0"], [sock.fileno()])
    channel.detach()
    sock.close()


async def client(args):
    log = Log(args.log)
    loop = asyncio.get_running_loop()
    log("start", specs=args.specs)
    await asyncio.gather(*(ClientConnection(s, args, log, loop).run() for s in args.specs))


# --- report -----------------------------------------------------------------------------------

def read_log(path):
    with open(path) as f:
        return [json.loads(line) for line in f if line.strip()]


def report(server_events, client_events=()):
    """Lines of a table: per connection name messages, answers, losses, round trips."""
    names = {}
    for e in server_events:
        if e.get("name"):
            n = names.setdefault(e["name"], {"interval": None, "send": 0, "ack": 0, "lost": [],
                                             "ping": 0, "rtt": [], "connect": 0, "silent": 0})
            if e["event"] == "connect":
                n["connect"] += 1
                n["interval"] = f'{e["kind"]}={e["interval"]}'
            elif e["event"] in ("send", "ping"):
                n[e["event"]] += 1
            elif e["event"] == "ack":
                n["ack"] += 1
                n["rtt"].append(e["rtt"])
            elif e["event"] == "lost":
                n["lost"].append(time.strftime("%H:%M", time.localtime(e["t"])))
    for e in client_events:
        if e.get("event") == "silent" and e.get("name") in names:
            names[e["name"]]["silent"] += 1
    lines = [f'{"connection":14} {"mode":11} {"conn":>4} {"sent":>5} {"ans":>5} {"ping":>5} '
             f'{"silent":>6} {"rtt med":>8} {"rtt max":>8}  lost at']
    for name, n in sorted(names.items()):
        med = f'{statistics.median(n["rtt"]):.2f}' if n["rtt"] else "-"
        top = f'{max(n["rtt"]):.2f}' if n["rtt"] else "-"
        lines.append(f'{name:14} {n["interval"] or "?":11} {n["connect"]:>4} {n["send"]:>5} '
                     f'{n["ack"]:>5} {n["ping"]:>5} {n["silent"]:>6} {med:>8} {top:>8}  '
                     f'{" ".join(n["lost"]) or "-"}')
    return lines


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    st = sub.add_parser("stdio")
    st.add_argument("--token", required=True)
    st.add_argument("--log")
    st.add_argument("--ack-timeout", type=int, default=180)
    f = sub.add_parser("fdpass")
    f.add_argument("host")
    f.add_argument("port")
    f.add_argument("iface")
    s = sub.add_parser("server")
    s.add_argument("--port", type=int, required=True)
    s.add_argument("--token", required=True)
    s.add_argument("--log")
    s.add_argument("--ack-timeout", type=int, default=180)
    c = sub.add_parser("client")
    where = c.add_mutually_exclusive_group(required=True)
    where.add_argument("--server")
    where.add_argument("--ssh")
    c.add_argument("--ssh-key")
    c.add_argument("--ssh-known-hosts")
    c.add_argument("--token", required=True)
    c.add_argument("--log")
    c.add_argument("--grace", type=int, default=300)
    c.add_argument("specs", nargs="+", type=parse_spec)
    r = sub.add_parser("report")
    r.add_argument("server_log")
    r.add_argument("client_log", nargs="?")
    args = parser.parse_args(argv)
    if args.command == "client" and args.ssh and not (args.ssh_key and args.ssh_known_hosts):
        parser.error("--ssh needs --ssh-key and --ssh-known-hosts")
    if args.command == "server":
        asyncio.run(serve(args))
    elif args.command == "stdio":
        asyncio.run(serve_stdio(args))
    elif args.command == "fdpass":
        fdpass(args.host, args.port, args.iface)
    elif args.command == "client":
        asyncio.run(client(args))
    else:
        events = read_log(args.client_log) if args.client_log else []
        print("\n".join(report(read_log(args.server_log), events)))
    return 0


if __name__ == "__main__":
    sys.exit(main())

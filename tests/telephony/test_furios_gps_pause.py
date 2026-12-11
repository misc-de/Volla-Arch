# furios-gps-contribute as built (pinned commit + our patches, from the source cache): how often
# it switches the GNSS receiver on when the fixes fail. Measured on 2026-12-09/10: a night indoors
# with the pause capped at 20 min ran the receiver 2 min out of every 22, 1.5 h in one night.
# Patch 0003 lets the pause grow to 6 h while the networks around stay the same and keeps a move
# cutting it short. Measured on 2026-12-10/11 with 0003: the doubling still began anew all night
# (28 attempts in 8.8 h, all without a fix), because a move was judged scan against scan and weak
# networks indoors come and go. Patch 0004 judges it against every network of the failed
# attempts at the place. A clock of our own drives measure() through a night and a walk; the
# receiver and the Wi-Fi scan are stand-ins, nothing reaches geoclue or NetworkManager.

import random
import shutil
import subprocess
from pathlib import Path

import pytest

from conftest import load_script
from prepare_helper import SRCDEST, Unavailable, run_prepare

PKGDIR = Path(__file__).resolve().parents[2] / "pkgbuilds" / "furios-gps-contribute"

pytestmark = pytest.mark.skipif(not SRCDEST.is_dir(), reason="no source cache")

HOME = ["00:11:22:33:44:%02X" % i for i in range(6)]
STREET = ["00:AA:BB:CC:DD:%02X" % i for i in range(6)]
# A block of flats as nmcli lists it at night: a few strong networks in every scan, most of the
# weak ones only now and then. Two scans of it overlap by less than half, as measured
FLAT_STRONG = ["00:22:33:44:55:%02X" % i for i in range(6)]
FLAT_WEAK = ["00:22:33:44:66:%02X" % i for i in range(24)]


@pytest.fixture(scope="module")
def tree(tmp_path_factory):
    work = tmp_path_factory.mktemp("furios-gps")
    try:
        r = run_prepare("furios-gps-contribute", work)
    except Unavailable as e:
        shutil.rmtree(work, ignore_errors=True)
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout + r.stderr
    yield work / "src" / "furios_gps"
    shutil.rmtree(work, ignore_errors=True)


class Clock:
    def __init__(self):
        self.now = 1_800_000_000.0

    def time(self):
        return self.now


class Phone:
    """The tool with a clock, a scan and a receiver of the test's own."""

    def __init__(self, m, monkeypatch, tmp_path):
        self.m, self.clock, self.attempts = m, Clock(), []
        self.where, self.sky = HOME, False
        monkeypatch.setattr(m, "STATE_DIR", str(tmp_path))
        monkeypatch.setattr(m, "STATS", str(tmp_path / "stats.json"))
        monkeypatch.setattr(m, "QUEUE", str(tmp_path / "queue.jsonl"))
        monkeypatch.setattr(m, "time", self.clock)
        monkeypatch.setattr(m, "log", lambda *a: None)
        monkeypatch.setattr(m, "scan_wifi", self.scan)
        monkeypatch.setattr(m, "gnss_fix", self.fix)

    def scan(self):
        where = self.where() if callable(self.where) else self.where
        return [{"macAddress": a} for a in where]

    def fix(self, not_before):
        self.attempts.append(self.clock.now)
        if not self.sky:
            self.clock.now += self.m.FIX_WAIT_S        # looked for the whole wait, found nothing
            return None
        return ({"latitude": 52.0, "longitude": 13.0, "accuracy": 5.0, "altitude": 40.0,
                 "source": "gps"}, self.clock.now)

    def run_for(self, seconds):
        """The service's loop: one pass, then INTERVAL_S of sleep."""
        end = self.clock.now + seconds
        while self.clock.now < end:
            self.m.measure()
            self.clock.now += self.m.INTERVAL_S


@pytest.fixture
def phone(tree, monkeypatch, tmp_path):
    m = load_script(tree / "tools" / "furios-gps-contribute", "furios_gps_contribute_pause")
    return Phone(m, monkeypatch, tmp_path)


def receiver_on(phone, since=None):
    return sum(1 for t in phone.attempts if since is None or t >= since) * phone.m.FIX_WAIT_S


def test_a_night_indoors_keeps_the_receiver_off(phone):
    phone.run_for(10 * 3600)
    # 1.5 h before patch 0003; now the pauses double up to 6 h: 3, 6, 12 ... 192 min, then 6 h
    assert len(phone.attempts) <= 9
    assert receiver_on(phone) <= 20 * 60
    gaps = [b - a for a, b in zip(phone.attempts, phone.attempts[1:])]
    assert gaps == sorted(gaps)
    assert gaps[-1] >= 3 * 3600


def test_the_pause_stops_at_six_hours(phone):
    assert phone.m.MISS_PAUSE_MAX_S == 6 * 3600
    phone.run_for(40 * 3600)
    gaps = [b - a for a, b in zip(phone.attempts, phone.attempts[1:])]
    assert max(gaps) <= 6 * 3600 + phone.m.INTERVAL_S + phone.m.FIX_WAIT_S
    assert sorted(gaps)[-2] >= 6 * 3600


def test_leaving_the_house_tries_at_once(phone):
    phone.run_for(10 * 3600)
    left = phone.clock.now
    phone.where = STREET
    phone.run_for(phone.m.INTERVAL_S)
    assert phone.attempts[-1] == left


def test_a_new_place_starts_the_pauses_afresh(phone):
    phone.run_for(10 * 3600)
    phone.where = STREET
    left = phone.clock.now
    phone.run_for(30 * 60)
    # The first failure at the new place waits 3 min, not the hours of the old place
    at_street = [t for t in phone.attempts if t >= left]
    assert len(at_street) >= 3
    assert at_street[1] - at_street[0] <= phone.m.INTERVAL_S + phone.m.FIX_WAIT_S + 1


def test_a_fix_ends_the_pauses(phone):
    phone.run_for(10 * 3600)
    phone.where, phone.sky = STREET, True
    phone.run_for(phone.m.INTERVAL_S)
    stats = phone.m.load_stats()
    assert stats.get("gnss_misses", 0) == 0
    assert "gnss_next_try" not in stats
    assert stats["collected"] == 1


def flat(seed=1):
    rng = random.Random(seed)
    return lambda: FLAT_STRONG + [a for a in FLAT_WEAK if rng.random() < 0.3]


def jaccard(a, b):
    return len(set(a) & set(b)) / len(set(a) | set(b))


def test_the_flat_flickers_as_measured():
    # The stand-in has to be as unsteady as the real night, or the next test proves nothing
    scan = flat()
    scans = [scan() for _ in range(100)]
    low = sum(jaccard(a, b) < 0.5 for a, b in zip(scans, scans[1:]))
    assert low >= 30


def test_flickering_networks_do_not_restart_the_pauses(phone):
    phone.where = flat()
    phone.run_for(10 * 3600)
    # scan against scan (0003) this ran the receiver every 5 to 12 minutes, 40 and more times
    assert len(phone.attempts) <= 9
    gaps = [b - a for a, b in zip(phone.attempts, phone.attempts[1:])]
    assert gaps == sorted(gaps)
    assert phone.m.load_stats()["gnss_misses"] == len(phone.attempts)


def test_leaving_the_flat_tries_at_once(phone):
    phone.where = flat()
    phone.run_for(10 * 3600)
    left = phone.clock.now
    # two of the strong networks still reach the street
    phone.where = STREET + FLAT_STRONG[:2]
    phone.run_for(phone.m.INTERVAL_S)
    assert phone.attempts[-1] == left


def test_a_new_place_forgets_the_old_networks(phone):
    phone.run_for(3600)
    phone.where = STREET
    phone.run_for(phone.m.INTERVAL_S)
    assert phone.m.load_stats()["miss_aps"] == STREET


def test_the_place_keeps_the_most_recent_networks(phone):
    m = phone.m
    many = ["02:00:00:00:%02X:%02X" % (i // 256, i % 256) for i in range(m.PLACE_MAX + 50)]
    place = m.remember_place([], [{"macAddress": a} for a in many])
    assert place == many[-m.PLACE_MAX:]
    # seen again: moves to the recent end instead of being kept twice
    place = m.remember_place(place, [{"macAddress": many[60]}])
    assert place[-1] == many[60] and place.count(many[60]) == 1 and len(place) == m.PLACE_MAX


def test_known_share(phone):
    m = phone.m
    aps = [{"macAddress": a} for a in HOME]
    assert m.known_share(aps, HOME + STREET) == 1
    assert m.known_share(aps, HOME[:3]) == 0.5
    assert m.known_share(aps, None) == 0
    assert m.known_share([], HOME) == 0


def test_its_output_reaches_the_journal(tree, tmp_path):
    pkgdir = tmp_path / "pkg"
    r = subprocess.run(["bash", "-c", 'set -e; source "$1/PKGBUILD"; package', "bash", str(PKGDIR)],
                       cwd=tree.parent, capture_output=True, text=True,
                       env={"PATH": "/usr/bin:/bin", "srcdir": str(PKGDIR), "pkgdir": str(pkgdir)})
    assert r.returncode == 0, r.stderr
    conf = pkgdir / "usr/lib/systemd/user/furios-gps-contribute.service.d/50-plinius-log-level.conf"
    lines = [l for l in conf.read_text().splitlines() if l and not l.startswith("#")]
    assert lines == ["[Service]", "SyslogLevel=notice"]
    assert (pkgdir / "usr/lib/systemd/user/furios-gps-contribute.service").is_file()

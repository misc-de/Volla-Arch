# furios-gps-contribute as built (pinned commit + our patches, from the source cache): how often
# it switches the GNSS receiver on when the fixes fail. Measured on 2026-12-09/10: a night indoors
# with the pause capped at 20 min ran the receiver 2 min out of every 22, 1.5 h in one night.
# Patch 0003 lets the pause grow to 6 h while the networks around stay the same and keeps a move
# cutting it short. A clock of our own drives measure() through a night and a walk; the
# receiver and the Wi-Fi scan are stand-ins, nothing reaches geoclue or NetworkManager.

import shutil

import pytest

from conftest import load_script
from prepare_helper import SRCDEST, Unavailable, run_prepare

pytestmark = pytest.mark.skipif(not SRCDEST.is_dir(), reason="no source cache")

HOME = ["00:11:22:33:44:%02X" % i for i in range(6)]
STREET = ["00:AA:BB:CC:DD:%02X" % i for i in range(6)]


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
        monkeypatch.setattr(m, "scan_wifi", lambda: [{"macAddress": a} for a in self.where])
        monkeypatch.setattr(m, "gnss_fix", self.fix)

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

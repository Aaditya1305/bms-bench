"""Safety fixes of 7 Dec 2026 (heartbeat default, ParEn effectiveness, host
control UI, I2C freshness, heartbeat robustness, small races). No hardware."""
import os
import zlib
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from logmon import codec
from logmon.balancer import ChargeBalancer
from logmon.config import Config
from logmon.controller import Controller
from logmon.engine import Engine
from logmon.i2c_source import I2CGroup, I2CSource
from logmon.max17332 import (BY_NAME, COMMSTAT_CHGOFF, COMMSTAT_DISOFF, COMMSTAT_REG,
                             DEVICE_NAME, I2CError, Max17332)

DEVNAME, RSENSE = BY_NAME["DevName"].addr, BY_NAME["RSense"].addr


def sink():
    records = []
    return SimpleNamespace(tz=None, records=records, flush=lambda *_: None,
                           record=lambda kind, row, wall: records.append((kind, row)))


class Gauge:
    """Fake gauge: records calls; optional failing sample."""

    def __init__(self, parallel=True, sample_error=None, row=None, on_sample=None):
        self.parallel_enabled = parallel
        self.calls = []
        self.sample_error = sample_error
        self.row = row or {"voltage_v": 3.7, "current_a": 0.0, "quality": ["valid"]}
        self.on_sample = on_sample
        self.bus = SimpleNamespace(close=lambda: None)
        self.notices = []

    def send_charge_heartbeat(self, *_):
        self.calls.append("heartbeat")

    def sample(self, *_args, **_kw):
        self.calls.append("sample")
        if self.on_sample:
            self.on_sample()
        if self.sample_error:
            raise self.sample_error
        return dict(self.row)


def source(gauge, cfg=None, snk=None):
    return I2CSource(cfg or Config(), snk or sink(), gauge=gauge, log=lambda _: None)


def run_once(src):
    """One sampler iteration: the fake sample stops the loop."""
    src.gauge.on_sample = src.stop_evt.set
    src._run()


# ---- 1. heartbeat starts OFF ------------------------------------------------------
def test_new_source_starts_with_heartbeat_off_and_sends_none():
    src = source(Gauge())
    assert src.charge_enabled is False
    assert src.status()["heartbeat"]["on"] is False
    run_once(src)
    assert src.gauge.calls == ["sample"]


def test_new_group_sources_start_with_charging_not_allowed():
    group = I2CGroup(Config(), sink(), [(1, 0x36), (1, 0x76)])   # no bus is opened
    assert [s.charge_enabled for s in group.sources] == [False, False]
    assert not any(s.status()["heartbeat"]["on"] for s in group.sources)


# ---- 2. heartbeat effectiveness depends on ParEn -------------------------------------
@pytest.mark.parametrize("allowed", [False, True])
@pytest.mark.parametrize("parallel", [False, None])
def test_heartbeat_command_not_effective_without_paren(allowed, parallel):
    snk = sink()
    src = source(Gauge(parallel=parallel), snk=snk)
    result = src.set_charge_allowed(allowed)
    assert result["effective"] is False and result["write_verified"] is False
    assert "ParEn" in result["warning"]
    assert snk.records[0][1]["effective"] is False


def test_heartbeat_command_effective_with_paren():
    result = source(Gauge(parallel=True)).set_charge_allowed(False)
    assert result["effective"] is True and "warning" not in result


def test_master_off_reports_batteries_it_cannot_block():
    group = I2CGroup.__new__(I2CGroup)
    group.sources = [source(Gauge(parallel=True), ), source(Gauge(parallel=False))]
    group.sources[1].device = "bat2"
    ctl = Controller(Config())
    ctl.i2c = group
    result = ctl.set_balanced_charging(False)
    assert result["effective"] is False
    assert len(result["warnings"]) == 1 and "bat2" in result["warnings"][0]


def test_balancer_warns_when_lagging_block_has_no_effect():
    calls = []

    class Group:
        sources = []

        def set_charge_allowed(self, battery, allowed):
            calls.append((battery, allowed))
            return {"heartbeat_on": allowed, "effective": battery == 1,
                    "warning": None if battery == 1 else "bat2: ParEn off"}

    cfg = SimpleNamespace(charge_balance_dwell_s=0)
    bal = ChargeBalancer(cfg, Group())
    bal._apply([{"charge_enabled": False}, {"charge_enabled": True}], [True, False])
    assert calls == [(1, True), (2, False)]
    assert bal.status()["warning"] == "bat2: ParEn off"


# ---- 3. host control UI truthfulness ------------------------------------------------
def _dev(override, parallel=True, hb_on=False, state="ok", age=0.5, sending=None):
    return {"device": "bat1", "state": state, "ship_requested": False, "sample_age_s": age,
            "sample_interval_s": 1.0, "charge_enabled": hb_on,
            "charge_control": {"override_enabled": override, "charge_allowed": not override,
                               "parallel_enabled": parallel},
            "heartbeat": {"on": hb_on, "sending": hb_on if sending is None else sending,
                          "interval_s": 0.5, "age_s": 0.2 if hb_on else None, "off_s": None},
            "last": {"charge_fet_on": True, "current_a": 0.0}}


@pytest.fixture(scope="module")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    widgets = pytest.importorskip("PySide6.QtWidgets")
    return widgets.QApplication.instance() or widgets.QApplication([])


def test_allow_charging_greyed_out_while_host_control_on(qapp):
    from logmon.gui.cards import BatteryCard
    card = BatteryCard(1, Config())
    card.set_controls(_dev(override=True))
    assert not card.charge_btn.isEnabled()
    assert "CHGOff" in card.charge_btn.toolTip()
    assert "host control" in card.charge_btn.text()
    card.set_controls(_dev(override=False))
    assert card.charge_btn.isEnabled()
    assert "CHGOff" not in card.charge_btn.toolTip()
    assert card.charge_btn.text() == "Allow charging: OFF"


def test_parallel_badge_shows_host_control_block():
    from logmon.gui.cards import parallel_status
    level, text, tip = parallel_status(_dev(override=True, hb_on=False), 5.0)
    assert "CHGOff" in text and "CHGOff" in tip


# ---- 4. freshness ------------------------------------------------------------------
def test_parallel_badge_never_claims_heartbeat_for_stale_gauge():
    from logmon.gui.cards import parallel_status
    _, text, _ = parallel_status(_dev(override=False, hb_on=True, state="retrying"), 5.0)
    assert "heartbeat 0.5 s" not in text and "not responding" in text
    _, text, _ = parallel_status(_dev(override=False, hb_on=True, age=30.0), 5.0)
    assert "unknown" in text
    level, text, _ = parallel_status(_dev(override=False, hb_on=True, sending=False), 5.0)
    assert level == "warn" and "not reaching" in text


def test_heartbeat_status_not_sending_while_gauge_failing():
    src = source(Gauge())
    src.charge_enabled = True
    src._last_charge_heartbeat = __import__("time").monotonic()
    src.state = "ok"
    assert src._heartbeat_status()["sending"] is True
    src.state = "retrying"
    assert src._heartbeat_status()["sending"] is False


def _row(device, volts=3.7):
    return {"device": device, "voltage_v": volts, "current_a": 0.01, "soc_pct": 50.0,
            "temperature_c": 25.0, "quality": ["valid"]}


def test_stale_battery_is_published_unavailable():
    eng = Engine(Config())
    eng.ingest_i2c(_row("bat1"), now=0.0)
    eng.ingest_i2c(_row("bat2"), now=2.0)
    fresh = eng.samples[-1]
    assert fresh["b1_available"] == 1 and fresh["b1_vcell_mv"] == pytest.approx(3700)
    eng.ingest_i2c(_row("bat2"), now=100.0)
    stale = eng.samples[-1]
    assert stale["b1_available"] == 0 and stale["b1_valid"] == 0
    assert stale["b1_vcell_mv"] is None and stale["b1_current_ma"] is None
    assert stale["b2_available"] == 1


def test_replay_uses_row_time_and_keepalive_for_freshness():
    eng = Engine(Config())                         # interval 1 s, keepalive 30 s -> 35 s
    t0 = datetime(2026, 12, 7, 12, 0, 0)
    eng.load_i2c(dict(_row("bat1"), ts=t0.isoformat()))
    eng.load_i2c(dict(_row("bat2"), ts=(t0 + timedelta(seconds=20)).isoformat()))
    assert eng.samples[-1]["b1_available"] == 1     # unchanged readings stored every 30 s
    eng.load_i2c(dict(_row("bat2"), ts=(t0 + timedelta(seconds=60)).isoformat()))
    assert eng.samples[-1]["b1_available"] == 0


# ---- 5. heartbeat robustness ---------------------------------------------------------
class Bus:
    def __init__(self, devname=DEVICE_NAME, rsense=10, commstat_reads=(0xF9,)):
        self.values = {DEVNAME: devname, RSENSE: rsense}
        self.commstat_reads = list(commstat_reads)
        self.writes = []

    def read_word_le(self, reg):
        if reg == COMMSTAT_REG:
            return self.commstat_reads.pop(0) if len(self.commstat_reads) > 1 else self.commstat_reads[0]
        return self.values.get(reg, 0)

    def write_word_le(self, reg, value):
        self.writes.append((reg, value))


def test_heartbeat_refuses_unconfirmed_disoff_and_writes_nothing():
    bus = Bus(commstat_reads=(0xF9 | COMMSTAT_DISOFF, 0xF9))
    gauge = Max17332(bus)
    with pytest.raises(I2CError):
        gauge.send_charge_heartbeat()
    assert bus.writes == []
    assert any("DISOff" in n for n in gauge.notices)


def test_heartbeat_never_sets_disoff_when_read_clear():
    bus = Bus(commstat_reads=(0xF9 | COMMSTAT_CHGOFF,))
    Max17332(bus).send_charge_heartbeat()
    assert bus.writes and all(not v & COMMSTAT_DISOFF for r, v in bus.writes if r == COMMSTAT_REG)


@pytest.mark.parametrize("devname", [0x0000, 0x4031])
def test_writes_refused_unless_device_identified(devname):
    bus = Bus(devname=devname)
    gauge = Max17332(bus)
    for action in (gauge.send_charge_heartbeat, gauge.enable_host_control,
                   gauge.disable_host_control, gauge.enter_ship_mode,
                   lambda: gauge.set_charge_allowed(True)):
        with pytest.raises(I2CError, match="not identified"):
            action()
    assert bus.writes == []


@pytest.mark.parametrize("rsense,accepted", [(0, False), (200, False), (10, True), (100, True)])
def test_rsense_outside_range_falls_back_and_is_logged(rsense, accepted):
    bus = Bus(rsense=rsense)
    gauge = Max17332(bus, sense_resistor_mohm=10.0)
    row = gauge.sample()
    assert (gauge.rsense_mohm == rsense) is accepted
    assert ("rsense_from_config" in row["quality"]) is not accepted
    assert bool(gauge.notices) is not accepted


def test_heartbeat_sent_before_sample_even_when_sample_fails():
    src = source(Gauge(sample_error=I2CError("nack")))
    src.charge_enabled = True
    run_once(src)
    assert src.gauge.calls == ["heartbeat", "sample"]
    assert src.failures == 1
    # one transient failure must not push the next heartbeat past 1.4 s
    assert src._delay(0.0) <= src.cfg.i2c_heartbeat_s


def test_gauge_notices_are_recorded_as_events():
    snk = sink()
    gauge = Gauge()
    gauge.notices = __import__("collections").deque(["RSense rejected"])
    src = source(gauge, snk=snk)
    run_once(src)
    assert any(k == "i2c_event" and r.get("event") == "gauge_notice" for k, r in snk.records)


# ---- 6. small fixes ----------------------------------------------------------------
def test_controller_status_reads_balancer_once():
    class Ctl(Controller):
        reads = 0

        @property
        def balancer(self):
            Ctl.reads += 1
            return SimpleNamespace(status=lambda: {"active": True}) if Ctl.reads == 1 else None

        @balancer.setter
        def balancer(self, _value):
            pass

    assert Ctl(Config()).status()["balance"] == {"active": True}


def test_corrupt_block_row_rebuild_raises_value_error():
    def varint(n):
        return codec._varint(n)
    head, extras = b"[[],[]]", b"[]"
    body = (varint(1) + b"\x01" + varint(0) + varint(len(head)) + head
            + varint(len(extras)) + extras + b"\x00")
    z = zlib.compressobj(zdict=codec.ZDICT)
    blob = bytes([codec.BLOCK]) + z.compress(body) + z.flush()
    with pytest.raises(ValueError, match="corrupt block"):
        codec.decode_block(blob)


def _repeat_source():
    snk = sink()
    cfg = Config()
    src = source(Gauge(), cfg=cfg, snk=snk)
    row = {"voltage_v": 3.7, "current_a": 0.0, "quality": ["valid"]}
    for _ in range(3):
        src._on_success(dict(row))
    assert src.stored == 1 and src.suppressed == 2
    return src, snk


def test_pending_repeat_is_flushed_on_stop():
    src, snk = _repeat_source()
    src.stop()
    rows = [r for k, r in snk.records if k == "i2c"]
    assert len(rows) == 2 and rows[1]["repeat"] == 1      # 1 + 1 suppressed + 1 = 3 samples


def test_pending_repeat_is_flushed_on_failure():
    src, snk = _repeat_source()
    src._on_failure(I2CError("nack"))
    rows = [r for k, r in snk.records if k == "i2c"]
    assert len(rows) == 2 and rows[1]["repeat"] == 1
    src.stop()                                            # nothing pending: no extra row
    assert len([r for k, r in snk.records if k == "i2c"]) == 2

from types import SimpleNamespace

from logmon.i2c_source import I2CGroup, I2CSource
from logmon.max17332 import (CONFIG_REG, CONFIG_SHIP, NCONFIG_PBEN, NCONFIG_REG,
                            NPROTCFG_DEEPSHPEN, NPROTCFG_REG, Max17332)


class FakeBus:
    def __init__(self):
        self.values = {
            CONFIG_REG: 0x2204,
            NPROTCFG_REG: 0x3800 | NPROTCFG_DEEPSHPEN,
            NCONFIG_REG: NCONFIG_PBEN,
            0x021: 0x4130,                 # DevName: MAX17332 (writes need an identified part)
            0x19C: 10,                     # RSense
        }
        self.writes = []

    def read_word_le(self, register):
        return self.values.get(register, 0)

    def write_word_le(self, register, value):
        self.writes.append((register, value))
        self.values[register] = value


def test_ship_command_preserves_config_and_reports_wake_sources():
    bus = FakeBus()

    result = Max17332(bus).enter_ship_mode()

    assert (CONFIG_REG, 0x2204 | CONFIG_SHIP) in bus.writes
    assert bus.writes[-2:] == [(0x061, 0x00F9)] * 2
    assert result["ship_mode"] == "deep_ship"
    assert result["config_readback"] & CONFIG_SHIP
    assert result["wake_sources"] == ["i2c", "pushbutton", "charge_source"]
    assert result["write_verified"] is True


class FakeGauge:
    class Bus:
        def __init__(self):
            self.closed = False

        def close(self):
            self.closed = True

    def __init__(self, fail=False):
        self.bus = self.Bus()
        self.fail = fail

    def enter_ship_mode(self):
        if self.fail:
            raise OSError("no response")
        return {"ship_mode": "deep_ship", "wake_sources": ["i2c", "charge_source"],
                "write_verified": True}


class FakeSink:
    tz = None

    def __init__(self):
        self.records = []
        self.flushes = []

    def record(self, kind, row, wall):
        self.records.append((kind, row))

    def flush(self, force=False):
        self.flushes.append(force)


def test_source_suspends_polling_and_records_ship_request():
    sink = FakeSink()
    cfg = SimpleNamespace(i2c_bus=1, i2c_address=0x36, i2c_timeout_s=0.25,
                          i2c_sense_resistor_mohm=10.0, i2c_retries=0,
                          i2c_heartbeat_s=0.5, i2c_interval_s=1.0)
    source = I2CSource(cfg, sink, gauge=FakeGauge(), log=lambda _line: None)
    source.charge_enabled = True

    result = source.enter_ship_mode()

    assert result["ship_mode"] == "deep_ship"
    assert source.ship_requested is True
    assert source.charge_enabled is False
    assert source.status()["state"] == "ship_pending"
    assert sink.records[0][0] == "i2c_control"
    assert sink.records[0][1]["control"] == "ship_mode"
    assert sink.flushes == [True]


def test_group_commands_all_then_silences_every_source_on_partial_error():
    sink = FakeSink()
    cfg = SimpleNamespace(i2c_bus=1, i2c_address=0x36, i2c_timeout_s=0.25,
                          i2c_sense_resistor_mohm=10.0, i2c_retries=0,
                          i2c_heartbeat_s=0.5, i2c_interval_s=1.0)
    first = I2CSource(cfg, sink, gauge=FakeGauge(), log=lambda _line: None,
                      address=0x36, device="bat1")
    second = I2CSource(cfg, sink, gauge=FakeGauge(fail=True), log=lambda _line: None,
                       address=0x76, device="bat2")
    group = I2CGroup.__new__(I2CGroup)
    group.sources = [first, second]

    result = group.enter_ship_mode_all()

    assert result["devices"]["bat1"]["write_verified"] is True
    assert result["errors"] == {"bat2": "no response"}
    assert result["bus_silenced"] is True
    assert first.ship_requested is second.ship_requested is True
    assert first.charge_enabled is second.charge_enabled is False
    assert first.gauge.bus.closed and second.gauge.bus.closed


def test_audit_failure_cannot_interrupt_pair_or_resume_bus():
    import pytest

    class BrokenSink(FakeSink):
        def record(self, *args):
            raise OSError("disk full")

    cfg = SimpleNamespace(i2c_bus=1, i2c_address=0x36, i2c_heartbeat_s=0.5, i2c_interval_s=1.0)
    group = I2CGroup.__new__(I2CGroup)
    group.sources = [I2CSource(cfg, BrokenSink(), gauge=FakeGauge(),
                             device=f"bat{i}", log=lambda _: None) for i in (1, 2)]
    result = group.enter_ship_mode_all()
    assert set(result["devices"]) == {"bat1", "bat2"}
    assert result["errors"] == {}
    assert result["audit_errors"] == {"bat1": "disk full", "bat2": "disk full"}
    for source in group.sources:
        assert source.stop_evt.is_set()
        assert source.gauge.bus.closed
        with pytest.raises(RuntimeError):
            source.set_charge_allowed(True)
    with pytest.raises(RuntimeError):
        group.enter_ship_mode_all()

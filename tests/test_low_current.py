import pytest

from logmon.analysis.summary import range_summary
from logmon.config import Config
from logmon.engine import Engine
from logmon.max17332 import BY_NAME, DEVICE_NAME, Max17332
from logmon.store import SampleStore


class FakeBus:
    def __init__(self, current=0xFFFF, averaged=0xFFFE, reported=0xFFFF):
        self.values = {
            BY_NAME["DevName"].addr: DEVICE_NAME,
            BY_NAME["RSense"].addr: 10,
            BY_NAME["Status"].addr: 0,
            BY_NAME["RepSOC"].addr: 50 * 256,
            BY_NAME["VCell"].addr: 40_000,
            BY_NAME["Temp"].addr: 25 * 256,
            BY_NAME["Current"].addr: current,
            BY_NAME["AvgCurrent"].addr: averaged,
            BY_NAME["CurrRep"].addr: reported,
        }
        self.reads = []

    def read_word_le(self, register):
        self.reads.append(register)
        return self.values.get(register, 0)


def test_low_current_registers_are_read_each_sample_at_full_precision():
    bus = FakeBus()
    row = Max17332(bus).sample()

    assert BY_NAME["AvgCurrent"].addr in bus.reads
    assert BY_NAME["CurrRep"].addr in bus.reads
    assert row["current_ua"] == -156.25
    assert row["avg_current_ua"] == -312.5
    assert row["current_rep_ua"] == -156.25


def test_precise_i2c_current_mapping_keeps_normal_current_scale():
    low = Engine._i2c_battery_fields({
        "device": "bat1", "quality": ["valid"], "current_a": -0.0002,
        "current_ua": -156.25, "avg_current_ua": -312.5, "current_rep_ua": -156.25,
    })
    assert low["b1_current_ma"] == -0.15625
    assert low["b1_avg_current_ma"] == -0.3125
    assert low["b1_current_rep_ma"] == -0.15625

    # Eight counts through 10 mOhm is 1.25 mA: the normal-current path keeps
    # the same sign and physical scale while gaining precision.
    normal_row = Max17332(FakeBus(current=8, averaged=8, reported=8)).sample()
    normal_row.update(device="bat1")
    normal = Engine._i2c_battery_fields(normal_row)
    assert normal["b1_current_ma"] == 1.25
    assert normal["b1_avg_current_ma"] == 1.25
    assert normal["b1_current_rep_ma"] == 1.25


def test_history_period_average_is_time_weighted_signed_current():
    store = SampleStore(16)
    for second, current in ((1, -0.15625), (2, -0.3125), (3, -0.15625)):
        store.append({
            "boot_id": "i2c", "utc_ms": second * 1000, "uptime_ms": second * 1000,
            "b1_available": 1, "b1_valid": 1, "b1_current_ma": current,
            "b1_vcell_mv": 3700.0, "b1_soc_pct": 50.0, "b1_temp_c": 25.0,
        })

    summary = range_summary(store.view("time"), 1, 1.0, 3.0, Config())

    assert summary is not None
    assert summary["avg_current_ma"] == pytest.approx(-0.234375)

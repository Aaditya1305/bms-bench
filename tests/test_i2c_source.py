from types import SimpleNamespace

from logmon.i2c_source import I2CSource


def _source(failures):
    source = I2CSource.__new__(I2CSource)
    source.cfg = SimpleNamespace(i2c_interval_s=1.0, i2c_max_backoff_s=30.0,
                                 i2c_heartbeat_s=0.5)
    source.failures = failures
    source.charge_enabled = True
    source._last_sample = 100.0
    source._last_charge_heartbeat = 100.0
    return source


def test_disconnected_retry_backoff_is_not_shortened_by_heartbeat(monkeypatch):
    monkeypatch.setattr("logmon.i2c_source.time.monotonic", lambda: 101.0)

    assert _source(failures=2)._delay(101.0) == 4.0


def test_connected_source_keeps_heartbeat_wakeup(monkeypatch):
    monkeypatch.setattr("logmon.i2c_source.time.monotonic", lambda: 101.0)

    assert _source(failures=0)._delay(101.0) == 0.05

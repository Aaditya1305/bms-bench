import sqlite3
import threading
from types import SimpleNamespace

import pytest

from logmon.config import Config
from logmon.controller import Controller
from logmon.live import LiveSession
from logmon.sink import recording_operation
from logmon.max17332 import Max17332, CONFIG_REG, COMMSTAT_REG


def test_storage_fault_latches_without_recursive_writes():
    class Writer:
        calls = 0

        @recording_operation
        def record(self):
            self.calls += 1
            raise sqlite3.OperationalError("database or disk is full")

    writer = Writer()
    writer.record()
    writer.record()
    assert writer.calls == 1
    assert "disk is full" in writer.recording_error


def test_shutdown_retains_resources_until_reader_exits():
    session = LiveSession.__new__(LiveSession)
    session._stopped = False
    session.stop_evt = threading.Event()
    session.t_read = SimpleNamespace(is_alive=lambda: True, join=lambda **kw: None)
    with pytest.raises(RuntimeError, match="resources remain open"):
        session.stop()
    assert not session._stopped


def test_disconnect_waits_for_control_transaction():
    controller = Controller(Config())
    entered, release, stopped = threading.Event(), threading.Event(), threading.Event()

    def command():
        entered.set()
        assert release.wait(2)
        return {}

    controller.i2c = SimpleNamespace(enter_ship_mode_all=command, stop=stopped.set)
    worker = threading.Thread(target=controller.enter_ship_mode_all)
    worker.start()
    assert entered.wait(2)
    closer = threading.Thread(target=controller.stop)
    closer.start()
    try:
        assert not stopped.wait(0.05)
    finally:
        release.set()
        worker.join(2)
        closer.join(2)
    assert stopped.is_set()


def test_ship_unlocks_protected_config_and_preserves_overrides():
    class Bus:
        values = {COMMSTAT_REG: 0x03F9, CONFIG_REG: 0x2204, 0x1D7: 0x3820, 0x1B0: 0,
                  0x021: 0x4130, 0x19C: 10}   # DevName = MAX17332, RSense

        def read_word_le(self, reg):
            return self.values[reg]

        def write_word_le(self, reg, value):
            if reg == CONFIG_REG and self.values[COMMSTAT_REG] & 0xF9:
                raise OSError("protected")
            self.values[reg] = value

    bus = Bus()
    result = Max17332(bus).enter_ship_mode()
    assert result["write_verified"]
    assert bus.values[COMMSTAT_REG] == 0x03F9

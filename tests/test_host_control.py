from types import SimpleNamespace

import pytest

from logmon.max17332 import (Max17332, I2CError, COMMSTAT_REG, COMMSTAT_CHGOFF,
    COMMSTAT_DISOFF, COMMSTAT_WRITE_PROTECT, NPROTCFG_REG, NPROTCFG_CMOVRDEN,
    CONFIG2_REG, CONFIG2_RESET, BY_NAME, DEVICE_NAME)

DEVNAME_REG, RSENSE_REG = BY_NAME['DevName'].addr, BY_NAME['RSense'].addr


class Bus:
    """Model double-write protection and configuration restart completion."""
    def __init__(self, enabled=False, disoff=False, locked_config=False, stuck=False):
        self.values = {COMMSTAT_REG: 0xF9 | (0x200 if disoff else 0),
                       NPROTCFG_REG: 0x1800 | (0x400 if enabled else 0),
                       DEVNAME_REG: DEVICE_NAME, RSENSE_REG: 10}
        self.events = []
        self.pending = None
        self.locked_config = locked_config
        self.stuck = stuck

    def read_word_le(self, reg):
        self.events.append(('read', reg))
        self.pending = None
        return self.values.get(reg, 0)

    def write_word_le(self, reg, value):
        self.events.append(('write', reg, value))
        if reg == COMMSTAT_REG:
            if self.pending == value:
                self.values[reg] = value
                self.pending = None
            else:
                self.pending = value
            return
        self.pending = None
        assert not self.values[COMMSTAT_REG] & COMMSTAT_WRITE_PROTECT
        if reg == NPROTCFG_REG and self.locked_config:
            return
        self.values[reg] = value
        if reg == CONFIG2_REG and not self.stuck:
            self.values[reg] = 0
            self.values[COMMSTAT_REG] |= COMMSTAT_WRITE_PROTECT

    @property
    def writes(self):
        return [(e[1], e[2]) for e in self.events if e[0] == 'write']


@pytest.mark.parametrize('enabled', [False, True])
@pytest.mark.parametrize('disoff', [False, True])
def test_enable_host_changes_only_bit10_and_starts_charge_off(enabled, disoff):
    bus = Bus(enabled, disoff)
    initial = bus.values[NPROTCFG_REG]
    result = Max17332(bus).enable_host_control()
    assert NPROTCFG_CMOVRDEN == 0x0400
    assert bus.values[NPROTCFG_REG] == initial | 0x400
    assert result['override_enabled'] and not result['charge_allowed']
    assert bus.values[COMMSTAT_REG] == (0x3F9 if disoff else 0x1F9)
    assert (CONFIG2_REG, CONFIG2_RESET) in bus.writes if not enabled else (
        CONFIG2_REG, CONFIG2_RESET) not in bus.writes
    assert {r for r, _ in bus.writes} <= {COMMSTAT_REG, NPROTCFG_REG, CONFIG2_REG}
    assert all(bool(v & 0x200) == disoff for r, v in bus.writes if r == COMMSTAT_REG)


@pytest.mark.parametrize('allowed', [False, True])
@pytest.mark.parametrize('disoff', [False, True])
def test_toggle_only_changes_commstat_and_preserves_discharge(allowed, disoff):
    bus = Bus(enabled=True, disoff=disoff)
    bus.values[COMMSTAT_REG] |= COMMSTAT_CHGOFF
    result = Max17332(bus).set_charge_allowed(allowed)
    assert result['charge_allowed'] == allowed
    assert {r for r, _ in bus.writes} == {COMMSTAT_REG}
    assert bus.values[COMMSTAT_REG] == 0xF9 | (0 if allowed else 0x100) | (0x200 if disoff else 0)
    assert all(bool(v & 0x200) == disoff for _, v in bus.writes)


def test_toggle_requires_explicit_host_enable_before_any_write():
    bus = Bus()
    with pytest.raises(I2CError, match='Host control ON'):
        Max17332(bus).set_charge_allowed(False)
    assert not bus.writes


def test_locked_config_failure_relocks_with_charge_off():
    bus = Bus(locked_config=True, disoff=True)
    with pytest.raises(I2CError, match='did not verify'):
        Max17332(bus).enable_host_control()
    assert bus.values[COMMSTAT_REG] == 0x3F9
    assert not any(r == CONFIG2_REG for r, v in bus.writes)


def test_restart_timeout_is_bounded_and_relocks(monkeypatch):
    bus = Bus(stuck=True)
    clock = iter([0, 0.2, 0.6])
    monkeypatch.setattr('logmon.max17332.time.monotonic', lambda: next(clock))
    monkeypatch.setattr('logmon.max17332.time.sleep', lambda _: None)
    with pytest.raises(I2CError, match='restart did not complete'):
        Max17332(bus).enable_host_control()
    assert bus.values[COMMSTAT_REG] == 0x1F9


@pytest.mark.parametrize('host', [False, True])
def test_individual_command_stops_balancer_and_routes_only_selected_battery(host):
    from logmon.config import Config
    from logmon.controller import Controller
    from logmon.i2c_source import I2CGroup
    calls = []
    group = I2CGroup.__new__(I2CGroup)
    group.sources = [SimpleNamespace(
        enable_host_control=lambda n=n: calls.append(('host', n)),
        set_charge_allowed=lambda allow, n=n: calls.append(('charge', n, allow))) for n in (1, 2)]
    ctl = Controller(Config())
    ctl.i2c = group
    ctl.balancer = SimpleNamespace(stop=lambda: calls.append('stop'))
    if host:
        ctl.enable_host_control(2)
        assert calls == ['stop', ('host', 2)]
    else:
        ctl.set_charge_allowed(1, False)
        assert calls == ['stop', ('charge', 1, False)]
    assert ctl.balancer is None


def test_traced_heartbeat_preserves_overrides_and_consecutive_pairs():
    bus = Bus(enabled=True, disoff=True)
    bus.values[COMMSTAT_REG] |= COMMSTAT_CHGOFF
    Max17332(bus).send_charge_heartbeat(trace=True)
    assert bus.values[COMMSTAT_REG] == 0x3F9
    assert all(v & 0x300 == 0x300 for r, v in bus.writes if r == COMMSTAT_REG)
    for i, event in enumerate(bus.events):
        if event[:2] == ('write', COMMSTAT_REG):
            assert (i > 0 and bus.events[i-1] == event) or (bus.events[i+1] == event)


def test_source_host_enable_stops_heartbeat_and_audits_selected_device():
    from logmon.i2c_source import I2CSource
    from logmon.config import Config
    calls, records = [], []
    gauge = SimpleNamespace(enable_host_control=lambda: (
        calls.append('host') or {'override_enabled': True, 'charge_allowed': False,
                                 'write_verified': True}),
        send_charge_heartbeat=lambda *_: calls.append('heartbeat'))
    sink = SimpleNamespace(tz=None, record=lambda kind, row, wall: records.append(row),
                           flush=lambda *_: None)
    source = I2CSource(Config(), sink, device='bat2', gauge=gauge, log=lambda _: None)
    source.charge_enabled = True
    source.enable_host_control()
    assert calls == ['host']
    assert source.charge_enabled is False
    assert not source._heartbeat_status()['on']
    assert source.charge_control['override_enabled']
    assert records[0]['device'] == 'bat2' and records[0]['control'] == 'host_control'


def test_source_failed_host_enable_does_not_report_success_or_send_heartbeat():
    from logmon.i2c_source import I2CSource
    from logmon.config import Config
    def fail():
        raise I2CError('locked')
    source = I2CSource(Config(), SimpleNamespace(),
                      gauge=SimpleNamespace(enable_host_control=fail), log=lambda _: None)
    source.charge_enabled = True
    source.charge_control = {'override_enabled': False, 'charge_allowed': True}
    with pytest.raises(I2CError):
        source.enable_host_control()
    assert source.charge_control is None
    assert not source._heartbeat_status()['on']


@pytest.mark.parametrize('enabled', [False, True])
@pytest.mark.parametrize('disoff', [False, True])
def test_disable_host_clears_only_bit10_and_chgoff(enabled, disoff):
    bus = Bus(enabled, disoff)
    bus.values[COMMSTAT_REG] |= COMMSTAT_CHGOFF
    initial = bus.values[NPROTCFG_REG]
    result = Max17332(bus).disable_host_control()
    assert bus.values[NPROTCFG_REG] == initial & ~0x400
    assert not result['override_enabled'] and result['write_verified']
    assert bus.values[COMMSTAT_REG] == (0x2F9 if disoff else 0xF9)
    assert ((CONFIG2_REG, CONFIG2_RESET) in bus.writes) == enabled
    assert {r for r, _ in bus.writes} <= {COMMSTAT_REG, NPROTCFG_REG, CONFIG2_REG}


def test_disable_host_locked_config_raises():
    with pytest.raises(I2CError):
        Max17332(Bus(enabled=True, locked_config=True)).disable_host_control()


def test_controller_disable_host_stops_balancer_and_routes_selected_battery():
    from logmon.config import Config
    from logmon.controller import Controller
    from logmon.i2c_source import I2CGroup
    calls = []
    group = I2CGroup.__new__(I2CGroup)
    group.sources = [SimpleNamespace(disable_host_control=lambda n=n: calls.append(('off', n)))
                     for n in (1, 2)]
    ctl = Controller(Config())
    ctl.i2c = group
    ctl.balancer = SimpleNamespace(stop=lambda: calls.append('stop'))
    ctl.disable_host_control(1)
    assert calls == ['stop', ('off', 1)] and ctl.balancer is None


def test_source_host_disable_keeps_heartbeat_off_and_audits():
    from logmon.i2c_source import I2CSource
    from logmon.config import Config
    calls, records = [], []
    gauge = SimpleNamespace(disable_host_control=lambda: (
        calls.append('off') or {'override_enabled': False, 'charge_allowed': True,
                                'write_verified': True}),
        send_charge_heartbeat=lambda *_: calls.append('heartbeat'))
    sink = SimpleNamespace(tz=None, record=lambda kind, row, wall: records.append(row),
                           flush=lambda *_: None)
    source = I2CSource(Config(), sink, device='bat1', gauge=gauge, log=lambda _: None)
    source.charge_enabled = True
    source.disable_host_control()
    assert calls == ['off'] and source.charge_enabled is False
    assert records[0]['control'] == 'host_control_off'


@pytest.mark.parametrize('allowed', [False, True])
def test_charge_command_is_heartbeat_only(allowed):
    from logmon.i2c_source import I2CSource
    from logmon.config import Config
    calls, records = [], []
    gauge = SimpleNamespace(
        set_charge_allowed=lambda *_: calls.append('chgoff_write'),
        send_charge_heartbeat=lambda *_: calls.append('heartbeat'))
    sink = SimpleNamespace(tz=None, record=lambda kind, row, wall: records.append(row),
                           flush=lambda *_: None)
    source = I2CSource(Config(), sink, device='bat1', gauge=gauge, log=lambda _: None)
    source.charge_control = {'override_enabled': True, 'charge_allowed': False}
    source.charge_enabled = not allowed
    result = source.set_charge_allowed(allowed)
    assert 'chgoff_write' not in calls
    assert calls == (['heartbeat'] if allowed else [])
    assert source.charge_enabled is allowed
    assert source._heartbeat_status()['on'] is allowed
    assert source.charge_control == {'override_enabled': True, 'charge_allowed': False}
    assert result['heartbeat_on'] is allowed
    assert records[0]['control'] == 'heartbeat'

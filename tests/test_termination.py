import pytest

from logmon.gui.cards import termination_status
from logmon.i2c_source import _VALUE_KEYS
from logmon.max17332 import DEVICE_NAME, Max17332


class Bus:
    def __init__(self, raw=0x0140, rsense=10):
        self.raw, self.rsense = raw, rsense
        self.reads = []

    def read_word_le(self, reg):
        self.reads.append(reg)
        return {0x021: DEVICE_NAME, 0x19C: self.rsense, 0x01E: self.raw}.get(reg, 0)

    def write_word_le(self, *_):
        raise AssertionError('Displaying termination must never write a BMS register')


@pytest.mark.parametrize('raw,rsense,amps', [(0x0280, 10, .1), (0x0140, 10, .05), (0x0140, 20, .025)])
def test_live_termination_uses_programmed_sense_resistor(raw, rsense, amps):
    bus = Bus(raw, rsense)
    row = Max17332(bus).sample()
    assert row['ichg_term_a'] == pytest.approx(amps)
    assert bus.reads.count(0x01E) == 1
    assert 'ichg_term_a' in _VALUE_KEYS


def device(**changes):
    result = dict(state='ok', sample_age_s=.5, sample_interval_s=1,
                  last={'ichg_term_a': .05})
    result.update(changes)
    return result


def test_termination_reflects_live_changes_without_restarting_gauge():
    bus = Bus()
    gauge = Max17332(bus)
    assert termination_status(device(last=gauge.sample()))[0] == 'Charge termination: 50 mA'
    bus.raw = 0x0280
    assert termination_status(device(last=gauge.sample()))[0] == 'Charge termination: 100 mA'


@pytest.mark.parametrize('dev', [None, device(state='down'), device(state='retrying'),
    device(sample_age_s=4), device(sample_age_s=None), device(ship_requested=True),
    device(last={}), device(last={'ichg_term_a': -1}), device(last={'ichg_term_a': float('nan')})])
def test_termination_never_labels_stale_or_missing_values_as_current(dev):
    assert termination_status(dev)[0] == 'Charge termination: Unknown'

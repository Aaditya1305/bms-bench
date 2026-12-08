import pytest

from logmon.gui.cards import fet_status
from logmon.max17332 import BY_NAME, DEVICE_NAME, Max17332
from logmon.i2c_source import _VALUE_KEYS


class FakeBus:
    def __init__(self, word):
        self.word = word
        self.reads = []

    def read_word_le(self, register):
        self.reads.append(register)
        return {BY_NAME['DevName'].addr: DEVICE_NAME,
                BY_NAME['RSense'].addr: 10,
                BY_NAME['HProtCfg2'].addr: self.word}.get(register, 0)


@pytest.mark.parametrize('word,charge,discharge', [(0, False, False), (1, True, False),
                                                  (2, False, True), (3, True, True),
                                                  (0xFFFC, False, False)])
def test_fets_refresh_each_sample(word, charge, discharge):
    bus = FakeBus(word)
    gauge = Max17332(bus)
    for slow in (False, True):
        bus.reads.clear()
        row = gauge.sample(slow=slow)
        assert row['charge_fet_on'] is charge
        assert row['discharge_fet_on'] is discharge
        assert bus.reads.count(BY_NAME['HProtCfg2'].addr) == 1
        if slow:
            assert row['charge_control']['discharge_fet_on'] is discharge
    bus.word = word ^ 3
    row = gauge.sample()
    assert row['charge_fet_on'] is not charge
    assert row['discharge_fet_on'] is not discharge
    assert 'hprot_cfg2' in _VALUE_KEYS  # FET-only transitions must be recorded.


def device(**changes):
    return dict(state='ok', sample_age_s=0.5, sample_interval_s=1.0,
                last={'charge_fet_on': True, 'discharge_fet_on': False}, **changes)


def test_fet_display_independent_states():
    assert fet_status(device(), 'charge_fet_on')[1] == 'Charge FET: ON'
    assert fet_status(device(), 'discharge_fet_on')[1] == 'Discharge FET: OFF'


@pytest.mark.parametrize('changes', [{'state': 'down'}, {'state': 'retrying'},
                                    {'sample_age_s': 4}, {'sample_age_s': None},
                                    {'ship_requested': True}, {'last': {}}])
def test_fet_display_does_not_show_unavailable_data_as_live(changes):
    dev = device()
    dev.update(changes)
    assert fet_status(dev, 'charge_fet_on')[1] == 'Charge FET: Unknown'


def test_fet_display_without_connection():
    assert fet_status(None, 'discharge_fet_on')[1] == 'Discharge FET: Unknown'

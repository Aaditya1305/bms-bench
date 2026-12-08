from types import SimpleNamespace

from logmon.balancer import BOTH, LAGGING, ChargeBalancer, decide

START, STOP = 1.0, 0.5


def d(mode, a, b, full=(False, False)):
    return decide(mode, [a, b], list(full), START, STOP)


def test_level_batteries_charge_together():
    assert d(BOTH, 1500, 1500.5) == (BOTH, [True, True])


def test_lower_battery_charges_alone_when_gap_exceeds_start():
    assert d(BOTH, 1500, 1600) == (LAGGING, [True, False])
    assert d(BOTH, 1600, 1500) == (LAGGING, [False, True])


def test_hysteresis_keeps_lagging_mode_until_gap_reaches_stop():
    assert d(BOTH, 1500, 1500.8) == (BOTH, [True, True])         # below start: stay level
    assert d(LAGGING, 1500, 1500.8) == (LAGGING, [True, False])  # above stop: keep going
    assert d(LAGGING, 1500, 1500.5) == (BOTH, [True, True])      # at stop: both again


def test_full_lower_battery_is_not_chosen():
    # A smaller pack that is already full: let the other one charge instead.
    assert d(BOTH, 1000, 1500, full=(True, False)) == (LAGGING, [False, True])


class Src:
    def __init__(self, device, cap, charge=True, state="ok", age=1.0, soc=50.0):
        self.s = {"device": device, "state": state, "rep_cap_mah": cap, "rep_cap_age_s": age,
                  "soc_pct": soc, "charge_enabled": charge, "ship_requested": False}

    def status(self):
        return dict(self.s)


class Group:
    def __init__(self, *sources):
        self.sources, self.calls = list(sources), []

    def set_charge_allowed(self, battery, allowed):
        self.calls.append((battery, allowed))
        self.sources[battery - 1].s["charge_enabled"] = allowed


def cfg(**kw):
    base = dict(charge_balance_interval_s=5.0, charge_balance_start_mah=START,
                charge_balance_stop_mah=STOP, charge_balance_dwell_s=30.0,
                charge_balance_max_age_s=120.0, charge_balance_design_mah=3500.0)
    return SimpleNamespace(**{**base, **kw})


def balancer(group, clock, **kw):
    return ChargeBalancer(cfg(**kw), group, log=lambda _t: None, clock=clock)


def test_step_disables_the_higher_battery_only():
    group = Group(Src("bat1", 1500), Src("bat2", 1700))
    balancer(group, lambda: 0.0).step()
    assert group.calls == [(2, False)]


def test_step_enables_before_disabling():
    group = Group(Src("bat1", 1500, charge=False), Src("bat2", 1700, charge=True))
    balancer(group, lambda: 0.0).step()
    assert group.calls == [(1, True), (2, False)]


def test_dwell_prevents_rapid_switching():
    now = [0.0]
    group = Group(Src("bat1", 1500), Src("bat2", 1700))
    b = balancer(group, lambda: now[0])
    b.step()
    group.sources[0].s["rep_cap_mah"] = 1700.5         # level again
    now[0] = 5.0
    b.step()
    assert group.calls == [(2, False)]                 # too soon to re-enable bat2
    now[0] = 40.0
    b.step()
    assert group.calls[1:] == [(2, True)]               # gap is 0.5 mAh: both charge again


def test_holds_when_reading_is_missing_stale_or_gauge_down():
    for src in (Src("bat2", None), Src("bat2", 1700, age=500.0), Src("bat2", 1700, state="down")):
        group = Group(Src("bat1", 1500), src)
        b = balancer(group, lambda: 0.0)
        b.step()
        assert group.calls == []
        assert b.status()["note"].startswith("Holding")


def test_switch_error_is_reported_not_raised():
    class Failing(Group):
        def set_charge_allowed(self, battery, allowed):
            raise RuntimeError("bus busy")

    group = Failing(Src("bat1", 1500), Src("bat2", 1700))
    b = balancer(group, lambda: 0.0)
    b.step()
    assert "bus busy" in b.status()["error"]


def test_single_battery_just_allows_charging():
    group = Group(Src("bat1", 1500, charge=False))
    balancer(group, lambda: 0.0).step()
    assert group.calls == [(1, True)]


def test_repcap_above_design_capacity_or_zero_is_rejected():
    for bad in (4050.0, 0.0):
        group = Group(Src("bat1", 1500), Src("bat2", bad))
        b = balancer(group, lambda: 0.0)
        b.step()
        assert group.calls == []
        assert "design capacity" in b.status()["note"]


def test_soc_is_ignored():
    group = Group(Src("bat1", 1500, soc=100.0), Src("bat2", 1700, soc=0.0))
    balancer(group, lambda: 0.0).step()
    assert group.calls == [(2, False)]                  # decided on RepCap only


def test_dwell_defers_disable_until_other_battery_can_be_enabled():
    now = [0.0]
    group = Group(Src("bat1", 1500), Src("bat2", 1700))
    b = balancer(group, lambda: now[0])
    b.step()
    group.sources[0].s["rep_cap_mah"] = 1800
    now[0] = 5.0
    b.step()
    assert group.calls == [(2, False)]
    assert b.status()["allow"] == [True, False]
    now[0] = 40.0
    b.step()
    assert group.calls[1:] == [(2, True), (1, False)]
    assert b.status()["allow"] == [False, True]


def test_stopped_balancer_cannot_issue_more_commands():
    group = Group(Src("bat1", 1500), Src("bat2", 1700))
    b = balancer(group, lambda: 0.0)
    b.stop()
    b.step()
    assert group.calls == []


def test_stop_reports_worker_that_did_not_exit():
    import pytest
    group = Group(Src("bat1", 1500))
    b = balancer(group, lambda: 0.0)
    b.thread = SimpleNamespace(is_alive=lambda: True, join=lambda timeout: None)
    with pytest.raises(RuntimeError, match="still stopping"):
        b.stop()


def test_single_unresponsive_battery_is_not_enabled():
    group = Group(Src("bat1", 1500, charge=False, state="down"))
    balancer(group, lambda: 0.0).step()
    assert group.calls == []


def test_missing_capacity_age_holds():
    group = Group(Src("bat1", 1500), Src("bat2", 1700, age=None))
    b = balancer(group, lambda: 0.0)
    b.step()
    assert group.calls == []
    assert b.status()["note"].startswith("Holding")


def test_master_off_attempts_both_batteries_after_one_failure():
    import pytest
    from logmon.config import Config
    from logmon.controller import Controller

    class Failing(Group):
        def set_charge_allowed(self, battery, allowed):
            self.calls.append((battery, allowed))
            if battery == 1:
                raise RuntimeError("bus error")

    controller = Controller(Config())
    controller.i2c = Failing(Src("bat1", 1500), Src("bat2", 1700))
    with pytest.raises(RuntimeError, match="battery 1"):
        controller.set_balanced_charging(False)
    assert controller.i2c.calls == [(1, False), (2, False)]

"""Duplex pattern with a standby replica, as scenarios of an FSM-SADF model.

A source feeds the primary channel P; a detector D checks P's result and
passes it to the sink. The backup channel B either fires all the time (hot
standby) or only after a fault of P (cold standby). After a fault, B first
needs a takeover iteration, in which it starts up and restores the state, and
then runs in place of P. The scenario state machine states the fault
hypothesis:

* single fault: normal operation any number of times, one takeover, then the
  backup stays active;
* unrestricted: takeovers may repeat without limit.

All actors run on one core. The execution times, including the takeover time
of the backup, are illustrative.
"""
from __future__ import annotations

import math

import pytest

from safesadf.evaluate.bag import AppChannel, MappedScenario, build

pytestmark = pytest.mark.sdf3

T_SOURCE, T_CHANNEL, T_DETECTOR, T_SINK = 1, 10, 2, 1
T_TAKEOVER = 25          # backup: start-up and state restore, then its computation

CORE = "core0"


def _chain(channel: str) -> list[AppChannel]:
    return [AppChannel("Src", channel), AppChannel(channel, "D"), AppChannel("D", "K")]


def _scenario(name: str, channel: str, channel_time: int) -> MappedScenario:
    times = {"Src": T_SOURCE, channel: channel_time, "D": T_DETECTOR, "K": T_SINK}
    return MappedScenario(name, times, _chain(channel),
                          {CORE: ["Src", channel, "D", "K"]})


def hot_standby():
    times = {"Src": T_SOURCE, "P": T_CHANNEL, "B": T_CHANNEL, "D": T_DETECTOR,
             "K": T_SINK}
    channels = [AppChannel("Src", "P"), AppChannel("Src", "B"), AppChannel("P", "D"),
                AppChannel("B", "D"), AppChannel("D", "K")]
    normal = MappedScenario("normal", times, channels, {CORE: ["Src", "P", "B", "D", "K"]})
    return build("hot", [normal], {"normal": ["normal"]}, initial="normal", detector="D")


SINGLE_FAULT = {"normal": ["normal", "takeover"],
                "takeover": ["standby_active"],
                "standby_active": ["standby_active"]}
UNRESTRICTED = {"normal": ["normal", "takeover"],
                "takeover": ["standby_active", "takeover"],
                "standby_active": ["standby_active", "normal"]}


def cold_standby(transitions, name):
    scenarios = [_scenario("normal", "P", T_CHANNEL),
                 _scenario("takeover", "B", T_TAKEOVER),
                 _scenario("standby_active", "B", T_CHANNEL)]
    return build(name, scenarios, transitions, initial="normal", detector="D")


def test_hot_standby(evaluator):
    timing = evaluator.timing(hot_standby())
    assert math.isclose(timing.throughput, 1 / 24, rel_tol=evaluator.rel_tol)
    assert math.isclose(timing.period["normal"], 24, rel_tol=evaluator.rel_tol)


@pytest.mark.parametrize("transitions, throughput", [
    (SINGLE_FAULT, 1 / 14),
    (UNRESTRICTED, 1 / 29),
], ids=["cold standby, single fault", "takeover unrestricted"])
def test_cold_standby(evaluator, transitions, throughput):
    timing = evaluator.timing(cold_standby(transitions, "cold"))
    assert math.isclose(timing.throughput, throughput, rel_tol=evaluator.rel_tol)
    expected_periods = {"normal": 14, "takeover": 29, "standby_active": 14}
    assert set(timing.period) == set(expected_periods)
    for scenario, period in expected_periods.items():
        assert math.isclose(timing.period[scenario], period, rel_tol=evaluator.rel_tol), scenario

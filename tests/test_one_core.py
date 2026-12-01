"""A core executes one actor at a time: with every actor bound to one core, the
period is the sum of the execution times, whatever the graph and the valid
static order. The same graph on separate cores is faster, which shows that the
evaluation sees the binding.

All execution times here are illustrative.
"""
from __future__ import annotations

import math

import pytest

from safesadf.evaluate.bag import AppChannel, MappedScenario, build

pytestmark = pytest.mark.sdf3

# Fork-join graph: a feeds b and c, both feed d, and d returns one token to a.
FORK_JOIN_TIMES = {"a": 1, "b": 5, "c": 5, "d": 1}
FORK_JOIN = [AppChannel("a", "b"), AppChannel("a", "c"), AppChannel("b", "d"),
             AppChannel("c", "d"), AppChannel("d", "a", tokens=1)]

# Pipeline whose feedback channel holds two tokens, so on separate cores two
# iterations overlap; on one core they cannot.
PIPELINE_TIMES = {"src": 2, "f": 7, "g": 3, "snk": 1}
PIPELINE = [AppChannel("src", "f"), AppChannel("f", "g"), AppChannel("g", "snk"),
            AppChannel("snk", "src", tokens=2)]


def _single_scenario(times, channels, schedule):
    return build("m", [MappedScenario("run", times, channels, schedule)],
                 transitions={"run": ["run"]}, initial="run")


@pytest.mark.parametrize("times, channels, order", [
    (FORK_JOIN_TIMES, FORK_JOIN, ["a", "b", "c", "d"]),
    (FORK_JOIN_TIMES, FORK_JOIN, ["a", "c", "b", "d"]),
    (PIPELINE_TIMES, PIPELINE, ["src", "f", "g", "snk"]),
], ids=["fork-join abcd", "fork-join acbd", "pipeline"])
def test_one_core_period_is_sum_of_execution_times(evaluator, times, channels, order):
    model = _single_scenario(times, channels, {"core0": order})
    timing = evaluator.timing(model)
    expected = sum(times.values())
    assert math.isclose(timing.period["run"], expected, rel_tol=evaluator.rel_tol)
    assert math.isclose(timing.guaranteed_period, expected, rel_tol=evaluator.rel_tol)


@pytest.mark.parametrize("times, channels, expected", [
    # critical cycle a -> b -> d -> a with one token: 1 + 5 + 1
    (FORK_JOIN_TIMES, FORK_JOIN, 7),
    # cycle src -> f -> g -> snk -> src with two tokens: 13 / 2, below f alone (7)
    (PIPELINE_TIMES, PIPELINE, 7),
], ids=["fork-join", "pipeline"])
def test_one_core_per_actor_is_faster(evaluator, times, channels, expected):
    model = _single_scenario(times, channels, {f"core{i}": [a] for i, a in enumerate(times)})
    timing = evaluator.timing(model)
    assert math.isclose(timing.period["run"], expected, rel_tol=evaluator.rel_tol)
    assert timing.period["run"] < sum(times.values())

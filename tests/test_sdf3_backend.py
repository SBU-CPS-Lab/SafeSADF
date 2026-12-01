"""The analysis back end turns every way the SDF3 tool can fail into an
exception, and the model rejects inputs the tool would misread."""
from __future__ import annotations

import pytest

from safesadf.evaluate.backend import AnalysisError, Deadlock, InconsistentModel
from safesadf.evaluate.bag import AppChannel, MappedScenario, build
from safesadf.evaluate.sdf3_backend import parse_throughput
from safesadf.model.fsmsadf import Channel, FsmSadf, ModelError, Scenario, State


def test_parse_throughput():
    out = "Throughput (max-plus automaton):          0.0714286\nanalysis time: 0.2ms\n"
    assert parse_throughput(out) == pytest.approx(0.0714286)


def test_zero_throughput_is_a_deadlock():
    with pytest.raises(Deadlock):
        parse_throughput("Throughput (max-plus automaton):          0\n")


def test_inconsistency_reported_with_exit_status_zero_is_an_error():
    out = ("FSM-SADF graph is not consistent. \nThe transistion from scenario N to "
           "scenario T is not consistent. \n")
    with pytest.raises(InconsistentModel):
        parse_throughput(out)


def test_unexpected_output_is_an_error():
    with pytest.raises(AnalysisError):
        parse_throughput("something else\n")


def test_token_sets_must_match_across_transitions():
    a = Scenario("a", {"x": 1}, (Channel("c", "x", "x", tokens=("t1",)),))
    b = Scenario("b", {"x": 1}, (Channel("c", "x", "x", tokens=("t2",)),))
    with pytest.raises(ModelError, match="park"):
        FsmSadf("m", (a, b), (State("qa", "a", ("qb",)), State("qb", "b", ("qa",))), "qa")


def test_idle_core_token_is_parked():
    busy = MappedScenario("busy", {"x": 1, "y": 1}, [], {"c1": ["x"], "c2": ["y"]})
    idle = MappedScenario("idle", {"x": 1}, [], {"c1": ["x"]})
    model = build("m", [busy, idle], {"busy": ["idle"], "idle": ["busy"]}, "busy")
    assert (model.scenario("busy").persistent_tokens()
            == model.scenario("idle").persistent_tokens()
            == {"core__c1", "core__c2"})
    assert model.scenario("idle").exec_time["park__core__c2"] == 0


def test_unbound_actor_is_rejected():
    s = MappedScenario("s", {"x": 1, "y": 1}, [], {"c1": ["x"]})
    with pytest.raises(ModelError, match="not bound"):
        build("m", [s], {"s": ["s"]}, "s")


@pytest.mark.sdf3
def test_static_order_against_a_dependency_raises_deadlock(sdf3_backend):
    # y needs x's result of the same iteration, but the core runs y first
    s = MappedScenario("s", {"x": 1, "y": 1}, [AppChannel("x", "y")], {"c1": ["y", "x"]})
    with pytest.raises(Deadlock):
        sdf3_backend.throughput(build("m", [s], {"s": ["s"]}, "s"))

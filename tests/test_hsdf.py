"""SDF to HSDF unfolding, and binding-aware scenario graphs on unfolded graphs.

Unfolding properties are checked on every application graph in ``data/``
(copied from SafeDSE) and, when ``SAFEDSE`` points to a SafeDSE checkout, on
every graph under its ``data/``. Execution times in the binding tests are
illustrative.
"""
from __future__ import annotations

import math
import os
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from safesadf.evaluate.bag import (AppChannel, HsdfScenario, MappedScenario, build,
                                   core_token, token_names)
from safesadf.evaluate.hsdf import HsdfEdge, HsdfGraph, HsdfNode, check_unfolding, unfold
from safesadf.model.errors import InputError
from safesadf.model.fsmsadf import ModelError
from safesadf.model.sdf import SdfActor, SdfChannel, SdfGraph, parse_sdf

DATA = Path(__file__).resolve().parents[1] / "data"
GRAPHS = sorted([*DATA.glob("apps/*.xml"), *DATA.glob("rosvall/*.hsdf.xml")])
SAFEDSE = os.environ.get("SAFEDSE")


def assert_unfolding(g: SdfGraph) -> None:
    h = unfold(g)
    assert check_unfolding(g, h) == []
    q = g.repetition_vector()
    assert dict(h.repetition) == q
    for a in g.actors:
        copies = h.copies(a.name)
        assert [c.copy_index for c in copies] == list(range(q[a.name]))
        assert all(c.parent == a.name and c.type == a.type for c in copies)
    for c in g.channels:
        edges = [e for e in h.edges if e.channel == c.name]
        assert [e.index for e in edges] == list(range(q[c.src] * c.prod))
        assert all(h.node(e.src).parent == c.src and h.node(e.dst).parent == c.dst
                   for e in edges)


@pytest.mark.parametrize("path", GRAPHS, ids=[f"{p.parent.name}/{p.name}" for p in GRAPHS])
def test_unfolding_properties_hold_on_safedse_graphs(path):
    assert_unfolding(parse_sdf(path))


@pytest.mark.skipif(not SAFEDSE, reason="SAFEDSE does not point to a SafeDSE checkout")
def test_unfolding_properties_hold_on_every_safedse_graph():
    found = 0
    for path in sorted(Path(SAFEDSE, "data").rglob("*.xml")):
        root = ET.parse(path).getroot()
        if root.tag == "sdf3" and root.get("type", "sdf") == "sdf":
            assert_unfolding(parse_sdf(path))
            found += 1
    assert found >= len(GRAPHS)


@pytest.mark.parametrize("path", [p for p in GRAPHS if p.name.endswith(".hsdf.xml")],
                         ids=lambda p: f"{p.parent.name}/{p.name}")
def test_single_rate_graph_unfolds_to_itself(path):
    g = parse_sdf(path)
    h = unfold(g)
    assert h.node_names == g.actor_names
    assert ([(e.name, e.src, e.dst, e.tokens) for e in h.edges]
            == [(c.name, c.src, c.dst, c.initial_tokens) for c in g.channels])


def test_multi_rate_jpeg_unfolds_to_sixteen_copies():
    g = parse_sdf(DATA / "apps" / "d_jpegEnc1.sdf.xml")
    h = unfold(g)
    assert len(h.nodes) == 16
    assert [n.name for n in h.copies("DCT")] == [f"DCT__{k}" for k in range(6)]
    assert h.node("DCT__3").parent == "DCT" and h.node("DCT__3").copy_index == 3


def _graph(actors, channels) -> SdfGraph:
    return SdfGraph("g", tuple(SdfActor(a, a) for a in actors),
                    tuple(SdfChannel(*c) for c in channels))


def test_rewiring_by_hand():
    # A fires 3 times and B twice per iteration; one initial token. Per
    # iteration the queue holds [x, a0, a0, a1, a1, a2, a2] where x is the
    # initial token: B's first firing takes x and A's first two tokens, its
    # second firing takes A's second pair and the first token of A's third
    # firing, and A's last token stays for the next iteration.
    g = _graph(["A", "B"], [("AB", "A", "B", 2, 3, 1)])
    h = unfold(g)
    assert [(e.name, e.src, e.dst, e.tokens) for e in h.edges] == [
        ("AB__0", "A__0", "B__0", 0), ("AB__1", "A__0", "B__0", 0),
        ("AB__2", "A__1", "B__1", 0), ("AB__3", "A__1", "B__1", 0),
        ("AB__4", "A__2", "B__1", 0), ("AB__5", "A__2", "B__0", 1)]


def test_delays_of_several_iterations():
    # five initial tokens, two tokens per iteration: delays of 2 and 3 iterations
    g = _graph(["A", "B"], [("AB", "A", "B", 1, 2, 5)])
    h = unfold(g)
    assert [(e.src, e.dst, e.tokens) for e in h.edges] == [("A__0", "B", 2), ("A__1", "B", 3)]
    assert check_unfolding(g, h) == []


@pytest.mark.parametrize("actors, channels", [
    (["x__y", "b"], [("c", "x__y", "b", 1, 1, 0)]),
    (["_a", "b"], [("c", "_a", "b", 1, 1, 0)]),
    (["a", "b"], [("c__1", "a", "b", 1, 1, 0)]),
], ids=["actor with __", "actor with leading _", "channel with __"])
def test_reserved_names_are_rejected(actors, channels):
    with pytest.raises(InputError, match="reserved"):
        unfold(_graph(actors, channels))


def test_inconsistent_graph_is_rejected():
    g = _graph(["a", "b"], [("ab", "a", "b", 2, 1, 0), ("ba", "b", "a", 1, 1, 1)])
    with pytest.raises(InputError, match="inconsistent"):
        unfold(g)


def test_hsdf_graph_validates_its_structure():
    node = HsdfNode("a", "a", 0, "a")
    with pytest.raises(InputError, match="unknown node"):
        HsdfGraph("g", (node,), (HsdfEdge("e", "a", "b", 0, "e", 0),), {"a": 1})
    with pytest.raises(InputError, match="copies"):
        HsdfGraph("g", (node,), (), {"a": 2})
    with pytest.raises(InputError, match="two nodes"):
        HsdfGraph("g", (node, node), (), {"a": 1})


# --------------------------------------------------------------------------
# Binding-aware graphs on unfolded graphs
# --------------------------------------------------------------------------
# a (q=2) produces one token per firing, b (q=1) consumes two; b returns two
# tokens to a, so the back channel carries two initial tokens: a__0 and a__1
# each hold one token of the previous iteration.
PAIR = _graph(["a", "b"], [("ab", "a", "b", 1, 2, 0), ("ba", "b", "a", 2, 1, 2)])


def _times(nodes) -> dict[str, int]:
    return {n: 3 for n in nodes}


def test_tokens_of_an_edge_have_the_same_names_in_every_scenario():
    h = unfold(PAIR)
    nodes = h.node_names
    one = HsdfScenario("one", h, _times(nodes), {"c1": ["a__0", "a__1", "b"]})
    two = HsdfScenario("two", h, _times(nodes), {"c1": ["a__0", "b"], "c2": ["a__1"]})
    model = build("m", [one, two], {"one": ["two"], "two": ["one"]}, "one")
    expected = {"ba__0__t0", "ba__1__t0", core_token("c1"), core_token("c2")}
    assert model.scenario("one").persistent_tokens() == expected
    assert model.scenario("two").persistent_tokens() == expected
    assert token_names("ba__1", 2) == ("ba__1__t0", "ba__1__t1")


def test_tokens_of_an_actor_that_does_not_fire_are_parked():
    h = unfold(PAIR)
    full = HsdfScenario("full", h, _times(h.node_names), {"c1": ["a__0", "a__1", "b"]})
    # b does not fire: the edges between a and b are left out and their
    # tokens wait on parking actors until b fires again
    alone = HsdfScenario("alone", h, _times(["a__0", "a__1"]), {"c1": ["a__0", "a__1"]})
    model = build("m", [full, alone], {"full": ["alone"], "alone": ["full"]}, "full")
    s = model.scenario("alone")
    assert {c.name for c in s.channels if not c.name.startswith("_")} == set()
    assert s.exec_time["_park__ba__0__t0"] == 0 and s.exec_time["_park__ba__1__t0"] == 0


def test_an_actor_fires_all_its_copies_or_none():
    h = unfold(PAIR)
    partial = HsdfScenario("p", h, _times(["a__0", "b"]), {"c1": ["a__0", "b"]})
    with pytest.raises(ModelError, match="all its copies"):
        build("m", [partial], {"p": ["p"]}, "p")


def test_unknown_node_is_rejected():
    h = unfold(PAIR)
    s = HsdfScenario("s", h, {"a": 1}, {"c1": ["a"]})
    with pytest.raises(ModelError, match="not a node"):
        build("m", [s], {"s": ["s"]}, "s")


def test_generated_names_cannot_collide_with_application_names():
    # A channel named "core" with one token and a core named "t0": the token
    # of the channel and the token of the core must stay two tokens.
    s = MappedScenario("s", {"x": 1, "y": 1}, [AppChannel("x", "y", tokens=1, name="core")],
                       {"t0": ["x", "y"]})
    model = build("m", [s], {"s": ["s"]}, "s")
    assert model.scenario("s").persistent_tokens() == {"core__t0", core_token("t0")}
    assert core_token("t0").startswith("_")


@pytest.mark.sdf3
def test_copies_on_one_core_take_the_sum_of_their_times(evaluator):
    # The JPEG encoder unfolded to 16 copies on one core: the period is the
    # sum of the execution times (illustrative), whatever the valid order.
    h = unfold(parse_sdf(DATA / "apps" / "d_jpegEnc1.sdf.xml"))
    times = {n.name: 1 + i for i, n in enumerate(h.nodes)}
    order = [n.name for n in h.nodes]          # actors are listed in data order
    model = build("jpeg", [HsdfScenario("s", h, times, {"c1": order})], {"s": ["s"]}, "s")
    timing = evaluator.timing(model)
    assert math.isclose(timing.period["s"], sum(times.values()), rel_tol=evaluator.rel_tol)


@pytest.mark.sdf3
def test_copies_on_separate_cores_run_in_parallel(evaluator):
    # The six DCT copies (5 each) on cores of their own, the other ten copies
    # (1 each) on c0 in the order getImage, CC, Huffman__0..5, CS, writeImage.
    # The critical cycle is c0's, which waits once per iteration for DCT__0:
    # getImage and CC (2), DCT__0 (5), the six Huffman copies, CS and
    # writeImage (8). Its 15 lie between c0's own work (10) and the sum of all
    # execution times (40).
    h = unfold(parse_sdf(DATA / "apps" / "d_jpegEnc1.sdf.xml"))
    times = {n.name: 5 if n.parent == "DCT" else 1 for n in h.nodes}
    others = [n.name for n in h.nodes if n.parent != "DCT"]
    schedule = {"c0": others, **{f"d{k}": [f"DCT__{k}"] for k in range(6)}}
    model = build("jpeg", [HsdfScenario("s", h, times, schedule)], {"s": ["s"]}, "s")
    timing = evaluator.timing(model)
    assert math.isclose(timing.period["s"], 15, rel_tol=evaluator.rel_tol)

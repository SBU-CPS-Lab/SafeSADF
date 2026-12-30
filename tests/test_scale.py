"""Generated problems, the profile of a run, and runs at scale.

The generator (tools/generate_graph.py) is checked for what its callers rely
on: the same parameters give the same files, the graph has the stated shape,
and both problems of a directory can be searched (docs/design.md#generated-graphs).
"""
from __future__ import annotations

import csv
import hashlib
import json
from collections import Counter
from pathlib import Path

import pytest

from generate_graph import Parameters, generate, main, topology
from safesadf.decode.decoder import Decoder
from safesadf.model.fsmsadf_input import ScenarioApplication
from safesadf.model.problem import load_problem
from safesadf.search.run import Settings, run


def _files(where: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in sorted(where.iterdir())}


@pytest.mark.parametrize("p", [
    Parameters(actors=16, seed=3),
    Parameters(actors=12, seed=3, scenarios=3, max_repetition=3, loss="recover"),
], ids=["sdf", "scenarios"])
def test_the_same_parameters_give_the_same_files(tmp_path: Path, p: Parameters) -> None:
    a = _files(generate(p, tmp_path / "a"))
    b = _files(generate(p, tmp_path / "b"))
    assert a == b
    graph = "app.fsmsadf.xml" if p.scenarios else "app.sdf.xml"
    assert set(a) == {graph, "WCETs.xml", "safety.xml", "desConst.xml", "platform.xml",
                      "cost_model.xml", "patterns.yaml", "patterns_modes.yaml", "static.yaml",
                      "modes.yaml", "generator.json"}
    record = json.loads(a["generator.json"])
    assert record["parameters"]["seed"] == 3 and record["parameters"]["actors"] == p.actors
    assert record["copied_from"]["platform.xml"]["sha256"] == \
        hashlib.sha256(a["platform.xml"]).hexdigest()


def test_the_draws_of_a_seed_do_not_change() -> None:
    """A recorded seed must give the recorded graph on a later Python."""
    assert topology(Parameters(actors=8, seed=1)) == PINNED
    assert topology(Parameters(actors=8, seed=2)) != PINNED


PINNED = [(0, 1), (0, 3), (0, 5), (1, 2), (1, 3), (1, 4), (1, 5), (2, 6), (3, 5), (5, 6), (5, 7), (6, 7)]


@pytest.mark.parametrize("n", [16, 32, 64, 128])
def test_shape_of_a_generated_problem(tmp_path: Path, n: int) -> None:
    out = generate(Parameters(actors=n, seed=1), tmp_path / "g")
    static, modes = load_problem(out / "static.yaml"), load_problem(out / "modes.yaml")
    assert not static.modal and modes.modal
    g = static.applications[0]
    assert len(g.actors) == n and len(g.channels) == 3 * n // 2
    assert set(g.repetition_vector().values()) == {1}            # connected, single-rate
    order = {a: i for i, a in enumerate(g.actor_names)}
    assert all(order[c.src] < order[c.dst] and c.initial_tokens == 0 for c in g.channels)
    degree = Counter(c.src for c in g.channels) + Counter(c.dst for c in g.channels)
    assert max(degree.values()) <= 5
    sil = Counter(static.required_sil(g.name, a) for a in g.actor_names)
    assert sil == {3: n // 4, 2: n // 4, 1: n // 2}
    # no pattern is dropped for a lack of WCET entries, and at every SIL an
    # actor has a choice
    for problem in (static, modes):
        layout = Decoder(problem).layout
        assert not layout.notes
        assert min(len(options) for options in layout.alleles().values()) >= 2


def test_multirate_scenarios(tmp_path: Path) -> None:
    p = Parameters(actors=10, seed=5, scenarios=3, max_repetition=3)
    problem = load_problem(generate(p, tmp_path / "g") / "static.yaml")
    app = problem.applications[0]
    assert isinstance(app, ScenarioApplication) and app.scenarios == ("s0", "s1", "s2")
    assert all(set(app.successors[s]) == set(app.scenarios) for s in app.scenarios)
    vectors = [app.graph(s).repetition_vector() for s in app.scenarios]
    assert any(v != vectors[0] for v in vectors) and max(max(v.values()) for v in vectors) > 1
    assert problem.wcet_key(app.name, "a0", "s2") == "a0_s2"


@pytest.mark.parametrize("bad", [
    {"actors": 1}, {"max_degree": 1}, {"mean_degree": 9.0}, {"scenarios": 1},
    {"time_min": 5, "time_max": 4}, {"sil3": 0.8, "sil2": 0.3}, {"loss": "stop"},
    {"pst_factor": 0.0}])
def test_bad_parameters(bad: dict) -> None:
    with pytest.raises(ValueError):
        Parameters(**{"actors": 8, "seed": 1, **bad})


def test_command_line(tmp_path: Path, capsys) -> None:
    out = tmp_path / "g"
    args = ["--actors", "8", "--seed", "4", "--out", str(out), "--pst-factor", "none"]
    assert main(args) == 0
    assert "process_safety_time" not in (out / "desConst.xml").read_text()
    assert json.loads((out / "generator.json").read_text())["process_safety_time"] is None
    assert main(args) == 2                                   # the directory is not empty
    assert "not empty" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# Searches, and their profile
# ---------------------------------------------------------------------------
def _checked_run(problem: Path, out: Path, **settings):
    r = run(problem, Settings(**settings), out)
    assert r.front and r.checked
    doc = json.loads((out / "run.json").read_text())
    p = doc["profile"]
    assert p["analysis_calls"] > 0 and p["decode_seconds"] > 0
    assert 0 < p["tool_seconds"] < p["analysis_seconds"] <= p["evaluation_seconds"]
    assert p["decode_seconds"] + p["evaluation_seconds"] <= \
        doc["settings"]["workers"] * doc["seconds"]
    assert doc["check_seconds"] > 0
    return r, p


@pytest.mark.sdf3
@pytest.mark.parametrize("kind, scenarios", [("static", 0), ("modes", 0), ("static", 3),
                                             ("modes", 3)])
def test_search_of_a_generated_problem(tmp_path: Path, kind: str, scenarios: int) -> None:
    g = generate(Parameters(actors=8, seed=1, scenarios=scenarios), tmp_path / "g")
    r, _ = _checked_run(g / f"{kind}.yaml", tmp_path / "out", evaluations=20, pop_size=10,
                        workers=4)
    if kind == "modes":
        # the generator's loss reaction keeps the application running after a
        # loss, so there are takeovers to analyse
        assert any(m.figures.timing.latencies for m in r.front)


@pytest.mark.sdf3
def test_a_run_of_128_actors(tmp_path: Path) -> None:
    g = generate(Parameters(actors=128, seed=1), tmp_path / "g")
    r, _ = _checked_run(g / "static.yaml", tmp_path / "out", evaluations=100, pop_size=50,
                        workers=4)
    assert r.evaluations == 100


@pytest.mark.sdf3
def test_each_genome_is_decoded_once(tmp_path: Path, monkeypatch) -> None:
    """The design decoded to find duplicates is the one evaluated; only the
    reported designs are decoded again."""
    g = generate(Parameters(actors=16, seed=1), tmp_path / "g")
    decoded: list[bytes] = []
    decode = Decoder.decode

    def counting(self, genome):
        decoded.append(repr(list(genome)).encode())
        return decode(self, genome)

    monkeypatch.setattr(Decoder, "decode", counting)
    r = run(g / "static.yaml", Settings(evaluations=100, pop_size=20), check=False)
    assert len(decoded) - len(r.front) == len(set(decoded))


@pytest.mark.sdf3
def test_the_profile_counts_every_question(tmp_path: Path) -> None:
    """With and without the cache the same questions are asked; the cache
    answers some of them itself. The result files stay the same."""
    g = generate(Parameters(actors=8, seed=1), tmp_path / "g")
    runs = {}
    for cache in (True, False):
        out = tmp_path / str(cache)
        r = run(g / "modes.yaml", Settings(evaluations=30, pop_size=10, analysis_cache=cache),
                out, check=False)
        with (out / "evaluations.csv").open(newline="") as f:
            runs[cache] = r.profile, list(csv.reader(f))
    (cached, rows), (plain, same) = runs[True], runs[False]
    assert rows == same
    assert cached.analysis_cache_hits > 0 == plain.analysis_cache_hits
    assert cached.analysis_calls + cached.analysis_cache_hits == plain.analysis_calls

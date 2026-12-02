"""FSM-SADF input (docs/inputs.md#applications-with-scenarios,
docs/design.md#applications-with-scenarios).

- SDF3's own models, read from ``third_party/sdf3/src`` (never copied) and
  written back, give SDF3's throughput on the original file. For
  ``mp3decoder.xml`` that is 1.71527e-07, the reference of SDF3's testbench.
- The exact analysis agrees with SDF3 on the models it can analyse in time.
- Malformed files are rejected with a message that names the fault.
- An application with scenarios reads into one graph per scenario with the
  WCET keys of each, and the checker's reader agrees with the model's.
- A duplex whose application has two scenarios composes into the product of
  the health and application machines, named ``<health>__<scenario>``, with
  periods and a latency computed by hand; SDF3 equals the exact analysis.
- Scenario alternation in a latency sequence (SDF3's ``(a+b)``) agrees
  between SDF3 and the exact analysis on random models.

All execution times of the test models are illustrative.
"""
from __future__ import annotations

import math
import random
import subprocess
import tempfile
from fractions import Fraction
from pathlib import Path

import pytest

from randdesigns import ExactBackend
from randmodels import random_instance, to_plain
from safesadf.check import maxplus as mp
from safesadf.check.inputs import ScenarioApp, read_problem
from safesadf.design import CoreConfig, Design, PatternChoice
from safesadf.evaluate.backend import LatencyUndefined, ScenarioSequence
from safesadf.evaluate.sdf3_backend import TOOL, parse_throughput
from safesadf.evaluate.timing import mode_timing
from safesadf.model import InputError, load_problem, parse_scenario_app, read_fsmsadf
from safesadf.model.fsmsadf_input import is_fsmsadf
from safesadf.patterns.modes import compose, scenario_orders

ROOT = Path(__file__).resolve().parent.parent
SDF3 = ROOT / "third_party" / "sdf3" / "src" / "sdf3" / "fsmsadf" / "testbench"
MP3 = SDF3 / "analysis" / "mp3decoder.xml"
CASE = ROOT / "data" / "case_study"
MODES = ROOT / "data" / "modes"
F = Fraction

# SDF3's own models that read and analyse in a few seconds, with SDF3's
# throughput on the original file
TESTBENCH = {
    "analysis/mp3decoder.xml": 1.71527e-07,
    "analysis/fsmsadf-susan.xml": 6.65442e-06,
    "buffersizing/simplefsmsadf.xml": 0.333333,
    "trace/fsmsadf-analyze-test.xml": 5e-05,
}


def sdf3_on_file(backend, path: Path) -> float:
    """SDF3's throughput of an SDF3 file as it is."""
    with tempfile.TemporaryDirectory(prefix="safesadf-") as tmp:
        done = subprocess.run([str(backend.bin_dir / TOOL), "--graph", str(path), "--algo",
                               "throughput-mpautomaton"], capture_output=True, text=True,
                              timeout=60, cwd=tmp)
    assert done.returncode == 0, done.stdout + done.stderr
    return parse_throughput(done.stdout + done.stderr)


def sdf3_model(name: str) -> Path:
    path = SDF3 / name
    if not path.exists():
        pytest.skip(f"{path} is missing: build SDF3 with tools/build_sdf3.sh")
    return path


# ---------------------------------------------------------------------------
# SDF3's models, read and written back
# ---------------------------------------------------------------------------
@pytest.mark.sdf3
def test_mp3decoder_read_and_written_back_gives_sdf3s_throughput(sdf3_backend) -> None:
    f = read_fsmsadf(sdf3_model("analysis/mp3decoder.xml"))
    model = f.to_model()
    got = sdf3_backend.throughput(model)
    assert math.isclose(got, 1.71527e-07, rel_tol=sdf3_backend.rel_tol)
    assert math.isclose(got, sdf3_on_file(sdf3_backend, MP3), rel_tol=sdf3_backend.rel_tol)
    # its non-persistent initial tokens are kept as free tokens
    assert sum(c.free for s in model.scenarios for c in s.channels) > 0


@pytest.mark.sdf3
@pytest.mark.parametrize("name", sorted(TESTBENCH))
def test_testbench_models_round_trip(sdf3_backend, name: str) -> None:
    path = sdf3_model(name)
    got = sdf3_backend.throughput(read_fsmsadf(path).to_model())
    assert math.isclose(got, TESTBENCH[name], rel_tol=sdf3_backend.rel_tol)
    assert math.isclose(got, sdf3_on_file(sdf3_backend, path), rel_tol=sdf3_backend.rel_tol)


@pytest.mark.parametrize("name", ["buffersizing/simplefsmsadf.xml",
                                  "trace/fsmsadf-analyze-test.xml"])
def test_the_exact_analysis_agrees_on_small_testbench_models(name: str) -> None:
    got = mp.throughput(to_plain(read_fsmsadf(sdf3_model(name)).to_model()))
    assert math.isclose(float(got), TESTBENCH[name], rel_tol=1e-5)


def test_the_reader_keeps_the_structure_of_the_file() -> None:
    f = read_fsmsadf(sdf3_model("analysis/mp3decoder.xml"))
    assert f.name and f.scenarios and f.initial in f.states
    for q, (scenario, succ) in f.states.items():
        f.scenario(scenario)
        assert all(d in f.states for d in succ)
    assert is_fsmsadf(MP3) and not is_fsmsadf(MODES / "duplex.sdf.xml")


# ---------------------------------------------------------------------------
# Rejections
# ---------------------------------------------------------------------------
GOOD = """<?xml version="1.0"?>
<sdf3 type="fsmsadf">
  <applicationGraph name="app">
    <fsmsadf>
      <scenariograph name="g">
        <actor name="a" type="A"><port name="o" type="out" rate="1"/></actor>
        <actor name="b" type="B"><port name="i" type="in" rate="1"/></actor>
        <channel name="ab" srcActor="a" srcPort="o" dstActor="b" dstPort="i"/>
      </scenariograph>
    </fsmsadf>
    <fsmsadfProperties>
      <scenarios>
        <scenario name="s" graph="g">
          <actorProperties actor="a"><processor type="p" default="true">
            <executionTime time="2"/></processor></actorProperties>
          <actorProperties actor="b"><processor type="p" default="true">
            <executionTime time="3"/></processor></actorProperties>
        </scenario>
        <scenario name="t" graph="g"/>
      </scenarios>
    </fsmsadfProperties>
    <fsm initialstate="q">
      <state name="q" scenario="s"><transition destination="r"/></state>
      <state name="r" scenario="t"><transition destination="q"/></state>
    </fsm>
  </applicationGraph>
</sdf3>
"""

BAD = {
    "type": (('type="fsmsadf"', 'type="sdf"'), "type='sdf'"),
    "graph": (('graph="g"/>', 'graph="h"/>'), "graph='h'"),
    "state": (('destination="r"', 'destination="x"'), "'x', which is not a state"),
    "initial": (('initialstate="q"', 'initialstate="x"'), "initialstate='x'"),
    "port": (('dstPort="i"', 'dstPort="j"'), "port"),
    "weak": (('dstPort="i"/>', 'dstPort="i" finalTokens="1"/>'), "weakly consistent"),
    "duplicate": (('<scenario name="t" graph="g"/>', '<scenario name="s" graph="g"/>'),
                  "a second scenario"),
}


@pytest.mark.parametrize("case", sorted(BAD))
def test_malformed_files_are_rejected(tmp_path: Path, case: str) -> None:
    (old, new), message = BAD[case]
    assert old in GOOD
    path = tmp_path / "bad.xml"
    path.write_text(GOOD.replace(old, new, 1))
    with pytest.raises(InputError, match=message):
        read_fsmsadf(path).to_model()


def test_a_missing_execution_time_is_named(tmp_path: Path) -> None:
    path = tmp_path / "m.xml"
    path.write_text(GOOD)
    f = read_fsmsadf(path)
    assert {a.name: a.exec_time for a in f.scenario("s").actors} == {"a": 2, "b": 3}
    with pytest.raises(InputError, match="scenario 't': no execution time"):
        f.to_model()


@pytest.mark.parametrize("old, new, message", [
    ('<state name="r" scenario="t">', '<state name="r" scenario="s">', "both execute"),
    ('<scenario name="t" graph="g"/>', '<scenario name="t__x" graph="g"/>', "without '__'"),
    ('<transition destination="q"/></state>\n    </fsm>',
     '<transition destination="r"/></state>\n    </fsm>', None),
])
def test_application_rules(tmp_path: Path, old: str, new: str, message: str | None) -> None:
    text = GOOD.replace(old, new, 1)
    if 't__x' in new:
        text = text.replace('scenario="t"', 'scenario="t__x"')
    path = tmp_path / "app.xml"
    path.write_text(text)
    if message is None:
        app = parse_scenario_app(path)                  # r repeats: still valid
        assert app.successors == {"s": ("t",), "t": ("t",)}
    else:
        with pytest.raises(InputError, match=message):
            parse_scenario_app(path)


# ---------------------------------------------------------------------------
# Applications with scenarios
# ---------------------------------------------------------------------------
def test_the_case_study_application_has_two_scenarios() -> None:
    app = parse_scenario_app(CASE / "uav.fsmsadf.xml")
    assert app.scenarios == ("lo", "hi") and app.initial == "lo"
    assert app.successors == {"lo": ("lo", "hi"), "hi": ("lo", "hi")}
    assert app.graph("lo").actor_names == ("Avoid", "Nav", "Stab", "Log", "Shar")
    assert app.graph("hi").actor_names == ("Nav", "Stab")
    assert app.graph("lo").sinks == ("Shar",) and app.graph("hi").sinks == ("Stab",)
    p = load_problem(CASE / "case_study.yaml")
    assert p.modal
    assert [p.wcet_key("uav", "Nav", s) for s in ("lo", "hi")] == ["Nav_LO", "Nav_HI"]
    assert [p.wcet_key("uav", "Stab", s) for s in ("lo", "hi")] == ["Stab_LO", "Stab_HI"]
    with pytest.raises(ValueError, match="depends on the scenario"):
        p.wcet_key("uav", "Nav")
    with pytest.raises(InputError, match="safesadf analyse"):
        p.require_static("the static evaluator")


def test_the_checkers_reader_agrees() -> None:
    mine = load_problem(CASE / "case_study.yaml")
    theirs = read_problem(CASE / "case_study.yaml")
    app = theirs.app("uav")
    assert isinstance(app, ScenarioApp) and theirs.modal
    model = mine.application("uav")
    assert dict(app.successors) == dict(model.successors) and app.initial == model.initial
    for s, g in app.scenarios.items():
        h = model.graph(s)
        assert [(a.name, a.type) for a in g.actors] == [(a.name, a.type) for a in h.actors]
        assert [(c.name, c.src, c.dst, c.prod, c.cons, c.tokens) for c in g.channels] == \
            [(c.name, c.src, c.dst, c.prod, c.cons, c.initial_tokens) for c in h.channels]
    assert theirs.pst == {"uav": 100} and theirs.safety.loss_of("uav", "Log") == "drop"


def two_scenario_problem(tmp_path: Path):
    """The duplex chain of data/modes as an application with scenarios a
    (P takes 10) and b (P takes 6), either of which may follow the other."""
    graph = """
      <scenariograph name="g{s}">
        <actor name="Src" type="Src"><port name="o" type="out" rate="1"/></actor>
        <actor name="P" type="P{s}"><port name="i" type="in" rate="1"/>
          <port name="o" type="out" rate="1"/></actor>
        <actor name="K" type="K"><port name="i" type="in" rate="1"/></actor>
        <channel name="c1" srcActor="Src" srcPort="o" dstActor="P" dstPort="i"/>
        <channel name="c2" srcActor="P" srcPort="o" dstActor="K" dstPort="i"/>
      </scenariograph>"""
    (tmp_path / "app.xml").write_text(f"""<?xml version="1.0"?>
<sdf3 type="fsmsadf"><applicationGraph name="duplex"><fsmsadf>{graph.format(s="a")}
{graph.format(s="b")}</fsmsadf>
<fsmsadfProperties><scenarios><scenario name="a" graph="ga"/><scenario name="b" graph="gb"/>
</scenarios></fsmsadfProperties>
<fsm initialstate="a"><state name="a" scenario="a"><transition destination="a"/>
<transition destination="b"/></state><state name="b" scenario="b">
<transition destination="a"/><transition destination="b"/></state></fsm>
</applicationGraph></sdf3>
""")
    times = {"Src": 1, "K": 1, "Pa": 10, "detector_Pa": 2, "standby_Pa": 3, "takeover_Pa": 25,
             "Pb": 6, "detector_Pb": 2, "standby_Pb": 3, "takeover_Pb": 15}
    (tmp_path / "WCETs.xml").write_text(
        "<WCET_table>" + "".join(f'<mapping task_type="{k}"><wcet processor="default" '
                                 f'mode="default" wcet="{v}"/></mapping>'
                                 for k, v in times.items()) + "</WCET_table>")
    (tmp_path / "p.yaml").write_text(
        f"name: two_scenarios\napplications: [app.xml]\nplatform: {MODES}/platform.xml\n"
        f"wcet: WCETs.xml\nconstraints: {MODES}/desConst.xml\n"
        f"safety: {MODES}/safety_duplex.xml\npatterns: {MODES}/../patterns_modes.yaml\n"
        f"cost_model: {MODES}/../cost_model.xml\n")
    return tmp_path / "p.yaml"


def duplex_design(p, variant: str) -> Design:
    patterns = {"duplex.Src": PatternChoice("none"),
                "duplex.P": PatternChoice("duplex_standby", variant),
                "duplex.K": PatternChoice("none")}
    base = {0: ["duplex.P"], 1: ["duplex.Src", "duplex.P_c0", "duplex.P_c1", "duplex.K"]}
    health = compose(p, patterns, {n: s for s, o in base.items() for n in o})
    return Design(patterns, {s: CoreConfig("default", 2) for s in base},
                  scenario_orders(health, base), problem=p.name)


def test_composition_with_application_scenarios(tmp_path: Path) -> None:
    p = load_problem(two_scenario_problem(tmp_path))
    d = duplex_design(p, "cold")
    t = mode_timing(p, d, ExactBackend())
    h = t.health
    # the product of 3 health modes with 2 application scenarios
    assert h.names == ("nominal__a", "nominal__b", "takeover_f0__a", "takeover_f0__b",
                       "post_f0__a", "post_f0__b")
    assert h.health_modes == ("nominal", "takeover_f0", "post_f0")
    assert h.scenario("takeover_f0__b").app_scenarios == {"duplex": "b"}
    assert h.scenario("nominal__b").firing["duplex.P"] == "Pb"
    assert h.scenario("takeover_f0__a").firing["duplex.P_c0"] == "takeover_Pa"
    assert h.machine.transitions["takeover_f0__a"] == ("post_f0__a", "post_f0__b")
    # by hand: the chain on card 1 waits for P on card 0 (Src 1, P, detector
    # 2, K 1): 14 with P 10, 10 with P 6; the takeover iteration 29 and 19
    (g,) = t.groups
    assert g.period == pytest.approx({"nominal__a": 14, "nominal__b": 10,
                                      "takeover_f0__a": 29, "takeover_f0__b": 19,
                                      "post_f0__a": 14, "post_f0__b": 10}, rel=1e-9)
    # a mode is its region: the slower scenario may repeat
    assert t.mode_periods("duplex") == pytest.approx({"nominal": 14, "takeover_f0": 29,
                                                      "post_f0": 14}, rel=1e-9)
    # the latency takes the worst scenario of every step: 14 + 29
    (x,) = t.latencies
    assert x.value == pytest.approx(43, rel=1e-9) and x.output_lost
    assert x.sequence.regex() == \
        "(nominal__a+nominal__b)*,(lost__a+lost__b),(takeover_f0__a+takeover_f0__b)," \
        "(post_f0__a+post_f0__b).end@"


@pytest.mark.sdf3
@pytest.mark.parametrize("variant", ["hot", "warm", "cold"])
def test_sdf3_equals_the_oracle_with_application_scenarios(tmp_path: Path, sdf3_backend,
                                                          variant: str) -> None:
    p = load_problem(two_scenario_problem(tmp_path))
    d = duplex_design(p, variant)
    exact, got = mode_timing(p, d, ExactBackend()), mode_timing(p, d, sdf3_backend)
    tol = sdf3_backend.rel_tol
    assert math.isclose(got.period("duplex"), exact.period("duplex"), rel_tol=tol)
    for mode, value in exact.mode_periods("duplex").items():
        assert math.isclose(got.mode_periods("duplex")[mode], value, rel_tol=tol), mode
    for a, b in zip(got.latencies, exact.latencies):
        assert a.sequence == b.sequence and math.isclose(a.value, b.value, rel_tol=2 * tol)


def test_static_problems_keep_their_names() -> None:
    p = load_problem(MODES / "duplex.yaml")
    d = duplex_design(p, "cold")
    assert d.scenarios.keys() == {"nominal", "takeover_f0", "post_f0"}


# ---------------------------------------------------------------------------
# Alternation in latency sequences
# ---------------------------------------------------------------------------
def random_alternation(rng: random.Random, names: list[str]) -> ScenarioSequence:
    def element():
        k = rng.randint(1, len(names))
        return tuple(rng.sample(names, k)) if k > 1 else rng.choice(names)
    return ScenarioSequence(rng.choice([None, element()]),
                            tuple(element() for _ in range(rng.randint(0, 2))), element())


@pytest.mark.sdf3
def test_sdf3_equals_the_oracle_on_alternations(sdf3_backend) -> None:
    defined = undefined = 0
    for seed in range(40):
        rng = random.Random(5000 + seed)
        model = random_instance(seed, 3)
        plain = to_plain(model)
        names = [s.name for s in model.scenarios]
        everywhere = set.intersection(*(set(s.exec_time) for s in model.scenarios))
        output = rng.choice(sorted(a for a in everywhere if not a.startswith("_")))
        seq = random_alternation(rng, names)
        slowest = max(mp.period(plain, s) for s in names)
        mu = math.nextafter(float(slowest * F(rng.choice([1, 2, 3, 4]), 2)), math.inf)
        as_dict = {"repeat": seq.repeat, "then": list(seq.then), "forever": seq.forever}
        try:
            want = mp.latency(plain, as_dict, F(mu), output)
        except mp.Undefined:
            with pytest.raises(LatencyUndefined):
                sdf3_backend.latency(model, seq, mu, output)
            undefined += 1
            continue
        got = sdf3_backend.latency(model, seq, mu, output)
        assert math.isclose(got, float(want), rel_tol=sdf3_backend.rel_tol, abs_tol=1e-9), \
            (seed, seq.regex(), mu, output, got, want)
        defined += 1
    assert defined >= 20 and undefined >= 3

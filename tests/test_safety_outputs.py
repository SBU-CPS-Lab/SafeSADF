"""Safety-related outputs of an application (docs/design.md#safety-related-outputs),
in the evaluator and in the independent checker.

Exit criteria:

- Without a declaration nothing changes, and neither does it when a
  declaration names the outputs that count anyway.
- In the case study, Stab holds the aircraft and Log and Shar only record and
  share data. With ``outputs="Stab"`` the loss of card 2, which drops Log and
  Shar, keeps the output of its iteration: the takeover latency is one period,
  45, instead of 90, and the service is degraded.
- Hand values, met by the evaluator within 1e-9 and by the checker within
  1e-12:

  - the case study without a safe state and with an input/output card that
    does not fail is a triple modular redundancy, 1 - (3R^2 - 2R^3), whatever
    the coverage, although an undetected failure of card 2 makes the outputs
    of Log and Shar wrong;
  - the time that it spends at degraded service after the loss of card 2;
  - a chain whose last actor is not safety-related: only the failures of the
    two cards before it are dangerous;
  - a duplex in such a chain: the loss of the last actor's card stops the
    application, also as a second failure.
- A declared output that a loss silences makes the loss dangerous.
- An application without a safety function keeps its figure, and the design's
  sum leaves it out.
- The checker agrees on random designs, on decoded designs and on designs
  that recover, and one mutation per input fails.

The declaration, the rates and the coverages are illustrative; execution
times are illustrative too or Medina et al.'s (``data/case_study/README.md``).
"""
from __future__ import annotations

import json
import math
import random
from pathlib import Path

import pytest

from randdesigns import ExactBackend
from safesadf.check.checker import check
from safesadf.check.files import FileFormatError, read_evaluation
from safesadf.check.inputs import CheckInputError, read_problem
from safesadf.check.__main__ import main as check_main
from safesadf.cli import main
from safesadf.decode import Decoder
from safesadf.design import Design
from safesadf.evaluate.risk import UNSAFE, risk_chain
from safesadf.evaluate.timing import mode_timing
from safesadf.model import InputError, load_problem
from safesadf.patterns.modes import health_model
from test_check_modes import failed_kinds, random_case
from test_check_risk import (CASE, DATA, copy_problem, evaluated, replace_in,
                             with_rates_and_risk)
from test_recovery import example
from test_risk import chain_patterns, make_design
from test_risk_extensions import ALL_ON, both, chain_files, meets, rates

UAV = Design.load(CASE / "uav.design.json")


def case_study(where: Path, uav: str = "", video: str = "", risk: str | None = None) -> Path:
    """The case study with ``<application>`` elements of these attributes,
    and with another ``<risk>`` element when its attributes are given."""
    path = copy_problem(CASE, where / "case", "case_study.yaml")
    safety = path.parent / "safety.xml"
    text = safety.read_text()
    if risk is not None:
        start = text.index("<risk ")
        text = text[:start] + f"<risk {risk}/>" + text[text.index("/>", start) + 2:]
    elements = "".join(f'<application name="{n}" {a}/>' for n, a in (("uav", uav),
                                                                      ("video", video)) if a)
    safety.write_text(text.replace("</safety>", f"{elements}</safety>"))
    return path


def files_of(path: Path, d: Design) -> tuple[str, str]:
    d_path, e_path, _ = evaluated(path, d, path.parent)
    r = check(path, d_path, e_path)
    assert r.ok, [x.to_dict() for x in r.failed()]
    return e_path.read_text(), json.dumps([x.to_dict() for x in r.records])


# ---------------------------------------------------------------------------
# What a declaration covers
# ---------------------------------------------------------------------------
def test_a_declaration_of_the_outputs_that_count_anyway_changes_nothing(tmp_path: Path) -> None:
    found = []
    for name, extra in (("without", ""), ("with", '<application name="chain" outputs="K" '
                                                  'safety_related="true"/>')):
        path = chain_files(tmp_path / name, 'coverage="0.9" beta="0.02" mission_time="1e4"',
                           rates(5e-7, 5e-6, 5e-6), extra=extra)
        d = make_design(load_problem(path), chain_patterns("duplex_standby", "cold"),
                        {0: ["chain.Src", "chain.P_c1", "chain.K"], 1: ["chain.P"],
                         2: ["chain.P_c0"]}, sil=2)
        found.append(files_of(path, d))
    assert found[0] == found[1]


def test_the_actors_that_an_output_depends_on(tmp_path: Path) -> None:
    p = load_problem(case_study(tmp_path / "stab", 'outputs="Stab"'))
    assert p.output_actors("uav", "lo") == p.output_actors("uav", "hi") == ("Stab",)
    # Avoid feeds Nav through a channel with a token; Log and Shar feed nobody
    assert p.safety_actors("uav") == {"Avoid", "Nav", "Stab"}
    assert p.output_actors("video") == ("Video",) and p.safety_actors("video") == {"Video"}
    p = load_problem(CASE / "case_study.yaml")
    assert p.output_actors("uav", "lo") == ("Shar",) and p.output_actors("uav", "hi") == ("Stab",)
    assert p.safety_actors("uav") == {"Avoid", "Nav", "Stab", "Log", "Shar"}


# ---------------------------------------------------------------------------
# Latency and service
# ---------------------------------------------------------------------------
def test_the_loss_of_the_loggers_keeps_the_safety_related_output(tmp_path: Path) -> None:
    figures = {}
    for name, uav in (("sinks", ""), ("stab", 'outputs="Stab"')):
        path = case_study(tmp_path / name, uav)
        d_path, e_path, a = evaluated(path, UAV, path.parent)
        r = check(path, d_path, e_path)
        assert r.ok
        health = a.timing.health
        assert health.service("post_f2", "uav") == "degraded"
        figures[name] = ({u: float(x) for u, x in r.figures["latency"]["uav"].items()},
                         "uav" in health.in_mode("post_f2")[0].lost)
        assert a.timing.latency("uav") == pytest.approx(figures[name][0], rel=1e-9)
    assert figures["sinks"] == ({"f1": 45, "f2": 90, "f3": 45}, True)
    assert figures["stab"] == ({"f1": 45, "f2": 45, "f3": 45}, False)


def test_a_process_safety_time_between_the_two_latencies(tmp_path: Path) -> None:
    """With 60, the loss of card 2 is late at the sinks and in time at Stab."""
    late = {}
    for name, uav in (("sinks", ""), ("stab", 'outputs="Stab"')):
        path = case_study(tmp_path / name, uav)
        replace_in(path.parent / "desConst.xml", 'process_safety_time="100"',
                   'process_safety_time="60"')
        p = load_problem(path)
        t = mode_timing(p, UAV, ExactBackend())
        late[name] = t.late("uav")
        both(path, UAV, frozenset({"latency"} if t.late("uav") else ()))
    assert late == {"sinks": {"f2"}, "stab": frozenset()}


# ---------------------------------------------------------------------------
# Hand values
# ---------------------------------------------------------------------------
LAM, T = 2e-5, 5e4


def tmr_case(where: Path, risk: str, uav: str) -> Path:
    """The case study with a card for input and output that does not fail and
    channel cards that fail at ``LAM``."""
    path = case_study(where, uav, risk=risk)
    replace_in(path.parent / "platform.xml", 'failure_rate="5e-7"', 'failure_rate="0"')
    replace_in(path.parent / "platform.xml", 'failure_rate="5e-6"', f'failure_rate="{LAM!r}"')
    return path


@pytest.mark.parametrize("coverage", ["0", "0.9", "1"])
def test_wrong_logs_are_not_dangerous(tmp_path: Path, coverage: str) -> None:
    risk = f'coverage="{coverage}" beta="0" mission_time="{T!r}"'
    r = math.exp(-LAM * T)
    tmr = 1 - (3 * r**2 - 2 * r**3)
    path = tmr_case(tmp_path / "stab", risk, 'outputs="Stab" safe_state="false"')
    ours, theirs = both(path, UAV)
    assert ours.applications["uav"].unsafe == pytest.approx(tmr, rel=1e-9)
    assert theirs["uav"]["unsafe"] == pytest.approx(tmr, rel=1e-12)
    # with the sinks as outputs, a wrong result of Log is dangerous
    path = tmr_case(tmp_path / "sinks", risk, 'safe_state="false"')
    found = both(path, UAV)[0].applications["uav"].unsafe
    assert found > 1.05 * tmr if coverage == "0" else found >= tmr * (1 - 1e-9)


def test_the_time_at_degraded_service(tmp_path: Path) -> None:
    """Every failure is detected: the first loss, at 3 l, is that of card 2 in
    one case out of three, and the second, at 2 l, ends the service."""
    path = tmr_case(tmp_path, f'coverage="1" beta="0" mission_time="{T!r}" service="true"',
                    'outputs="Stab"')
    x = LAM * T
    nominal = -math.expm1(-3 * x) / (3 * x)
    after = -math.expm1(-2 * x) / (2 * x) - nominal          # of each of the three losses
    ours, theirs = both(path, UAV)
    s, c = ours.applications["uav"].service, theirs["uav"]["service"]
    assert (s.degraded, s.operational) == pytest.approx((after, nominal + 2 * after),
                                                        rel=1e-9)
    assert (c["degraded"], c["operational"]) == pytest.approx((after, nominal + 2 * after),
                                                              rel=1e-12)


def test_an_actor_behind_the_output_is_not_dangerous(tmp_path: Path) -> None:
    """Src, P and K on a card each, the output is P's: an undetected failure
    of K's card changes nothing, a detected one stops the application."""
    l0, l1, l2, c, mission = 1e-5, 2e-5, 3e-5, 0.5, 4e4
    path = chain_files(tmp_path, f'coverage="{c}" beta="0" mission_time="{mission!r}"',
                       rates(l0, l1, l2), sil=1, extra='<application name="chain" outputs="P"/>')
    d = make_design(load_problem(path), chain_patterns("none"),
                    {0: ["chain.Src"], 1: ["chain.P"], 2: ["chain.K"]}, sil=1)
    out = l0 + l1 + c * l2
    total = -math.expm1(-out * mission)
    meets(path, d, unsafe=(1 - c) * (l0 + l1) / out * total,
          safe=c * (l0 + l1 + l2) / out * total)


def test_a_second_loss_that_stops_the_application_counts(tmp_path: Path) -> None:
    """Hot duplex around P, whose output is the safety-related one, and K on a
    card of its own: K does not count, but its loss stops the application,
    without a safe state dangerously. Every failure is detected. The record
    survives the loss of the primary only, so the function ends with the first
    loss of any other card, before or after it."""
    l0, l1, l2, lk, mission = 1e-6, 2e-5, 3e-5, 4e-5, 4e4
    path = chain_files(tmp_path, f'coverage="1" beta="0" mission_time="{mission!r}"',
                       rates(l0, l1, l2, lk),
                       extra='<application name="chain" outputs="P" safe_state="false"/>')
    d = make_design(load_problem(path), chain_patterns("duplex_standby", "hot"),
                    {0: ["chain.Src", "chain.P_c1"], 1: ["chain.P"], 2: ["chain.P_c0"],
                     3: ["chain.K"]}, sil=2)
    meets(path, d, unsafe=-math.expm1(-(l0 + l2 + lk) * mission))


# ---------------------------------------------------------------------------
# The rules of the chain
# ---------------------------------------------------------------------------
def test_a_loss_that_silences_a_declared_output_is_dangerous(tmp_path: Path) -> None:
    """Shar declared as well: the loss of its card drops it, and the
    application goes on without that output."""
    chains = {}
    for name, outputs in (("stab", "Stab"), ("both", "Stab, Shar")):
        path = case_study(tmp_path / name, f'outputs="{outputs}"')
        p = load_problem(path)
        h = health_model(p, UAV)
        chains[name] = risk_chain(p, h, "uav", {u.name: 1e-6 for u in h.units})
        both(path, UAV)
    detected = 0.9 * 0.99 * 1e-6
    assert chains["stab"].rate("nominal", "post_f2") == pytest.approx(detected)
    assert "post_f2" not in {b for a, b in chains["both"].rates if a == "nominal"}
    # the detected loss, and the undetected one: Log's and Shar's wrong values
    assert chains["both"].rate("nominal", UNSAFE) - chains["stab"].rate("nominal", UNSAFE) == \
        pytest.approx(detected + 0.1 * 0.98 * 1e-6)


def test_only_nodes_that_the_output_depends_on_must_start(tmp_path: Path) -> None:
    """The loss of card 0 moves Src and K; with P's output, K does not count."""
    path = copy_problem(DATA / "recovery", tmp_path / "recovery", "chain.yaml")
    replace_in(path.parent / "safety.xml", 'mission_time="87600"',
               'mission_time="87600" startup_failure="0.1"')
    replace_in(path.parent / "safety.xml", "</safety>",
               '<application name="chain" outputs="P"/></safety>')
    p = load_problem(path)
    d = example(p)
    c = risk_chain(p, health_model(p, d), "chain", {"f0": 1e-6, "f1": 1e-6})
    assert c.rate("nominal", "post_f0") == pytest.approx(0.9 * 0.9e-6)
    both(path, d)


def test_an_application_without_a_safety_function_is_left_out_of_the_sum(tmp_path: Path,
                                                                         capsys,
                                                                         monkeypatch) -> None:
    every, _ = both(case_study(tmp_path / "every"), UAV)
    path = case_study(tmp_path / "uav", video='safety_related="false"')
    some, mine = both(path, UAV)
    assert some.pfh == every.applications["uav"].pfh < every.pfh
    assert some.applications["video"].pfh == every.applications["video"].pfh
    assert (some.applications["uav"].safety_related, some.applications["video"].safety_related) \
        == (True, False)
    assert mine["video"]["safety_related"] is False and "safety_related" not in mine["uav"]
    doc = json.loads((path.parent / "evaluation.json").read_text())
    assert [a for a, x in doc["risk"]["applications"].items()
            if x.get("safety_related") is False] == ["video"]
    monkeypatch.setattr("safesadf.evaluate.sdf3_backend.Sdf3Backend", ExactBackend)
    assert main(["analyse", str(path), str(CASE / "uav.design.json"), "--check"]) == 0
    assert "video 4.892e-07 not safety-related)" in capsys.readouterr().out
    assert check_main(["--problem", str(path), "--design", str(CASE / "uav.design.json")]) == 0
    assert "not safety-related)" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# Agreement
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("part", range(3))
def test_random_designs_with_declared_outputs(tmp_path: Path, part: int) -> None:
    """Two applications that share cards, a random actor of each as output."""
    compared = 0
    for seed in range(part, 30, 3):
        where = tmp_path / f"s{seed}"
        where.mkdir()
        path, d = random_case(seed, where)
        with_rates_and_risk(where, path)
        p = load_problem(path)
        if p.safety.fault_unit == "node":
            continue
        rng = random.Random(f"outputs:{seed}")
        replace_in(where / "safety.xml", "</safety>", "".join(
            f'<application name="{a.name}" outputs="{rng.choice(a.actor_names)}" '
            f'safe_state="{rng.choice(["true", "false"])}"/>' for a in p.applications)
            + "</safety>")
        replace_in(where / "safety.xml", "<risk ", f"<risk {ALL_ON} ")
        both(path, d, frozenset({"mode_period", "latency"}))
        compared += 1
    assert compared >= 4


@pytest.mark.parametrize("outputs", ["Stab", "Nav", "Log Stab"])
def test_decoded_designs_with_declared_outputs(tmp_path: Path, outputs: str) -> None:
    path = case_study(tmp_path, f'outputs="{outputs}"', 'safety_related="false"')
    replace_in(path.parent / "safety.xml", "<risk ", f"<risk {ALL_ON} ")
    decoder = Decoder(load_problem(path))
    rng = random.Random(f"decoded:{outputs}")
    for _ in range(4):
        d = decoder.decode([rng.random() for _ in range(decoder.layout.size)]).design
        both(path, d, frozenset({"period", "mode_period", "latency", "memory"}))


# ---------------------------------------------------------------------------
# Mutations and readers
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("old,new,kinds", [
    ('outputs="Stab"', 'outputs="Stab Shar"', {"risk", "latency"}),
    ('safety_related="false"', 'safety_related="true"', {"risk"})])
def test_a_declaration_changed_after_the_evaluation_is_noticed(tmp_path: Path, old: str, new: str,
                                                               kinds: set[str]) -> None:
    path = case_study(tmp_path, 'outputs="Stab"', 'safety_related="false"')
    d_path, e_path, _ = evaluated(path, UAV, path.parent)
    assert check(path, d_path, e_path).ok
    replace_in(path.parent / "safety.xml", old, new)
    r = check(path, d_path, e_path)
    assert not r.ok and "risk" in failed_kinds(r) <= kinds


def test_the_evaluation_file_reads_the_flag_strictly(tmp_path: Path) -> None:
    path = case_study(tmp_path, video='safety_related="false"')
    _, e_path, _ = evaluated(path, UAV, path.parent)
    assert read_evaluation(e_path).risk.unrelated == {"video"}
    doc = json.loads(e_path.read_text())
    doc["risk"]["applications"]["video"]["safety_related"] = "no"
    e_path.write_text(json.dumps(doc))
    with pytest.raises(FileFormatError, match="safety_related"):
        read_evaluation(e_path)


@pytest.mark.parametrize("uav,video", [
    ('outputs=""', ""), ('outputs="Stap"', ""), ('outputs="Stab" safety_related="false"', ""),
    ('safety_related="false"', 'safety_related="false"'), ('output="Stab"', "")])
def test_both_readers_reject_a_wrong_declaration(tmp_path: Path, uav: str, video: str) -> None:
    path = case_study(tmp_path, uav, video)
    with pytest.raises(InputError, match="safety.xml"):
        load_problem(path)
    with pytest.raises(CheckInputError, match="safety.xml"):
        read_problem(path)


def test_a_process_safety_time_needs_an_output_in_every_scenario(tmp_path: Path) -> None:
    """Avoid runs in the scenario ``lo`` only."""
    path = case_study(tmp_path, 'outputs="Avoid"')
    with pytest.raises(InputError, match="in scenario 'hi'"):
        load_problem(path)

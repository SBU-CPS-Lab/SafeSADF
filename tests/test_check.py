"""The independent checker of static designs.

* SafeDSE's three verified total-cost optima (``tests/designs/``) pass the
  checker. Its exact periods round up to SafeDSE's periods, and its cost
  terms equal SafeDSE's. They also pass with the evaluation files that the
  evaluator writes for them.
* Each class of mutation is rejected by its matching record, and by no
  record other than figures left uncomputed because of it. The classes:
  * a placement relation broken;
  * a core provisioned below a node's SIL;
  * a firing node missing from the orders;
  * an inactive component bound;
  * a wrong execution time or cost in the evaluation file.
* ``safesadf.check`` imports nothing from the other subpackages.
* The checker's readings, unfolding and active graphs agree with those of
  the main code. On random designs that fit their problem, its exact figures
  equal the evaluator's.
* Every kind of design that the evaluator refuses as a mismatch fails the
  matching record of the checker.

Execution times, prices, SILs and memory sizes of the small problems in this
file are illustrative; the RASTA, JPEG and Rosvall data are SafeDSE's
example data (data/README.md).
"""
from __future__ import annotations

import ast
import json
import math
import random
import subprocess
import sys
from collections import Counter
from fractions import Fraction
from functools import cache
from pathlib import Path

import pytest

from randdesigns import ExactBackend, random_design
from randmodels import random_sdf, to_plain
from safesadf.check import maxplus as mp
from safesadf.check.__main__ import main as check_main
from safesadf.check.checker import PERIOD_REL_TOL, Checker, check
from safesadf.check.inputs import read_problem
from safesadf.check.structure import Edge, Patterns, repetition, slot_name
from safesadf.check.structure import unfold as check_unfold
from safesadf.design import CoreConfig, Design, PatternChoice
from safesadf.evaluate.cost import DesignMismatch
from safesadf.evaluate.evaluator import Evaluator
from safesadf.evaluate.hsdf import unfold
from safesadf.model.problem import load_problem
from safesadf.patterns.superpose import superpose

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
PROBLEMS = DATA / "problems"
DESIGNS = ROOT / "tests" / "designs"

# SafeDSE's reported period (mu) and cost terms (hardware, development,
# partitioning, patterns, total, promotion) of its verified optima
# (out/<name>.sol.json; tests/designs/README.md)
REFERENCE = {
    "f_both3": ("rasta_fm_both3", 1130, (426, 2974, 0, 6, 3406, 0)),
    "f_random_hw": ("rasta_fm_random_hw", 1079, (369, 2974, 0, 6, 3349, 0)),
    "v_nvp": ("rasta_nvp", 1185, (624, 5046, 0, 10, 5680, 0)),
}


@cache
def checker(problem: str) -> Checker:
    return Checker(PROBLEMS / f"{problem}.yaml")


@cache
def main_problem(problem: str):
    return load_problem(PROBLEMS / f"{problem}.yaml")


def costs_of(report) -> tuple[int, ...]:
    c = report.figures["costs"]
    return tuple(c[k] for k in ("hardware", "development", "partitioning", "patterns", "total",
                                "promotion"))


def write(path: Path, doc: object) -> Path:
    path.write_text(json.dumps(doc, indent=1))
    return path


def exact_evaluation(problem: str, design: Path, out: Path) -> Path:
    """The evaluation file the evaluator writes, with exact analysis."""
    p = main_problem(problem)
    Evaluator(ExactBackend()).evaluate(p, Design.load(design)).save(out)
    return out


def assert_rejected_by(report, kind: str) -> None:
    """``kind`` fails, and every other failing record is a figure that was
    not computed because of it."""
    assert not report.ok
    assert report.failed(kind), [r.to_dict() for r in report.failed()]
    others = [r.to_dict() for r in report.failed() if r.kind != kind]
    assert all(r.get("computed") is False for r in others), others


# ---------------------------------------------------------------------------
# SafeDSE's verified optima pass
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("name", sorted(REFERENCE))
def test_reference_design_passes(name: str) -> None:
    problem, mu, costs = REFERENCE[name]
    report = checker(problem).check(DESIGNS / f"{name}.design.json")
    assert report.ok, [r.to_dict() for r in report.failed()]
    (period,) = report.figures["period"].values()
    assert math.ceil(period) == mu
    (group,) = Evaluator(ExactBackend()).models(main_problem(problem),
                                                Design.load(DESIGNS / f"{name}.design.json"))
    assert period == mp.guaranteed_period(to_plain(group.model))
    assert costs_of(report) == costs
    kinds = Counter(r.kind for r in report.records)
    for kind in ("design", "activation", "order", "period", "load_bound", "cost"):
        assert kinds[kind] == 1
    assert kinds["pattern"] == 7 and kinds["placement"] > 0
    assert kinds["wcet"] == kinds["sil"] == sum(
        len(e["order"]) for e in json.loads((DESIGNS / f"{name}.design.json").read_text())
        ["scenarios"]["nominal"])


@pytest.mark.parametrize("name", sorted(REFERENCE))
def test_reference_design_passes_with_its_evaluation(name: str, tmp_path: Path) -> None:
    problem = REFERENCE[name][0]
    design = DESIGNS / f"{name}.design.json"
    ev = exact_evaluation(problem, design, tmp_path / "evaluation.json")
    report = checker(problem).check(design, ev)
    assert report.ok, [r.to_dict() for r in report.failed()]
    assert "as reported" in report.records_of("cost")[0].detail


@pytest.mark.sdf3
@pytest.mark.parametrize("name", sorted(REFERENCE))
def test_reference_design_passes_with_sdf3_evaluation(evaluator: Evaluator, name: str,
                                                      tmp_path: Path) -> None:
    problem = REFERENCE[name][0]
    design = DESIGNS / f"{name}.design.json"
    e = evaluator.evaluate(main_problem(problem), Design.load(design))
    e.save(tmp_path / "evaluation.json")
    report = checker(problem).check(design, tmp_path / "evaluation.json")
    assert report.ok, [r.to_dict() for r in report.failed()]
    (claimed,) = e.period.values()
    (period,) = report.figures["period"].values()
    assert claimed != period                      # six digits from SDF3, accepted within rel_tol
    assert abs(Fraction(claimed) - period) <= PERIOD_REL_TOL * period


# ---------------------------------------------------------------------------
# Mutations
# ---------------------------------------------------------------------------
def _orders(doc: dict) -> dict[int, list[str]]:
    return {e["slot"]: e["order"] for e in doc["scenarios"]["nominal"]}


def _drop_empty(doc: dict) -> None:
    entries = doc["scenarios"]["nominal"]
    empty = {e["slot"] for e in entries if not e["order"]}
    doc["scenarios"]["nominal"] = [e for e in entries if e["order"]]
    doc["cores"] = [c for c in doc["cores"] if c["slot"] not in empty]


def mutate_placement(problem: str, name: str, doc: dict, ev: dict) -> str:
    """Move a member of a separating relation onto its partner's slot, right
    after the partner, choosing a member that the slot can host (WCET entry
    in the slot's mode, SIL within the slot's provisioning)."""
    c = checker(problem)
    report = c.check(DESIGNS / f"{name}.design.json")
    wcet = {r.subject: r.data for r in report.records_of("wcet")}
    sil = {r.subject: r.data for r in report.records_of("sil")}

    def hosts(node: str, slot: int) -> bool:
        core = c.problem.platform.slots[slot].core
        mode = next(x["mode"] for x in doc["cores"] if x["slot"] == slot)
        provisioned = next(x["sil"] for x in doc["cores"] if x["slot"] == slot)
        return (c.problem.wcet.time(wcet[node]["key"], core.model, mode) is not None
                and sil[node]["required"] <= provisioned)

    moves = [(v, u) for r in report.records_of("placement") if r.data["relation"] != "SAME"
             for u, v in (r.data["nodes"], r.data["nodes"][::-1])
             if hosts(v, wcet[u]["slot"])]
    assert moves, "no relation to break"
    v, u = moves[0]
    orders = _orders(doc)
    for order in orders.values():
        if v in order:
            order.remove(v)
    for order in orders.values():
        if u in order:
            order.insert(order.index(u) + 1, v)
    _drop_empty(doc)
    return "placement"


def mutate_sil(problem: str, name: str, doc: dict, ev: dict) -> str:
    """Provision a core one level below the highest SIL its nodes require."""
    report = checker(problem).check(DESIGNS / f"{name}.design.json")
    need: dict[int, int] = {}
    for r in report.records_of("sil"):
        need[r.data["slot"]] = max(need.get(r.data["slot"], 0), r.data["required"])
    slot = next(s for s, n in sorted(need.items()) if n > 0)
    next(c for c in doc["cores"] if c["slot"] == slot)["sil"] = need[slot] - 1
    return "sil"


def mutate_missing(problem: str, name: str, doc: dict, ev: dict) -> str:
    """Remove the last node of an order that holds more than one."""
    order = next(o for o in _orders(doc).values() if len(o) > 1)
    order.pop()
    return "order"


def mutate_inactive(problem: str, name: str, doc: dict, ev: dict) -> str:
    """Bind a component slot that the actor's chosen pattern does not use."""
    pats = checker(problem).patterns
    for actor, choice in sorted(doc["patterns"].items()):
        app, _, name = actor.rpartition(".")
        unused = [n for n, roles in pats.slot_names(app, name).items()
                  if choice["pattern"] not in roles]
        if unused:
            doc["scenarios"]["nominal"][0]["order"].append(f"{app}.{unused[0]}")
            return "activation"
    raise AssertionError("every component slot is in use")


def mutate_wcet(problem: str, name: str, doc: dict, ev: dict) -> str:
    times = ev["execution_times"]["nominal"]
    times[sorted(times)[0]] += 1
    return "wcet"


def mutate_cost(problem: str, name: str, doc: dict, ev: dict) -> str:
    ev["costs"]["development"] += 1
    return "cost"


MUTATIONS = {"placement broken": (mutate_placement, False),
             "SIL under-provisioned": (mutate_sil, False),
             "node missing from an order": (mutate_missing, False),
             "inactive component bound": (mutate_inactive, False),
             "WCET changed": (mutate_wcet, True),
             "cost misreported": (mutate_cost, True)}


@pytest.mark.parametrize("name", sorted(REFERENCE))
@pytest.mark.parametrize("mutation", list(MUTATIONS))
def test_mutation_is_rejected_by_its_record(name: str, mutation: str, tmp_path: Path) -> None:
    problem = REFERENCE[name][0]
    design = DESIGNS / f"{name}.design.json"
    doc = json.loads(design.read_text())
    ev = json.loads(exact_evaluation(problem, design, tmp_path / "ev.json").read_text())
    mutate, claims = MUTATIONS[mutation]
    kind = mutate(problem, name, doc, ev)
    report = checker(problem).check(write(tmp_path / "design.json", doc),
                                    write(tmp_path / "ev.json", ev) if claims else None)
    assert_rejected_by(report, kind)


def test_mutations_change_the_design() -> None:
    """Guard against a mutation helper that silently changes nothing."""
    doc = json.loads((DESIGNS / "f_both3.design.json").read_text())
    for mutation, (mutate, claims) in MUTATIONS.items():
        if claims:
            continue
        copy = json.loads(json.dumps(doc))
        mutate("rasta_fm_both3", "f_both3", copy, {})
        assert copy != doc, mutation


# ---------------------------------------------------------------------------
# Independence
# ---------------------------------------------------------------------------
def test_check_imports_nothing_from_other_subpackages() -> None:
    bad = []
    for f in sorted((ROOT / "src" / "safesadf" / "check").glob("*.py")):
        for node in ast.walk(ast.parse(f.read_text())):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                if node.level > 1:
                    bad.append(f"{f.name}: relative import of level {node.level}")
                    continue
                if node.level == 1:
                    continue                    # within safesadf.check
                names = [node.module or ""]
            else:
                continue
            for n in names:
                if (n == "safesadf" or n.startswith("safesadf.")) and not (
                        n == "safesadf.check" or n.startswith("safesadf.check.")):
                    bad.append(f"{f.name}: imports {n}")
    assert bad == []


def test_check_loads_no_other_subpackage() -> None:
    code = ("import sys, safesadf.check.checker, safesadf.check.__main__; "
            "print(sorted(m for m in sys.modules if m.startswith('safesadf')))")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    loaded = eval(out.stdout)
    assert loaded and all(m == "safesadf" or m.startswith("safesadf.check") for m in loaded), loaded


# ---------------------------------------------------------------------------
# Agreement with the main code
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("path", sorted(PROBLEMS.glob("*.yaml")), ids=lambda p: p.stem)
def test_inputs_read_alike(path: Path) -> None:
    mine, theirs = read_problem(path), load_problem(path)
    assert mine.name == theirs.name
    for a, g in zip(mine.apps, theirs.applications, strict=True):
        assert a.name == g.name
        assert [(x.name, x.type, x.state) for x in a.actors] == \
            [(x.name, x.type, x.state_size) for x in g.actors]
        assert [(c.src, c.dst, c.prod, c.cons, c.tokens) for c in a.channels] == \
            [(c.src, c.dst, c.prod, c.cons, c.initial_tokens) for c in g.channels]
    slots = theirs.platform.slots
    assert [(s.index, s.card) for s in mine.platform.slots] == [(s.index, s.fcr) for s in slots]
    for s, t in zip(mine.platform.slots, slots, strict=True):
        ct = t.core_type
        assert (s.core.model, dict(s.core.modes), s.core.max_sil, s.core.mem,
                s.core.partitionable, s.core.partition_cost) == \
            (ct.model, {m.name: m.monetary for m in ct.modes}, ct.max_sil, ct.mem,
             ct.partitionable, ct.partition_cost)
    assert list(mine.platform.cards) == [f.monetary for f in theirs.platform.fcrs]
    assert dict(mine.wcet.entries) == dict(theirs.wcet.entries)
    assert dict(mine.bounds) == {a: b for a, b in theirs.constraints.period.items()
                                 if b is not None}
    sf, st = mine.safety, theirs.safety
    assert (sf.fault_model, sf.profile, sf.promotion, sf.default_sil, dict(sf.sil)) == \
        (st.fault_model, st.cost_profile, st.allow_promotion, st.default_sil, dict(st.sil))
    for g in theirs.applications:
        for x in g.actors:
            assert sf.required(g.name, x.name) == theirs.required_sil(g.name, x.name)
            assert mine.wcet_key(mine.app(g.name).actor(x.name)) == theirs.wcet_key(g.name, x.name)
    if theirs.cost_model is not None:
        cm = theirs.cost_model
        assert {n: p.multipliers for n, p in cm.profiles.items()} == dict(mine.costs.profiles)
        assert (mine.costs.default, mine.costs.baseline_default, dict(mine.costs.baseline)) == \
            (cm.default_profile, cm.baseline_default, dict(cm.baseline))
    if theirs.catalogue is not None:
        assert [(p.id, p.recurring, p.sils, p.faults, p.output_from) for p in mine.catalogue] == \
            [(p.id, p.recurring_cost_units, frozenset(p.achieves_sil),
              frozenset(p.covers_faults), p.output_from) for p in theirs.catalogue.patterns]


def _same_unfolding(g) -> None:
    channels = [Edge(c.src, c.dst, c.prod, c.cons, c.initial_tokens) for c in g.channels]
    q = repetition(list(g.actor_names), channels)
    h = unfold(g)
    assert q == dict(h.repetition)
    assert Counter((e.src, e.dst, e.tokens) for e in check_unfold(tuple(channels), q)) == \
        Counter((e.src, e.dst, e.tokens) for e in h.edges)


@pytest.mark.parametrize("seed", range(100))
def test_unfolding_agrees_on_random_graphs(seed: int) -> None:
    _same_unfolding(random_sdf(random.Random(seed)))


@pytest.mark.parametrize("path", sorted(PROBLEMS.glob("*.yaml")), ids=lambda p: p.stem)
def test_unfolding_agrees_on_data_graphs(path: Path) -> None:
    for g in load_problem(path).applications:
        _same_unfolding(g)


@pytest.mark.parametrize("problem", ["rasta_patterns", "rasta_fm_both3", "rasta_fm_random_hw",
                                     "rasta_nvp"])
def test_patterns_agree_with_superposition(problem: str) -> None:
    pats = checker(problem).patterns
    sup = superpose(main_problem(problem))
    rng = random.Random(4)
    for s in sup.applications:
        for actor, ids in s.applicable.items():
            assert pats.admissible(s.name, actor) == ids
            assert pats.slot_names(s.name, actor) == {
                n: dict(c.roles) for n, c in s.slots.items() if c.owner == actor}
        for _ in range(40):
            choice = {a: rng.choice(ids) for a, ids in s.applicable.items()}
            act, h = pats.active(s.name, choice), unfold(s.active_graph(choice))
            assert set(act.firings) == set(h.node_names)
            assert Counter((e.src, e.dst, e.tokens) for e in act.edges) == \
                Counter((e.src, e.dst, e.tokens) for e in h.edges)
            assert sorted((p.u, p.v, p.relation) for p in act.pairs) == sorted(
                (p.u, p.v, p.relation) for p in s.active_placements(choice))


RANDOM_PROBLEMS = ["rasta_patterns", "rasta_fm_both3", "rasta_nvp", "jpeg_sdf_mixed",
                   "jpeg_r3_mixed", "rosvall_all"]


@pytest.mark.parametrize("problem", RANDOM_PROBLEMS)
def test_random_designs_agree_with_the_evaluator(problem: str, tmp_path: Path) -> None:
    """On designs that fit the problem, the checker's exact figures equal the
    evaluator's, and it fails exactly the constraints the evaluator says
    are violated."""
    p = main_problem(problem)
    sup = superpose(p) if p.catalogue is not None else None
    evaluator = Evaluator(ExactBackend())
    rng = random.Random(11)
    group_counts = set()
    for i in range(15):
        d = random_design(p, rng, sup)
        e = evaluator.evaluate(p, d, sup)
        d.save(tmp_path / "d.json")
        e.save(tmp_path / "e.json")
        report = checker(problem).check(tmp_path / "d.json", tmp_path / "e.json")
        exact = {a: mp.guaranteed_period(to_plain(g.model))
                 for g in evaluator.models(p, d, sup) for a in g.applications}
        assert report.figures["period"] == exact
        c = e.costs
        assert costs_of(report) == (c.hardware, c.development, c.partitioning, c.patterns,
                                    c.total, c.promotion)
        assert {m["slot"]: (m["used"], m["capacity"]) for m in report.figures["memory"]} == \
            dict(e.memory)
        assert [tuple(r.data["applications"]) for r in report.records_of("period")] == \
            list(e.groups)
        group_counts.add(len(e.groups))
        found = set()
        for r in report.failed():
            assert r.kind in ("period", "memory") and r.data["computed"], r.to_dict()
            assert "evaluation reports" not in r.detail, r.detail
            if r.kind == "period":
                found |= {("period", a) for a, b in r.data["bounds"].items()
                          if b is not None and Fraction(r.data["exact"]) > b}
            else:
                found.add(("memory", f"slot {r.data['slot']}"))
        assert found == {(v.kind, v.subject) for v in e.violations}
    if len(p.applications) > 1:
        assert len(group_counts) > 1, "every design had the same number of groups"


# ---------------------------------------------------------------------------
# Designs that do not fit their problem
# ---------------------------------------------------------------------------
def small_problem(root: Path, *, partitionable: bool = True, promotion: bool = True,
                  cost_model: bool = True, bounds: dict[str, int] | None = None,
                  state: tuple[int, int, int] = (0, 0, 0), catalogue: str | None = None) -> Path:
    """Two applications, ``app1`` (x -> y, y -> x with one token) and
    ``app2`` (z), on one card A (price 100) with two ``big`` cores (modes
    fast 30 and slow 20, SIL 4, memory 100, partitioning at 50) and two
    cards B (price 60) with one ``small`` core each (mode std 10, SIL 2,
    memory 10). All values are illustrative."""
    root.mkdir(parents=True, exist_ok=True)

    def app(name: str, actors: list[tuple[str, str, int]], channels: list[tuple]) -> str:
        ports = {a: [] for a, _, _ in actors}
        chans = []
        for i, (src, dst, tokens) in enumerate(channels):
            ports[src].append(f'<port name="o{i}" type="out" rate="1"/>')
            ports[dst].append(f'<port name="i{i}" type="in" rate="1"/>')
            chans.append(f'<channel name="ch{i}" srcActor="{src}" srcPort="o{i}" '
                         f'dstActor="{dst}" dstPort="i{i}" initialTokens="{tokens}"/>')
        acts = "".join(f'<actor name="{a}" type="{t}">{"".join(ports[a])}</actor>'
                       for a, t, _ in actors)
        props = "".join(f'<actorProperties actor="{a}"><processor type="p" default="true">'
                        f'<memory><stateSize max="{s}"/></memory></processor></actorProperties>'
                        for a, _, s in actors)
        (root / f"{name}.xml").write_text(
            f'<sdf3 type="sdf"><applicationGraph name="{name}"><sdf name="{name}">{acts}'
            f'{"".join(chans)}</sdf><sdfProperties>{props}</sdfProperties></applicationGraph>'
            f'</sdf3>')
        return f"{name}.xml"

    apps = [app("app1", [("x", "tx", state[0]), ("y", "ty", state[1])],
                [("x", "y", 0), ("y", "x", 1)]),
            app("app2", [("z", "tz", state[2])], [])]
    part = "true" if partitionable else "false"
    (root / "platform.xml").write_text(f"""<platform name="small">
  <fcr_template name="A" max_instances="1" monetary="100">
    <processor model="big" count="2" max_sil="4" mem="100" partitionable="{part}"
               partition_cost="50">
      <mode name="fast" monetary="30"/><mode name="slow" monetary="20"/>
    </processor>
  </fcr_template>
  <fcr_template name="B" max_instances="2" monetary="60">
    <processor model="small" count="1" max_sil="2" mem="10"><mode name="std" monetary="10"/>
    </processor>
  </fcr_template>
</platform>""")
    wcet = {"tx": [("big", "fast", 3), ("big", "slow", 5), ("small", "std", 4)],
            "ty": [("big", "fast", 2), ("big", "slow", 3), ("small", "std", 6)],
            "tz": [("big", "fast", 7), ("big", "slow", 9)],
            "voter_tz": [("big", "fast", 1), ("big", "slow", 1)]}
    (root / "wcet.xml").write_text("<WCET_table>" + "".join(
        f'<mapping task_type="{t}">' + "".join(
            f'<wcet processor="{c}" mode="{m}" wcet="{w}"/>' for c, m, w in es) + "</mapping>"
        for t, es in wcet.items()) + "</WCET_table>")
    (root / "safety.xml").write_text(
        f'<safety fault_model="random_hw" cost_profile="p" '
        f'allow_promotion="{"true" if promotion else "false"}"><default sil="0"/>'
        f'<actor name="x" sil="2"/><actor name="z" sil="1"/></safety>')
    (root / "costs.xml").write_text(
        '<cost_model><profile name="p" default="true">' + "".join(
            f'<sil level="{i}" multiplier="{m}"/>' for i, m in enumerate((100, 110, 200, 400, 800)))
        + '</profile><baseline default="100"><task task_type="tx" cost="300"/></baseline>'
          '</cost_model>')
    lines = [f"applications: {apps}", "platform: platform.xml", "wcet: wcet.xml",
             "safety: safety.xml"]
    if cost_model:
        lines.append("cost_model: costs.xml")
    if bounds:
        (root / "bounds.xml").write_text("<designConstraints>" + "".join(
            f'<constraint app_name="{a}" period="{b}"/>' for a, b in bounds.items())
            + "</designConstraints>")
        lines.append("constraints: bounds.xml")
    if catalogue is not None:
        (root / "patterns.yaml").write_text(catalogue)
        lines.append("patterns: patterns.yaml")
    (root / "problem.yaml").write_text("name: test\n" + "\n".join(lines) + "\n")
    return root / "problem.yaml"


def small_design(cores: dict[int, CoreConfig], orders: dict[int, list[str]],
                 patterns: dict[str, PatternChoice] | None = None,
                 scenarios: dict | None = None) -> Design:
    pats = patterns if patterns is not None else {
        a: PatternChoice("none") for a in ("app1.x", "app1.y", "app2.z")}
    return Design(pats, cores, scenarios if scenarios is not None else {"nominal": orders})


PROMOTED = small_design({0: CoreConfig("fast", 2), 1: CoreConfig("slow", 1)},
                        {0: ["app1.x", "app1.y"], 1: ["app2.z"]})
PARTITIONED = small_design({0: CoreConfig("fast", 2, partitioned=True), 1: CoreConfig("slow", 1)},
                           {0: ["app1.x", "app1.y"], 1: ["app2.z"]})
FITS = {"promoted": (PROMOTED, (150, 910, 0, 0, 1060, 100)),
        "partitioned": (PARTITIONED, (150, 810, 50, 0, 1010, 0))}

MISMATCHES = {
    # name: (design, problem options, record kind that rejects it)
    "unknown mode": (small_design({0: CoreConfig("turbo", 2), 1: CoreConfig("slow", 1)},
                                  {0: ["app1.x", "app1.y"], 1: ["app2.z"]}), {}, "core"),
    "slot out of range": (small_design({0: CoreConfig("fast", 2), 9: CoreConfig("slow", 1)},
                                       {0: ["app1.x", "app1.y"], 9: ["app2.z"]}), {}, "core"),
    "SIL above ceiling": (small_design({0: CoreConfig("fast", 2), 2: CoreConfig("std", 3)},
                                       {0: ["app1.x", "app2.z"], 2: ["app1.y"]}), {}, "isolation"),
    "partitioning not offered": (PARTITIONED, {"partitionable": False}, "isolation"),
    "under-provisioned": (small_design({0: CoreConfig("fast", 1), 1: CoreConfig("slow", 1)},
                                       {0: ["app1.x", "app1.y"], 1: ["app2.z"]}), {}, "sil"),
    "promotion forbidden": (PROMOTED, {"promotion": False}, "sil"),
    "forbidden binding": (small_design({0: CoreConfig("fast", 2), 2: CoreConfig("std", 1)},
                                       {0: ["app1.x", "app1.y"], 2: ["app2.z"]}), {}, "wcet"),
    "node missing": (small_design({0: CoreConfig("fast", 2)}, {0: ["app1.x", "app1.y"]}), {},
                     "order"),
    "node extra": (small_design({0: CoreConfig("fast", 2), 1: CoreConfig("slow", 1)},
                                {0: ["app1.x", "app1.y", "app1.w"], 1: ["app2.z"]}), {},
                   "activation"),
    "pattern without catalogue": (small_design(
        {0: CoreConfig("fast", 2), 1: CoreConfig("slow", 1)},
        {0: ["app1.x", "app1.y"], 1: ["app2.z"]},
        patterns={"app1.x": PatternChoice("tmr"), "app1.y": PatternChoice("none"),
                  "app2.z": PatternChoice("none")}), {}, "pattern"),
    "variant": (small_design(
        {0: CoreConfig("fast", 2), 1: CoreConfig("slow", 1)},
        {0: ["app1.x", "app1.y"], 1: ["app2.z"]},
        patterns={"app1.x": PatternChoice("none", "hot"), "app1.y": PatternChoice("none"),
                  "app2.z": PatternChoice("none")}), {}, "pattern"),
    "actor missing": (small_design(
        {0: CoreConfig("fast", 2), 1: CoreConfig("slow", 1)},
        {0: ["app1.x", "app1.y"], 1: ["app2.z"]},
        patterns={"app1.x": PatternChoice("none"), "app2.z": PatternChoice("none")}), {},
        "pattern"),
    "several health scenarios": (small_design(
        {0: CoreConfig("fast", 2), 1: CoreConfig("slow", 1)}, {},
        scenarios={"nominal": {0: ["app1.x", "app1.y"], 1: ["app2.z"]},
                   "degraded": {0: ["app1.x", "app1.y", "app2.z"]}}), {}, "design"),
    "no cost model": (PROMOTED, {"cost_model": False}, "cost"),
}


@pytest.mark.parametrize("case", sorted(FITS))
def test_fitting_small_designs_pass(case: str, tmp_path: Path) -> None:
    design, costs = FITS[case]
    problem = small_problem(tmp_path)
    design.save(tmp_path / "d.json")
    Evaluator(ExactBackend()).evaluate(load_problem(problem), design).save(tmp_path / "e.json")
    report = check(problem, tmp_path / "d.json", tmp_path / "e.json")
    assert report.ok, [r.to_dict() for r in report.failed()]
    assert costs_of(report) == costs
    # app1 alone on fast core 0: 3 + 2; app2 alone on slow core 1: 9
    assert report.figures["period"] == {"app1": 5, "app2": 9}


@pytest.mark.parametrize("case", sorted(MISMATCHES))
def test_evaluator_mismatch_fails_the_matching_record(case: str, tmp_path: Path) -> None:
    design, options, kind = MISMATCHES[case]
    problem = small_problem(tmp_path, **options)
    with pytest.raises(DesignMismatch):
        Evaluator(ExactBackend()).evaluate(load_problem(problem), design)
    design.save(tmp_path / "d.json")
    report = check(problem, tmp_path / "d.json")
    assert_rejected_by(report, kind)


# ---------------------------------------------------------------------------
# Constraints, tolerance, files, command line
# ---------------------------------------------------------------------------
def test_period_bound_is_decided_exactly(tmp_path: Path) -> None:
    PROMOTED.save(tmp_path / "d.json")
    met = check(small_problem(tmp_path / "met", bounds={"app1": 5, "app2": 9}), tmp_path / "d.json")
    assert met.ok
    broken = check(small_problem(tmp_path / "broken", bounds={"app1": 4}), tmp_path / "d.json")
    (r,) = broken.failed()
    assert r.kind == "period" and r.subject == "app1" and "exceeds its bound 4" in r.detail


def test_claimed_period_is_compared_within_six_digits(tmp_path: Path) -> None:
    problem = small_problem(tmp_path)
    PROMOTED.save(tmp_path / "d.json")
    Evaluator(ExactBackend()).evaluate(load_problem(problem), PROMOTED).save(tmp_path / "e.json")
    doc = json.loads((tmp_path / "e.json").read_text())
    doc["period"]["app1"] = 5.00004                  # within 1e-5 of 5, as SDF3 may print it
    assert check(problem, tmp_path / "d.json", write(tmp_path / "e.json", doc)).ok
    doc["period"]["app1"] = 5.0001
    report = check(problem, tmp_path / "d.json", write(tmp_path / "e.json", doc))
    assert [(r.kind, r.subject) for r in report.failed()] == [("period", "app1")]


def test_memory_over_capacity_fails(tmp_path: Path) -> None:
    PROMOTED.save(tmp_path / "d.json")
    report = check(small_problem(tmp_path, state=(60, 50, 5)), tmp_path / "d.json")
    (r,) = report.failed()
    assert (r.kind, r.subject, r.data["used"], r.data["capacity"]) == ("memory", "slot 0", 110, 100)


def test_deadlocking_order_fails(tmp_path: Path) -> None:
    # y before x on one core, while x -> y carries no token
    d = small_design({0: CoreConfig("fast", 2), 1: CoreConfig("slow", 1)},
                     {0: ["app1.y", "app1.x"], 1: ["app2.z"]})
    d.save(tmp_path / "d.json")
    report = check(small_problem(tmp_path), tmp_path / "d.json")
    assert_rejected_by(report, "order")
    assert report.failed("order")[0].data["deadlocked"] == ["app1.x", "app1.y"]


def test_shared_core_couples_applications(tmp_path: Path) -> None:
    d = small_design({0: CoreConfig("fast", 2), 1: CoreConfig("fast", 2)},
                     {0: ["app1.x", "app2.z"], 1: ["app1.y"]})
    d.save(tmp_path / "d.json")
    report = check(small_problem(tmp_path), tmp_path / "d.json")
    assert report.ok
    # core 0 runs x (3) and z (7)
    assert report.figures["period"] == {"app1": 10, "app2": 10}
    assert [r.subject for r in report.records_of("period")] == ["app1+app2"]


MALFORMED_DESIGNS = {
    "duplicate key": '{"format": "safesadf-design", "format": "x"}',
    "not JSON": "{",
    "version": None,
    "bool as SIL": None,
    "unknown key": None,
}


@pytest.mark.parametrize("case", sorted(MALFORMED_DESIGNS))
def test_malformed_design_file_fails_input(case: str, tmp_path: Path) -> None:
    doc = PROMOTED.to_dict()
    if case == "version":
        doc["version"] = 2
    elif case == "bool as SIL":
        doc["cores"][0]["sil"] = True
    elif case == "unknown key":
        doc["extra"] = 1
    text = MALFORMED_DESIGNS[case] or json.dumps(doc)
    (tmp_path / "d.json").write_text(text)
    report = check(small_problem(tmp_path), tmp_path / "d.json")
    assert [(r.kind, r.subject) for r in report.failed()] == [("input", "design")]


def test_malformed_evaluation_and_problem_fail_input(tmp_path: Path) -> None:
    problem = small_problem(tmp_path)
    PROMOTED.save(tmp_path / "d.json")
    write(tmp_path / "e.json", {"format": "safesadf-evaluation", "version": 1})
    report = check(problem, tmp_path / "d.json", tmp_path / "e.json")
    assert ("input", "evaluation") in [(r.kind, r.subject) for r in report.failed()]
    report = check(tmp_path / "missing.yaml", tmp_path / "d.json")
    assert [(r.kind, r.subject) for r in report.failed()] == [("input", "problem")]


def test_design_for_another_problem_fails(tmp_path: Path) -> None:
    d = Design(PROMOTED.patterns, PROMOTED.cores, PROMOTED.scenarios, problem="other")
    d.save(tmp_path / "d.json")
    assert_rejected_by(check(small_problem(tmp_path), tmp_path / "d.json"), "design")


def test_command_line(tmp_path: Path, capsys) -> None:
    problem = PROBLEMS / "rasta_fm_both3.yaml"
    design = DESIGNS / "f_both3.design.json"
    assert check_main(["--problem", str(problem), "--design", str(design),
                       "--json-report", str(tmp_path / "log.json")]) == 0
    out = capsys.readouterr().out
    assert "period c_rasta: 1130" in out and "check OK" in out
    log = json.loads((tmp_path / "log.json").read_text())
    assert (log["format"], log["version"], log["ok"], log["failed"]) == ("safesadf-check", 1,
                                                                          True, 0)
    assert log["figures"]["period"]["c_rasta"] == {"exact": "1130", "value": 1130.0}
    assert all({"kind", "ok", "subject", "detail"} <= set(r) for r in log["checks"])

    doc = json.loads(design.read_text())
    doc["cores"][0]["sil"] = 0
    write(tmp_path / "bad.json", doc)
    assert check_main(["--problem", str(problem), "--design", str(tmp_path / "bad.json"),
                       "--quiet"]) == 1
    assert "check FAILED" in capsys.readouterr().out


def test_command_line_runs_as_a_module() -> None:
    out = subprocess.run([sys.executable, "-m", "safesadf.check",
                          "--problem", str(PROBLEMS / "rasta_nvp.yaml"),
                          "--design", str(DESIGNS / "v_nvp.design.json"), "--quiet"],
                         capture_output=True, text=True)
    assert out.returncode == 0 and "check OK" in out.stdout


# ---------------------------------------------------------------------------
# The voter rule (docs/design.md#independent-checker)
# ---------------------------------------------------------------------------
VOTER_CATALOGUE = """patterns:
  - id: none
    achieves_sil: [0, 1, 2]
    covers_faults: [random_hw]
  - id: nvp
    components:
      - {role: v2}
      - {role: v3}
      - {role: voter, wcet_type: "voter_<owner>"}
    edges:
      - {from: owner, to: voter}
      - {from: v2, to: voter}
      - {from: v3, to: voter}
    input_fanout: [v2, v3]
    output_from: voter
    achieves_sil: [0, 1, 2]
    covers_faults: [random_hw]
"""


def test_every_channel_leaving_an_explicit_voter_owner_leaves_the_voter(tmp_path: Path) -> None:
    """app2's actor z gets a self-loop through its state; under a pattern with
    an explicit voter, the loop and its copies to the other versions all
    carry the voted value."""
    problem = small_problem(tmp_path, catalogue=VOTER_CATALOGUE)
    xml = (tmp_path / "app2.xml").read_text()
    xml = xml.replace('<actor name="z" type="tz">',
                      '<actor name="z" type="tz"><port name="si" type="in" rate="1"/>'
                      '<port name="so" type="out" rate="1"/>')
    xml = xml.replace("</sdf>", '<channel name="s" srcActor="z" srcPort="so" dstActor="z" '
                                'dstPort="si" initialTokens="1"/></sdf>')
    (tmp_path / "app2.xml").write_text(xml)
    pats = Patterns(read_problem(problem))
    assert pats.admissible("app2", "z") == ("none", "nvp")
    act = pats.active("app2", {"z": "nvp"})
    voter = pats.node("app2", "z", "nvp", "voter")
    v2, v3 = (pats.node("app2", "z", "nvp", r) for r in ("v2", "v3"))
    assert voter == slot_name("z", 2)
    loops = {(c.src, c.dst) for c in act.channels if c.tokens == 1}
    assert loops == {(voter, "z"), (voter, v2), (voter, v3)}

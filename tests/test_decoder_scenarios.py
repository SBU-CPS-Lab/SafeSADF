"""Decoder and search over applications with scenarios of their own
(docs/design.md#genome-of-an-application-with-scenarios).

Exit test: seeded random genomes on the case study and on a problem around
SDF3's ``mp3decoder`` decode deterministically, and the independent checker
accepts every decoded design; a short search on the case study completes and
its reported designs pass the checker. ``SAFESADF_DECODER_GENOMES`` (default
10,000) sets the genomes of the case study and ``SAFESADF_MP3_GENOMES``
(default 200; its designs have 1,661 nodes) those of the mp3decoder problem.
``SAFESADF_TEST_WORKERS`` sets the number of processes (default: one per
CPU, at most 8); genome ``i`` depends on ``i`` alone, so the result does not
depend on it.

The other tests check:

* the layout: one gene per node of the union of the scenario graphs;
* the meaning of each gene, by recomputing bindings and static orders from
  the genome with the checker's own structure of the active graphs;
* the evaluator against the checker on decoded designs;
* scenarios that order two nodes in opposite ways;
* names of scenarios and copies that are the same in every scenario;
* variants that can be placed in each scenario but not in all together;
* that decoding gives the same designs in other processes;
* what still refuses such applications.

The mp3decoder problem is generated from the file in ``third_party/sdf3/src``
in a temporary directory; nothing of it is copied into the repository. Its
execution times are those of the file, a key per actor and scenario. Its
platform, its SILs and the times of the pattern components (fixed fractions of
the owner's) are illustrative, and so are all values of the small models.
"""
from __future__ import annotations

import heapq
import os
import random
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from functools import cache
from pathlib import Path

import pytest

from randdesigns import ExactBackend
from safesadf.check.checker import Checker, Report
from safesadf.check.inputs import read_problem
from safesadf.check.structure import Patterns
from safesadf.cli import main
from safesadf.decode import Decoder, key_index
from safesadf.design import split_node
from safesadf.evaluate.analysis import analyse
from safesadf.evaluate.evaluator import Evaluator
from safesadf.model import InputError, load_problem, read_fsmsadf
from safesadf.patterns import relation_holds
from safesadf.patterns.superpose import mode_keys
from safesadf.search import Settings, run
from safesadf.search.exhaustive import enumerate_designs

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
CASE = DATA / "case_study" / "case_study.yaml"
TESTBENCH = ROOT / "third_party" / "sdf3" / "src" / "sdf3" / "fsmsadf" / "testbench"
MP3 = TESTBENCH / "analysis" / "mp3decoder.xml"
SUSAN = TESTBENCH / "analysis" / "fsmsadf-susan.xml"

GENOMES = {"case_study": int(os.environ.get("SAFESADF_DECODER_GENOMES", "10000")),
           "mp3decoder": int(os.environ.get("SAFESADF_MP3_GENOMES", "200"))}
WORKERS = int(os.environ.get("SAFESADF_TEST_WORKERS", min(8, os.process_cpu_count() or 1)))
COMPARED = {"case_study": 50, "mp3decoder": 20}     # every how many genomes to evaluate


# ---------------------------------------------------------------------------
# Problems
# ---------------------------------------------------------------------------
def core(model: str) -> str:
    return (f'<processor model="{model}" count="1" max_sil="4" mem="1000000">'
            f'<mode name="default" monetary="5"/></processor>')


def write_problem(where: Path, name: str, application: str, times: dict[str, object],
                  cards: dict[str, tuple[str, int]], safety: str = "",
                  patterns: bool = True) -> Path:
    """The files of a problem with one application. ``times`` maps a WCET key
    to its time on every core type or to a time per core type; ``cards`` maps
    a card template to its core type and its number of instances."""
    (where / "app.xml").write_text(application)
    rows = []
    for key, t in times.items():
        per = t if isinstance(t, dict) else {"default": t}
        rows.append(f'<mapping task_type="{key}">' + "".join(
            f'<wcet processor="{ct}" mode="default" wcet="{v}"/>' for ct, v in per.items())
            + "</mapping>")
    (where / "WCETs.xml").write_text(f"<WCET_table>{''.join(rows)}</WCET_table>")
    (where / "platform.xml").write_text(f'<platform name="{name}">' + "".join(
        f'<fcr_template name="{c}" max_instances="{n}" monetary="10">{core(ct)}</fcr_template>'
        for c, (ct, n) in cards.items()) + "</platform>")
    (where / "safety.xml").write_text(f'<safety fault_model="random_hw" fault_unit="fcr">'
                                      f'<default sil="0" loss="fail_safe"/>{safety}</safety>')
    path = where / "problem.yaml"
    path.write_text(f"name: {name}\napplications: [app.xml]\nplatform: platform.xml\n"
                    f"wcet: WCETs.xml\nsafety: safety.xml\n"
                    + (f"patterns: {DATA}/patterns_modes.yaml\n" if patterns else "")
                    + f"cost_model: {DATA}/cost_model.xml\n")
    return path


def component_times(key: str, time: int) -> dict[str, int]:
    """Illustrative times of the pattern components of an actor."""
    return {f"detector_{key}": max(1, time // 10), f"voter_{key}": max(1, time // 10),
            f"checker_{key}": max(1, time // 2), f"standby_{key}": max(1, time // 5),
            f"takeover_{key}": 2 * time}


def mp3_problem(where: Path) -> Path:
    """SDF3's mp3decoder on four single-core cards, ``Huffman`` and
    ``WriteBack`` at SIL 2, all other actors at SIL 0 without a pattern."""
    if not MP3.exists():
        pytest.skip(f"{MP3} is missing: build SDF3 with tools/build_sdf3.sh")
    root = ET.parse(MP3).getroot()
    for e in root.iter():
        e.tag = e.tag.rpartition("}")[2]
    # the times differ between scenarios: a task type per actor and scenario
    scenarios = read_fsmsadf(MP3).scenarios
    of_graph = {s.graph: s.name for s in scenarios}
    assert len(of_graph) == len(scenarios)
    for g in root.iter("scenariograph"):
        for a in g.findall("actor"):
            a.set("type", f"{a.get('name')}_{of_graph[g.get('name')]}")
    times: dict[str, int] = {}
    for s in scenarios:
        for a in s.actors:
            key = f"{a.name}_{s.name}"
            times[key] = a.exec_time
            if a.name in ("Huffman", "WriteBack"):
                times.update(component_times(key, a.exec_time))
    return write_problem(where, "mp3decoder", ET.tostring(root, encoding="unicode"), times,
                         {"io": ("core", 1), "channel": ("core", 3)},
                         '<actor name="Huffman" sil="2"/><actor name="WriteBack" sil="2"/>')


Graph = tuple[dict[str, str], list[tuple[str, str, str, int, int]]]


def fsmsadf(name: str, graphs: dict[str, Graph]) -> str:
    """An FSM-SADF file in which every scenario may follow every other.
    ``graphs`` gives, per scenario, the actors with their types and the
    channels ``(name, source, destination, production, consumption)``."""
    parts, scenarios, states = [], [], []
    for s, (actors, channels) in graphs.items():
        ports: dict[str, str] = dict.fromkeys(actors, "")
        for c, u, v, p, q in channels:
            ports[u] += f'<port name="{c}_o" type="out" rate="{p}"/>'
            ports[v] += f'<port name="{c}_i" type="in" rate="{q}"/>'
        parts.append(f'<scenariograph name="g_{s}">' + "".join(
            f'<actor name="{a}" type="{t}">{ports[a]}</actor>' for a, t in actors.items())
            + "".join(f'<channel name="{c}" srcActor="{u}" srcPort="{c}_o" dstActor="{v}" '
                      f'dstPort="{c}_i"/>' for c, u, v, _, _ in channels) + "</scenariograph>")
        scenarios.append(f'<scenario name="{s}" graph="g_{s}"/>')
        states.append(f'<state name="{s}" scenario="{s}">' + "".join(
            f'<transition destination="{d}"/>' for d in graphs) + "</state>")
    return (f'<sdf3 type="fsmsadf"><applicationGraph name="{name}"><fsmsadf>{"".join(parts)}'
            f'</fsmsadf><fsmsadfProperties><scenarios>{"".join(scenarios)}</scenarios>'
            f'</fsmsadfProperties><fsm initialstate="{next(iter(graphs))}">{"".join(states)}'
            f'</fsm></applicationGraph></sdf3>')


@pytest.fixture(scope="module")
def problems(tmp_path_factory) -> dict[str, Path]:
    return {"case_study": CASE, "mp3decoder": mp3_problem(tmp_path_factory.mktemp("mp3"))}


@cache
def instance(path: Path) -> tuple[Decoder, Checker]:
    return Decoder(load_problem(path)), Checker(path)


def genome(name: str, size: int, i: int) -> list[float]:
    """Genome ``i``: all zeros, ones and halves, then uniform random ones."""
    if i < 3:
        return [(0.0, 1.0, 0.5)[i]] * size
    rng = random.Random(f"scenarios:{name}:{i}")
    return [rng.random() for _ in range(size)]


# ---------------------------------------------------------------------------
# Exit test
# ---------------------------------------------------------------------------
BOUNDED = ("period", "mode_period", "latency", "memory")


def unexpected(report: Report) -> list[str]:
    """Failed records other than a bound that the design exceeds."""
    return [f"{r.kind} {r.subject}: {r.detail}" for r in report.failed()
            if not (r.kind in BOUNDED and r.data.get("computed") is True)]


def judge(job: tuple[str, Path, int]) -> tuple[list[str], set[tuple[str, str, str]], bool, int]:
    """Decode genome ``i`` twice and check the design; every
    ``COMPARED[name]``-th design is evaluated too, and the checker recomputes
    the evaluation's figures. Returns what is wrong, the alleles chosen,
    whether every bound holds, and the number of scenarios."""
    name, path, i = job
    decoder, checker = instance(path)
    x = genome(name, decoder.layout.size, i)
    decoded = decoder.decode(x)
    design = decoded.design
    wrong = [f"decoder: {v}" for v in decoded.violations]
    if decoder.decode(x).design.to_json() != design.to_json():
        wrong.append("a second decoding gives another design")
    with tempfile.TemporaryDirectory(prefix="safesadf-test-") as tmp:
        design.save(Path(tmp) / "design.json")
        evaluation = None
        if i % COMPARED[name] == 0:
            evaluation = Path(tmp) / "evaluation.json"
            found = analyse(decoder.problem, design, ExactBackend(), decoder.superposition,
                            with_risk=decoder.problem.safety.risk is not None)
            found.save(evaluation)
        report = checker.check(Path(tmp) / "design.json", evaluation)
        if evaluation is not None and found.feasible != report.ok:
            wrong.append(f"the evaluation finds {found.violations}, the checker "
                         f"{[r.detail for r in report.failed()]}")
    wrong += unexpected(report)
    if not report.records_of("period") or \
            not all(r.data.get("computed") is True for r in report.records_of("period")):
        wrong.append("no exact period")
    return ([f"genome {i}: {w}" for w in wrong],
            {(a, c.pattern, c.variant) for a, c in design.patterns.items()}, report.ok,
            len(design.scenarios))


@pytest.mark.parametrize("name", sorted(GENOMES))
def test_random_genomes_decode_to_designs_that_pass_the_checker(problems, name: str) -> None:
    path = problems[name]
    count = GENOMES[name] + 3
    chosen: set[tuple[str, str, str]] = set()
    within = done = 0
    sizes: Counter[int] = Counter()
    began = time.monotonic()
    with ProcessPoolExecutor(WORKERS) as pool:
        results = pool.map(judge, ((name, path, i) for i in range(count)),
                           chunksize=max(1, min(50, count // (8 * WORKERS))))
        for wrong, alleles, ok, scenarios in results:
            if wrong:
                pool.shutdown(wait=False, cancel_futures=True)
            assert not wrong, wrong
            chosen |= alleles
            within += ok
            done += 1
            sizes[scenarios] += 1
            if done % 500 == 0:
                print(f"{name}: {done} of {count} genomes, {time.monotonic() - began:.0f} s",
                      flush=True)
    print(f"{name}: {done} designs pass, {within} within every bound; designs per number of "
          f"scenarios {dict(sorted(sizes.items()))}; {time.monotonic() - began:.0f} s")
    assert done == count
    if name == "mp3decoder":
        assert within == count                      # no bound is set, memory is ample
    # every allele of every actor was decoded at least once
    decoder, _ = instance(path)
    assert chosen == {(a, c.pattern, c.variant) for a, options in decoder.layout.alleles().items()
                      for c in options}


@pytest.mark.sdf3
def test_a_short_search_on_the_case_study(tmp_path: Path, capsys) -> None:
    out = tmp_path / "run"
    status = main(["search", str(CASE), "--out", str(out), "--evaluations", "240",
                   "--pop-size", "24", "--workers", str(WORKERS)])
    assert status == 0                              # every reported design passes the checker
    assert "pass the checker" in capsys.readouterr().out
    reports = sorted((out / "front").glob("*.check.json"))
    assert reports
    checker = Checker(CASE)
    for r in reports:
        stem = r.name.removesuffix(".check.json")
        assert checker.check(out / "front" / f"{stem}.design.json").ok


def test_the_search_optimises_the_guaranteed_period(tmp_path: Path) -> None:
    """The period objective is the exact period that the checker guarantees
    over every sequence of application and health scenarios."""
    r = run(CASE, Settings(evaluations=60, pop_size=20, seed=3), out=tmp_path / "run",
            backend=ExactBackend)
    assert r.front and r.checked
    checker = Checker(CASE)
    for m in r.front:
        m.design.save(tmp_path / "d.json")
        exact = checker.check(tmp_path / "d.json").figures["period"]
        assert dict(zip(r.settings.objectives, m.objectives))["period"] == \
            pytest.approx(float(max(exact.values())), rel=1e-9)


# ---------------------------------------------------------------------------
# Layout
# ---------------------------------------------------------------------------
def test_the_case_study_has_one_genome_for_both_scenarios() -> None:
    decoder, _ = instance(CASE)
    layout = decoder.layout
    node = {n.name: n for n in layout.nodes}
    # Avoid and Stab with TMR (three components), Nav, Log, Shar and Video
    assert len(node) == len(layout.nodes) == 12
    assert set(layout.graphs) == {("uav", "lo"), ("uav", "hi"), ("video", None)}
    assert node["uav.Stab"].scenarios == ("lo", "hi")
    assert node["uav.Stab"].keys == ("Stab_LO", "Stab_HI")
    assert node["uav.Stab_c2"].keys == ("voter_Stab_LO", "voter_Stab_HI")
    assert node["uav.Avoid_c0"].scenarios == ("lo",)
    assert node["video.Video"].scenarios == (None,) and node["video.Video"].keys == ("Video",)


def test_the_genes_of_a_copy_serve_every_scenario_in_which_it_fires(problems) -> None:
    decoder, _ = instance(problems["mp3decoder"])
    layout = decoder.layout
    app = decoder.problem.applications[0]
    firings = {s: app.graph(s).repetition_vector() for s in app.scenarios}
    copies: dict[str, int] = Counter(n.parent for n in layout.nodes)
    for a in app.actor_names:
        # one gene per copy, up to the largest count over the scenarios
        assert copies[a] == max(q.get(a, 0) for q in firings.values()), a
    assert sum(copies[a] for a in app.actor_names) == 1661
    for n in layout.nodes:
        owner = split_node(n.owner)[1]
        assert n.scenarios == tuple(s for s in app.scenarios if firings[s].get(owner, 0) > n.copy)
        assert len(n.keys) == len(n.scenarios)
    assert len({n.name for n in layout.nodes}) == len(layout.nodes)
    # some counts do differ between the scenarios
    assert any(len({q[a] for q in firings.values() if a in q}) > 1 for a in app.actor_names)


# ---------------------------------------------------------------------------
# Meaning of the genes, recomputed with the checker's structure
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("name, count", [("case_study", 60), ("mp3decoder", 3)])
def test_bindings_and_orders_follow_the_documented_rules(problems, name: str, count: int) -> None:
    path = problems[name]
    decoder, _ = instance(path)
    problem, layout, slots = decoder.problem, decoder.layout, decoder.problem.platform.slots
    theirs = read_problem(path)
    patterns = Patterns(theirs)
    names = [n.name for n in layout.nodes]
    position = {n: i for i, n in enumerate(names)}
    blocks = layout.blocks
    assert not layout.modes and problem.safety.allow_promotion
    for i in range(3, 3 + count):
        x = genome(f"rules:{name}", layout.size, i)
        design = decoder.decode(x).design
        choice: dict[str, dict[str, str]] = {}
        allele = dict(layout.fixed)
        for g, k in zip(layout.patterns, x[blocks["pattern"]]):
            allele[g.actor] = g.options[key_index(k, len(g.options))]
        assert dict(design.patterns) == allele
        for a, c in allele.items():
            choice.setdefault(split_node(a)[0], {})[split_node(a)[1]] = c.pattern
        active = {(app.name, s): patterns.active(app.name, {a.name: choice[app.name][a.name]
                                                            for a in g.actors}, s)
                  for app in theirs.apps for s, g in app.graphs}

        # bindings: the keys and relations of every scenario that has the copy
        keys: dict[str, set[str]] = {}
        partners: dict[str, set[tuple[str, str]]] = {}
        for (app, s), act in active.items():
            for f in act.firings.values():
                q = f"{app}.{f.name}"
                c = allele[f"{app}.{f.node.owner}"]
                keys.setdefault(q, set()).update(mode_keys(
                    problem, app, f.node.owner, problem.catalogue.pattern(c.pattern), c.variant,
                    s)[f.node.role])
            for pair in act.pairs:
                for k in range(act.repetition[pair.owner]):
                    u, v = (f"{app}.{act.copy_name(n, k)}" for n in (pair.u, pair.v))
                    partners.setdefault(u, set()).add((v, pair.relation))
                    partners.setdefault(v, set()).add((u, pair.relation))
        placed: dict[str, int] = {}

        def fits(n: str, slot, others: dict[str, int]) -> bool:
            ct = slot.core_type
            return ct.max_sil >= layout.nodes[position[n]].required \
                and all(problem.wcet.get(k, ct.model, "default") is not None for k in keys[n]) \
                and all(relation_holds(r, slot, slots[others[v]])
                        for v, r in partners.get(n, ()) if v in others)

        def extends(rest: list[str], others: dict[str, int]) -> bool:
            return not rest or any(extends(rest[1:], {**others, rest[0]: s.index})
                                   for s in slots if fits(rest[0], s, others))

        groups: dict[int, list[str]] = {}
        for n in layout.nodes:
            if n.name in keys:
                groups.setdefault(n.group, []).append(n.name)
        binding = dict(zip(names, x[blocks["binding"]]))
        for members in groups.values():
            near = {v: placed[v] for m in members for v, _ in partners.get(m, ()) if v in placed}
            for pos, n in enumerate(members):
                found = [s.index for s in slots if fits(n, s, near)]
                found = [s for s in found
                         if extends(members[pos + 1:], {**near, n: s})] or found
                near[n] = placed[n] = found[key_index(binding[n], len(found))]
        got = dict(design.idle_binding)
        for s in design.scenarios:
            for n, slot in design.binding(s).items():
                assert got.setdefault(n, slot) == slot       # one slot in every scenario
        assert got == placed

        # orders: a list schedule per combination, restricted to what fires
        priority = dict(zip(names, x[blocks["priority"]]))
        with_scenarios = [a.name for a in problem.applications if (a.name, None) not in active]
        base: dict[tuple[str, ...], list[str]] = {}
        for scenario, orders in design.scenarios.items():
            combo = tuple(scenario.split("__")[1:])
            if combo not in base:
                chosen = dict(zip(with_scenarios, combo, strict=True))
                here = {a.name: active[(a.name, chosen.get(a.name))]
                        for a in problem.applications}
                waiting = {f"{a}.{f}": 0 for a, act in here.items() for f in act.firings}
                after: dict[str, list[str]] = {n: [] for n in waiting}
                for a, act in here.items():
                    for e in act.edges:
                        if e.tokens == 0:
                            after[f"{a}.{e.src}"].append(f"{a}.{e.dst}")
                            waiting[f"{a}.{e.dst}"] += 1
                ready = [(priority[n], position[n], n) for n, k in waiting.items() if not k]
                heapq.heapify(ready)
                base[combo] = []
                while ready:
                    *_, n = heapq.heappop(ready)
                    base[combo].append(n)
                    for v in after[n]:
                        waiting[v] -= 1
                        if not waiting[v]:
                            heapq.heappush(ready, (priority[v], position[v], v))
            fires = {n for order in orders.values() for n in order}
            want: dict[int, list[str]] = {}
            for n in base[combo]:
                if n in fires:
                    want.setdefault(placed[n], []).append(n)
            assert {s: list(o) for s, o in orders.items()} == want


DIGEST_SCRIPT = """
import hashlib, random, sys
from safesadf.decode import Decoder
from safesadf.model import load_problem
for count, path in zip(sys.argv[1::2], sys.argv[2::2]):
    decoder = Decoder(load_problem(path))
    rng = random.Random("hashseed")
    h = hashlib.sha256()
    for _ in range(int(count)):
        g = [rng.random() for _ in range(decoder.layout.size)]
        h.update(decoder.decode(g).design.to_json().encode())
    print(h.hexdigest())
"""


def test_decoding_is_the_same_in_other_processes(problems) -> None:
    args = ["200", str(problems["case_study"]), "5", str(problems["mp3decoder"])]
    started = [subprocess.Popen([sys.executable, "-c", DIGEST_SCRIPT, *args], text=True,
                                stdout=subprocess.PIPE, env={**os.environ, "PYTHONHASHSEED": s})
               for s in ("0", "4242")]
    found = [p.communicate(timeout=100)[0] for p in started]
    assert all(p.returncode == 0 for p in started)
    assert found[0] == found[1] and len(found[0].split()) == 2


# ---------------------------------------------------------------------------
# Scenarios that order the same nodes in opposite ways
# ---------------------------------------------------------------------------
def opposite(where: Path) -> Path:
    actors = {"s": "S", "a": "A", "b": "B"}
    return write_problem(where, "opposite", fsmsadf("app", {
        "x": (actors, [("sa", "s", "a", 1, 1), ("ab", "a", "b", 1, 1)]),
        "y": (actors, [("sb", "s", "b", 1, 1), ("ba", "b", "a", 1, 1)])}),
        {"S": 1, "A": 2, "B": 3}, {"card": ("core", 2)}, patterns=False)


def test_each_scenario_gets_an_order_of_its_own(tmp_path: Path) -> None:
    """``a`` precedes ``b`` in x and follows it in y, so no single order over
    the union of the graphs exists; each scenario has its own order from the
    same priority genes, and the binding is shared."""
    path = opposite(tmp_path)
    decoder, checker = instance(path)
    seen = set()
    for i in range(43):
        design = decoder.decode(genome("opposite", decoder.layout.size, i)).design
        design.save(tmp_path / "d.json")
        assert checker.check(tmp_path / "d.json").ok
        assert design.binding("nominal__x") == design.binding("nominal__y")
        if len(design.cores) == 1:
            ((slot, x),), ((_, y),) = (tuple(design.scenarios[f"nominal__{s}"].items())
                                       for s in "xy")
            assert list(x) == ["app.s", "app.a", "app.b"]
            assert list(y) == ["app.s", "app.b", "app.a"]
            seen.add(slot)
    assert seen


def test_a_cycle_within_a_scenario_is_an_input_error(tmp_path: Path) -> None:
    actors = {"a": "A", "b": "B"}
    path = write_problem(tmp_path, "cycle", fsmsadf("app", {
        "x": (actors, [("ab", "a", "b", 1, 1)]),
        "y": (actors, [("ab", "a", "b", 1, 1), ("ba", "b", "a", 1, 1)])}),
        {"A": 2, "B": 3}, {"card": ("core", 2)}, patterns=False)
    with pytest.raises(InputError, match="graph of scenario 'y' has a cycle"):
        Decoder(load_problem(path))


# ---------------------------------------------------------------------------
# Names that are the same in every scenario
# ---------------------------------------------------------------------------
def rates(where: Path) -> Path:
    """``b`` fires twice in x and once in y."""
    actors = {"a": "A", "b": "B"}
    return write_problem(where, "rates", fsmsadf("app", {
        "x": (actors, [("ab", "a", "b", 2, 1)]), "y": (actors, [("ab", "a", "b", 1, 1)])}),
        {"A": 2, "B": 3, "detector_B": 1, "standby_B": 1, "takeover_B": 6, "checker_B": 2},
        {"card": ("core", 3)}, '<actor name="b" sil="2"/>')


def test_a_copy_has_one_name_in_every_scenario(tmp_path: Path) -> None:
    path = rates(tmp_path)
    decoder, checker = instance(path)
    names = [n.node for n in decoder.layout.nodes]
    assert names[:3] == ["a", "b__0", "b_c0__0"] and "b" not in names and "b_c0" not in names
    node = {n.node: n for n in decoder.layout.nodes}
    assert node["b__0"].scenarios == ("x", "y") and node["b__1"].scenarios == ("x",)
    for i in range(60):
        design = decoder.decode(genome("rates", decoder.layout.size, i)).design
        found = analyse(decoder.problem, design, ExactBackend(), decoder.superposition,
                        with_risk=False)
        design.save(tmp_path / "d.json")
        found.save(tmp_path / "e.json")
        report = checker.check(tmp_path / "d.json", tmp_path / "e.json")
        assert report.ok, [r.detail for r in report.failed()]
        # every copy of the union is bound, and priced, once
        chosen = {a: c.pattern for a, c in design.patterns.items()}
        active = [n for n in decoder.layout.nodes if n.active(chosen)]
        bound = dict(design.idle_binding)
        for s in design.scenarios:
            bound.update(design.binding(s))
        assert set(bound) == {n.name for n in active}


def test_susan_pays_for_a_copy_once(tmp_path: Path) -> None:
    """In SDF3's susan model ``susan_thin`` fires twice in one scenario and
    once in the other: 14 copies in all."""
    if not SUSAN.exists():
        pytest.skip(f"{SUSAN} is missing: build SDF3 with tools/build_sdf3.sh")
    times: dict[str, int] = {}
    for s in read_fsmsadf(SUSAN).scenarios:
        for a in s.actors:
            times[a.name] = max(times.get(a.name, 0), a.exec_time)
    path = write_problem(tmp_path, "susan", SUSAN.read_text(), times, {"card": ("core", 2)},
                         patterns=False)
    decoder, checker = instance(path)
    names = {n.node for n in decoder.layout.nodes}
    assert len(names) == 14 and {"susan_thin__0", "susan_thin__1"} <= names
    design = decoder.decode([0.0] * decoder.layout.size).design
    found = analyse(decoder.problem, design, ExactBackend(), latency=False, with_risk=False)
    assert found.costs.development == sum(n.baseline for n in decoder.layout.nodes)
    design.save(tmp_path / "d.json")
    found.save(tmp_path / "e.json")
    assert checker.check(tmp_path / "d.json", tmp_path / "e.json").ok


def test_scenarios_are_named_by_health_mode_first(tmp_path: Path) -> None:
    """Also when no fault leaves the application running, so that nominal is
    the only health mode."""
    decoder, _ = instance(opposite(tmp_path))
    design = decoder.decode([0.5] * decoder.layout.size).design
    assert list(design.scenarios) == ["nominal__x", "nominal__y"]


# ---------------------------------------------------------------------------
# One binding for all scenarios
# ---------------------------------------------------------------------------
def test_a_variant_needs_one_placement_for_all_scenarios(tmp_path: Path) -> None:
    """The warm spare can idle only on type p in x and only on type q in y:
    each scenario alone can place it, the shared binding cannot. A node
    without a common core type is an input error."""
    def files(where: Path, standby: dict[str, dict[str, int]],
              b: dict[str, dict[str, int]]) -> Path:
        where.mkdir()
        both = {"p": 5, "q": 5}
        times: dict[str, object] = {"A": both}
        for s in "xy":
            times[f"B{s}"] = b[s]
            times.update({f"detector_B{s}": both, f"takeover_B{s}": both,
                          f"standby_B{s}": standby[s]})
        return write_problem(where, "shared", fsmsadf("app", {
            s: ({"a": "A", "b": f"B{s}"}, [("ab", "a", "b", 1, 1)]) for s in "xy"}), times,
            {"one": ("p", 3), "two": ("q", 3)}, '<actor name="b" sil="2"/>')

    both = {"p": 5, "q": 5}
    ok = files(tmp_path / "ok", {"x": both, "y": both}, {"x": both, "y": both})
    split = files(tmp_path / "split", {"x": {"p": 5}, "y": {"q": 5}}, {"x": both, "y": both})
    variants = [[c.variant for c in Decoder(load_problem(p)).layout.alleles()["app.b"]
                 if c.pattern == "duplex_standby"] for p in (ok, split)]
    assert variants == [["hot", "warm", "cold"], ["hot", "cold"]]
    notes = Decoder(load_problem(split)).layout.notes
    assert any("variant 'warm'" in n and "standby_Bx" in n and "standby_By" in n for n in notes)
    decoder, checker = instance(split)
    for i in range(40):
        decoder.decode(genome("split", decoder.layout.size, i)).design.save(tmp_path / "d.json")
        assert checker.check(tmp_path / "d.json").ok
    apart = files(tmp_path / "apart", {"x": both, "y": both}, {"x": {"p": 5}, "y": {"q": 5}})
    with pytest.raises(InputError):
        Decoder(load_problem(apart))


# ---------------------------------------------------------------------------
# What still handles SDF applications only
# ---------------------------------------------------------------------------
def test_static_evaluation_and_enumeration_refuse_scenarios() -> None:
    decoder, _ = instance(CASE)
    design = decoder.decode([0.5] * decoder.layout.size).design
    with pytest.raises(InputError, match="static evaluator handles SDF applications only"):
        Evaluator(ExactBackend()).evaluate(decoder.problem, design, decoder.superposition)
    with pytest.raises(InputError, match="exhaustive enumeration handles SDF applications only"):
        next(enumerate_designs(decoder))

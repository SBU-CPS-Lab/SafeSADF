#!/usr/bin/env python3
"""Generate a random application graph and the problem around it, from a seed.

Usage:  generate_graph.py --actors N --seed S --out DIR [options]

DIR (empty or absent) receives a problem that `safesadf search` reads as it
is: the graph in SDF3's XML format (SDF, or FSM-SADF with --scenarios), its
WCET table, safety specification and constraints, copies of the platform, the
cost model and the two pattern catalogues, the problem files static.yaml and
modes.yaml, and generator.json with every parameter and the seed.

The same parameters give the same files, byte for byte: the only source of
randomness is Python's Random.random(), whose sequence for a seed is stable
across versions.

Every execution time, SIL and time bound written here is illustrative: it is
drawn or derived by this script, not measured (docs/design.md#generated-graphs).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import shutil
import sys
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from fractions import Fraction
from math import ceil, gcd
from pathlib import Path

from safesadf.model.catalogue import load_catalogue

DATA = Path(__file__).resolve().parents[1] / "data"
FORMAT = "safesadf-generated-graph"
VERSION = 1
FAULT_MODELS = ("random_hw", "systematic_sw", "both")
LOSS_REACTIONS = ("fail_safe", "drop", "recover")

#: Execution time of a pattern component relative to its owner, by the prefix
#: of its WCET key: the ratios of the protected actor of the reference chain
#: (data/library/WCETs.xml). Illustrative. A replica has the owner's own key.
COMPONENT_FACTORS = {
    "detector_": Fraction(2, 10), "standby_": Fraction(3, 10), "takeover_": Fraction(25, 10),
    "checker_": Fraction(3, 10), "voter_": Fraction(2, 10), "alternate_": Fraction(12, 10),
    "acceptance_": Fraction(2, 10), "recovery_": Fraction(16, 10), "selector_": Fraction(1, 10),
    "fallback_": Fraction(4, 10), "fallback_takeover_": Fraction(6, 10),
    "executive_": Fraction(2, 10),
}


@dataclass(frozen=True)
class Parameters:
    """What a generated problem depends on, besides the copied input files."""
    actors: int
    seed: int
    mean_degree: float = 3.0       # channels at an actor on average, both ends counted
    max_degree: int = 5            # channels at an actor at most
    max_repetition: int = 1        # repetition counts drawn from 1..max_repetition
    scenarios: int = 0             # 0: an SDF graph; k >= 2: k application scenarios
    time_min: int = 10             # nominal execution times drawn from time_min..time_max
    time_max: int = 100
    sil3: float = 0.25             # share of the actors that require SIL 3
    sil2: float = 0.25             # share that require SIL 2; the others require SIL 1
    fault_model: str = "random_hw"
    loss: str = "drop"             # reaction to a loss that no pattern covers
    restart: int = 10              # with loss "recover": the migration delay of a moved node
    pst_factor: float | None = 2.0  # process safety time / sum of nominal times; None: none

    def __post_init__(self) -> None:
        def need(condition: bool, text: str) -> None:
            if not condition:
                raise ValueError(text)
        need(self.actors >= 2, "a graph needs at least 2 actors")
        need(self.max_degree >= 2, "--max-degree must be at least 2")
        need(0 <= self.mean_degree <= self.max_degree,
             "--mean-degree must lie between 0 and --max-degree")
        need(self.max_repetition >= 1, "--max-repetition must be at least 1")
        need(self.scenarios == 0 or self.scenarios >= 2,
             "--scenarios is 0 (an SDF graph) or at least 2")
        need(1 <= self.time_min <= self.time_max, "execution times need 1 <= min <= max")
        need(self.sil3 >= 0 and self.sil2 >= 0 and self.sil3 + self.sil2 <= 1,
             "the SIL shares must be non-negative and sum to at most 1")
        need(self.fault_model in FAULT_MODELS, f"the fault model is one of {FAULT_MODELS}")
        need(self.loss in LOSS_REACTIONS, f"the loss reaction is one of {LOSS_REACTIONS}")
        need(self.restart >= 0, "--restart must not be negative")
        need(self.pst_factor is None or self.pst_factor > 0, "--pst-factor must be positive")

    @property
    def name(self) -> str:
        scenarios = f"_k{self.scenarios}" if self.scenarios else ""
        return f"gen{self.actors}_s{self.seed}{scenarios}"


class _Stream:
    """An independent stream of random draws for one purpose, so that a
    parameter of one purpose does not shift the draws of another."""

    def __init__(self, seed: int, purpose: str) -> None:
        self._random = random.Random(f"{seed}/{purpose}").random

    def below(self, n: int) -> int:
        """A uniform integer in 0..n-1."""
        return min(int(self._random() * n), n - 1)

    def between(self, low: int, high: int) -> int:
        return low + self.below(high - low + 1)


def topology(p: Parameters) -> list[tuple[int, int]]:
    """The channels (from, to) of a connected acyclic graph: a random spanning
    tree, in which every actor but the first has a predecessor among the
    earlier ones, plus further channels from an earlier to a later actor until
    the mean degree is reached or the maximum degree allows no more."""
    draw = _Stream(p.seed, "topology")
    degree = [0] * p.actors
    channels: set[tuple[int, int]] = set()

    def add(i: int, j: int) -> None:
        channels.add((i, j))
        degree[i] += 1
        degree[j] += 1

    for j in range(1, p.actors):
        free = [i for i in range(j) if degree[i] < p.max_degree]
        add(free[draw.below(len(free))], j)
    target = int(p.actors * p.mean_degree / 2 + 0.5)
    pairs = [(i, j) for j in range(p.actors) for i in range(j) if (i, j) not in channels]
    while len(channels) < target and pairs:
        k = draw.below(len(pairs))
        pairs[k], pairs[-1] = pairs[-1], pairs[k]
        i, j = pairs.pop()
        if degree[i] < p.max_degree and degree[j] < p.max_degree:
            add(i, j)
    return sorted(channels)


def actor_names(p: Parameters) -> list[str]:
    width = len(str(p.actors - 1))
    return [f"a{i:0{width}d}" for i in range(p.actors)]


def scenario_names(p: Parameters) -> list[str]:
    return [f"s{k}" for k in range(p.scenarios)]


def draws(p: Parameters) -> tuple[list[list[int]], list[list[int]]]:
    """Per scenario (one for an SDF graph) the repetition count and the
    nominal execution time of every actor."""
    repetition = _Stream(p.seed, "repetitions")
    time = _Stream(p.seed, "times")
    n = max(p.scenarios, 1)
    q = [[repetition.between(1, p.max_repetition) for _ in range(p.actors)] for _ in range(n)]
    t = [[time.between(p.time_min, p.time_max) for _ in range(p.actors)] for _ in range(n)]
    return q, t


def sil_levels(p: Parameters) -> list[int]:
    """The required SIL of every actor: the shares of SIL 3 and SIL 2, rounded
    to whole actors, placed at random; SIL 1 elsewhere."""
    draw = _Stream(p.seed, "sil")
    order = list(range(p.actors))
    for i in range(p.actors - 1, 0, -1):
        j = draw.below(i + 1)
        order[i], order[j] = order[j], order[i]
    three = int(p.actors * p.sil3 + 0.5)
    two = min(int(p.actors * p.sil2 + 0.5), p.actors - three)
    levels = [1] * p.actors
    for i in order[:three]:
        levels[i] = 3
    for i in order[three:three + two]:
        levels[i] = 2
    return levels


# ---- files ------------------------------------------------------------------
HEADER = ('<?xml version="1.0" encoding="UTF-8"?>\n'
          "<!-- Generated by tools/generate_graph.py (generator.json). "
          "All values are illustrative. -->\n")


def _ports_and_channels(names: list[str], channels: list[tuple[int, int]],
                        q: list[int]) -> tuple[list[str], list[str]]:
    """The <actor> ports and <channel> elements of one scenario graph, with
    the rates that balance the repetition counts ``q``."""
    ports: list[list[str]] = [[] for _ in names]
    lines: list[str] = []
    width = len(str(max(len(channels) - 1, 0)))
    for c, (i, j) in enumerate(channels):
        name = f"c{c:0{width}d}"
        g = gcd(q[i], q[j])
        ports[i].append(f'<port name="out_{name}" type="out" rate="{q[j] // g}"/>')
        ports[j].append(f'<port name="in_{name}" type="in" rate="{q[i] // g}"/>')
        lines.append(f'<channel name="{name}" srcActor="{names[i]}" srcPort="out_{name}" '
                     f'dstActor="{names[j]}" dstPort="in_{name}"/>')
    return ["".join(x) for x in ports], lines


def _properties(name: str, time: int) -> str:
    return (f'<actorProperties actor="{name}"><processor type="nominal" default="true">'
            f'<executionTime time="{time}"/></processor></actorProperties>')


def sdf_xml(p: Parameters) -> str:
    names, channels = actor_names(p), topology(p)
    q, t = draws(p)
    ports, lines = _ports_and_channels(names, channels, q[0])
    actors = [f'<actor name="{a}" type="{a}">{x}</actor>' for a, x in zip(names, ports)]
    body = "\n".join(actors + lines)
    properties = "\n".join(_properties(a, t[0][i]) for i, a in enumerate(names))
    return (f'{HEADER}<sdf3 type="sdf" version="1.0">\n<applicationGraph name="{p.name}">\n'
            f'<sdf name="{p.name}" type="{p.name}">\n{body}\n</sdf>\n'
            f"<sdfProperties>\n{properties}\n</sdfProperties>\n"
            f"</applicationGraph>\n</sdf3>\n")


def fsmsadf_xml(p: Parameters) -> str:
    """Scenario graphs with the same actors and channels; an actor's type, and
    with it its WCET key, its time and its repetition count change with the
    scenario. Every scenario may follow every scenario."""
    names, channels = actor_names(p), topology(p)
    q, t = draws(p)
    graphs, scenarios, states = [], [], []
    for k, s in enumerate(scenario_names(p)):
        ports, lines = _ports_and_channels(names, channels, q[k])
        actors = [f'<actor name="{a}" type="{a}_{s}">{x}</actor>' for a, x in zip(names, ports)]
        body = "\n".join(actors + lines)
        graphs.append(f'<scenariograph name="g_{s}" type="g_{s}">\n{body}\n</scenariograph>')
        properties = "\n".join(_properties(a, t[k][i]) for i, a in enumerate(names))
        scenarios.append(f'<scenario name="{s}" graph="g_{s}">\n{properties}\n</scenario>')
        to = "".join(f'<transition destination="{d}"/>' for d in scenario_names(p))
        states.append(f'<state name="{s}" scenario="{s}">{to}</state>')
    return (f'{HEADER}<sdf3 type="fsmsadf" version="1.0">\n<applicationGraph name="{p.name}">\n'
            "<fsmsadf>\n" + "\n".join(graphs) + "\n</fsmsadf>\n"
            "<fsmsadfProperties>\n<scenarios>\n" + "\n".join(scenarios) +
            '\n</scenarios>\n</fsmsadfProperties>\n<fsm initialstate="s0">\n' +
            "\n".join(states) + "\n</fsm>\n</applicationGraph>\n</sdf3>\n")


def platform_modes(platform: Path) -> list[tuple[str, str, Fraction]]:
    """(core type, operating mode, cycle factor) of the platform's cores."""
    found: dict[tuple[str, str], Fraction] = {}
    for processor in ET.parse(platform).getroot().iter("processor"):
        for mode in processor.findall("mode"):
            found[processor.get("model"), mode.get("name")] = Fraction(mode.get("cycle", "1"))
    if not found:
        raise ValueError(f"{platform}: no processor with a mode")
    return [(model, mode, cycle) for (model, mode), cycle in found.items()]


def component_keys(owner: str, catalogues: Sequence[Path]) -> list[str]:
    """The WCET keys that the patterns of the catalogues can give the
    components of an actor with the key ``owner``."""
    keys: set[str] = set()
    for path in catalogues:
        for pattern in load_catalogue(path).patterns:
            keys.update(c.wcet_key(owner) for c in pattern.components)
            keys.update(pattern.mode_wcet_keys(owner))
    return sorted(keys - {owner})


def wcet_xml(p: Parameters, platform: Path, catalogues: Sequence[Path]) -> str:
    """Per owner key and component key, the time on every core type and mode:
    the nominal time (a component's: its factor times the owner's) multiplied
    by the mode's cycle factor, each product rounded up."""
    modes = platform_modes(platform)
    names = actor_names(p)
    _, t = draws(p)
    suffixes = [f"_{s}" for s in scenario_names(p)] or [""]
    # the keys of one owner, with the owner's name replaced, are those of all
    templates = component_keys("<owner>", catalogues)
    unknown = [k for k in templates if k.replace("<owner>", "") not in COMPONENT_FACTORS
               or not k.endswith("<owner>")]
    if unknown:
        raise ValueError(f"no execution-time factor for the component keys {unknown}")
    lines = []
    for i, actor in enumerate(names):
        for k, suffix in enumerate(suffixes):
            owner = actor + suffix
            entries = [(owner, t[k][i])]
            entries += [(key.replace("<owner>", owner),
                         ceil(t[k][i] * COMPONENT_FACTORS[key.replace("<owner>", "")]))
                        for key in templates]
            for key, nominal in entries:
                times = "".join(f'<wcet processor="{model}" mode="{mode}" '
                                f'wcet="{ceil(nominal * cycle)}"/>'
                                for model, mode, cycle in modes)
                lines.append(f'<mapping task_type="{key}">{times}</mapping>')
    return HEADER + "<WCET_table>\n" + "\n".join(lines) + "\n</WCET_table>\n"


def safety_xml(p: Parameters) -> str:
    actors = "".join(f'  <actor name="{a}" sil="{s}"/>\n'
                     for a, s in zip(actor_names(p), sil_levels(p)) if s != 1)
    # generated actors have no state, so the transfer part of the delay is 0
    recovery = f'  <recovery restart="{p.restart}" transfer="0"/>\n' if p.loss == "recover" else ""
    return (f'{HEADER}<safety fault_model="{p.fault_model}" fault_unit="fcr" '
            f'cost_profile="myklebust2015" allow_promotion="true">\n'
            f'  <default sil="1" loss="{p.loss}"/>\n{actors}{recovery}</safety>\n')


def process_safety_time(p: Parameters) -> int | None:
    """``pst_factor`` times the sum of the nominal times of all firings of one
    iteration, in the scenario where that sum is largest."""
    if p.pst_factor is None:
        return None
    q, t = draws(p)
    work = max(sum(a * b for a, b in zip(qs, ts)) for qs, ts in zip(q, t))
    return max(1, int(work * p.pst_factor + 0.5))


def constraints_xml(p: Parameters) -> str:
    pst = process_safety_time(p)
    bound = "" if pst is None else f' process_safety_time="{pst}"'
    return (f"{HEADER}<designConstraints>\n"
            f'  <constraint app_name="{p.name}" period="-1"{bound}/>\n</designConstraints>\n')


def problem_yaml(p: Parameters, kind: str, graph: str, catalogue: str) -> str:
    return (f"# Generated problem {p.name}: pattern catalogue {catalogue} "
            f"(generator.json). All values are illustrative.\n"
            f"name: {p.name}_{kind}\napplications: [{graph}]\nplatform: platform.xml\n"
            f"wcet: WCETs.xml\nconstraints: desConst.xml\nsafety: safety.xml\n"
            f"cost_model: cost_model.xml\npatterns: {catalogue}\n")


def generate(p: Parameters, out: str | Path, platform: str | Path | None = None) -> Path:
    """Write the problem of ``p`` into the directory ``out``; returns it."""
    out = Path(out)
    if out.exists() and any(out.iterdir()):
        raise FileExistsError(f"{out} is not empty")
    out.mkdir(parents=True, exist_ok=True)
    platform = DATA / "platform" / "mixed_3type.xml" if platform is None else Path(platform)
    copies = {"platform.xml": platform, "cost_model.xml": DATA / "cost_model.xml",
              "patterns.yaml": DATA / "patterns.yaml",
              "patterns_modes.yaml": DATA / "patterns_modes.yaml"}
    for name, source in copies.items():
        shutil.copyfile(source, out / name)
    graph = "app.fsmsadf.xml" if p.scenarios else "app.sdf.xml"
    files = {graph: fsmsadf_xml(p) if p.scenarios else sdf_xml(p),
             "WCETs.xml": wcet_xml(p, platform, [copies["patterns.yaml"],
                                                 copies["patterns_modes.yaml"]]),
             "safety.xml": safety_xml(p),
             "desConst.xml": constraints_xml(p),
             "static.yaml": problem_yaml(p, "static", graph, "patterns.yaml"),
             "modes.yaml": problem_yaml(p, "modes", graph, "patterns_modes.yaml")}
    for name, text in files.items():
        (out / name).write_text(text, encoding="utf-8")
    record = {
        "format": FORMAT, "version": VERSION, "name": p.name,
        "parameters": asdict(p),
        "channels": len(topology(p)),
        "process_safety_time": process_safety_time(p),
        "copied_from": {name: {"file": source.name,
                               "sha256": hashlib.sha256(source.read_bytes()).hexdigest()}
                        for name, source in copies.items()},
    }
    (out / "generator.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return out


def _optional_factor(text: str) -> float | None:
    return None if text == "none" else float(text)


def main(argv: Sequence[str] | None = None) -> int:
    d = Parameters(actors=2, seed=0)
    a = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    a.add_argument("--actors", type=int, required=True)
    a.add_argument("--seed", type=int, required=True)
    a.add_argument("--out", type=Path, required=True, help="empty or absent directory")
    a.add_argument("--mean-degree", type=float, default=d.mean_degree,
                   help=f"channels at an actor on average (default {d.mean_degree})")
    a.add_argument("--max-degree", type=int, default=d.max_degree,
                   help=f"channels at an actor at most (default {d.max_degree})")
    a.add_argument("--max-repetition", type=int, default=d.max_repetition,
                   help=f"largest repetition count (default {d.max_repetition}: single-rate)")
    a.add_argument("--scenarios", type=int, default=d.scenarios,
                   help="application scenarios; 0 writes an SDF graph (default 0)")
    a.add_argument("--time-min", type=int, default=d.time_min,
                   help=f"least nominal execution time (default {d.time_min})")
    a.add_argument("--time-max", type=int, default=d.time_max,
                   help=f"largest nominal execution time (default {d.time_max})")
    a.add_argument("--sil3", type=float, default=d.sil3,
                   help=f"share of actors with SIL 3 (default {d.sil3})")
    a.add_argument("--sil2", type=float, default=d.sil2,
                   help=f"share of actors with SIL 2 (default {d.sil2}); the rest has SIL 1")
    a.add_argument("--fault-model", choices=FAULT_MODELS, default=d.fault_model)
    a.add_argument("--loss", choices=LOSS_REACTIONS, default=d.loss,
                   help=f"reaction to a loss that no pattern covers (default {d.loss})")
    a.add_argument("--restart", type=int, default=d.restart,
                   help=f"migration delay with --loss recover (default {d.restart})")
    a.add_argument("--pst-factor", type=_optional_factor, default=d.pst_factor,
                   help=f"process safety time as a multiple of the sum of the nominal times, "
                        f"or 'none' (default {d.pst_factor})")
    a.add_argument("--platform", type=Path, default=None,
                   help="platform file (default data/platform/mixed_3type.xml)")
    args = vars(a.parse_args(argv))
    out, platform = args.pop("out"), args.pop("platform")
    try:
        generate(Parameters(**args), out, platform)
    except (ValueError, OSError) as e:
        print(f"generate_graph: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())

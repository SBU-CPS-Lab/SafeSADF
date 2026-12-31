"""The independent checker of designs, static and with health scenarios.

:class:`Checker` re-validates a design from three sources only: the problem
file and the files it names, the design file, and optionally the evaluation
file in which the tool reports the design's figures. It recomputes every
derived quantity. Each check appends a :class:`Record` to the check log, and
the design passes when every record is ok (docs/design.md#independent-checker).

The log records what was checked, not what is true: a figure that could not
be computed gets a failing record that says why (``computed: false``), so
that "nobody looked" and "someone looked and it was fine" stay apart.

Record kinds, in the order they are made:

``input``       a file was read
``design``      the design's structure, the problem it names, one health scenario
``pattern``     per actor: a pattern is chosen, exists, is admissible; variant ``default``
``core``        per used slot: the slot exists and the mode is one of its type's
``activation``  every bound node fires under the chosen patterns
``order``       every firing node is bound, and the static orders cannot deadlock
``wcet``        per node: the WCET table allows the binding; the claimed time is the table's
``placement``   per placement relation and firing copy: the relation holds
``sil``         per node: the core is provisioned to its SIL; implemented SIL by rule 2
``isolation``   per used slot: SIL within the type's ceiling, partitioning offered
``memory``      per used slot: the nodes' state fits; the claim is right
``period``      per group of applications that share cores: the exact period,
                the bounds, the claimed period
``load_bound``  per group: the period is at least the busiest core's load
``cost``        the cost terms; the claim is right

A problem whose catalogue has templates with modes, with an application that
has scenarios of its own, or with an actor that recovers, is *modal*: its
designs have health scenarios, which the checker composes itself (:mod:`.modes`,
docs/design.md#independent-checker). Their records differ:

``design``       as above, with any number of scenarios
``pattern``      the variant is one of the template's
``scenarios``    the design names exactly the composed scenarios; every node
                 keeps its slot in all of them, unless it recovers
``recovery``     per fault unit whose loss moves nodes: exactly the nodes of
                 recovering actors that fire on the unit before the fault
                 move, to a slot outside it, the same in all its scenarios
``activation``, ``order``, ``wcet``  per scenario
``placement``, ``sil``, ``isolation``, ``memory``, ``cost``  over every node
                 bound in some scenario, on its slot before a fault and on
                 the one where it recovers; the placement relations also
                 after every recovery
``period``       per group: the exact guaranteed period over every scenario
                 sequence; the claim is right
``mode_period``  per group and health mode: the exact period, the bound of the
                 service of each application, the claim
``latency``      per application and fault unit: the exact takeover latency,
                 the process safety time, the claim
``risk``         per application and for the design, when the problem states
                 ``<risk>`` and failure rates: the checker's own risk figure
                 (:mod:`.risk`), the claim if the evaluation file reports one

The risk figure is checked for designs with health scenarios only; a static
design whose evaluation file reports one gets a failing ``risk`` record.
"""
from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from types import MappingProxyType

from . import maxplus
from .files import COST_TERMS, DesignFile, EvaluationFile, FileFormatError, read_design, \
    read_evaluation
from . import modes as composition
from . import risk as riskfig
from .inputs import CheckInputError, Problem, read_problem
from .structure import NO_PATTERN, Active, Edge, Firing, Patterns, StructureError, \
    relation_holds, repetition

LOG_FORMAT = "safesadf-check"
LOG_VERSION = 1
DEFAULT_VARIANT = "default"
PERIOD_REL_TOL = Fraction(1, 100_000)
"""Relative tolerance between a claimed period and the exact one: SDF3
prints six significant digits (docs/design.md#analysis-kernel)."""
LATENCY_REL_TOL = 2 * PERIOD_REL_TOL
"""Relative tolerance between a claimed takeover latency and the exact one
for SDF3's six digits: the figure is the difference of two latencies that
SDF3 prints. The reference term of :func:`latency_tolerance` comes on top
(docs/design.md#independent-checker)."""
REFERENCE_REL_TOL = (1 + PERIOD_REL_TOL) ** 2 - 1
"""Largest relative distance between the reference period of claimed
latencies and the exact nominal period: SDF3's period, within
PERIOD_REL_TOL of the exact one, raised by the back end's tolerance
(docs/design.md#takeover-latency)."""
RISK_REL_TOL = Decimal("1e-9")
"""Relative tolerance between a claimed risk figure and the checker's: the
tool's matrix exponential in floating point agrees with the checker's
uniformisation within 4.2e-13 relative on the problems of the tests
(docs/design.md#independent-checker); a changed rate, coverage or
common-cause factor moves the figure by far more."""
RISK_ABS_TOL = Decimal("1e-15")
"""Absolute tolerance on a claimed probability (on a PFH: divided by the
mission time): the rounding of floating point near zero."""

_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")


@dataclass(frozen=True)
class Record:
    """One entry of the check log. ``data`` holds the nodes, slots and
    values the check looked at."""
    kind: str
    ok: bool
    subject: str
    detail: str
    data: Mapping[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "data", MappingProxyType(dict(self.data)))

    def to_dict(self) -> dict:
        return {"kind": self.kind, "ok": self.ok, "subject": self.subject,
                "detail": self.detail, **self.data}


@dataclass(frozen=True)
class Report:
    """The check log of one design: the records, the files read, and the
    figures the checker computed (exact periods as fractions)."""
    records: tuple[Record, ...]
    inputs: Mapping[str, str | None]
    figures: Mapping[str, object]

    @property
    def ok(self) -> bool:
        return all(r.ok for r in self.records)

    def failed(self, kind: str | None = None) -> tuple[Record, ...]:
        return tuple(r for r in self.records if not r.ok and (kind is None or r.kind == kind))

    def records_of(self, kind: str) -> tuple[Record, ...]:
        return tuple(r for r in self.records if r.kind == kind)

    def to_dict(self) -> dict:
        figures = dict(self.figures)
        if "period" in figures:
            figures["period"] = {a: {"exact": str(p), "value": float(p)}
                                 for a, p in figures["period"].items()}
        for key in ("mode_periods", "latency"):
            if key in figures:
                figures[key] = {a: {k: {"exact": str(v), "value": float(v)}
                                    for k, v in per.items()}
                                for a, per in figures[key].items()}
        return {"format": LOG_FORMAT, "version": LOG_VERSION, "ok": self.ok,
                "inputs": dict(self.inputs), "failed": len(self.failed()),
                "figures": figures, "checks": [r.to_dict() for r in self.records]}

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=1) + "\n"

    def save(self, path: str | Path) -> None:
        Path(path).write_text(self.to_json())


def latency_tolerance(value: Fraction, mu: Fraction, reference: float | None) -> Fraction:
    """The largest distance between a claimed takeover latency and the exact
    one ``value``, whose nominal period is ``mu``, when the claim was
    measured against the reference period ``reference`` (the largest one
    REFERENCE_REL_TOL allows when the evaluation does not state it). The
    claim carries the reference's excess over ``mu`` twice, once in the
    reference and once in the difference of the two latencies, plus SDF3's
    six digits (docs/design.md#independent-checker)."""
    excess = abs(Fraction(reference) - mu) if reference is not None else REFERENCE_REL_TOL * mu
    return 2 * excess + LATENCY_REL_TOL * max(value, mu)


class Checker:
    """Checks designs against one problem; the problem is read once.

    Raises :class:`CheckInputError` when the problem cannot be read.
    """

    def __init__(self, problem: str | Path) -> None:
        self.path = str(problem)
        self.problem = read_problem(problem)
        try:
            for app in self.problem.apps:
                for _, g in app.graphs:
                    repetition([a.name for a in g.actors],
                               [Edge(c.src, c.dst, c.prod, c.cons, c.tokens)
                                for c in g.channels])
            self.patterns = Patterns(self.problem)
        except StructureError as e:
            raise CheckInputError(self.path, str(e)) from None

    def check(self, design: str | Path, evaluation: str | Path | None = None) -> Report:
        """The check log of a design file, compared with an evaluation file
        if one is given."""
        return _Run(self, str(design), None if evaluation is None else str(evaluation)).report()


def check(problem: str | Path, design: str | Path,
          evaluation: str | Path | None = None) -> Report:
    """Check one design; a problem that cannot be read gives a failing
    ``input`` record."""
    try:
        checker = Checker(problem)
    except CheckInputError as e:
        return Report((Record("input", False, "problem", f"the problem cannot be read: {e}"),),
                      {"problem": str(problem), "design": str(design),
                       "evaluation": None if evaluation is None else str(evaluation)}, {})
    return checker.check(design, evaluation)


# ---------------------------------------------------------------------------
# One check
# ---------------------------------------------------------------------------
class _Run:
    def __init__(self, checker: Checker, design_path: str, evaluation_path: str | None) -> None:
        self.p: Problem = checker.problem
        self.pats = checker.patterns
        self.inputs = {"problem": checker.path, "design": design_path,
                       "evaluation": evaluation_path}
        self.design_path, self.evaluation_path = design_path, evaluation_path
        self.records: list[Record] = []
        self.figures: dict[str, object] = {}
        self.failed: set[str] = set()       # prerequisites that do not hold
        self.latency_of: dict[str, dict[str, Fraction]] = {}
        self.timed: set[str] = set()        # applications with all their latencies

    def add(self, kind: str, ok: bool, subject: str, detail: str, **data: object) -> None:
        self.records.append(Record(kind, ok, subject, detail, data))

    def not_computed(self, kind: str, needs: tuple[str, ...]) -> bool:
        """Add a failing record for a figure whose prerequisites fail."""
        missing = [n for n in needs if n in self.failed]
        if missing:
            self.add(kind, False, "design", f"not computed: the checks of {missing} failed",
                     computed=False, blocked_by=missing)
        return bool(missing)

    def report(self) -> Report:
        p = self.p
        self.add("input", True, "problem",
                 f"problem {p.name!r}: {len(p.apps)} application(s), "
                 f"{len(p.platform.slots)} candidate cores on {len(p.platform.cards)} cards, "
                 + (f"a catalogue of {len(p.catalogue)} patterns" if p.catalogue is not None
                    else "no pattern catalogue"))
        try:
            d = read_design(self.design_path)
        except FileFormatError as e:
            self.add("input", False, "design", f"the design file cannot be read: {e}")
            return self._done()
        self.add("input", True, "design", "the design file was read")
        ev = self._evaluation()
        if p.modal:
            return self._modal(d, ev)

        scenario = self._design(d)
        choice = self._patterns(d)
        self._cores(d)
        if scenario is None:
            self.failed.update({"activation", "order"})
            for kind in ("memory", "period", "cost"):
                self.not_computed(kind, ("design",))
            return self._static_risk(ev)
        orders = {slot: order for slot, order in d.scenarios[scenario]}
        binding: dict[str, int] = {}
        for slot, order in orders.items():
            for n in order:
                binding.setdefault(n, slot)
        firing = self._activation(scenario, choice, binding)
        if firing is None:
            for kind in ("memory", "period", "cost"):
                self.not_computed(kind, ("pattern choice",))
            return self._static_risk(ev)
        actives, nodes = firing
        self._order(scenario, actives, nodes, binding, orders)
        times = self._wcet(d, scenario, nodes, binding, ev)
        self._placement(actives, binding)
        places = {n: (s,) for n, s in binding.items()}
        self._sil(d, nodes, places)
        self._isolation(d, nodes, places)
        self._memory(d, nodes, places, ev)
        self._period(scenario, actives, nodes, orders, times, ev)
        self._cost(d, nodes, places, ev)
        return self._static_risk(ev)

    def _done(self) -> Report:
        return Report(tuple(self.records), self.inputs, self.figures)

    def _static_risk(self, ev: EvaluationFile | None) -> Report:
        if ev is not None and ev.risk is not None:
            self.add("risk", False, "design",
                     "not computed: the checker computes the risk figure of designs with health "
                     "scenarios only, but the evaluation reports one for a static design",
                     computed=False)
        return self._done()

    # ---- files -----------------------------------------------------------
    def _evaluation(self) -> EvaluationFile | None:
        if self.evaluation_path is None:
            return None
        try:
            ev = read_evaluation(self.evaluation_path)
        except FileFormatError as e:
            self.add("input", False, "evaluation", f"the evaluation file cannot be read: {e}")
            return None
        if ev.problem is not None and ev.problem != self.p.name:
            self.add("input", False, "evaluation",
                     f"the evaluation is of problem {ev.problem!r}, not {self.p.name!r}")
            return None
        self.add("input", True, "evaluation", "the evaluation file was read")
        return ev

    # ---- structure -------------------------------------------------------
    def _design(self, d: DesignFile, modal: bool = False) -> str | None:
        bad: list[str] = []
        apps = {a.name for a in self.p.apps}
        if d.problem is not None and d.problem != self.p.name:
            bad.append(f"it was made for problem {d.problem!r}, not {self.p.name!r}")
        if not modal and len(d.scenarios) != 1:
            bad.append(f"it has health scenarios {sorted(d.scenarios)}; only static designs "
                       f"(one health scenario) are checked")
        if d.idle and not modal:
            bad.append("it lists idle nodes, but every node of a static design fires")
        used: set[int] = set()
        ordered = {n for entries in d.scenarios.values() for _, order in entries for n in order}
        idle: set[str] = set()
        for slot, resting in d.idle:
            used.add(slot)
            if not resting:
                bad.append(f"idle: slot {slot} lists no node")
            if slot not in d.cores:
                bad.append(f"idle: slot {slot} has no core entry")
            for n in resting:
                if n in idle:
                    bad.append(f"idle node {n!r} is bound twice")
                if n in ordered:
                    bad.append(f"node {n!r} is listed as idle but is in a static order")
                idle.add(n)
        for name, entries in d.scenarios.items():
            if not _IDENTIFIER.match(name):
                bad.append(f"scenario name {name!r} is not an identifier")
            seen: dict[str, int] = {}
            for slot, order in entries:
                used.add(slot)
                if not order:
                    bad.append(f"scenario {name!r}: slot {slot} has an empty order")
                if slot not in d.cores:
                    bad.append(f"scenario {name!r}: slot {slot} has an order but no core entry")
                for n in order:
                    app, dot, local = n.rpartition(".")
                    if not dot or not app or not local or any(ch.isspace() for ch in n):
                        bad.append(f"node name {n!r} is not '<application>.<node>'")
                    elif app not in apps:
                        bad.append(f"node {n!r} belongs to no application of the problem")
                    if n in seen:
                        bad.append(f"scenario {name!r}: node {n!r} is bound to slots {seen[n]} "
                                   f"and {slot}")
                    seen.setdefault(n, slot)
        unused = sorted(set(d.cores) - used)
        if unused:
            bad.append(f"cores lists slots {unused}, which no scenario uses")
        self.add("design", not bad, "design",
                 "; ".join(bad) if bad else
                 (f"design with {len(d.scenarios)} health scenarios on {len(d.cores)} cores"
                  if modal else
                  f"static design with health scenario {next(iter(d.scenarios))!r} on "
                  f"{len(d.cores)} cores"), violations=bad)
        if bad:
            self.failed.add("design")
        return next(iter(d.scenarios)) if len(d.scenarios) == 1 else None

    def _patterns(self, d: DesignFile, modal: bool = False) -> dict[str, dict[str, str]] | None:
        p = self.p
        choice: dict[str, dict[str, str]] = {a.name: {} for a in p.apps}
        complete = True
        for app in p.apps:
            for actor in app.actors:
                q = f"{app.name}.{actor.name}"
                need = p.safety.required(app.name, actor.name)
                if q not in d.patterns:
                    self.add("pattern", False, q, f"no pattern is chosen for {q}", required_sil=need)
                    complete = False
                    continue
                pid, variant = d.patterns[q]
                bad = []
                if p.catalogue is None:
                    if pid != NO_PATTERN:
                        bad.append(f"the problem has no catalogue, so every actor takes "
                                   f"{NO_PATTERN!r}, not {pid!r}")
                elif pid not in {x.id for x in p.catalogue}:
                    bad.append(f"pattern {pid!r} is not in the catalogue")
                else:
                    why = self.pats.why_not(app.name, actor.name, pid)
                    if why is not None:
                        bad.append(f"pattern {pid!r} is not admissible: {why}")
                if bad:
                    complete = False
                else:
                    choice[app.name][actor.name] = pid
                if modal and p.catalogue is not None and not bad:
                    if variant not in p.pattern(pid).variants:
                        bad.append(f"pattern {pid!r} has no variant {variant!r}; it has "
                                   f"{sorted(p.pattern(pid).variants)}")
                elif variant != DEFAULT_VARIANT:
                    bad.append(f"variant {variant!r}; static patterns have only "
                               f"{DEFAULT_VARIANT!r}")
                pat = p.pattern(pid) if p.catalogue is not None and not bad else None
                self.add("pattern", not bad, q,
                         "; ".join(bad) if bad else
                         f"{pid!r} is admissible for {q} (SIL {need} under fault model "
                         f"{p.safety.fault_model!r})",
                         pattern=pid, variant=variant, required_sil=need,
                         fault_model=p.safety.fault_model,
                         achieves_sil=sorted(pat.sils) if pat else None,
                         covers_faults=sorted(pat.faults) if pat else None)
                if bad:
                    self.failed.add("pattern")
        actors = {f"{a.name}.{x.name}" for a in p.apps for x in a.actors}
        for q in sorted(set(d.patterns) - actors):
            self.add("pattern", False, q, f"{q} is not an actor of the problem")
            self.failed.add("pattern")
        if not complete:
            self.failed.add("pattern choice")
            return None
        return choice

    def _cores(self, d: DesignFile) -> None:
        slots = self.p.platform.slots
        for s, cc in sorted(d.cores.items()):
            if not s < len(slots):
                ok, detail = False, (f"slot {s} does not exist: the platform has slots 0 to "
                                     f"{len(slots) - 1}")
                data = {}
            else:
                ct = slots[s].core
                ok = cc.mode in ct.modes
                detail = (f"slot {s}: core type {ct.model!r} on card {slots[s].card}, mode "
                          f"{cc.mode!r}" if ok else
                          f"slot {s} ({ct.model}): no mode {cc.mode!r}; modes {sorted(ct.modes)}")
                data = {"core_type": ct.model, "card": slots[s].card}
            self.add("core", ok, f"slot {s}", detail, slot=s, mode=cc.mode, **data)
            if not ok:
                self.failed.add("core")

    def _valid(self, d: DesignFile, slot: int) -> bool:
        return slot in d.cores and slot < len(self.p.platform.slots) \
            and d.cores[slot].mode in self.p.platform.slots[slot].core.modes

    def _activation(self, scenario: str, choice: dict[str, dict[str, str]] | None,
                    binding: dict[str, int]
                    ) -> tuple[dict[str, Active], dict[str, tuple[str, Firing]]] | None:
        if choice is None:
            self.add("activation", False, f"scenario {scenario}",
                     "not checked: some actor has no valid pattern choice", computed=False)
            self.failed.update({"activation", "order"})
            return None
        actives = {app: self.pats.active(app, choice[app]) for app in choice}
        nodes = {f"{app}.{n}": (app, f) for app, act in actives.items()
                 for n, f in act.firings.items()}
        extra = []
        for n in binding:
            if n in nodes:
                continue
            app, _, local = n.rpartition(".")
            base = local.rpartition("__")[0] if "__" in local else local
            owner = next((a.name for a in (self.p.app(app).actors if app in choice else ())
                          if base in self.pats.slot_names(app, a.name)), None)
            if owner is not None:
                extra.append(f"{n} is a component slot of {app}.{owner} that its pattern "
                             f"{choice[app][owner]!r} does not use")
            else:
                extra.append(f"{n} is no node of the active graph")
        self.add("activation", not extra, f"scenario {scenario}",
                 "; ".join(extra) if extra else
                 f"all {len(binding)} bound nodes fire under the chosen patterns",
                 inactive=sorted(n.split(" ")[0] for n in extra))
        if extra:
            self.failed.add("activation")
        return actives, nodes

    def _order(self, scenario: str, actives: dict[str, Active],
               nodes: dict[str, tuple[str, Firing]], binding: dict[str, int],
               orders: dict[int, tuple[str, ...]]) -> None:
        missing = [n for n in nodes if n not in binding]
        # dependencies without tokens: data edges and consecutive nodes of an order
        succ: dict[str, list[str]] = {n: [] for n in nodes if n in binding}
        for app, act in actives.items():
            for e in act.edges:
                u, v = f"{app}.{e.src}", f"{app}.{e.dst}"
                if e.tokens == 0 and u in succ and v in succ:
                    succ[u].append(v)
        for order in orders.values():
            live = [n for n in order if n in succ]
            for u, v in zip(live, live[1:]):
                succ[u].append(v)
        indegree = dict.fromkeys(succ, 0)
        for vs in succ.values():
            for v in vs:
                indegree[v] += 1
        ready = [n for n, k in indegree.items() if k == 0]
        while ready:
            u = ready.pop()
            for v in succ[u]:
                indegree[v] -= 1
                if indegree[v] == 0:
                    ready.append(v)
        stuck = sorted(n for n, k in indegree.items() if k > 0)
        bad = []
        if missing:
            bad.append(f"{missing} fire but are in no static order")
        if stuck:
            bad.append(f"the static orders and the data dependencies form a cycle without "
                       f"tokens through {stuck}: the design deadlocks")
        self.add("order", not bad, f"scenario {scenario}",
                 "; ".join(bad) if bad else
                 f"every one of the {len(nodes)} firing nodes is in exactly one static order, "
                 f"and the orders cannot deadlock", missing=missing, deadlocked=stuck)
        if bad:
            self.failed.add("order")

    # ---- per node --------------------------------------------------------
    def _bound(self, d: DesignFile, nodes: dict[str, tuple[str, Firing]],
               binding: dict[str, int]):
        """The firing nodes that are bound to an existing slot in a valid mode."""
        for n, (app, f) in nodes.items():
            if n in binding and self._valid(d, binding[n]):
                yield n, app, f, binding[n]

    def _wcet(self, d: DesignFile, scenario: str, nodes: dict[str, tuple[str, Firing]],
              binding: dict[str, int], ev: EvaluationFile | None) -> dict[str, int]:
        slots = self.p.platform.slots
        claimed = ev.exec_time.get(scenario, {}) if ev is not None else {}
        times: dict[str, int] = {}
        for n, _, f, s in self._bound(d, nodes, binding):
            ct, mode = slots[s].core, d.cores[s].mode
            t = self.p.wcet.time(f.node.key, ct.model, mode)
            bad = []
            if t is None:
                bad.append(f"the WCET table has no entry for {f.node.key!r} on {ct.model!r} in "
                           f"mode {mode!r}: the binding is forbidden")
                self.failed.add("wcet")
            else:
                times[n] = t
            if ev is not None and claimed.get(n) != t:
                bad.append(f"the evaluation reports execution time {claimed.get(n)}, the table "
                           f"gives {t}")
            self.add("wcet", not bad, n,
                     "; ".join(bad) if bad else
                     f"{t} for {f.node.key!r} on slot {s} ({ct.model}, {mode})",
                     key=f.node.key, slot=s, core_type=ct.model, mode=mode, time=t,
                     **({"claimed": claimed.get(n)} if ev is not None else {}))
        if ev is not None:
            want = {n for n in nodes if n in binding}
            wrong = sorted(set(ev.exec_time) - {scenario})
            extra = sorted(set(claimed) - want)
            if wrong or extra:
                self.add("wcet", False, "evaluation",
                         f"the evaluation reports times for scenarios {wrong} or nodes {extra} "
                         f"that the design does not have", scenarios=wrong, nodes=extra)
        return times

    def _placement(self, actives: dict[str, Active], binding: dict[str, int]) -> None:
        slots = self.p.platform.slots
        for app, act in actives.items():
            for pair in act.pairs:
                for k in range(act.repetition[pair.owner]):
                    u = f"{app}.{act.copy_name(pair.u, k)}"
                    v = f"{app}.{act.copy_name(pair.v, k)}"
                    if u not in binding or v not in binding or not all(
                            binding[x] < len(slots) for x in (u, v)):
                        continue
                    a, b = slots[binding[u]], slots[binding[v]]
                    ok = relation_holds(pair.relation, a, b)
                    self.add("placement", ok, f"{u}/{v}",
                             f"{pair.relation} between {u} and {v} ({pair.pattern!r} of "
                             f"{app}.{pair.owner}): slots {a.index}/{b.index}, cards "
                             f"{a.card}/{b.card}, core types {a.core.model}/{b.core.model}"
                             + ("" if ok else ": violated"),
                             relation=pair.relation, nodes=[u, v], owner=f"{app}.{pair.owner}",
                             pattern=pair.pattern, slots=[a.index, b.index],
                             cards=[a.card, b.card], core_types=[a.core.model, b.core.model])
                    if not ok:
                        self.failed.add("placement")

    def _required(self, app: str, f: Firing) -> int:
        return self.p.safety.required(app, f.node.owner)

    def _sil(self, d: DesignFile, nodes: dict[str, tuple[str, Firing]],
             places: Mapping[str, Sequence[int]]) -> None:
        for n, s in ((n, s) for n in nodes for s in places.get(n, ())):
            if s not in d.cores:
                continue
            app, f = nodes[n]
            cc = d.cores[s]
            need = self._required(app, f)
            implemented = need if cc.partitioned else cc.sil
            bad = []
            if need > cc.sil:
                bad.append(f"{n} requires SIL {need}, but slot {s} is provisioned to SIL {cc.sil}")
            elif implemented > need and not self.p.safety.promotion:
                bad.append(f"{n} would be promoted from SIL {need} to {implemented} on "
                           f"unpartitioned slot {s}, but the safety specification forbids "
                           f"promotion")
            self.add("sil", not bad, n if s == places[n][0] else f"{n} recovered on slot {s}",
                     "; ".join(bad) if bad else
                     f"requires SIL {need}, implemented at SIL {implemented} on slot {s} "
                     f"(provisioned to SIL {cc.sil}, "
                     f"{'partitioned' if cc.partitioned else 'not partitioned'})",
                     required=need, implemented=implemented, slot=s, core_sil=cc.sil,
                     partitioned=cc.partitioned)
            if bad:
                self.failed.add("sil")

    def _isolation(self, d: DesignFile, nodes: dict[str, tuple[str, Firing]],
                   places: Mapping[str, Sequence[int]]) -> None:
        slots = self.p.platform.slots
        for s, cc in sorted(d.cores.items()):
            if s >= len(slots):
                continue
            ct = slots[s].core
            hosted = sorted({self._required(app, f) for n, (app, f) in nodes.items()
                             if s in places.get(n, ())})
            bad = []
            if cc.sil > ct.max_sil:
                bad.append(f"slot {s} ({ct.model}) is provisioned to SIL {cc.sil}, but its type "
                           f"can be certified to SIL {ct.max_sil} at most")
            if cc.partitioned and not ct.partitionable:
                bad.append(f"slot {s} ({ct.model}) is partitioned, but its type offers no "
                           f"certified partitioning")
            rule = ("each node at its own SIL (partitioned)" if cc.partitioned
                    else f"every node at the core's SIL {cc.sil} (rule 2, not partitioned)")
            self.add("isolation", not bad, f"slot {s}",
                     "; ".join(bad) if bad else
                     f"slot {s} ({ct.model}, ceiling SIL {ct.max_sil}) hosts nodes requiring "
                     f"SILs {hosted}: {rule}",
                     slot=s, core_type=ct.model, core_sil=cc.sil, ceiling=ct.max_sil,
                     hosted_sils=hosted, partitioned=cc.partitioned,
                     partitionable=ct.partitionable)
            if bad:
                self.failed.add("isolation")

    # ---- figures ---------------------------------------------------------
    def _memory(self, d: DesignFile, nodes: dict[str, tuple[str, Firing]],
                places: Mapping[str, Sequence[int]], ev: EvaluationFile | None) -> None:
        if self.not_computed("memory", ("design", "core", "activation")):
            return
        slots = self.p.platform.slots
        figures = []
        state_of = getattr(self, "state_of", {})
        for s in sorted(d.cores):
            used = sum(state_of.get(n, f.node.state) for n, (_, f) in nodes.items()
                       if s in places.get(n, ()))
            cap = slots[s].core.mem
            bad = []
            if used > cap:
                bad.append(f"slot {s} needs memory {used}, its core type has {cap}")
            if ev is not None and ev.memory.get(s) != (used, cap):
                bad.append(f"the evaluation reports {ev.memory.get(s)} as (used, capacity), "
                           f"the checker computes {(used, cap)}")
            self.add("memory", not bad, f"slot {s}",
                     "; ".join(bad) if bad else f"slot {s} uses {used} of {cap}",
                     computed=True, slot=s, used=used, capacity=cap)
            figures.append({"slot": s, "used": used, "capacity": cap})
        if ev is not None and set(ev.memory) != set(d.cores):
            self.add("memory", False, "evaluation",
                     f"the evaluation reports memory of slots {sorted(ev.memory)}, the design "
                     f"uses {sorted(d.cores)}", computed=True)
        self.figures["memory"] = figures

    def _period(self, scenario: str, actives: dict[str, Active],
                nodes: dict[str, tuple[str, Firing]], orders: dict[int, tuple[str, ...]],
                times: dict[str, int], ev: EvaluationFile | None) -> None:
        if self.not_computed("period", ("design", "pattern choice", "core", "activation",
                                        "order", "wcet")):
            return
        # weakly connected components of the binding-aware graph
        parent = {n: n for n in nodes}

        def find(x: str) -> str:
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        data = [(f"{app}.{e.src}", f"{app}.{e.dst}", e.tokens)
                for app, act in actives.items() for e in act.edges]
        for u, v, _ in data:
            parent[find(u)] = find(v)
        live = {s: [n for n in order if n in nodes] for s, order in orders.items()}
        for order in live.values():
            for u, v in zip(order, order[1:]):
                parent[find(u)] = find(v)
        app_order = [a.name for a in self.p.apps]
        groups: dict[str, list[str]] = {}
        for n in nodes:
            groups.setdefault(find(n), []).append(n)
        groups_sorted = sorted(groups.values(),
                               key=lambda g: min(app_order.index(nodes[n][0]) for n in g))
        period_of: dict[str, Fraction] = {}
        for members in groups_sorted:
            mine = set(members)
            apps = [a for a in app_order if any(nodes[n][0] == a for n in members)]
            subject = "+".join(apps)
            channels: list[dict] = []
            for i, (u, v, tokens) in enumerate(data):
                if u in mine:
                    channels.append({"src": u, "dst": v,
                                     "tokens": [f"d{i}_{j}" for j in range(tokens)]})
            load: dict[int, int] = {}
            for s, order in sorted(live.items()):
                if order and order[0] in mine:
                    channels.extend({"src": u, "dst": v} for u, v in zip(order, order[1:]))
                    channels.append({"src": order[-1], "dst": order[0], "tokens": [f"core{s}"]})
                    load[s] = sum(times[n] for n in order)
            model = {"scenarios": {scenario: {"actors": {n: times[n] for n in members},
                                              "channels": channels}},
                     "states": {scenario: {"scenario": scenario, "next": [scenario]}},
                     "initial": scenario}
            try:
                period = maxplus.guaranteed_period(model)
            except maxplus.Deadlock as e:
                self.add("period", False, subject, f"the exact analysis finds a deadlock: {e}",
                         computed=False, applications=apps)
                continue
            bad = []
            split = [a for a in apps if any(nodes[n][0] == a and n not in mine for n in nodes)]
            if split:
                bad.append(f"applications {split} are split over several groups")
            bounds = {a: self.p.bounds.get(a) for a in apps}
            for a, bound in bounds.items():
                if bound is not None and period > bound:
                    bad.append(f"the period {period} of {a} exceeds its bound {bound}")
            claimed = {a: ev.period.get(a) for a in apps} if ev is not None else {}
            for a, c in claimed.items():
                if c is None or abs(Fraction(c) - period) > PERIOD_REL_TOL * period:
                    bad.append(f"the evaluation reports period {c} for {a}, the exact period "
                               f"is {period} ({float(period):.6g})")
            self.add("period", not bad, subject,
                     "; ".join(bad) if bad else
                     f"exact period {period} ({float(period):.6g}) of {apps}"
                     + (f", within the bounds {bounds}" if any(bounds.values()) else "")
                     + (", as reported" if ev is not None else ""),
                     computed=True, applications=apps, exact=str(period), value=float(period),
                     bounds=bounds, **({"claimed": claimed} if ev is not None else {}))
            busiest = max(load, key=lambda s: load[s])
            self.add("load_bound", period >= load[busiest], subject,
                     f"the period {period} is at least the load {load[busiest]} of the busiest "
                     f"core, slot {busiest}", computed=True, period=str(period),
                     load=load[busiest], slot=busiest)
            for a in apps:
                period_of[a] = period
        if ev is not None and set(ev.period) != set(app_order):
            self.add("period", False, "evaluation",
                     f"the evaluation reports periods of {sorted(ev.period)}, the problem has "
                     f"{app_order}", computed=True)
        self.figures["period"] = period_of

    def _cost(self, d: DesignFile, nodes: dict[str, tuple[str, Firing]],
              places: Mapping[str, Sequence[int]], ev: EvaluationFile | None) -> None:
        if self.not_computed("cost", ("design", "pattern", "pattern choice", "core",
                                      "activation", "sil", "isolation")):
            return
        p = self.p
        if [n for n in nodes if not places.get(n)]:
            self.add("cost", False, "design", "not computed: some firing node is not bound",
                     computed=False, blocked_by=["order"])
            return
        if p.costs is None:
            self.add("cost", False, "design", "not computed: the problem has no cost model, so "
                     "development cost cannot be priced", computed=False)
            return
        profile = p.safety.profile or p.costs.default
        if profile not in p.costs.profiles:
            self.add("cost", False, "design", f"not computed: cost profile {profile!r} is not in "
                     f"the cost model", computed=False)
            return
        mult = p.costs.profiles[profile]
        slots = p.platform.slots
        used = sorted(d.cores)
        base_of = getattr(self, "base_of", {})
        hardware = (sum(p.platform.cards[c] for c in {slots[s].card for s in used})
                    + sum(slots[s].core.modes[d.cores[s].mode] for s in used))
        dev = promo = 0
        for n, (app, f) in nodes.items():
            need = self._required(app, f)
            # one development, to the highest SIL that one of its cores asks
            sil = max(need if d.cores[s].partitioned else d.cores[s].sil for s in places[n])
            base = base_of.get(n, p.costs.base(f.node.cost_type))
            dev += base * mult[sil]
            promo += base * (mult[sil] - mult[need])
        terms = {"hardware": hardware, "development": dev // 100,
                 "partitioning": sum(slots[s].core.partition_cost for s in used
                                     if d.cores[s].partitioned),
                 "patterns": sum(p.pattern(pid).recurring for pid, _ in d.patterns.values())
                 if p.catalogue is not None else 0,
                 "promotion": promo // 100}
        terms["total"] = (terms["hardware"] + terms["development"] + terms["partitioning"]
                          + terms["patterns"])
        bad = []
        if ev is not None and ev.costs is None:
            bad = ["the evaluation reports no costs"]
        elif ev is not None:
            bad = [f"{k}: reported {ev.costs[k]}, recomputed {terms[k]}"
                   for k in COST_TERMS if ev.costs[k] != terms[k]]
        self.add("cost", not bad, "design",
                 "; ".join(bad) if bad else
                 "cost terms (profile " + repr(profile) + "): "
                 + ", ".join(f"{k} {terms[k]}" for k in COST_TERMS)
                 + (", as reported" if ev is not None else ""),
                 computed=True, profile=profile, **terms,
                 **({"claimed": dict(ev.costs) if ev.costs is not None else None}
                    if ev is not None else {}))
        self.figures["costs"] = terms

    # ---- designs with health scenarios -----------------------------------
    def _modal(self, d: DesignFile, ev: EvaluationFile | None) -> Report:
        p = self.p
        self._design(d, modal=True)
        picks = self._patterns(d, modal=True)
        self._cores(d)
        orders = {name: {slot: order for slot, order in entries}
                  for name, entries in d.scenarios.items()}
        resting = {n: slot for slot, nodes in d.idle for n in nodes}
        binding: dict[str, int] = dict(resting)
        moved: list[str] = []
        away: dict[str, dict[str, int]] = {}            # scenario -> node -> other slot
        # with recoveries, the slot before a fault is that of the nominal
        # scenarios, and slots used only after one have fault units too
        first = (lambda n: (not n.startswith(composition.NOMINAL), n)) if p.recovering else None
        for name in sorted(orders, key=first):
            for slot, order in orders[name].items():
                for n in order:
                    if binding.setdefault(n, slot) != slot:
                        moved.append(f"{n} is bound to slot {binding[n]} and, in {name!r}, to "
                                     f"slot {slot}")
                        away.setdefault(name, {})[n] = slot
        others = {s for per in away.values() for s in per.values()} if p.recovering else ()
        comp = None
        if picks is not None and "pattern" not in self.failed:
            choice = {app: {actor: (pid, d.patterns[f"{app}.{actor}"][1])
                            for actor, pid in per.items()} for app, per in picks.items()}
            try:
                comp = composition.compose(p, self.pats, choice, binding, others)
            except composition.CompositionError as e:
                self.add("scenarios", False, "design", f"cannot be composed: {e}")
        if comp is None:
            if picks is None or "pattern" in self.failed:
                self.add("scenarios", False, "design",
                         "not composed: some actor has no valid pattern choice", computed=False)
            self.failed.update({"scenarios", "activation", "order"})
            for kind in ("memory", "period", "cost"):
                self.not_computed(kind, ("scenarios",))
            if p.safety.risk is not None or (ev is not None and ev.risk is not None):
                self.not_computed("risk", ("scenarios",))
            return self._done()

        want, have = list(comp.scenarios), set(d.scenarios)
        if p.recovering:                                # judged per unit by _recovery
            moved = [f"{sorted(per)} change their slot in {name!r}, before any fault"
                     for name, per in away.items()
                     if name in comp.scenarios and comp.scenarios[name].unit is None]
        bad = list(moved)
        missing = [s for s in want if s not in have]
        if missing:
            bad.append(f"the composition has scenarios {missing} that the design lacks")
        extra = sorted(have - set(want))
        if extra:
            bad.append(f"the design has scenarios {extra} that the composition lacks")
        self.add("scenarios", not bad, "design",
                 "; ".join(bad) if bad else
                 f"the design names the {len(want)} composed scenarios over "
                 f"{len(comp.units)} fault units ({p.safety.fault_unit}), and every node keeps "
                 f"its slot" + (" unless it recovers" if comp.moving else ""),
                 composed=want, units=sorted(comp.units))
        if bad:
            self.failed.add("scenarios")
        if p.recovering:
            self._recovery(comp, orders, away)
        places = {n: [s] for n, s in binding.items()}
        for per in comp.settled.values():
            for n, s in per.items():
                if s not in places[n]:
                    places[n].append(s)

        if resting:
            self._idle(d, comp, resting)

        # nodes that fire in some scenario or are bound as idle, with their
        # firing in some graph
        nodes: dict[str, tuple[str, Firing]] = {}
        self.state_of, self.base_of = {}, {}
        for (app, _), act in comp.actives.items():
            for f in act.firings.values():
                n = f"{app}.{f.name}"
                if n not in resting and \
                        not any(n in sc.firing for sc in comp.scenarios.values()):
                    continue
                nodes.setdefault(n, (app, f))
                self.state_of[n] = max(self.state_of.get(n, 0), f.node.state)
                if p.costs is not None:
                    self.base_of[n] = max(self.base_of.get(n, 0), p.costs.base(f.node.cost_type))

        times: dict[str, dict[str, int]] = {}
        for name, sc in comp.scenarios.items():
            if name not in orders:
                continue
            here = {n: s for s, order in orders[name].items() for n in order}
            self._mode_activation(name, sc, here)
            self._mode_order(name, comp, sc, here, orders[name])
            times[name] = self._mode_wcet(d, name, comp, sc, here, ev)
        if ev is not None:
            wrong = sorted(set(ev.exec_time) - set(comp.scenarios))
            if wrong:
                self.add("wcet", False, "evaluation",
                         f"the evaluation reports times for scenarios {wrong} that the "
                         f"composition does not have", scenarios=wrong)
        self._mode_placement(comp, binding)
        for u, per in comp.settled.items():
            # the binding after the loss: what the unit held is gone
            after = {n: s for n, s in binding.items() if comp.unit_of_slot.get(s) != u} | per
            self._mode_placement(comp, after, u, per)
        self._sil(d, nodes, places)
        self._isolation(d, nodes, places)
        self._memory(d, nodes, places, ev)
        self._mode_timing(comp, orders, times, ev)
        self._cost(d, nodes, places, ev)
        self._risk(comp, ev)
        return self._done()

    def _recovery(self, comp: composition.Composition,
                  orders: dict[str, dict[int, tuple[str, ...]]],
                  away: dict[str, dict[str, int]]) -> None:
        """A record per fault unit whose loss moves nodes, or in whose
        scenarios the design moves some (docs/design.md#recovery-bindings).
        Notes the new slots in the composition."""
        slots = self.p.platform.slots
        for u in comp.units:
            must = comp.moving.get(u, frozenset())
            mine = [sc for sc in comp.scenarios.values() if sc.unit == u and sc.name in orders]
            bad: list[str] = []
            settled: dict[str, int] = {}
            for sc in mine:
                went = away.get(sc.name, {})
                wrong = sorted(set(went) - must)
                if wrong:
                    bad.append(f"{wrong} change their slot in {sc.name!r}, but the loss of {u} "
                               f"does not move them")
                stay = sorted(n for n in must if n in sc.firing and n not in went)
                if stay:
                    bad.append(f"{stay} are lost with {u} and recover, but keep their slot in "
                               f"{sc.name!r}")
                for n, s in sorted(went.items()):
                    if s >= len(slots):
                        bad.append(f"{n} recovers on slot {s}, which does not exist")
                    elif comp.unit_of_slot[s] == u:
                        bad.append(f"{n} recovers on slot {s}, which is lost with {u}")
                    if settled.setdefault(n, s) != s:
                        bad.append(f"{n} recovers on slot {settled[n]} and, in {sc.name!r}, on "
                                   f"slot {s}")
            if not must and not bad:
                continue
            if settled:
                comp.settled[u] = settled
            self.add("recovery", not bad, f"loss of {u}",
                     "; ".join(bad) if bad else
                     f"the {len(must)} lost nodes that recover continue on slots "
                     f"{sorted(set(settled.values()))}; no other node moves",
                     unit=u, moved={n: [comp.home[n], s] for n, s in sorted(settled.items())})
            if bad:
                self.failed.add("recovery")

    def _idle(self, d: DesignFile, comp: composition.Composition,
              resting: dict[str, int]) -> None:
        """A record per idle node: it fires in no composed scenario, and its
        core could run it."""
        slots = self.p.platform.slots
        keys = {f"{app}.{f.name}": f.node.key for (app, _), act in comp.actives.items()
                for f in act.firings.values()}
        for n, s in sorted(resting.items()):
            fires = [name for name, sc in comp.scenarios.items() if n in sc.firing]
            bad = []
            if n not in keys:
                bad.append(f"{n} is no node of the chosen patterns")
            if fires:
                bad.append(f"{n} is listed as idle but fires in {fires}")
            if self._valid(d, s):
                ct, mode = slots[s].core, d.cores[s].mode
                if n in keys and self.p.wcet.time(keys[n], ct.model, mode) is None:
                    bad.append(f"the WCET table has no entry for {keys[n]!r} on {ct.model!r} in "
                               f"mode {mode!r}: the binding is forbidden")
            self.add("idle", not bad, n,
                     "; ".join(bad) if bad else f"fires in no scenario; bound to slot {s}",
                     slot=s, scenarios=fires)
            if bad:
                self.failed.add("activation")

    def _mode_activation(self, name: str, sc: composition.Combined, here: dict[str, int]) -> None:
        extra = sorted(n for n in here if n not in sc.firing)
        self.add("activation", not extra, f"scenario {name}",
                 f"{extra} are bound but do not fire in this scenario" if extra else
                 f"all {len(here)} bound nodes fire in this scenario", inactive=extra)
        if extra:
            self.failed.add("activation")

    def _mode_order(self, name: str, comp: composition.Composition, sc: composition.Combined,
                    here: dict[str, int], orders: dict[int, tuple[str, ...]]) -> None:
        missing = sorted(n for n in sc.firing if n not in here)
        succ: dict[str, list[str]] = {n: [] for n in sc.firing if n in here}
        for app in sc.services:
            for e in comp.actives[(app, sc.app_scenarios.get(app))].edges:
                u, v = f"{app}.{e.src}", f"{app}.{e.dst}"
                if e.tokens == 0 and u in succ and v in succ:
                    succ[u].append(v)
        for order in orders.values():
            live = [n for n in order if n in succ]
            for u, v in zip(live, live[1:]):
                succ[u].append(v)
        indegree = dict.fromkeys(succ, 0)
        for vs in succ.values():
            for v in vs:
                indegree[v] += 1
        ready = [n for n, k in indegree.items() if k == 0]
        while ready:
            u = ready.pop()
            for v in succ[u]:
                indegree[v] -= 1
                if indegree[v] == 0:
                    ready.append(v)
        stuck = sorted(n for n, k in indegree.items() if k > 0)
        bad = []
        if missing:
            bad.append(f"{missing} fire but are in no static order")
        if stuck:
            bad.append(f"the static orders and the data dependencies form a cycle without "
                       f"tokens through {stuck}: the design deadlocks")
        self.add("order", not bad, f"scenario {name}",
                 "; ".join(bad) if bad else
                 f"every one of the {len(sc.firing)} firing nodes is in exactly one static "
                 f"order, and the orders cannot deadlock", missing=missing, deadlocked=stuck)
        if bad:
            self.failed.add("order")

    def _mode_wcet(self, d: DesignFile, name: str, comp: composition.Composition,
                   sc: composition.Combined, here: dict[str, int],
                   ev: EvaluationFile | None) -> dict[str, int]:
        slots = self.p.platform.slots
        claimed = ev.exec_time.get(name, {}) if ev is not None else {}
        times: dict[str, int] = {}
        for n, key in sc.firing.items():
            if n not in here or not self._valid(d, here[n]):
                continue
            s = here[n]
            ct, mode = slots[s].core, d.cores[s].mode
            t = self.p.wcet.time(key, ct.model, mode)
            # a node that recovers pays its migration in the takeover iteration
            delay = self.p.safety.migration_time(self.state_of[n]) \
                if sc.kind == composition.TAKEOVER and n in comp.moving.get(sc.unit, ()) else 0
            if t is not None:
                t += delay
            bad = []
            if t is None:
                bad.append(f"the WCET table has no entry for {key!r} on {ct.model!r} in mode "
                           f"{mode!r}: the binding is forbidden")
                self.failed.add("wcet")
            else:
                times[n] = t
            if ev is not None and claimed.get(n) != t:
                bad.append(f"the evaluation reports execution time {claimed.get(n)}, the table "
                           f"gives {t}" + (f" with the migration delay {delay}" if delay else ""))
            self.add("wcet", not bad, f"{n} in {name}",
                     "; ".join(bad) if bad else f"{t} for {key!r} on slot {s} ({ct.model}, {mode})"
                     + (f", of which {delay} for its migration" if delay else ""),
                     scenario=name, key=key, slot=s, core_type=ct.model, mode=mode, time=t,
                     **({"migration": delay} if delay else {}),
                     **({"claimed": claimed.get(n)} if ev is not None else {}))
        if ev is not None:
            extra = sorted(set(claimed) - set(sc.firing))
            if extra:
                self.add("wcet", False, f"evaluation of {name}",
                         f"the evaluation reports times for nodes {extra} that do not fire",
                         nodes=extra)
        return times

    def _mode_placement(self, comp: composition.Composition, binding: dict[str, int],
                        lost: str | None = None, moved: Mapping[str, int] | None = None) -> None:
        """The placement relations under a binding. After the loss of unit
        ``lost``, only those of the nodes that ``moved`` have changed; a node
        that is lost and does not move has none."""
        slots = self.p.platform.slots
        after = "" if lost is None else f" after the loss of {lost}"
        done: set[tuple[str, str, str]] = set()
        for (app, _), act in comp.actives.items():
            for pair in act.pairs:
                for k in range(act.repetition[pair.owner]):
                    u = f"{app}.{act.copy_name(pair.u, k)}"
                    v = f"{app}.{act.copy_name(pair.v, k)}"
                    if (u, v, pair.relation) in done:
                        continue
                    done.add((u, v, pair.relation))
                    if moved is not None and (not {u, v} & set(moved)
                                              or u not in binding or v not in binding):
                        continue
                    free = [x for x in (u, v) if x not in binding]
                    if free:
                        self.add("placement", True, f"{u}/{v}",
                                 f"{pair.relation} between {u} and {v}: {free} not bound in any "
                                 f"scenario", relation=pair.relation, nodes=[u, v])
                        continue
                    if not all(binding[x] < len(slots) for x in (u, v)):
                        continue
                    a, b = slots[binding[u]], slots[binding[v]]
                    ok = relation_holds(pair.relation, a, b)
                    self.add("placement", ok, f"{u}/{v}{after}",
                             f"{pair.relation} between {u} and {v} ({pair.pattern!r} of "
                             f"{app}.{pair.owner}){after}: slots {a.index}/{b.index}, cards "
                             f"{a.card}/{b.card}, core types {a.core.model}/{b.core.model}"
                             + ("" if ok else ": violated"),
                             relation=pair.relation, nodes=[u, v], owner=f"{app}.{pair.owner}",
                             pattern=pair.pattern, slots=[a.index, b.index],
                             cards=[a.card, b.card], core_types=[a.core.model, b.core.model])
                    if not ok:
                        self.failed.add("placement")

    def _mode_timing(self, comp: composition.Composition,
                     orders: dict[str, dict[int, tuple[str, ...]]],
                     times: dict[str, dict[str, int]], ev: EvaluationFile | None) -> None:
        needs = ("design", "pattern choice", "core", "scenarios", "recovery", "activation",
                 "order", "wcet")
        if self.not_computed("period", needs):
            for kind in ("mode_period", "latency"):
                self.not_computed(kind, needs)
            return
        p = self.p
        try:
            groups = composition.groups(p, comp, orders, times)
        except (composition.CompositionError, maxplus.InvalidModel) as e:
            self.add("period", False, "design", f"the models cannot be built: {e}",
                     computed=False)
            return
        period_of: dict[str, Fraction] = {}
        modes_of: dict[str, dict[str, Fraction]] = {}
        latency_of: dict[str, dict[str, Fraction]] = {}
        for g in groups:
            subject = "+".join(g.apps)
            try:
                period = maxplus.guaranteed_period(g.exact)
            except maxplus.Deadlock as e:
                self.add("period", False, subject, f"the exact analysis finds a deadlock: {e}",
                         computed=False, applications=g.apps)
                continue
            claimed = {a: ev.period.get(a) for a in g.apps} if ev is not None else {}
            bad = [f"the evaluation reports period {c} for {a}, the exact period is {period} "
                   f"({float(period):.6g})" for a, c in claimed.items()
                   if c is None or abs(Fraction(c) - period) > PERIOD_REL_TOL * period]
            self.add("period", not bad, subject,
                     "; ".join(bad) if bad else
                     f"exact guaranteed period {period} ({float(period):.6g}) of {g.apps} over "
                     f"every scenario sequence" + (", as reported" if ev is not None else ""),
                     computed=True, applications=g.apps, exact=str(period), value=float(period),
                     **({"claimed": claimed} if ev is not None else {}))
            for a in g.apps:
                period_of[a] = period

            present = set(g.model["scenarios"])
            for h in comp.health_modes:
                names = [c.name for c in comp.in_mode(h) if c.name in present]
                if not names:
                    continue
                value = composition.mode_period(g, names)
                kind = comp.in_mode(h)[0].kind
                bad, bounds = [], {}
                for a in g.apps:
                    service = comp.service(h, a)
                    if service is None:
                        continue
                    modes_of.setdefault(a, {})[h] = value
                    bound = None if kind == composition.TAKEOVER else \
                        p.mode_bounds.get(a, {}).get(service)
                    bounds[a] = {"service": service, "bound": bound}
                    if bound is not None and value > bound:
                        bad.append(f"the period {value} of {a} in {h} (service {service}) "
                                   f"exceeds its bound {bound}")
                    if ev is not None:
                        c = (ev.mode_periods or {}).get(a, {}).get(h)
                        if c is None or abs(Fraction(c) - value) > PERIOD_REL_TOL * value:
                            bad.append(f"the evaluation reports period {c} for {a} in {h}, "
                                       f"the exact period is {value} ({float(value):.6g})")
                self.add("mode_period", not bad, f"{subject} in {h}",
                         "; ".join(bad) if bad else
                         f"exact period {value} ({float(value):.6g}) over scenarios {names}"
                         + (", within the bounds" if any(b["bound"] for b in bounds.values())
                            else "") + (", as reported" if ev is not None else ""),
                         computed=True, mode=h, scenarios=names, exact=str(value),
                         value=float(value), services=bounds)
            for a in g.apps:
                complete = True
                for u in comp.units:
                    try:
                        found = composition.latency(comp, g, a, u)
                    except (maxplus.Undefined, maxplus.Deadlock, maxplus.InvalidModel) as e:
                        self.add("latency", False, f"{a} on loss of {u}",
                                 f"the exact latency is not defined: {e}", computed=False)
                        complete = False
                        continue
                    if found is None:
                        continue
                    value, mu, at_nominal, at_fault, lost = found
                    latency_of.setdefault(a, {})[u] = value
                    pst = p.pst.get(a)
                    bad = []
                    if pst is not None and value > pst:
                        bad.append(f"the takeover latency {value} exceeds the process safety "
                                   f"time {pst}")
                    if ev is not None:
                        c = (ev.latency or {}).get(a, {}).get(u)
                        ref = (ev.latency_reference or {}).get(a)
                        if ref is not None and abs(Fraction(ref) - mu) > REFERENCE_REL_TOL * mu:
                            bad.append(f"the evaluation measures latencies against the period "
                                       f"{ref}, the exact nominal period is {mu} "
                                       f"({float(mu):.6g})")
                        elif c is None or abs(Fraction(c) - value) > \
                                latency_tolerance(value, mu, ref):
                            bad.append(f"the evaluation reports latency {c}, the exact one is "
                                       f"{value} ({float(value):.6g})")
                    self.add("latency", not bad, f"{a} on loss of {u}",
                             "; ".join(bad) if bad else
                             f"exact takeover latency {value} ({float(value):.6g}) = "
                             f"{mu} + {at_fault} - {at_nominal}"
                             + ("" if pst is None else f", within the PST {pst}")
                             + (", as reported" if ev is not None else ""),
                             computed=True, exact=str(value), value=float(value),
                             reference=str(mu), output_lost=lost, pst=pst)
                if complete:
                    self.timed.add(a)
        if ev is not None:
            app_order = [a.name for a in p.apps]
            if set(ev.period) != set(app_order):
                self.add("period", False, "evaluation",
                         f"the evaluation reports periods of {sorted(ev.period)}, the problem "
                         f"has {app_order}", computed=True)
            extra = sorted((a, h) for a, per in (ev.mode_periods or {}).items() for h in per
                           if h not in modes_of.get(a, {}))
            if extra:
                self.add("mode_period", False, "evaluation",
                         f"the evaluation reports mode periods {extra} that the checker does "
                         f"not find", computed=True)
            extra = sorted((a, u) for a, per in (ev.latency or {}).items() for u in per
                           if u not in latency_of.get(a, {}))
            if extra:
                self.add("latency", False, "evaluation",
                         f"the evaluation reports latencies {extra} that the checker does not "
                         f"find", computed=True)
        self.figures["period"] = period_of
        self.figures["mode_periods"] = modes_of
        self.figures["latency"] = latency_of
        self.latency_of = latency_of

    # ---- the risk figure -------------------------------------------------
    def _risk(self, comp: composition.Composition, ev: EvaluationFile | None) -> None:
        """One ``risk`` record per application and one for the design
        (docs/design.md#independent-checker): the checker's own chain over
        its composition, the latency coupling with its exact latencies, its
        own transient solution, and the claim of the evaluation file."""
        p = self.p
        claim = ev.risk if ev is not None else None
        params = p.safety.risk
        if params is None:
            if claim is not None:
                self.add("risk", False, "design", "the evaluation reports a risk figure, but the "
                         "safety specification has no <risk> element", computed=False)
            return
        try:
            rates = riskfig.unit_rates(p, comp)
        except riskfig.NoRates as e:
            if claim is not None:
                self.add("risk", False, "design",
                         f"not computed: {e}; the evaluation reports a risk figure",
                         computed=False)
            return
        groups = riskfig.ccf_groups(p, comp)
        mission = params.mission
        hours = Decimal(mission.numerator) / Decimal(mission.denominator)
        needs = ("design", "pattern choice", "core", "scenarios", "recovery", "activation",
                 "order", "wcet")
        said = "" if ev is None else \
            ", as reported" if claim is not None else ", not reported in the evaluation file"
        found: dict[str, riskfig.AppFigure] = {}
        services: dict[str, dict[str, object]] = {}
        for app in (a.name for a in p.apps):
            pst = p.pst.get(app)
            if pst is not None and app not in self.timed:
                self.add("risk", False, app,
                         f"not computed: {app} has a process safety time, and its exact takeover "
                         f"latencies could not be computed", computed=False,
                         blocked_by=[n for n in needs if n in self.failed] or ["latency"])
                continue
            late = frozenset(u for u, v in self.latency_of.get(app, {}).items()
                             if pst is not None and v > pst)
            fig = riskfig.app_figure(p, comp, app, rates, groups, late)
            found[app] = fig
            bad: list[str] = []
            claimed = claim.applications.get(app) if claim is not None else None
            if claim is not None and claimed is None:
                bad.append(f"the evaluation reports no risk figure for {app}")
            elif claimed is not None:
                for key, exact, floor in (("pfh", fig.pfh, (RISK_ABS_TOL + fig.bound) / hours),
                                          ("unsafe", fig.unsafe, RISK_ABS_TOL + fig.bound),
                                          ("safe", fig.safe, RISK_ABS_TOL + fig.bound)):
                    if not _agrees(claimed[key], exact, floor):
                        bad.append(f"the evaluation reports {key} {claimed[key]!r}, the checker "
                                   f"computes {float(exact):.10g}")
            more: dict[str, object] = {}
            if claimed is not None:
                bad.extend(self._service(claim.service.get(app), fig.service))
            if fig.service is not None:
                s = fig.service
                more = {"service": {"operational": float(s.operational),
                                    "degraded": float(s.degraded),
                                    "stop_rate": float(s.stop_rate),
                                    "error_bound": float(s.bound)}}
            related = app not in p.safety.unrelated
            if not related:
                more["safety_related"] = False
            if claimed is not None and (app in claim.unrelated) == related:
                bad.append(f"the evaluation counts {app} as "
                           f"{'not ' if related else ''}safety-related, the problem "
                           f"{'does' if related else 'does not'}")
            services[app] = more
            self.add("risk", not bad, app,
                     "; ".join(bad) if bad else
                     f"PFH {float(fig.pfh):.6g} per hour over {float(hours):g} h (unsafe "
                     f"{float(fig.unsafe):.6g}, safe {float(fig.safe):.6g} at the mission time, "
                     f"each within {float(fig.bound):.1e}); {len(fig.chain.states)} states"
                     + (f", detected losses of {sorted(late)} beyond the process safety time "
                        f"{pst}" if late else "")
                     + (f"; operational {float(fig.service.operational):.6g} and degraded "
                        f"{float(fig.service.degraded):.6g} of the mission, "
                        f"{float(fig.service.stop_rate):.6g} safe stops per hour"
                        if fig.service is not None else "") + said,
                     computed=True, pfh=float(fig.pfh), unsafe=float(fig.unsafe),
                     safe=float(fig.safe), error_bound=float(fig.bound), late=sorted(late),
                     pst=pst, states=list(fig.chain.states), transitions=len(fig.chain.rates),
                     groups=[sorted(g) for g in groups],
                     rates={u: str(r) for u, r in rates.items()}, **more,
                     **({"claimed": dict(claimed) if claimed is not None else None}
                        if claim is not None else {}))
        figures: dict[str, object] = {
            "pfh": None, "mission_time": float(hours),
            "applications": {a: {"pfh": float(f.pfh), "unsafe": float(f.unsafe),
                                 "safe": float(f.safe), "error_bound": float(f.bound),
                                 **services[a]}
                             for a, f in found.items()}}
        if len(found) < len(p.apps):
            self.add("risk", False, "design", "not computed: the figure of some application could "
                     "not be computed", computed=False, blocked_by=["risk"])
        else:
            summed = [a for a in found if a not in p.safety.unrelated]
            total = sum((found[a].pfh for a in summed), Decimal(0))
            floor = (RISK_ABS_TOL * len(found) + sum((f.bound for f in found.values()),
                                                     Decimal(0))) / hours
            bad = []
            if claim is not None:
                if not _agrees(claim.pfh, total, floor):
                    bad.append(f"the evaluation reports PFH {claim.pfh!r}, the checker computes "
                               f"{float(total):.10g}")
                if abs(Fraction(claim.mission_time) - mission) > mission / 10**12:
                    bad.append(f"the evaluation is for a mission time of {claim.mission_time!r} h, "
                               f"the problem states {float(mission):g} h")
                extra = sorted(set(claim.applications) - set(found))
                if extra:
                    bad.append(f"the evaluation reports risk figures of {extra}, which are not "
                               f"applications of the problem")
            self.add("risk", not bad, "design",
                     "; ".join(bad) if bad else
                     f"PFH {float(total):.6g} per hour over {float(hours):g} h, the sum over "
                     f"{summed}" + said,
                     computed=True, pfh=float(total), mission_time=float(hours),
                     **({"claimed": {"pfh": claim.pfh, "mission_time": claim.mission_time}}
                        if claim is not None else {}))
            figures["pfh"] = float(total)
        self.figures["risk"] = figures


    @staticmethod
    def _service(claimed: Mapping[str, float] | None,
                 mine: riskfig.ServiceFigure | None) -> list[str]:
        """What is wrong with the service measure that the evaluation file
        reports for an application."""
        if mine is None:
            return [] if claimed is None else \
                ["the evaluation reports a service measure, which the problem does not ask for"]
        if claimed is None:
            return ["the evaluation reports no service measure"]
        return [f"the evaluation reports {key} {claimed[key]!r}, the checker computes "
                f"{float(exact):.10g}"
                for key, exact, bound in (("operational", mine.operational, mine.bound),
                                          ("degraded", mine.degraded, mine.bound),
                                          ("stop_rate", mine.stop_rate, mine.stop_bound))
                if not _agrees(claimed[key], exact, RISK_ABS_TOL + bound)]


def _agrees(claimed: float, exact: Decimal, floor: Decimal) -> bool:
    """Whether a claimed figure is within the relative tolerance of the
    checker's, or within ``floor`` of it."""
    return abs(Decimal(claimed) - exact) <= RISK_REL_TOL * abs(exact) + floor

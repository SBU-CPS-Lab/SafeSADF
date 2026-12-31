"""The risk figure: a continuous-time Markov chain over the health modes of a
design, and the average frequency of dangerous failure it gives.

See docs/design.md#risk-figure. The per-mode timing works at the scale of an
iteration; failures of hardware happen at the scale of hours. At that scale
an iteration, and so a takeover, is instantaneous, and the health modes of
the composition (:mod:`safesadf.patterns.modes`) become the states of a
continuous-time Markov chain, one per application:

* ``nominal``; ``post_<unit>`` after the detected loss of a unit whose loss
  the application survives; ``latent_<unit>`` after an undetected failure of
  a unit that does not reach the application's output (a spare, a checker,
  a channel that a voter outvotes, a node that does not fire); ``safe`` (the
  application has stopped, or runs in its fail-safe mode); ``unsafe``.
* A failure of a unit (its rate from the platform) is detected with the
  probability ``coverage``. Detected, the composition's reaction follows; the
  reaction counts only if its latency is within the application's process
  safety time, otherwise the chain goes to ``unsafe``. Undetected, it is
  unsafe at once if the unit holds a node that drives the output.
* A second failure, of a unit that holds a node firing in the current state,
  goes to ``safe`` when detected and to ``unsafe`` when not: no reaction
  covers a second loss under the single-fault hypothesis.
* Common-cause failures follow the beta-factor model over the units that hold
  the identical channels of an actor.
* Optionally, detected losses and safe stops are repaired, and proof tests at
  a fixed interval find latent failures (the multiphase Markov model of
  IEC 61508-6, B.5.2).

Options refine these rules (docs/design.md#risk-figure-options); each default
leaves the figure as it is without them: a lower failure rate and another
coverage of units on which nothing fires, nodes that fail to start in a
takeover, a coverage per unit, failures that no proof test finds
(``hidden_<unit>``), an application without a safe stopped state, a takeover
onto a unit that has failed silently, a measure of the service, and the
outputs of an application that are safety-related
(docs/design.md#safety-related-outputs).

The figure of an application is IEC 61508's PFH over the mission time T,
``F(T) / T`` with ``F(T)`` the probability of reaching ``unsafe`` by T
(IEC 61508-6, B.2.3.2 and B.5.2.2); the figure of a design is the sum over
its applications.
"""
from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

import numpy as np
from scipy.linalg import expm

from safesadf.design import Design, split_node
from safesadf.evaluate.backend import AnalysisBackend
from safesadf.evaluate.timing import ModeTiming, checked_health, mode_timing
from safesadf.model.catalogue import OWNER, OWNER_PLACEHOLDER, PatternTemplate
from safesadf.model.errors import InputError
from safesadf.model.platform import CoreType, FcrTemplate
from safesadf.model.problem import Problem
from safesadf.model.safety import RiskSpec
from safesadf.patterns.modes import (NOMINAL, NO_PATTERN, POST, TAKEOVER, FaultUnit,
                                     HealthModel)
from safesadf.patterns.superpose import Superposition

__all__ = ["AppRisk", "Chain", "Risk", "SAFE", "Service", "UNSAFE", "ccf_groups",
           "drives_output", "risk", "risk_chain", "risk_obstacle", "service_measure", "starting",
           "unit_coverage", "unit_rates"]

SAFE = "safe"
UNSAFE = "unsafe"
LATENT = "latent"
HIDDEN = "hidden"
MASKING = "masking"
DEGRADED = "degraded"
FAIL_SAFE = "fail_safe"
"""The service of an application in its safe state (``SERVICES`` of
:mod:`safesadf.patterns.modes`)."""


# ---------------------------------------------------------------------------
# The chain
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Chain:
    """A continuous-time Markov chain with optional periodic proof tests.

    ``rates`` maps pairs of distinct states to transition rates per hour; a
    state without outgoing rates is absorbing. ``tests`` maps states to the
    state that a proof test at ``test_interval``, ``2·test_interval``, ...
    moves them to (IEC 61508-6, B.5.2.1: the linking matrix of the multiphase
    model); without ``test_interval`` there are no tests.
    """
    states: tuple[str, ...]
    rates: Mapping[tuple[str, str], float]
    initial: str
    tests: Mapping[str, str] = field(default_factory=dict)
    test_interval: float | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "states", tuple(self.states))
        object.__setattr__(self, "rates", MappingProxyType(
            {k: float(v) for k, v in self.rates.items() if v != 0}))
        object.__setattr__(self, "tests", MappingProxyType(dict(self.tests)))
        known = set(self.states)
        if len(known) != len(self.states):
            raise ValueError("a state is named twice")
        if self.initial not in known:
            raise ValueError(f"initial state {self.initial!r} is not a state")
        for (a, b), r in self.rates.items():
            if a not in known or b not in known or a == b:
                raise ValueError(f"rate {a!r} -> {b!r}: not a pair of distinct states")
            if not 0 < r < float("inf"):
                raise ValueError(f"rate {a!r} -> {b!r} is {r}; rates are positive and finite")
        for a, b in self.tests.items():
            if a not in known or b not in known:
                raise ValueError(f"proof test {a!r} -> {b!r}: unknown state")
        if self.test_interval is not None and not 0 < self.test_interval < float("inf"):
            raise ValueError(f"test interval {self.test_interval} must be positive")

    def rate(self, a: str, b: str) -> float:
        return self.rates.get((a, b), 0.0)

    def generator(self) -> np.ndarray:
        """The generator matrix in the order of ``states``."""
        index = {s: i for i, s in enumerate(self.states)}
        q = np.zeros((len(self.states), len(self.states)))
        for (a, b), r in self.rates.items():
            q[index[a], index[b]] += r
        q[np.diag_indices_from(q)] = -q.sum(axis=1)
        return q

    def distribution(self, t: float) -> dict[str, float]:
        """The probability of every state at time ``t`` hours, starting in
        ``initial``, after the proof tests at the multiples of
        ``test_interval`` up to ``t``."""
        if not 0 <= t < float("inf"):
            raise ValueError(f"time {t} must be finite and not negative")
        index = {s: i for i, s in enumerate(self.states)}
        q = self.generator()
        p = np.zeros(len(self.states))
        p[index[self.initial]] = 1.0
        tau = self.test_interval
        if tau is not None and self.tests:
            phases, rest = self._phases(t)
            step = expm(q * tau)
            link = self._link()
            for _ in range(phases):
                p = p @ step @ link
            if rest > 0:
                p = p @ expm(q * rest)
        elif t > 0:
            p = p @ expm(q * t)
        p = np.clip(p, 0.0, None)
        return {s: float(p[i]) for s, i in index.items()}

    def occupancy(self, t: float) -> dict[str, float]:
        """The expected fraction of the first ``t`` hours that the chain
        spends in every state: the time average of :meth:`distribution`.

        Between proof tests the average over a phase of ``h`` hours is
        ``p int_0^1 e^{Q h s} ds``, a block of the exponential of the
        augmented matrix ``[[Q h, I], [0, 0]]``.
        """
        if not 0 < t < float("inf"):
            raise ValueError(f"time {t} must be finite and positive")
        n = len(self.states)
        index = {s: i for i, s in enumerate(self.states)}
        q = self.generator()

        def phase(h: float) -> tuple[np.ndarray, np.ndarray]:
            both = np.zeros((2 * n, 2 * n))
            both[:n, :n] = q * h
            both[:n, n:] = np.eye(n)
            e = expm(both)
            return e[:n, :n], e[:n, n:]

        spans, link = [t], np.eye(n)
        if self.test_interval is not None and self.tests:
            phases, rest = self._phases(t)
            spans = [self.test_interval] * phases + ([rest] if rest > 0 else [])
            link = self._link()
        p = np.zeros(n)
        p[index[self.initial]] = 1.0
        spent = np.zeros(n)
        known: dict[float, tuple[np.ndarray, np.ndarray]] = {}
        for h in spans:
            if h not in known:
                known[h] = phase(h)
            step, average = known[h]
            spent += p @ average * (h / t)
            p = p @ step @ link                              # after the last phase: unused
        spent = np.clip(spent, 0.0, None)
        return {s: float(spent[i]) for s, i in index.items()}

    def _phases(self, t: float) -> tuple[int, float]:
        """The proof-test intervals that fit into ``t``, and the rest."""
        phases, rest = divmod(t, self.test_interval)
        # a remainder that is rounding noise of a whole number of phases
        if rest > self.test_interval * (1 - 1e-12):
            phases, rest = phases + 1, 0.0
        return int(phases), rest

    def _link(self) -> np.ndarray:
        """The linking matrix of a proof test."""
        index = {s: i for i, s in enumerate(self.states)}
        link = np.eye(len(self.states))
        for a, b in self.tests.items():
            link[index[a], index[a]] = 0.0
            link[index[a], index[b]] = 1.0
        return link


# ---------------------------------------------------------------------------
# Results
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Service:
    """The service of an application over the mission time
    (docs/design.md#risk-figure-options): the expected fractions of the
    mission in which it delivers its full function (``operational``) and a
    degraded one (``degraded``), and the expected number of safe stops per
    hour of the mission (``stop_rate``; a stop that a proof test plans is not
    counted). The rest of the mission it is stopped, in its fail-safe mode or
    has failed dangerously."""
    operational: float
    degraded: float
    stop_rate: float


@dataclass(frozen=True)
class AppRisk:
    """The risk figure of one application.

    ``unsafe`` is the probability of a dangerous failure by the mission time
    and ``pfh`` that probability per hour; ``safe`` the probability that the
    application is stopped in its safe state at the mission time (without
    repair: that it has stopped by then). ``service`` is the service measure,
    if the parameters ask for it; ``safety_related`` says whether the figure
    counts in the design's sum.
    """
    application: str
    pfh: float
    unsafe: float
    safe: float
    chain: Chain
    service: Service | None = None
    safety_related: bool = True


@dataclass(frozen=True)
class Risk:
    """The risk figure of a design: ``pfh``, the sum of the average
    frequencies of dangerous failure of the safety-related applications over
    ``mission_time`` hours, and the figure of each application."""
    pfh: float
    applications: Mapping[str, AppRisk]
    mission_time: float

    def __post_init__(self) -> None:
        object.__setattr__(self, "applications", MappingProxyType(dict(self.applications)))


# ---------------------------------------------------------------------------
# From a design to its chains
# ---------------------------------------------------------------------------
def risk(problem: Problem, design: Design, timing: ModeTiming | None = None,
         backend: AnalysisBackend | None = None,
         superposition: Superposition | None = None) -> Risk:
    """The risk figure of a design (docs/design.md#risk-figure).

    The parameters come from the safety specification's ``<risk>`` element,
    the failure rates from the platform. The takeover latencies are needed
    only for applications with a process safety time: they come from
    ``timing``, or :func:`~safesadf.evaluate.timing.mode_timing` computes
    them with ``backend`` (SDF3 by default). Raises
    :class:`~safesadf.model.errors.InputError` when a parameter or a failure
    rate is missing, and :class:`~safesadf.design.DesignMismatch` when the
    design does not fit the problem.
    """
    params = _params(problem)
    apps = [g.name for g in problem.applications]
    timed = any(problem.process_safety_time(a) is not None for a in apps)
    if timed and timing is None:
        timing = mode_timing(problem, design, backend, superposition)
    if timing is not None:
        if timed and not timing.with_latency:
            raise ValueError("the timing has no takeover latencies (mode_timing(..., "
                             "latency=False)), but an application has a process safety time")
        health = timing.health
    else:
        health = checked_health(problem, design, superposition)
    rates = unit_rates(problem, health)
    found = {}
    for app in apps:
        late = timing.late(app) if timing is not None else frozenset()
        chain = risk_chain(problem, health, app, rates, late, params)
        dist = chain.distribution(params.mission_time)
        found[app] = AppRisk(app, dist[UNSAFE] / params.mission_time, dist[UNSAFE], dist[SAFE],
                             chain, service_measure(health, app, chain, params.mission_time)
                             if params.service else None,
                             problem.safety.application(app).safety_related)
    return Risk(sum(a.pfh for a in found.values() if a.safety_related), found,
                params.mission_time)


def risk_obstacle(problem: Problem) -> str | None:
    """Why the risk figure is not defined for every design of ``problem``, or
    ``None`` when it is: the designs have health scenarios, the safety
    specification states ``<risk>`` and a fault unit of hardware, and every
    card (or core type, for fault unit ``core``) states its failure rate."""
    if not problem.modal:
        return ("the risk figure is that of designs with health scenarios, but no pattern of "
                "the problem's catalogue states modes")
    if problem.safety.risk is None:
        return ("the safety specification has no <risk> element: the risk figure needs its "
                "coverage, beta and mission_time")
    platform = problem.platform
    if problem.safety.fault_unit == "node":
        return ("the risk figure needs failure rates of hardware: fault units 'fcr' or 'core', "
                "not 'node'")
    if problem.safety.fault_unit == "fcr":
        without = sorted({f.template for f in platform.fcrs
                          if platform.template(f.template).failure_rate is None})
        what = "card templates"
    else:
        without = sorted({ct.model for ct in platform.core_types if ct.failure_rate is None})
        what = "core types"
    if without:
        return (f"platform {platform.name!r}: {what} {without} state no failure_rate, which the "
                f"risk figure needs")
    return None


def unit_rates(problem: Problem, health: HealthModel) -> dict[str, float]:
    """The failure rate per hour of every fault unit of a health model: the
    card's template for ``fcr`` units, the core type for ``core`` units.
    ``node`` units, the loss of one software channel, model systematic
    faults, which the probability model leaves out
    (docs/design.md#risk-figure)."""
    granularity = problem.safety.fault_unit
    platform = problem.platform
    if granularity == "node":
        raise InputError("the risk figure needs failure rates of hardware: fault units 'fcr' or "
                         "'core'; fault unit 'node' models systematic faults of software, "
                         "which the probability model leaves out")
    out: dict[str, float] = {}
    for u in health.units:
        part, where = _part(problem, u)
        if part.failure_rate is None:
            raise InputError(f"platform {platform.name!r}: {where} states no failure_rate, "
                             f"which the risk figure needs for fault unit {u.name!r}")
        out[u.name] = part.failure_rate
    return out


def unit_coverage(problem: Problem, health: HealthModel, params: RiskSpec) -> dict[str, float]:
    """The coverage of every fault unit: that of its card's template
    (``fcr``) or its core type (``core``), else the one of ``params``."""
    out: dict[str, float] = {}
    for u in health.units:
        own = None if problem.safety.fault_unit == "node" else _part(problem, u)[0].coverage
        out[u.name] = params.coverage if own is None else own
    return out


def _part(problem: Problem, u: FaultUnit) -> tuple[FcrTemplate | CoreType, str]:
    """What a hardware unit is made of, which states its rate and coverage,
    and how the platform file names it."""
    platform = problem.platform
    slot = platform.slots[min(u.slots)]
    if problem.safety.fault_unit == "fcr":
        template = platform.template(platform.fcrs[slot.fcr].template)
        return template, f"<fcr_template name={template.name!r}>"
    return slot.core_type, f"<processor model={slot.core_type.model!r}>"


def drives_output(problem: Problem, health: HealthModel, node: str) -> bool:
    """Whether a wrong result of ``node``, which no detector notices, reaches
    its application's output: true for an actor without a pattern, for the
    role that produces a pattern's output, and for the owner of a pattern
    that does not mask a faulty channel (``failure_mode`` other than
    ``masking``); false for spares, checkers and voted channels."""
    role = health.roles[node]
    template = _template(problem, role.pattern)
    if template is None:
        return True
    if role.role == template.output_from:
        return True
    return role.role == OWNER and template.failure_mode != MASKING


def ccf_groups(problem: Problem, health: HealthModel) -> tuple[frozenset[str], ...]:
    """The groups of fault units that a common-cause failure takes together:
    per actor with at least two identical channels (the owner and the roles
    whose WCET key is the owner's, ``<owner>``), the units that hold them, if
    there are at least two; groups that share a unit are merged."""
    unit_of: dict[str, set[str]] = {}
    for u in health.units:
        for n in u.members:
            unit_of.setdefault(n, set()).add(u.name)
    channels: dict[str, dict[str, set[str]]] = {}         # actor -> channel role -> units
    for node, role in health.roles.items():
        template = _template(problem, role.pattern)
        if role.role == OWNER or (template is not None and any(
                c.role == role.role and c.wcet_type == OWNER_PLACEHOLDER
                for c in template.components)):
            channels.setdefault(role.actor, {})[role.role] = unit_of.get(node, set())
    groups: list[set[str]] = []
    for roles in channels.values():
        units = set().union(*roles.values())
        if len(roles) < 2 or len(units) < 2:
            continue
        merged = set(units)
        for g in [g for g in groups if g & merged]:
            merged |= g
            groups.remove(g)
        groups.append(merged)
    order = {u.name: i for i, u in enumerate(health.units)}
    return tuple(frozenset(g) for g in sorted(groups, key=lambda g: min(order[u] for u in g)))


def starting(health: HealthModel, app: str, u: FaultUnit) -> frozenset[str]:
    """The nodes of an application that the reaction to the loss of ``u`` has
    to start, to restore or to move, each of which can fail to do so
    (docs/design.md#risk-figure-options): those that fire after the loss and
    did not before, those whose execution time has another WCET key in the
    takeover iteration than before, and those that a recovery moves. None for
    a spare or a channel that has run all along."""
    def keys(mode: str) -> dict[tuple[str, str | None], str]:
        return {(n, s.app_scenarios.get(app)): k for s in health.in_mode(mode)
                for n, k in s.firing.items() if split_node(n)[0] == app}

    before = keys(NOMINAL)
    found = {n for (n, s), k in keys(f"{TAKEOVER}_{u.name}").items() if before.get((n, s)) != k}
    found |= {n for n, s in keys(f"{POST}_{u.name}") if (n, s) not in before}
    moved = health.moves.get(u.name, {})
    found |= {n for n in health.roles if split_node(n)[0] == app
              and any(c in moved for c in health.copies.get(n, ()))}
    return frozenset(found)


def service_measure(health: HealthModel, app: str, chain: Chain, mission: float) -> Service:
    """The service of an application over ``mission`` hours, from the
    expected time in every state of its chain."""
    spent = chain.occupancy(mission)
    full = degraded = stops = 0.0
    for state, share in spent.items():
        if state in (SAFE, UNSAFE):
            continue
        if health.service(state, app) == DEGRADED:               # a post_<unit> state
            degraded += share
        else:
            full += share
        stops += share * chain.rate(state, SAFE)
    return Service(full, degraded, stops)


def risk_chain(problem: Problem, health: HealthModel, app: str, rates: Mapping[str, float],
               late: Collection[str] = (), params: RiskSpec | None = None) -> Chain:
    """The Markov chain of one application (docs/design.md#risk-figure).

    ``rates`` gives the failure rate per hour of every fault unit, ``late``
    the units on whose loss the application's takeover latency exceeds its
    process safety time, ``params`` the coverage, common-cause factors,
    repair time, proof-test interval and options (default: the problem's).
    """
    params = params or _params(problem)
    beta, beta_d = params.beta, params.beta_detected
    coverage = unit_coverage(problem, health, params)
    # where a detected loss leads that ends the function of the application
    stopped = SAFE if problem.safety.application(app).safe_state else UNSAFE
    units = health.units
    mine = {n for n in health.roles if split_node(n)[0] == app}
    # the nodes that the safety-related output depends on (all by default):
    # a failure that leaves them alone is not dangerous
    actors = problem.safety_actors(app)
    vital = {n for n in mine if split_node(health.roles[n].actor)[1] in actors}
    nominal = health.mode_firing(NOMINAL, app) & vital

    def held(mode: str, u: FaultUnit) -> frozenset[str]:
        """The vital nodes that fire on ``u`` in a health mode, where a
        recovery may have moved them."""
        return health.held(mode, u) & vital

    groups = ccf_groups(problem, health)
    grouped = set().union(*groups) if groups else set()

    sleeps = params.dormancy != 1 or params.dormant_coverage is not None

    def failing(u: FaultUnit, mode: str = NOMINAL, lost: str | None = None
                ) -> tuple[float, float]:
        """The rate and the coverage of the failures of ``u`` in a health
        mode: those of a dormant unit when no node of any application fires
        on it there. The unit ``lost``, which has failed already, counts as
        it was built."""
        rate, c = rates[u.name], coverage[u.name]
        if sleeps and u.name != lost and not health.held(mode, u):
            return (params.dormancy * rate,
                    c if params.dormant_coverage is None else params.dormant_coverage)
        return rate, c

    def detected(u: FaultUnit, mode: str = NOMINAL) -> float:
        rate, c = failing(u, mode)
        return c * rate * ((1 - beta_d) if u.name in grouped else 1)

    def undetected(u: FaultUnit, mode: str = NOMINAL) -> float:
        rate, c = failing(u, mode)
        return (1 - c) * rate * ((1 - beta) if u.name in grouped else 1)

    def common(g: frozenset[str], mode: str = NOMINAL, lost: str | None = None
               ) -> tuple[float, float]:
        """The rates of the undetected and the detected common-cause failures
        of a group: the largest over its units."""
        each = [failing(u, mode, lost) for u in units if u.name in g]
        return (max(beta * (1 - c) * rate for rate, c in each),
                max(beta_d * c * rate for rate, c in each))

    def survives(u: FaultUnit) -> bool:
        """Whether the application keeps its function after the loss of
        ``u``: it runs, and not in its fail-safe mode."""
        return health.service(f"{POST}_{u.name}", app) not in (None, FAIL_SAFE)

    def ends(mode: str, u: FaultUnit) -> bool:
        """Whether a detected failure of ``u`` in a later state ends the
        function of the application: a vital node fires on ``u``, or a node
        whose loss stops the application."""
        return bool(held(mode, u)) or (not survives(u) and bool(health.held(mode, u) & mine))

    def silences(u: FaultUnit) -> bool:
        """Whether the application goes on after the loss of ``u`` without one
        of its declared outputs."""
        return bool(problem.safety.application(app).outputs) and any(
            n not in s.firing for s in health.in_mode(f"{POST}_{u.name}")
            for n in health.output_nodes(app, s.name))

    def needs(u: FaultUnit, failed: FaultUnit) -> bool:
        """Whether the reaction to the loss of ``u`` puts the output of an
        actor on ``failed``: after it, a node of an actor that lost a role on
        ``u`` fires there, in a pattern that does not mask a faulty channel."""
        hurt = {health.roles[n].actor for n in u.members & mine}
        after = held(f"{TAKEOVER}_{u.name}", failed) | held(f"{POST}_{u.name}", failed)
        for n in after:
            template = _template(problem, health.roles[n].pattern)
            if health.roles[n].actor in hurt and \
                    (template is None or template.failure_mode != MASKING):
                return True
        return False

    out: dict[tuple[str, str], float] = {}

    def add(a: str, b: str, r: float) -> None:
        if r > 0:
            out[(a, b)] = out.get((a, b), 0.0) + r

    first: dict[str, tuple[FaultUnit, str]] = {}      # state -> failed unit, health mode
    tests: dict[str, str] = {}

    def enter_post(u: FaultUnit) -> str:
        post = f"{POST}_{u.name}"
        if post not in first:
            first[post] = (u, post)
        return post

    for u in units:
        if rates[u.name] == 0:
            continue
        # the guests of a unit need it for their recovery: a unit that holds
        # nothing else is lost like a cold spare
        hit = (u.members | u.guests) & mine
        # a detected loss: the reaction of the composition, where a reaction
        # beyond the process safety time is unsafe (also for an application
        # that a takeover on a shared core only delays); a stop or a switch
        # to the fail-safe mode is safe, if the application has a safe state.
        # A reaction in which a vital node fails to start is unsafe too, and
        # so is one that leaves a safety-related output without a producer.
        if u.name in late or (survives(u) and silences(u)):
            add(NOMINAL, UNSAFE, detected(u))
        elif hit or not survives(u):
            starts = (1 - params.startup_failure) ** len(starting(health, app, u) & vital) \
                if params.startup_failure > 0 else 1.0
            add(NOMINAL, enter_post(u) if survives(u) else stopped, starts * detected(u))
            add(NOMINAL, UNSAFE, (1 - starts) * detected(u))
        if not hit & vital:
            continue
        # an undetected failure
        if any(drives_output(problem, health, n) for n in u.members & nominal):
            add(NOMINAL, UNSAFE, undetected(u))
        else:
            tested = params.proof_test_interval is not None
            findable = params.proof_test_coverage if tested else 1.0
            if findable > 0:
                latent = f"{LATENT}_{u.name}"
                first[latent] = (u, NOMINAL)
                if tested:
                    # a proof test finds the failure and the reaction to the
                    # loss follows; a planned switch is not a takeover under
                    # demand, so the process safety time does not apply, and a
                    # planned stop is safe
                    tests[latent] = enter_post(u) if survives(u) else SAFE
                add(NOMINAL, latent, findable * undetected(u))
            if findable < 1:                              # no proof test finds the rest
                hidden = f"{HIDDEN}_{u.name}"
                first[hidden] = (u, NOMINAL)
                add(NOMINAL, hidden, (1 - findable) * undetected(u))
    for g in groups:
        missed, found = common(g)
        if any(u.members & nominal for u in units if u.name in g):
            add(NOMINAL, UNSAFE, missed)
        if any(ends(NOMINAL, u) for u in units if u.name in g):
            add(NOMINAL, stopped, found)

    # a second failure: detected, the application stops; undetected, unsafe
    for state, (lost, mode) in first.items():
        silent = not state.startswith(f"{POST}_")
        others = [w for w in units if w.name != lost.name]
        holding = {w.name for w in others if held(mode, w)}
        ending = {w.name for w in others if ends(mode, w)}
        for w in others:
            if w.name in ending:
                onto_failed = silent and params.failed_spare == UNSAFE and needs(w, lost)
                add(state, UNSAFE if onto_failed else stopped, detected(w, mode))
            if w.name in holding:
                add(state, UNSAFE, undetected(w, mode))
        for g in groups:
            missed, found = common(g, mode, lost.name)
            if g & holding:
                add(state, UNSAFE, missed)
            if g & ending:
                add(state, stopped, found)

    if params.repair_time is not None:
        for state in first:
            if state.startswith(f"{POST}_"):
                add(state, NOMINAL, 1 / params.repair_time)
        add(SAFE, NOMINAL, 1 / params.repair_time)
    return Chain((NOMINAL, *first, SAFE, UNSAFE), out, NOMINAL, tests,
                 params.proof_test_interval)


# ---------------------------------------------------------------------------
# Internals
# ---------------------------------------------------------------------------
def _params(problem: Problem) -> RiskSpec:
    if problem.safety.risk is None:
        raise InputError("the safety specification has no <risk> element: the risk figure needs "
                         "its coverage, beta and mission_time")
    return problem.safety.risk


def _template(problem: Problem, pattern: str) -> PatternTemplate | None:
    if pattern == NO_PATTERN or problem.catalogue is None:
        return None
    return problem.catalogue.pattern(pattern)

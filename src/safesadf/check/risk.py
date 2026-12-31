"""The checker's own risk figure: a Markov chain per application over the
health modes of its composition, solved by uniformisation in decimal
arithmetic.

Written from the rules of docs/design.md#risk-figure, sharing no code with
:mod:`safesadf.evaluate.risk`. Where an independent route exists, it is
taken:

* The chain is built from the checker's own composition (:mod:`.modes`), its
  own readers (:mod:`.inputs`) and its own exact takeover latencies; its
  states are found by a breadth-first search over the documented events from
  ``nominal``, and its rates are exact fractions.
* The transient distribution comes from uniformisation (Jensen's method):
  ``e^{Qt} = sum_k Poisson(k; L t) P^k`` with ``P = I + Q/L`` and ``L`` the
  largest exit rate, in 50-digit decimal arithmetic, not from a matrix
  exponential in floating point. Every term is non-negative, so nothing
  cancels; the series is cut where the Poisson mass that it leaves out is
  below a budget. The solution states an absolute bound on the error of every
  probability: the mass left out plus the rounding.
* The time spent in a state comes from the integral of the same series,
  ``int_0^h e^{Qs} ds = (1/L) sum_j Poisson(j; L h) sum_{k<j} P^k``, not from
  the exponential of an augmented matrix; it has a bound as well.

States: ``nominal``; ``post_<unit>`` (a detected loss that the application
survives); ``latent_<unit>`` (an undetected failure that does not reach the
output) and ``hidden_<unit>`` (one that no proof test finds either);
``safe``; ``unsafe``.
"""
from __future__ import annotations

import math
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from decimal import Decimal, localcontext
from fractions import Fraction
from types import MappingProxyType

from .inputs import OWNER, OWNER_PLACEHOLDER, Problem, Risk
from .modes import NOMINAL, POST, TAKEOVER, Composition

SAFE, UNSAFE, LATENT, HIDDEN = "safe", "unsafe", "latent", "hidden"
MASKING = "masking"
FAIL_SAFE = "fail_safe"
PRECISION = 50
"""Significant digits of the decimal arithmetic."""
STEP = 8
"""The largest ``L h`` of one uniformisation step: its weights start at
``e^{-8}``, far from any underflow, and the series needs few terms."""
TRUNCATION = Decimal("1e-35")
"""The Poisson mass that one solution may leave out in total."""


class NoRates(ValueError):
    """The fault units of a design have no failure rates: a rate is missing,
    or the units are ``node`` units, which model systematic faults."""


@dataclass(frozen=True)
class Chain:
    """``rates`` maps pairs of distinct states to exact rates per hour;
    ``tests`` maps the states that a proof test empties to where it moves
    them."""
    states: tuple[str, ...]
    rates: Mapping[tuple[str, str], Fraction]
    tests: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "rates", MappingProxyType(dict(self.rates)))
        object.__setattr__(self, "tests", MappingProxyType(dict(self.tests)))


@dataclass(frozen=True)
class Solution:
    """The probability of every state, each within ``bound`` of the exact
    transient probability of the chain."""
    probability: Mapping[str, Decimal]
    bound: Decimal


@dataclass(frozen=True)
class ServiceFigure:
    """The service of an application over the mission: the expected
    fractions of the time at full and at degraded service, each within
    ``bound``, and the expected number of safe stops per hour that no proof
    test planned, within ``stop_bound``."""
    operational: Decimal
    degraded: Decimal
    stop_rate: Decimal
    bound: Decimal
    stop_bound: Decimal


@dataclass(frozen=True)
class AppFigure:
    """The checker's risk figure of one application: ``unsafe`` and ``safe``
    are the probabilities of those states at the mission time, each within
    ``bound``; ``pfh`` is ``unsafe`` per hour of the mission. ``late`` are
    the units on whose loss the exact takeover latency exceeds the process
    safety time; ``service`` is there when the problem asks for it."""
    application: str
    pfh: Decimal
    unsafe: Decimal
    safe: Decimal
    bound: Decimal
    chain: Chain
    late: frozenset[str]
    service: ServiceFigure | None = None


# ---------------------------------------------------------------------------
# Inputs of the chain
# ---------------------------------------------------------------------------
def unit_rates(problem: Problem, comp: Composition) -> dict[str, Fraction]:
    """The failure rate of every fault unit: its card's for ``fcr`` units
    (named ``f<card>``), its core type's for ``core`` units (``s<slot>``)."""
    granularity = problem.safety.fault_unit
    if granularity == "node":
        raise NoRates("fault unit 'node' models systematic faults of software, which have no "
                      "failure rate per hour")
    platform = problem.platform
    out: dict[str, Fraction] = {}
    for name in comp.units:
        index = int(name[1:])
        if granularity == "fcr":
            rate = platform.card_rates[index] if index < len(platform.card_rates) else None
            where = f"card {index}"
        else:
            rate = platform.slots[index].core.rate
            where = f"core type {platform.slots[index].core.model!r}"
        if rate is None:
            raise NoRates(f"{where} states no failure_rate, which fault unit {name} needs")
        out[name] = rate
    return out


def unit_coverages(problem: Problem, comp: Composition) -> dict[str, Fraction]:
    """The probability that a failure of a fault unit is detected: the
    coverage that its card or core type states, else that of ``<risk>``."""
    risk, platform = problem.safety.risk, problem.platform
    assert risk is not None
    out: dict[str, Fraction] = {}
    for name in comp.units:
        own = None
        if problem.safety.fault_unit == "fcr" and int(name[1:]) < len(platform.card_coverages):
            own = platform.card_coverages[int(name[1:])]
        elif problem.safety.fault_unit == "core":
            own = platform.slots[int(name[1:])].core.coverage
        out[name] = risk.coverage if own is None else own
    return out


def identical(problem: Problem, pattern: str | None, role: str) -> bool:
    """Whether a role is an identical channel of its actor: the owner, or a
    component whose WCET type is the owner's (``<owner>``)."""
    if role == OWNER:
        return True
    if pattern is None:
        return False
    return any(r == role and t == OWNER_PLACEHOLDER for r, t in problem.pattern(pattern).components)


def ccf_groups(problem: Problem, comp: Composition) -> tuple[frozenset[str], ...]:
    """The common-cause groups: per actor with at least two identical
    channels, the units that hold them, when there are at least two; groups
    that share a unit are merged."""
    holders: dict[tuple[str, str], set[str]] = {}
    for u, members in comp.units.items():
        for m in members:
            holders.setdefault(m, set()).add(u)
    roles: dict[tuple[str, str], set[str]] = {}
    units: dict[tuple[str, str], set[str]] = {}
    for (app, node), (actor, pattern, role) in comp.roles.items():
        if identical(problem, pattern, role):
            roles.setdefault((app, actor), set()).add(role)
            units.setdefault((app, actor), set()).update(holders.get((app, node), ()))
    found: list[set[str]] = []
    for key, held in units.items():
        if len(roles[key]) < 2 or len(held) < 2:
            continue
        group = set(held)
        for other in [g for g in found if g & group]:
            group |= other
            found.remove(other)
        found.append(group)
    rank = {u: i for i, u in enumerate(comp.units)}
    return tuple(frozenset(g) for g in sorted(found, key=lambda g: min(rank[u] for u in g)))


def drives_output(problem: Problem, comp: Composition, node: tuple[str, str]) -> bool:
    """Whether an undetected wrong result of a node reaches the output: an
    actor without a pattern, the role named by ``output_from``, or the owner
    of a pattern that does not mask a faulty channel."""
    _, pattern, role = comp.roles[node]
    if pattern is None:
        return True
    p = problem.pattern(pattern)
    return role == p.output_from or (role == OWNER and p.failure_mode != MASKING)


def firing(comp: Composition, health: str, app: str) -> frozenset[tuple[str, str]]:
    """The nodes of an application that fire in some scenario of a health
    mode."""
    return frozenset(comp.node_of[c] for sc in comp.in_mode(health) for c in sc.firing
                     if comp.node_of[c][0] == app)


def beginning(comp: Composition, app: str, unit: str) -> frozenset[tuple[str, str]]:
    """The nodes of an application that must start, restore or move when
    ``unit`` is lost, copy by copy against the nominal scenario with the same
    scenario of the application: a copy that fires after the loss only, one
    that takes another WCET key in the takeover iteration, and one that the
    recovery puts on another slot."""
    before = {sc.app_scenarios.get(app): sc.firing for sc in comp.in_mode(NOMINAL)}
    copies = set(comp.settled.get(unit, ()))
    for sc in comp.scenarios.values():
        if sc.unit != unit:
            continue
        usual = before[sc.app_scenarios.get(app)]
        for c, key in sc.firing.items():
            if c not in usual or (sc.kind == TAKEOVER and usual[c] != key):
                copies.add(c)
    return frozenset(comp.node_of[c] for c in copies if comp.node_of[c][0] == app)


def mute(problem: Problem, comp: Composition, app: str, unit: str) -> bool:
    """Whether a copy that produces a declared output of the application no
    longer fires in some scenario after the loss of ``unit``."""
    return app in problem.safety.outputs and any(
        c not in sc.firing for sc in comp.in_mode(f"{POST}_{unit}")
        for c in comp.outputs[(app, sc.app_scenarios.get(app))])


def leans_on(problem: Problem, comp: Composition, app: str, unit: str, failed: str) -> bool:
    """Whether the reaction of an application to the loss of ``unit`` relies on
    the unit ``failed``: an actor that loses a role on ``unit`` has a copy
    that fires on ``failed`` afterwards, and its pattern masks no faulty
    channel."""
    hurt = {comp.roles[m][0] for m in comp.units[unit] if m[0] == app}
    slots = {**comp.home, **comp.settled.get(unit, {})}
    for sc in comp.scenarios.values():
        if sc.unit != unit:
            continue
        for c in sc.firing:
            node = comp.node_of[c]
            if node[0] != app or not comp.counts(node) \
                    or comp.unit_of_slot.get(slots[c]) != failed:
                continue
            actor, pattern, _ = comp.roles[node]
            if actor in hurt and (pattern is None
                                  or problem.pattern(pattern).failure_mode != MASKING):
                return True
    return False


# ---------------------------------------------------------------------------
# The chain
# ---------------------------------------------------------------------------
def chain(problem: Problem, comp: Composition, app: str, rates: Mapping[str, Fraction],
          groups: Collection[frozenset[str]], late: Collection[str], risk: Risk) -> Chain:
    """The chain of one application (docs/design.md#risk-figure), found by a
    breadth-first search over the events from ``nominal``."""
    beta, beta_d = risk.beta, risk.beta_detected
    covered = unit_coverages(problem, comp)
    grouped = set().union(*groups) if groups else set()
    stop = UNSAFE if app in problem.safety.no_safe_state else SAFE

    def split(u: str, health: str, lost: str | None) -> tuple[Fraction, Fraction]:
        """The rates of the detected and of the undetected failures of a unit
        in a health mode. A unit other than the failed one is dormant when no
        copy of any application fires on it."""
        rate, c = rates[u], covered[u]
        if u != lost and not comp.held(health, u):
            rate *= risk.dormancy
            c = c if risk.dormant_coverage is None else risk.dormant_coverage
        return c * rate, (1 - c) * rate

    def detected(u: str, health: str) -> Fraction:
        return split(u, health, None)[0] * ((1 - beta_d) if u in grouped else 1)

    def undetected(u: str, health: str) -> Fraction:
        return split(u, health, None)[1] * ((1 - beta) if u in grouped else 1)

    def survives(u: str) -> bool:
        return comp.service(f"{POST}_{u}", app) not in (None, FAIL_SAFE)

    nominal = firing(comp, NOMINAL, app)
    # transient state -> (the unit that failed, the health mode the
    # application is in)
    known: dict[str, tuple[str | None, str]] = {NOMINAL: (None, NOMINAL)}
    queue = [NOMINAL]
    out: dict[tuple[str, str], Fraction] = {}
    tests: dict[str, str] = {}

    def reach(state: str, lost: str, mode: str) -> str:
        if state not in known:
            known[state] = (lost, mode)
            queue.append(state)
        return state

    def post(u: str) -> str:
        return reach(f"{POST}_{u}", u, f"{POST}_{u}")

    def busy(mode: str, u: str) -> bool:
        """Whether a node that the application's output depends on fires on
        ``u`` in a mode."""
        return any(m[0] == app and comp.counts(m) for m in comp.held(mode, u))

    def fatal(mode: str, u: str) -> bool:
        """Whether the detected loss of ``u`` in a mode in which no reaction
        covers it ends the application's function. An actor that no output
        depends on matters only when its own loss stops the application."""
        return busy(mode, u) or (not survives(u) and any(m[0] == app for m in comp.held(mode, u)))

    def add(a: str, b: str, rate: Fraction) -> None:
        if rate > 0:
            out[(a, b)] = out.get((a, b), Fraction(0)) + rate

    while queue:
        state = queue.pop(0)
        lost, health = known[state]
        for u, members in comp.units.items():
            if rates[u] == 0 or u == lost:
                continue
            held = {m for m in members if m[0] == app}
            spare = {m for m in comp.awaited(u) if m[0] == app}
            if state == NOMINAL:
                # first failure, detected: a reaction beyond the process
                # safety time is unsafe, and so is one in which a node does
                # not start; a stop or a fail-safe service is safe, unless the
                # application has no safe state
                ready = (1 - risk.startup) ** sum(
                    comp.counts(m) for m in beginning(comp, app, u))
                if u in late or (survives(u) and mute(problem, comp, app, u)):
                    add(state, UNSAFE, detected(u, health))
                elif not survives(u):
                    add(state, stop, ready * detected(u, health))
                    add(state, UNSAFE, (1 - ready) * detected(u, health))
                elif held or spare:
                    add(state, post(u), ready * detected(u, health))
                    add(state, UNSAFE, (1 - ready) * detected(u, health))
                held, spare = ({m for m in x if comp.counts(m)} for x in (held, spare))
                if not held and not spare:
                    continue
                # first failure, undetected
                if any(drives_output(problem, comp, m) for m in held & nominal):
                    add(state, UNSAFE, undetected(u, health))
                    continue
                # proof tests find a share of the failures and never the rest
                share = risk.findable if risk.interval is not None else Fraction(1)
                if share:
                    latent = reach(f"{LATENT}_{u}", u, NOMINAL)
                    add(state, latent, share * undetected(u, health))
                    if risk.interval is not None:
                        tests[latent] = post(u) if survives(u) else SAFE
                if share < 1:
                    add(state, reach(f"{HIDDEN}_{u}", u, NOMINAL),
                        (1 - share) * undetected(u, health))
            elif fatal(health, u):
                # a second failure: no reaction covers it. After a silent
                # failure the reaction may even switch to the failed unit.
                blind = risk.spare_unsafe and health == NOMINAL and lost is not None \
                    and leans_on(problem, comp, app, u, lost)
                add(state, UNSAFE if blind else stop, detected(u, health))
                if busy(health, u):
                    add(state, UNSAFE, undetected(u, health))
        for g in groups:
            parts = [split(w, health, lost) for w in g]
            if any(busy(health, w) for w in g if w != lost):
                add(state, UNSAFE, beta * max(missed for _, missed in parts))
            if any(fatal(health, w) for w in g if w != lost):
                add(state, stop, beta_d * max(found for found, _ in parts))
        if risk.repair is not None and state.startswith(f"{POST}_"):
            add(state, NOMINAL, 1 / risk.repair)
    if risk.repair is not None:
        add(SAFE, NOMINAL, 1 / risk.repair)
    return Chain((*known, SAFE, UNSAFE), out, tests)


# ---------------------------------------------------------------------------
# Transient solution
# ---------------------------------------------------------------------------
def _dec(x: Fraction | int) -> Decimal:
    x = Fraction(x)
    return Decimal(x.numerator) / Decimal(x.denominator)


def solve(ch: Chain, mission: Fraction, interval: Fraction | None = None,
          initial: str = NOMINAL) -> Solution:
    """The distribution at ``mission`` hours, starting in ``initial``, with
    the proof tests at every multiple of ``interval`` up to ``mission``
    included: ``p(0) (e^{Q T1} L)^k e^{Q r}`` with ``mission = k T1 + r``."""
    with localcontext() as ctx:
        ctx.prec = PRECISION
        n = len(ch.states)
        index = {s: i for i, s in enumerate(ch.states)}
        q, leaving, lam = _generator(ch)
        phases, spans = _spans(ch, mission, interval)

        def steps(t: Fraction) -> int:
            return _steps(lam, t)

        budget = TRUNCATION / max(1, sum(steps(t) for t in spans))
        p = [Decimal(0)] * n
        p[index[initial]] = Decimal(1)
        bound, depth = Decimal(0), 0
        cache: dict[Fraction, tuple[list[list[Decimal]], Decimal, int]] = {}
        for k, t in enumerate(spans):
            if lam > 0 and t > 0:
                if t not in cache:
                    cache[t] = _power(q, leaving, lam, t, steps(t), budget)
                e, tail, levels = cache[t]
                p = [sum(p[i] * e[i][j] for i in range(n)) for j in range(n)]
                bound += tail
                depth += levels + 1
            if k < phases:
                for a, b in ch.tests.items():
                    p[index[b]] += p[index[a]]
                    p[index[a]] = Decimal(0)
        # every operation is a sum of products of non-negative numbers, so
        # the relative rounding error stays below (n + 2) u per level of the
        # computation, with u = 10^(1 - PRECISION)
        bound += (n + 2) * Decimal(10) ** (1 - PRECISION) * max(depth, 1)
        return Solution(MappingProxyType({s: +p[i] for s, i in index.items()}), bound)


def _generator(ch: Chain) -> tuple[list[list[Fraction]], list[Fraction], Fraction]:
    """The rates as a matrix, the exit rate of every state, the largest."""
    n = len(ch.states)
    index = {s: i for i, s in enumerate(ch.states)}
    q = [[Fraction(0)] * n for _ in range(n)]
    for (a, b), r in ch.rates.items():
        q[index[a]][index[b]] += r
    leaving = [sum(row) for row in q]
    return q, leaving, max(leaving)


def _spans(ch: Chain, mission: Fraction, interval: Fraction | None
           ) -> tuple[int, list[Fraction]]:
    """The times between proof tests up to the mission time, and how many of
    them end with a test."""
    if not ch.tests or interval is None:
        return 0, [Fraction(mission)]
    phases, rest = divmod(Fraction(mission), Fraction(interval))
    return int(phases), [Fraction(interval)] * int(phases) + ([rest] if rest else [])


def _steps(lam: Fraction, t: Fraction) -> int:
    return max(1, math.ceil(lam * t / STEP))


def time_spent(ch: Chain, mission: Fraction, interval: Fraction | None = None,
               initial: str = NOMINAL) -> Solution:
    """The expected fraction of the mission that the chain spends in every
    state. The sum over any set of states is within the bound too."""
    with localcontext() as ctx:
        ctx.prec = PRECISION
        n = len(ch.states)
        index = {s: i for i, s in enumerate(ch.states)}
        q, leaving, lam = _generator(ch)
        phases, spans = _spans(ch, mission, interval)
        budget = TRUNCATION / max(1, sum(_steps(lam, t) for t in spans))
        p = [Decimal(0)] * n
        p[index[initial]] = Decimal(1)
        hours = [Decimal(0)] * n
        behind = error = Decimal(0)          # of p, and of the hours so far
        depth = 0
        cache: dict[Fraction, tuple] = {}
        for k, t in enumerate(spans):
            if lam == 0:
                hours = [h + x * _dec(t) for h, x in zip(hours, p)]
                continue
            if t not in cache:
                cache[t] = _integral(q, leaving, lam, t, _steps(lam, t), budget)
            e, spent, tail, missing, levels = cache[t]
            hours = [hours[j] + sum(p[i] * spent[i][j] for i in range(n)) for j in range(n)]
            error += missing + behind * _dec(t)
            p = [sum(p[i] * e[i][j] for i in range(n)) for j in range(n)]
            behind += tail
            depth += levels + 1
            if k < phases:
                for a, b in ch.tests.items():
                    p[index[b]] += p[index[a]]
                    p[index[a]] = Decimal(0)
        whole = _dec(mission)
        bound = error / whole + (n + 2) * Decimal(10) ** (1 - PRECISION) * max(depth, 1)
        return Solution(MappingProxyType({s: hours[i] / whole for s, i in index.items()}), bound)


def _integral(q: list[list[Fraction]], leaving: list[Fraction], lam: Fraction, t: Fraction,
              m: int, budget: Decimal) -> tuple:
    """``E = e^{Q t}`` and ``J = int_0^t e^{Q s} ds`` from m steps of ``h =
    t/m``. One step sums the Poisson series; its J is ``(1/L) sum_j w_j
    (P^0 + ... + P^{j-1})``, and cutting it after j = k leaves out at most
    ``(1/L) sum_{j>k} j w_j = h P(N >= k)``. Steps combine as ``(E, J)(E', J')
    = (E E', J + E J')``. Returns E, J, the bound on what E leaves out, that
    of J in hours, and the depth of the computation."""
    n = len(q)
    y = lam * t / m
    yd = _dec(y)
    move = [[_dec((1 - leaving[i] / lam) if i == j else q[i][j] / lam) for j in range(n)]
            for i in range(n)]
    w = (-yd).exp()
    power = [[Decimal(int(i == j)) for j in range(n)] for i in range(n)]
    e = [[w * x for x in row] for row in power]
    j_sum = [[Decimal(0)] * n for _ in range(n)]
    before = [[Decimal(0)] * n for _ in range(n)]            # P^0 + ... + P^(k-1)
    k = 0
    while True:
        k += 1
        before = _add(before, power)
        power = _mul(power, move)
        w = w * yd / k
        e = _add(e, [[w * x for x in row] for row in power])
        j_sum = _add(j_sum, [[w * x for x in row] for row in before])
        if k + 2 > y:
            tail = w * yd / (k + 1) * (k + 2) / (k + 2 - yd)      # P(N > k), from above
            if w + tail <= budget:
                break
    step = e, [[x / _dec(lam) for x in row] for row in j_sum]
    done: tuple | None = None
    left, levels = m, 2 * (k + 1)
    while left:
        if left & 1:
            done = step if done is None else _join(done, step)
            levels += 1
        left >>= 1
        if left:
            step = _join(step, step)
            levels += 1
    assert done is not None
    return *done, tail * m, _dec(t) * (w + tail + m * tail), levels


def _join(a: tuple, b: tuple) -> tuple:
    return _mul(a[0], b[0]), _add(a[1], _mul(a[0], b[1]))


def _add(a: list[list[Decimal]], b: list[list[Decimal]]) -> list[list[Decimal]]:
    return [[x + y for x, y in zip(r, s)] for r, s in zip(a, b)]


def _power(q: list[list[Fraction]], leaving: list[Fraction], lam: Fraction, t: Fraction, m: int,
           budget: Decimal) -> tuple[list[list[Decimal]], Decimal, int]:
    """``e^{Q t}`` as the m-th power of one uniformisation step of ``t/m``:
    the matrix, the Poisson mass it leaves out (m times that of a step, which
    is at most ``budget``), and the number of matrix products in it."""
    n = len(q)
    y = lam * t / m
    yd = _dec(y)
    rows = [[(j, _dec(q[i][j] / lam)) for j in range(n) if j != i and q[i][j]]
            + [(i, _dec(1 - leaving[i] / lam))] for i in range(n)]
    w = (-yd).exp()
    power = [[Decimal(int(i == j)) for j in range(n)] for i in range(n)]
    step = [[w * x for x in row] for row in power]
    k = 0
    while True:
        k += 1
        nxt = []
        for row in power:
            new = [Decimal(0)] * n
            for l, x in enumerate(row):
                if x:
                    for j, v in rows[l]:
                        new[j] += x * v
            nxt.append(new)
        power = nxt
        w = w * yd / k
        for i in range(n):
            for j in range(n):
                step[i][j] += w * power[i][j]
        if k + 2 > y:
            tail = w * yd / (k + 1) * (k + 2) / (k + 2 - yd)
            if tail <= budget:
                break
    result: list[list[Decimal]] | None = None
    base, e, levels = step, m, k + 1
    while e:
        if e & 1:
            result = base if result is None else _mul(result, base)
            levels += 1
        e >>= 1
        if e:
            base = _mul(base, base)
            levels += 1
    assert result is not None
    return result, tail * m, levels


def _mul(a: list[list[Decimal]], b: list[list[Decimal]]) -> list[list[Decimal]]:
    n = len(a)
    return [[sum((a[i][l] * b[l][j] for l in range(n)), Decimal(0)) for j in range(n)]
            for i in range(n)]


# ---------------------------------------------------------------------------
# The figure of an application
# ---------------------------------------------------------------------------
def service_figure(comp: Composition, app: str, ch: Chain, risk: Risk) -> ServiceFigure:
    """The service of an application: the time in every state that runs, by
    the service of its health mode, and the expected number of events that
    lead to ``safe``, which is the time in each state times its rate."""
    sol = time_spent(ch, risk.mission, risk.interval)
    running = [s for s in ch.states if s not in (SAFE, UNSAFE)]
    weak = {s for s in running if comp.service(s, app) == "degraded"}
    to_safe = {a: _dec(r) for (a, b), r in ch.rates.items() if b == SAFE}
    with localcontext() as ctx:
        ctx.prec = PRECISION
        time = sol.probability
        return ServiceFigure(
            sum((time[s] for s in running if s not in weak), Decimal(0)),
            sum((time[s] for s in weak), Decimal(0)),
            sum((time[s] * r for s, r in to_safe.items()), Decimal(0)),
            sol.bound, sol.bound * max(to_safe.values(), default=Decimal(0)))


def app_figure(problem: Problem, comp: Composition, app: str, rates: Mapping[str, Fraction],
               groups: Collection[frozenset[str]], late: Collection[str]) -> AppFigure:
    """The risk figure of one application at the problem's mission time."""
    risk = problem.safety.risk
    assert risk is not None
    ch = chain(problem, comp, app, rates, groups, late, risk)
    sol = solve(ch, risk.mission, risk.interval)
    with localcontext() as ctx:
        ctx.prec = PRECISION
        unsafe, safe = sol.probability[UNSAFE], sol.probability[SAFE]
        return AppFigure(app, unsafe / _dec(risk.mission), unsafe, safe, sol.bound, ch,
                         frozenset(late),
                         service_figure(comp, app, ch, risk) if risk.service else None)

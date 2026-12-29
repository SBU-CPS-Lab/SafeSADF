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

States: ``nominal``; ``post_<unit>`` (a detected loss that the application
survives); ``latent_<unit>`` (an undetected failure that does not reach the
output); ``safe``; ``unsafe``.
"""
from __future__ import annotations

import math
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from decimal import Decimal, localcontext
from fractions import Fraction
from types import MappingProxyType

from .inputs import OWNER, OWNER_PLACEHOLDER, Problem, Risk
from .modes import NOMINAL, POST, Composition

SAFE, UNSAFE, LATENT = "safe", "unsafe", "latent"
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
class AppFigure:
    """The checker's risk figure of one application: ``unsafe`` and ``safe``
    are the probabilities of those states at the mission time, each within
    ``bound``; ``pfh`` is ``unsafe`` per hour of the mission. ``late`` are
    the units on whose loss the exact takeover latency exceeds the process
    safety time."""
    application: str
    pfh: Decimal
    unsafe: Decimal
    safe: Decimal
    bound: Decimal
    chain: Chain
    late: frozenset[str]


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


# ---------------------------------------------------------------------------
# The chain
# ---------------------------------------------------------------------------
def chain(problem: Problem, comp: Composition, app: str, rates: Mapping[str, Fraction],
          groups: Collection[frozenset[str]], late: Collection[str], risk: Risk) -> Chain:
    """The chain of one application (docs/design.md#risk-figure), found by a
    breadth-first search over the events from ``nominal``."""
    c, beta, beta_d = risk.coverage, risk.beta, risk.beta_detected
    grouped = set().union(*groups) if groups else set()

    def detected(u: str) -> Fraction:
        return c * rates[u] * ((1 - beta_d) if u in grouped else 1)

    def undetected(u: str) -> Fraction:
        return (1 - c) * rates[u] * ((1 - beta) if u in grouped else 1)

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
        """Whether a node of the application fires on ``u`` in a mode."""
        return any(m[0] == app for m in comp.held(mode, u))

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
                # safety time is unsafe; a stop or a fail-safe service safe
                if u in late:
                    add(state, UNSAFE, detected(u))
                elif not survives(u):
                    add(state, SAFE, detected(u))
                elif held or spare:
                    add(state, post(u), detected(u))
                if not held and not spare:
                    continue
                # first failure, undetected
                if any(drives_output(problem, comp, m) for m in held & nominal):
                    add(state, UNSAFE, undetected(u))
                else:
                    latent = reach(f"{LATENT}_{u}", u, NOMINAL)
                    add(state, latent, undetected(u))
                    if risk.interval is not None:
                        tests[latent] = post(u) if survives(u) else SAFE
            elif busy(health, u):
                # a second failure: no reaction covers it
                add(state, SAFE, detected(u))
                add(state, UNSAFE, undetected(u))
        for g in groups:
            if any(busy(health, w) for w in g if w != lost):
                worst = max(rates[w] for w in g)
                add(state, UNSAFE, beta * (1 - c) * worst)
                add(state, SAFE, beta_d * c * worst)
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
        q = [[Fraction(0)] * n for _ in range(n)]
        for (a, b), r in ch.rates.items():
            q[index[a]][index[b]] += r
        leaving = [sum(row) for row in q]
        lam = max(leaving)
        if ch.tests and interval is not None:
            phases, rest = divmod(Fraction(mission), Fraction(interval))
            spans = [Fraction(interval)] * int(phases) + ([rest] if rest else [])
        else:
            phases, spans = 0, [Fraction(mission)]

        def steps(t: Fraction) -> int:
            return max(1, math.ceil(lam * t / STEP))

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
                         frozenset(late))

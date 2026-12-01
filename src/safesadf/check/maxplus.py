"""Exact max-plus analysis of FSM-SADF models in rational arithmetic.

This is the reference against which the analysis kernel (SDF3) is checked,
and the timing analysis of the independent checker. It imports nothing from
the rest of SafeSADF and is written from the definitions, not from another
implementation (docs/design.md#exact-reference-analysis).

Input is plain data::

    {"scenarios": {
         "<scenario>": {
             "actors": {"<actor>": <execution time: int or Fraction, >= 0>},
             "channels": [{"src": "<actor>", "dst": "<actor>",
                           "prod": 1, "cons": 1,              # optional, default 1
                           "tokens": ["<token>", ...],        # optional, head first
                           "name": "<channel>"}]}},           # optional
     "states": {"<state>": {"scenario": "<scenario>", "next": ["<state>", ...]}},
     "initial": "<state>"}

Every initial token has a name. A token with the same name in two scenarios
is the same token: it keeps its time when one scenario follows the other.

Semantics (the same as SDF3's max-plus automaton):

* A scenario's iteration fires every actor as often as its repetition vector
  says (the smallest one, per connected component). Channels are queues: a
  firing takes ``cons`` tokens from the head of each input, starts at the
  latest of their times, and appends ``prod`` tokens with time start +
  execution time to each output. An actor without inputs starts at minus
  infinity.
* Token names are queue positions, head first, before and after the
  iteration. The scenario's max-plus matrix ``M`` gives, for each final token
  ``r`` and initial token ``c``, the delay ``M[r][c]`` from ``c`` to ``r``;
  minus infinity (no dependency) is left out.
* The max-plus automaton has a node per (state, token) for the states
  reachable from the initial one, and for each transition ``q1 -> q2`` and
  each entry ``M[r][c]`` of the matrix of ``q2``'s scenario an edge
  ``(q1, c) -> (q2, r)`` with that weight. Its maximum cycle mean is the
  guaranteed period: the worst long-run time per iteration over every scenario
  sequence the FSM allows. The guaranteed throughput is its inverse.

The maximum cycle mean is computed by Karp's algorithm on each strongly
connected component, in exact arithmetic.
"""
from __future__ import annotations

from collections import deque
from collections.abc import Hashable, Iterable, Mapping
from fractions import Fraction
from math import gcd, lcm

Value = int | Fraction
Vector = dict[str, Value]               # initial token -> delay; absent: minus infinity
Matrix = dict[str, dict[str, Value]]    # final token -> {initial token -> delay}


class InvalidModel(ValueError):
    """The input breaks a structural rule of FSM-SADF models."""


class Deadlock(RuntimeError):
    """A scenario cannot complete its iteration: some actors wait for tokens
    that never come."""


class Unbounded(ValueError):
    """The model has no cycle of positive weight, so its throughput has no bound."""


# --------------------------------------------------------------------------
# Input
# --------------------------------------------------------------------------
class _Channel:
    __slots__ = ("name", "src", "dst", "prod", "cons", "tokens")

    def __init__(self, name: str, src: str, dst: str, prod: int, cons: int,
                 tokens: tuple[str, ...]) -> None:
        self.name, self.src, self.dst = name, src, dst
        self.prod, self.cons, self.tokens = prod, cons, tokens


_SCENARIO_KEYS = {"actors", "channels"}
_CHANNEL_KEYS = {"src", "dst", "prod", "cons", "tokens", "name"}
_STATE_KEYS = {"scenario", "next"}
_MODEL_KEYS = {"scenarios", "states", "initial"}


def _keys(where: str, data: object, allowed: set[str], required: set[str]) -> None:
    if not isinstance(data, Mapping):
        raise InvalidModel(f"{where}: expected a mapping, got {type(data).__name__}")
    unknown = set(data) - allowed
    if unknown:
        raise InvalidModel(f"{where}: unknown keys {sorted(unknown)}")
    missing = required - set(data)
    if missing:
        raise InvalidModel(f"{where}: missing keys {sorted(missing)}")


def _name(where: str, value: object) -> str:
    if not isinstance(value, str) or not value:
        raise InvalidModel(f"{where}: a name must be a non-empty string, got {value!r}")
    return value


def _rate(where: str, value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise InvalidModel(f"{where}: a rate must be a positive integer, got {value!r}")
    return value


def _read_scenario(name: str, data: object) -> tuple[dict[str, Value], list[_Channel]]:
    where = f"scenario {name!r}"
    _keys(where, data, _SCENARIO_KEYS, {"actors"})
    assert isinstance(data, Mapping)
    actors_in = data["actors"]
    if not isinstance(actors_in, Mapping) or not actors_in:
        raise InvalidModel(f"{where}: 'actors' must be a non-empty mapping")
    actors: dict[str, Value] = {}
    for actor, time in actors_in.items():
        _name(where, actor)
        if (not isinstance(time, (int, Fraction)) or isinstance(time, bool)
                or time < 0):
            raise InvalidModel(f"{where}: execution time of {actor!r} must be a "
                               f"non-negative int or Fraction, got {time!r}")
        actors[actor] = time
    channels: list[_Channel] = []
    seen_tokens: set[str] = set()
    for i, ch in enumerate(data.get("channels", ())):
        cwhere = f"{where}, channel {i}"
        _keys(cwhere, ch, _CHANNEL_KEYS, {"src", "dst"})
        cname = _name(cwhere, ch.get("name", f"#{i}"))
        src, dst = _name(cwhere, ch["src"]), _name(cwhere, ch["dst"])
        for end in (src, dst):
            if end not in actors:
                raise InvalidModel(f"{cwhere}: unknown actor {end!r}")
        tokens = tuple(_name(cwhere, t) for t in ch.get("tokens", ()))
        for t in tokens:
            if t in seen_tokens:
                raise InvalidModel(f"{where}: token {t!r} appears twice")
            seen_tokens.add(t)
        channels.append(_Channel(cname, src, dst, _rate(cwhere, ch.get("prod", 1)),
                                 _rate(cwhere, ch.get("cons", 1)), tokens))
    return actors, channels


def _token_set(channels: list[_Channel]) -> frozenset[str]:
    return frozenset(t for c in channels for t in c.tokens)


# --------------------------------------------------------------------------
# One scenario: repetition vector and max-plus matrix
# --------------------------------------------------------------------------
def _repetition_vector(scenario: str, actors: Mapping[str, Value],
                       channels: list[_Channel]) -> dict[str, int]:
    """Smallest positive solution of the balance equations, per connected
    component."""
    adjacent: dict[str, list[tuple[str, Fraction]]] = {a: [] for a in actors}
    for c in channels:
        adjacent[c.src].append((c.dst, Fraction(c.prod, c.cons)))
        adjacent[c.dst].append((c.src, Fraction(c.cons, c.prod)))
    result: dict[str, int] = {}
    for root in actors:
        if root in result:
            continue
        ratio = {root: Fraction(1)}
        stack = [root]
        while stack:
            u = stack.pop()
            for v, r in adjacent[u]:
                want = ratio[u] * r
                if v not in ratio:
                    ratio[v] = want
                    stack.append(v)
                elif ratio[v] != want:
                    raise InvalidModel(f"scenario {scenario!r} is inconsistent: the "
                                       f"balance equations have no solution at {v!r}")
        scale = lcm(*(f.denominator for f in ratio.values()))
        whole = {a: int(f * scale) for a, f in ratio.items()}
        divisor = gcd(*whole.values())
        result.update({a: n // divisor for a, n in whole.items()})
    return result


def _max(a: Vector, b: Vector) -> Vector:
    out = dict(a)
    for k, v in b.items():
        if k not in out or v > out[k]:
            out[k] = v
    return out


def _matrix(name: str, actors: Mapping[str, Value], channels: list[_Channel]) -> Matrix:
    q = _repetition_vector(name, actors, channels)
    queues: list[deque[Vector]] = [deque({t: 0} for t in c.tokens) for c in channels]
    inputs: dict[str, list[tuple[int, int]]] = {a: [] for a in actors}
    outputs: dict[str, list[tuple[int, int]]] = {a: [] for a in actors}
    for i, c in enumerate(channels):
        inputs[c.dst].append((i, c.cons))
        outputs[c.src].append((i, c.prod))

    def enabled(a: str) -> bool:
        return all(len(queues[i]) >= n for i, n in inputs[a])

    remaining = dict(q)
    while any(remaining.values()):
        fired = False
        for a in actors:
            while remaining[a] and enabled(a):
                start: Vector = {}
                for i, n in inputs[a]:
                    for _ in range(n):
                        start = _max(start, queues[i].popleft())
                end = {k: v + actors[a] for k, v in start.items()}
                for i, n in outputs[a]:
                    queues[i].extend(end for _ in range(n))
                remaining[a] -= 1
                fired = True
        if not fired:
            waiting = sorted(a for a, n in remaining.items() if n)
            raise Deadlock(f"scenario {name!r} deadlocks: {waiting} cannot complete "
                           f"their firings of the iteration")

    matrix: Matrix = {}
    for c, queue in zip(channels, queues):
        if len(queue) != len(c.tokens):
            raise AssertionError(f"scenario {name!r}, channel {c.name!r}: "
                                 f"{len(queue)} tokens after an iteration, "
                                 f"{len(c.tokens)} before")
        for token, vector in zip(c.tokens, queue):
            matrix[token] = vector
    return matrix


def scenario_matrix(scenario: Mapping, name: str = "scenario") -> Matrix:
    """The max-plus matrix of one iteration of a scenario (plain-data form).

    ``M[r][c]`` is the delay from initial token ``c`` to final token ``r``;
    an absent entry is minus infinity. Raises :class:`Deadlock` when the
    iteration cannot complete.
    """
    actors, channels = _read_scenario(name, scenario)
    return _matrix(name, actors, channels)


# --------------------------------------------------------------------------
# Maximum cycle mean
# --------------------------------------------------------------------------
def _components(succ: Mapping[Hashable, list[tuple[Hashable, Value]]]) -> list[list[Hashable]]:
    """Strongly connected components (Tarjan's algorithm, iterative)."""
    index: dict[Hashable, int] = {}
    low: dict[Hashable, int] = {}
    on_stack: set[Hashable] = set()
    stack: list[Hashable] = []
    result: list[list[Hashable]] = []
    counter = 0
    for root in succ:
        if root in index:
            continue
        work = [(root, iter(succ[root]))]
        index[root] = low[root] = counter
        counter += 1
        stack.append(root)
        on_stack.add(root)
        while work:
            v, it = work[-1]
            advanced = False
            for w, _ in it:
                if w not in index:
                    index[w] = low[w] = counter
                    counter += 1
                    stack.append(w)
                    on_stack.add(w)
                    work.append((w, iter(succ[w])))
                    advanced = True
                    break
                if w in on_stack:
                    low[v] = min(low[v], index[w])
            if advanced:
                continue
            work.pop()
            if work:
                parent = work[-1][0]
                low[parent] = min(low[parent], low[v])
            if low[v] == index[v]:
                component = []
                while True:
                    w = stack.pop()
                    on_stack.discard(w)
                    component.append(w)
                    if w == v:
                        break
                result.append(component)
    return result


def _karp(nodes: list[Hashable], edges: list[tuple[int, int, Value]]) -> Fraction:
    """Maximum cycle mean of a strongly connected graph with at least one edge."""
    n = len(nodes)
    into: list[list[tuple[int, Value]]] = [[] for _ in range(n)]
    for u, v, w in edges:
        into[v].append((u, w))
    # walks[k][v]: largest weight of a walk with k edges from node 0 to v
    walks: list[list[Value | None]] = [[None] * n for _ in range(n + 1)]
    walks[0][0] = 0
    for k in range(1, n + 1):
        prev, cur = walks[k - 1], walks[k]
        for v in range(n):
            best = None
            for u, w in into[v]:
                if prev[u] is not None:
                    cand = prev[u] + w
                    if best is None or cand > best:
                        best = cand
            cur[v] = best
    result: Fraction | None = None
    for v in range(n):
        top = walks[n][v]
        if top is None:
            continue
        worst = min(Fraction(top - walks[k][v], n - k)
                    for k in range(n) if walks[k][v] is not None)
        if result is None or worst > result:
            result = worst
    assert result is not None, "a strongly connected graph with an edge has a cycle"
    return result


def max_cycle_mean(succ: Mapping[Hashable, Iterable[tuple[Hashable, Value]]]) -> Fraction | None:
    """Largest mean edge weight over the cycles of a graph, or ``None`` when
    the graph has no cycle.

    ``succ`` maps each node to its outgoing edges ``(target, weight)``.
    """
    graph: dict[Hashable, list[tuple[Hashable, Value]]] = {}
    for u, out in succ.items():
        graph.setdefault(u, [])
        for v, w in out:
            graph[u].append((v, w))
            graph.setdefault(v, [])
    best: Fraction | None = None
    for component in _components(graph):
        position = {v: i for i, v in enumerate(component)}
        edges = [(position[u], position[v], w)
                 for u in component for v, w in graph[u] if v in position]
        if not edges:
            continue
        mean = _karp(component, edges)
        if best is None or mean > best:
            best = mean
    return best


def _matrix_graph(matrix: Matrix) -> dict[str, list[tuple[str, Value]]]:
    succ: dict[str, list[tuple[str, Value]]] = {}
    for r, row in matrix.items():
        succ.setdefault(r, [])
        for c, w in row.items():
            succ.setdefault(c, []).append((r, w))
    return succ


# --------------------------------------------------------------------------
# Models
# --------------------------------------------------------------------------
class _Model:
    def __init__(self, data: object) -> None:
        _keys("model", data, _MODEL_KEYS, _MODEL_KEYS)
        assert isinstance(data, Mapping)
        scenarios = data["scenarios"]
        states = data["states"]
        if not isinstance(scenarios, Mapping) or not scenarios:
            raise InvalidModel("model: 'scenarios' must be a non-empty mapping")
        if not isinstance(states, Mapping) or not states:
            raise InvalidModel("model: 'states' must be a non-empty mapping")
        self.scenarios = {_name("model", s): _read_scenario(s, sc) for s, sc in scenarios.items()}
        self.states: dict[str, tuple[str, tuple[str, ...]]] = {}
        for q, st in states.items():
            where = f"state {_name('model', q)!r}"
            _keys(where, st, _STATE_KEYS, _STATE_KEYS)
            scenario = _name(where, st["scenario"])
            if scenario not in self.scenarios:
                raise InvalidModel(f"{where}: unknown scenario {scenario!r}")
            succ = tuple(_name(where, d) for d in st["next"])
            if not succ:
                raise InvalidModel(f"{where} has no successor")
            self.states[q] = (scenario, succ)
        for q, (_, succ) in self.states.items():
            for d in succ:
                if d not in self.states:
                    raise InvalidModel(f"state {q!r}: unknown successor {d!r}")
        self.initial = _name("model", data["initial"])
        if self.initial not in self.states:
            raise InvalidModel(f"model: initial state {self.initial!r} is not a state")

        # Only sequences that start in the initial state are allowed.
        self.reachable = [self.initial]
        seen = {self.initial}
        for q in self.reachable:
            for d in self.states[q][1]:
                if d not in seen:
                    seen.add(d)
                    self.reachable.append(d)
        for q in self.reachable:
            here = _token_set(self.scenarios[self.states[q][0]][1])
            for d in self.states[q][1]:
                there = _token_set(self.scenarios[self.states[d][0]][1])
                if here != there:
                    raise InvalidModel(f"transition {q!r} -> {d!r}: the scenarios hold "
                                       f"different tokens ({sorted(here ^ there)} in only "
                                       f"one of them)")
        self._matrices: dict[str, Matrix] = {}

    def matrix(self, scenario: str) -> Matrix:
        if scenario not in self._matrices:
            actors, channels = self.scenarios[scenario]
            self._matrices[scenario] = _matrix(scenario, actors, channels)
        return self._matrices[scenario]


def period(model: Mapping, scenario: str) -> Fraction:
    """Time per iteration when ``scenario`` repeats on its own: the max-plus
    eigenvalue of its matrix (0 when no token depends on itself).

    Raises :class:`Deadlock` when the scenario deadlocks.
    """
    m = _Model(model)
    if scenario not in m.scenarios:
        raise InvalidModel(f"model has no scenario {scenario!r}")
    mean = max_cycle_mean(_matrix_graph(m.matrix(scenario)))
    return Fraction(0) if mean is None else Fraction(mean)


def guaranteed_period(model: Mapping) -> Fraction:
    """Worst long-run time per iteration over every scenario sequence the FSM
    allows from its initial state: the maximum cycle mean of the max-plus
    automaton (0 when it has no cycle).

    Raises :class:`Deadlock` when the scenario of a reachable state deadlocks.
    """
    m = _Model(model)
    succ: dict[tuple[str, str], list[tuple[tuple[str, str], Value]]] = {}
    for q1 in m.reachable:
        tokens = _token_set(m.scenarios[m.states[q1][0]][1])
        for c in tokens:
            succ.setdefault((q1, c), [])
        for q2 in m.states[q1][1]:
            for r, row in m.matrix(m.states[q2][0]).items():
                for c, w in row.items():
                    succ[(q1, c)].append(((q2, r), w))
    mean = max_cycle_mean(succ)
    return Fraction(0) if mean is None else Fraction(mean)


def throughput(model: Mapping) -> Fraction:
    """Guaranteed throughput in iterations per time unit: the inverse of
    :func:`guaranteed_period`.

    Raises :class:`Deadlock` as :func:`guaranteed_period` does, and
    :class:`Unbounded` when no cycle has positive weight.
    """
    p = guaranteed_period(model)
    if p == 0:
        raise Unbounded("no cycle of the max-plus automaton has positive weight; "
                        "the throughput has no bound")
    return 1 / p

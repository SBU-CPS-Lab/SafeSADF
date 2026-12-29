"""A cache of analysis results, keyed by the content of the analysed scenarios.

Designs that a search visits differ in one or two genes, and most of the
scenario graphs they lead to were analysed before: the same nodes with the
same execution times in the same static orders, on other core slots or after
the loss of another card. :class:`CachingBackend` wraps an analysis back end
and answers such a repeated question from memory
(docs/design.md#cache-of-analysis-results).

The key is the *canonical form* of a model. The names that say where a design
was bound (scenarios, states, channels, tokens and parking actors) are
replaced by numbers, channels are sorted, and the parked tokens of a model
with one scenario are left out. The canonical model is isomorphic to the
original, so it has the same throughput and latencies. It is also what the
wrapped back end analyses on a miss. The answer to a question is therefore a
function of its key alone: it does not depend on which design asked first,
nor on how the designs were spread over worker processes.
"""
from __future__ import annotations

import hashlib
from collections.abc import Sequence

from safesadf.evaluate.backend import AnalysisBackend, ScenarioSequence
from safesadf.model.fsmsadf import Channel, FsmSadf, Scenario, State

__all__ = ["CachingBackend", "canonical"]


def _parked(c: Channel) -> bool:
    """Whether the channel is a token parked on an actor of its own
    (docs/design.md#persistent-tokens-and-parking)."""
    return c.src == c.dst and c.src.startswith("_park__")


def canonical(model: FsmSadf) -> tuple[FsmSadf, dict[str, str]]:
    """The canonical form of ``model`` (see the module docstring) and the new
    name of each of its scenarios.

    Every actor but the parking ones keeps its name. A token is numbered by
    the places it takes: the ends of its channel and its position there, in
    every scenario. Two tokens with equal places lie on parallel channels in
    every scenario; their old names then decide, which can only cost a hit.
    """
    drop = len(model.scenarios) == 1 and any(not _parked(c) for c in model.scenarios[0].channels)
    kept = [[c for c in s.channels if not (drop and _parked(c))] for s in model.scenarios]
    places: dict[str, list[tuple]] = {}
    for channels in kept:
        for c in channels:
            for j, t in enumerate(c.tokens):
                places.setdefault(t, []).append(
                    ("", "", 0) if _parked(c) else (c.src, c.dst, j))
    order = sorted(places, key=lambda t: (places[t], t))
    token = {t: f"_t{i}" for i, t in enumerate(order)}

    def end(c: Channel, name: str) -> str:
        return f"_park{token[c.tokens[0]]}" if _parked(c) and c.tokens else name

    scenarios = []
    names = {s.name: f"s{i}" for i, s in enumerate(model.scenarios)}
    for s, channels in zip(model.scenarios, kept):
        parking = {c.src: end(c, c.src) for c in channels if _parked(c)}
        gone = {c.src for c in s.channels if _parked(c)} if drop else set()
        rows = sorted((parking.get(c.src, c.src), parking.get(c.dst, c.dst), c.prod, c.cons,
                       c.free, tuple(token[t] for t in c.tokens)) for c in channels)
        scenarios.append(Scenario(
            names[s.name],
            dict(sorted((parking.get(a, a), t) for a, t in s.exec_time.items() if a not in gone)),
            tuple(Channel(f"_e{i}", src, dst, tokens=tokens, prod=prod, cons=cons, free=free)
                  for i, (src, dst, prod, cons, free, tokens) in enumerate(rows))))
    state = {q.name: f"q{i}" for i, q in enumerate(model.states)}
    states = tuple(State(state[q.name], names[q.scenario],
                         tuple(sorted(state[d] for d in q.successors))) for q in model.states)
    return FsmSadf("model", tuple(scenarios), states, state[model.initial]), names


def _key(model: FsmSadf, question: Sequence[object]) -> bytes:
    text = repr((tuple(question),
                 [(tuple(s.exec_time.items()),
                   [(c.src, c.dst, c.prod, c.cons, c.free, c.tokens) for c in s.channels])
                  for s in model.scenarios],
                 [(q.name, q.scenario, q.successors) for q in model.states], model.initial))
    return hashlib.sha256(text.encode()).digest()


class CachingBackend:
    """An :class:`~safesadf.evaluate.backend.AnalysisBackend` that asks
    ``backend`` each question once. ``hits`` and ``misses`` count the
    questions. An analysis that raises is not remembered."""

    def __init__(self, backend: AnalysisBackend) -> None:
        self.backend = backend
        self.hits = 0
        self.misses = 0
        self._known: dict[bytes, float] = {}

    @property
    def rel_tol(self) -> float:
        return self.backend.rel_tol

    def _ask(self, key: bytes, analyse) -> float:
        found = self._known.get(key)
        if found is not None:
            self.hits += 1
            return found
        self.misses += 1
        value = self._known[key] = analyse()
        return value

    def throughput(self, model: FsmSadf) -> float:
        m, _ = canonical(model)
        return self._ask(_key(m, ("throughput",)), lambda: self.backend.throughput(m))

    def latency(self, model: FsmSadf, sequence: ScenarioSequence, period: float,
                output: str) -> float:
        m, names = canonical(model)

        def rename(element):
            return names[element] if isinstance(element, str) else \
                tuple(names[x] for x in element)
        seq = ScenarioSequence(None if sequence.repeat is None else rename(sequence.repeat),
                               tuple(rename(x) for x in sequence.then), rename(sequence.forever))
        # the state machine plays no part in a latency, and the scenarios that
        # the sequence does not name none either, but both are kept in the key
        return self._ask(_key(m, ("latency", seq.regex(), float(period), output)),
                         lambda: self.backend.latency(m, seq, period, output))

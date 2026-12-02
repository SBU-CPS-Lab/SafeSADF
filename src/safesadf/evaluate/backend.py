"""The interface between the evaluator and a timing-analysis kernel.

Everything above this interface works with :class:`FsmSadf` models and plain
numbers; nothing above it knows how the analysis is computed. The current
implementation calls the SDF3 command-line tools
(:mod:`safesadf.evaluate.sdf3_backend`); an in-process analysis can replace it
without changes elsewhere. See docs/design.md#analysis-kernel.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from safesadf.model.fsmsadf import FsmSadf


class AnalysisError(RuntimeError):
    """The analysis did not produce a result."""


class Deadlock(AnalysisError):
    """The model deadlocks, typically because a static order contradicts a
    data dependency; it has no throughput."""


class InconsistentModel(AnalysisError):
    """The analysis kernel rejected the model as inconsistent."""


class AnalysisTimeout(AnalysisError):
    """The analysis did not finish within its time limit."""


class ToolNotFound(AnalysisError):
    """The external analysis tool is not installed where it was looked for."""


class LatencyUndefined(AnalysisError):
    """The latency has no bound: a scenario that repeats in the sequence has a
    cycle time above the reference period, so its outputs fall ever further
    behind."""


Element = str | tuple[str, ...]


def _element(value: Element, what: str) -> Element:
    """A scenario, or a tuple of at least two scenarios (one of a tuple of
    one is the scenario itself)."""
    if isinstance(value, str):
        return value
    items = tuple(value)
    if not items or not all(isinstance(v, str) for v in items) or len(set(items)) != len(items):
        raise ValueError(f"{what} must be a scenario or distinct scenarios, got {value!r}")
    return items[0] if len(items) == 1 else items


def _members(value: Element) -> tuple[str, ...]:
    return (value,) if isinstance(value, str) else value


def _notation(value: Element) -> str:
    return value if isinstance(value, str) else "(" + "+".join(value) + ")"


@dataclass(frozen=True)
class ScenarioSequence:
    """An omega-regular set of scenario sequences: ``repeat`` any number of
    times (none when ``None``), then the elements of ``then`` once each, in
    order, then ``forever`` for ever. Each element is a scenario or a tuple of
    scenarios, any one of which takes that place. In SDF3's notation
    ``repeat*,then_1,...,then_n.forever@``, a tuple as ``(a+b)``."""
    repeat: Element | None
    then: tuple[Element, ...]
    forever: Element

    def __post_init__(self) -> None:
        if self.repeat is not None:
            object.__setattr__(self, "repeat", _element(self.repeat, "repeat"))
        object.__setattr__(self, "then", tuple(_element(t, "then") for t in self.then))
        object.__setattr__(self, "forever", _element(self.forever, "forever"))

    @property
    def scenarios(self) -> tuple[str, ...]:
        """The scenarios that the sequence names, in order, each once."""
        head = () if self.repeat is None else (self.repeat,)
        out: dict[str, None] = {}
        for element in (*head, *self.then, self.forever):
            out.update(dict.fromkeys(_members(element)))
        return tuple(out)

    def regex(self) -> str:
        """The sequence in SDF3's regular-expression notation."""
        prefix = [] if self.repeat is None else [f"{_notation(self.repeat)}*"]
        return ",".join([*prefix, *map(_notation, self.then)]) + f".{_notation(self.forever)}@"


class AnalysisBackend(Protocol):
    """A timing-analysis kernel for FSM-SADF models."""

    #: Relative error bound of the values this back end returns.
    rel_tol: float

    def throughput(self, model: FsmSadf) -> float:
        """Guaranteed throughput, in graph iterations per time unit, over every
        infinite scenario sequence the model's FSM allows.

        Raises :class:`Deadlock` instead of returning zero.
        """
        ...

    def latency(self, model: FsmSadf, sequence: ScenarioSequence, period: float,
                output: str) -> float:
        """Latency of the firings of actor ``output`` over the scenario
        sequences of ``sequence``, relative to a periodic reference of
        ``period``: the largest difference between the completion of the k-th
        output firing (counted from 0 over the whole sequence) and ``k *
        period``, over every sequence, when every initial token is available
        at time 0. The state machine of ``model`` is not used; every scenario
        that ``sequence`` names must be in it.

        Raises :class:`LatencyUndefined` when a scenario that repeats has a
        cycle time above ``period``, and :class:`AnalysisError` when no output
        firing depends on an initial token.
        """
        ...

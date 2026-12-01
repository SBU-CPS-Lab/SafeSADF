"""The interface between the evaluator and a timing-analysis kernel.

Everything above this interface works with :class:`FsmSadf` models and plain
numbers; nothing above it knows how the analysis is computed. The current
implementation calls the SDF3 command-line tools
(:mod:`safesadf.evaluate.sdf3_backend`); an in-process analysis can replace it
without changes elsewhere. See docs/design.md#analysis-kernel.
"""
from __future__ import annotations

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

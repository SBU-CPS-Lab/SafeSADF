"""The evaluator: what a design achieves, computed through an analysis back end.

At present it computes the timing of an FSM-SADF model: the guaranteed
throughput over all scenario sequences that the FSM allows, and the period of
each scenario when that scenario repeats on its own. Cost, takeover latency
and the risk figure will be added here, behind the same entry point.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

from safesadf.evaluate.backend import AnalysisBackend
from safesadf.model.fsmsadf import FsmSadf


@dataclass(frozen=True)
class Timing:
    """Timing of an FSM-SADF model.

    ``throughput`` is guaranteed over every infinite scenario sequence the FSM
    allows, in iterations per time unit. ``period`` maps each scenario to the
    time per iteration when that scenario repeats on its own.
    """
    throughput: float
    period: Mapping[str, float]

    def __post_init__(self) -> None:
        object.__setattr__(self, "period", MappingProxyType(dict(self.period)))

    @property
    def guaranteed_period(self) -> float:
        """Long-run time per iteration in the worst allowed scenario sequence."""
        return 1.0 / self.throughput


class Evaluator:
    """Computes the figures of a design with the given analysis back end.

    Without a back end it uses the SDF3 tools.
    """

    def __init__(self, backend: AnalysisBackend | None = None) -> None:
        if backend is None:
            from safesadf.evaluate.sdf3_backend import Sdf3Backend
            backend = Sdf3Backend()
        self.backend = backend

    @property
    def rel_tol(self) -> float:
        """Relative error bound of the figures, inherited from the back end."""
        return self.backend.rel_tol

    def timing(self, model: FsmSadf) -> Timing:
        throughput = self.backend.throughput(model)
        period = {s.name: 1.0 / self.backend.throughput(model.isolated(s.name))
                  for s in model.scenarios}
        return Timing(throughput=throughput, period=period)

"""Where the time of a search goes (docs/design.md#profile-of-a-run).

Every process that decodes and evaluates keeps a :class:`Profile`; the search
adds them up and ``run.json`` holds the sum
(docs/inputs.md#search-results).
"""
from __future__ import annotations

import time
from dataclasses import dataclass, fields

from safesadf.evaluate.backend import AnalysisBackend, ScenarioSequence
from safesadf.model.fsmsadf import FsmSadf

__all__ = ["Profile", "TimedBackend"]


@dataclass
class Profile:
    """Times in seconds, summed over the processes, so that with several
    workers they can exceed the wall time of the run."""
    decode_seconds: float = 0.0       # genomes into designs
    evaluation_seconds: float = 0.0   # figures of designs, the analysis included
    analysis_seconds: float = 0.0     # inside the analysis back end: model file, tool, output
    tool_seconds: float = 0.0         # of the latter, in the SDF3 processes
    analysis_calls: int = 0           # questions put to the back end
    analysis_cache_hits: int = 0      # questions answered from memory instead

    def add(self, other: Profile) -> None:
        for f in fields(self):
            setattr(self, f.name, getattr(self, f.name) + getattr(other, f.name))


class TimedBackend:
    """An :class:`~safesadf.evaluate.backend.AnalysisBackend` that counts the
    questions it passes to ``backend`` and the time they take, failed ones
    included, and, for a back end that runs a tool and reports its
    ``tool_seconds``, the part of that time spent in the tool."""

    def __init__(self, backend: AnalysisBackend) -> None:
        self.backend = backend
        self.seconds = 0.0
        self.tool_seconds = 0.0
        self.calls = 0

    @property
    def rel_tol(self) -> float:
        return self.backend.rel_tol

    def _timed(self, ask):
        tool = getattr(self.backend, "tool_seconds", 0.0)
        start = time.perf_counter()
        try:
            return ask()
        finally:
            self.seconds += time.perf_counter() - start
            self.tool_seconds += getattr(self.backend, "tool_seconds", 0.0) - tool
            self.calls += 1

    def throughput(self, model: FsmSadf) -> float:
        return self._timed(lambda: self.backend.throughput(model))

    def latency(self, model: FsmSadf, sequence: ScenarioSequence, period: float,
                output: str) -> float:
        return self._timed(lambda: self.backend.latency(model, sequence, period, output))

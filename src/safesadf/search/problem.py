"""The search problem: decode and evaluate genomes for pymoo.

:class:`Worker` decodes one genome and evaluates the design it gives.
:class:`SearchProblem` is the pymoo problem around it: it decodes every
genome of a batch to find the designs evaluated before (a per-run cache keyed by
the digest of the design), and evaluates the designs of the new ones, both in a
pool of worker processes, each with its own decoder and analysis back end
(docs/design.md#evaluation-in-the-search).
"""
from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path

import numpy as np
from pymoo.core.problem import Problem as PymooProblem

from safesadf.decode.decoder import Decoded, Decoder
from safesadf.design import Design, Violation
from safesadf.evaluate.analysis import analyse
from safesadf.evaluate.backend import AnalysisBackend
from safesadf.evaluate.cache import CachingBackend
from safesadf.evaluate.evaluator import Evaluator
from safesadf.evaluate.risk import risk_obstacle
from safesadf.model.problem import Problem, load_problem
from safesadf.search.objectives import (CONSTRAINTS, DEFAULT_OBJECTIVES, METRICS, Figures, Outcome,
                                        check_metrics, constraint_vector, digest, metric_names,
                                        text_digest)
from safesadf.search.profile import Profile, TimedBackend

__all__ = ["BackendFactory", "LogEntry", "SearchProblem", "Worker"]

#: A callable without arguments that returns an analysis back end; it is
#: called once per process, so it must be picklable for a pool (a class or a
#: module-level function). ``None`` selects the SDF3 tools.
BackendFactory = Callable[[], AnalysisBackend]

#: A decoded design as it goes from the process that decoded it to the one
#: that evaluates it: its JSON text and the rules that the decoder broke.
Parcel = tuple[str, tuple[Violation, ...]]


class Worker:
    """Decoder and evaluator of one problem.

    With ``analysis_cache`` the worker analyses each scenario model once
    (docs/design.md#cache-of-analysis-results). ``switches`` are the decoder's
    keyword arguments ``recovery``, ``constraint_handling``, ``symmetry`` and
    ``always_firing``. Raises
    :class:`~safesadf.model.errors.InputError` when the problem lacks an
    input that an objective needs.
    """

    def __init__(self, problem: Problem, objectives: Sequence[str] = DEFAULT_OBJECTIVES,
                 backend: BackendFactory | None = None, analysis_cache: bool = True,
                 **switches) -> None:
        self.problem = problem
        self.objectives = metric_names(objectives)
        check_metrics(problem, self.objectives)
        self.decoder = Decoder(problem, **switches)
        self.kernel = Evaluator(None if backend is None else backend()).backend
        self._meter = TimedBackend(self.kernel)
        self.backend = CachingBackend(self._meter) if analysis_cache else self._meter
        self.evaluator = Evaluator(self.backend)
        self._decode_seconds = self._evaluation_seconds = 0.0
        self._hits = 0              # cache hits already reported by take_profile
        self._timed = any(problem.process_safety_time(a.name) is not None
                          for a in problem.applications)
        self._has_risk = risk_obstacle(problem) is None

    def take_profile(self) -> Profile:
        """Where the time went since the last call."""
        hits = self.backend.hits if isinstance(self.backend, CachingBackend) else 0
        meter = self._meter
        spent = Profile(self._decode_seconds, self._evaluation_seconds, meter.seconds,
                        meter.tool_seconds, meter.calls, hits - self._hits)
        self._decode_seconds = self._evaluation_seconds = 0.0
        meter.seconds = meter.tool_seconds = 0.0
        meter.calls, self._hits = 0, hits
        return spent

    def decode(self, genome: Sequence[float]) -> Decoded:
        start = time.perf_counter()
        decoded = self.decoder.decode(genome)
        self._decode_seconds += time.perf_counter() - start
        return decoded

    def evaluate(self, decoded: Decoded, full: bool = False) -> Figures:
        """The figures of a decoded design: those that the objectives and the
        constraints need, or, with ``full``, every figure that the problem
        defines (the takeover latencies without a process safety time, and
        the risk figure when it is no objective)."""
        start = time.perf_counter()
        try:
            return self._figures(decoded, full)
        finally:
            self._evaluation_seconds += time.perf_counter() - start

    def _figures(self, decoded: Decoded, full: bool) -> Figures:
        if not self.problem.modal:
            return self.evaluator.evaluate(self.problem, decoded.design,
                                           self.decoder.superposition)
        return analyse(self.problem, decoded.design, self.backend, self.decoder.superposition,
                       latency=full or self._timed,
                       with_risk="pfh" in self.objectives or (full and self._has_risk))

    def outcome(self, genome: Sequence[float]) -> Outcome:
        """Decode ``genome`` and, unless the decoder broke a rule, evaluate the
        design."""
        return self.rate(self.decode(genome))

    def rate(self, decoded: Decoded) -> Outcome:
        """Evaluate a decoded design unless the decoder broke a rule."""
        return self.judge(decoded, None if decoded.violations else self.evaluate(decoded))

    def judge(self, decoded: Decoded, evaluation: Figures | None) -> Outcome:
        design = decoded.design
        if evaluation is None:
            objectives = (float("inf"),) * len(self.objectives)
            violations = decoded.violations
        else:
            objectives = tuple(METRICS[m](evaluation, design) for m in self.objectives)
            violations = decoded.violations + evaluation.violations
        return Outcome(digest=digest(design), objectives=objectives,
                       constraints=constraint_vector(self.problem, decoded.violations,
                                                     evaluation),
                       violations=violations, evaluated=evaluation is not None)


# ---- worker processes ------------------------------------------------------
_worker: Worker | None = None


def _start(problem_path: str, objectives: tuple[str, ...],
           backend: BackendFactory | None, analysis_cache: bool,
           switches: dict | None = None) -> None:
    global _worker
    _worker = Worker(load_problem(problem_path), objectives, backend, analysis_cache,
                     **(switches or {}))


def _rate(design: str) -> Outcome:
    """The outcome of a design given as its JSON text."""
    assert _worker is not None, "worker process not initialised"
    return _worker.rate(Decoded(Design.from_json(design)))


def _packed(decoded: Decoded) -> tuple[str, Parcel]:
    """The digest of a decoded design, and its parcel."""
    text = decoded.design.to_json()
    return text_digest(text), (text, decoded.violations)


def _pack(genome: list[float]) -> tuple[str, Parcel]:
    assert _worker is not None, "worker process not initialised"
    return _packed(_worker.decode(genome))


def _evaluated(worker: Worker, job: tuple[list[float], Parcel | None]) -> Outcome:
    """The outcome of a genome, from its parcel when it was decoded before."""
    genome, parcel = job
    if parcel is None:
        return worker.outcome(genome)
    text, violations = parcel
    return worker.rate(Decoded(Design.from_json(text), violations))


def _evaluate_job(job: tuple[list[float], Parcel | None]) -> Outcome:
    assert _worker is not None, "worker process not initialised"
    return _evaluated(_worker, job)


def _repaired(worker: Worker, genome: list[float]) -> tuple[tuple[float, ...], str, Parcel]:
    """The repaired form of a genome, and the digest and parcel of its design."""
    decoded = worker.decode(genome)
    assert decoded.genome is not None, "only the constraint handling 'repair' returns genomes"
    return (decoded.genome, *_packed(decoded))


def _repair(genome: list[float]) -> tuple[tuple[float, ...], str, Parcel]:
    assert _worker is not None, "worker process not initialised"
    return _repaired(_worker, genome)


def _profiled(fn: Callable, argument):
    """``fn(argument)`` and where the worker process spent its time on it."""
    assert _worker is not None, "worker process not initialised"
    return fn(argument), _worker.take_profile()


@dataclass(frozen=True)
class LogEntry:
    """One evaluation of the search: its number (from 1), the batch it
    belongs to (0 for the initial population), the design's digest and
    whether the design had been evaluated before in this run."""
    evaluation: int
    generation: int
    digest: str
    cached: bool


class SearchProblem(PymooProblem):
    """The pymoo problem of a SafeSADF problem: genes in [0, 1], the chosen
    objectives, and one inequality constraint per kind of violation
    (:data:`~safesadf.search.objectives.CONSTRAINTS`; feasible when all are
    0).

    ``workers`` > 1 evaluates in that many processes, which then read the
    problem from ``problem_path``. ``switches`` are the decoder's, as for
    :class:`Worker`; with ``constraint_handling="repair"``, pass
    :meth:`repaired` to the algorithm as
    :class:`~safesadf.search.operators.GenomeRepair`. Use it as a context manager, or call
    :meth:`close`, so that the pool is shut down.
    """

    def __init__(self, problem: str | Path | Problem,
                 objectives: Sequence[str] = DEFAULT_OBJECTIVES,
                 backend: BackendFactory | None = None, workers: int = 1,
                 analysis_cache: bool = True, **switches) -> None:
        if isinstance(problem, Problem):
            if workers > 1:
                raise ValueError("evaluation in worker processes needs the problem file's path")
            self.path = None
            loaded = problem
        else:
            self.path = str(problem)
            loaded = load_problem(self.path)
        self.worker = Worker(loaded, objectives, backend, analysis_cache, **switches)
        self.objectives = self.worker.objectives
        layout = self.worker.decoder.layout
        super().__init__(n_var=layout.size, n_obj=len(self.objectives),
                         n_ieq_constr=len(CONSTRAINTS), xl=0.0, xu=1.0)
        self.workers = workers
        self._pool: ProcessPoolExecutor | None = None
        if workers > 1:
            self._pool = ProcessPoolExecutor(
                max_workers=workers, initializer=_start,
                initargs=(self.path, self.objectives, backend, analysis_cache, switches))
        self.cache: dict[str, Outcome] = {}
        self.genome: dict[str, tuple[float, ...]] = {}   # digest -> first genome giving it
        self.log: list[LogEntry] = []
        self._digest: dict[bytes, str] = {}
        self._repair: dict[bytes, np.ndarray] = {}
        self._parcel: dict[str, Parcel] = {}     # designs decoded and not yet evaluated
        self._profile = Profile()
        self._batches = 0

    @property
    def problem(self) -> Problem:
        return self.worker.problem

    @property
    def profile(self) -> Profile:
        """Where the time of all processes has gone so far."""
        self._profile.add(self.worker.take_profile())
        return replace(self._profile)

    # ---- digests ------------------------------------------------------------
    def digests(self, X: np.ndarray) -> list[str]:
        """The digests of the designs that the genomes (rows of ``X``) decode
        to; genomes seen before are not decoded again, the others are decoded
        in the pool."""
        X = np.atleast_2d(np.asarray(X, dtype=float))
        keys = [x.tobytes() for x in X]
        todo = {k: x for k, x in zip(keys, X) if k not in self._digest}
        genomes = [list(map(float, x)) for x in todo.values()]
        packed = self._map(_pack, genomes, lambda g: _packed(self.worker.decode(g)))
        for k, (d, parcel) in zip(todo, packed):
            self._digest[k] = d
            self._keep(d, parcel)
        return [self._digest[k] for k in keys]

    def _keep(self, design: str, parcel: Parcel) -> None:
        """Keep a decoded design for its evaluation, unless it was evaluated."""
        if design not in self.cache:
            self._parcel.setdefault(design, parcel)

    def repaired(self, X: np.ndarray) -> np.ndarray:
        """The repaired forms of the genomes (rows of ``X``), with the
        constraint handling ``repair``; their digests are remembered, so that
        :meth:`digests` does not decode them again."""
        X = np.atleast_2d(np.asarray(X, dtype=float))
        keys = [x.tobytes() for x in X]
        todo = {k: x for k, x in zip(keys, X) if k not in self._repair}
        genomes = [list(map(float, x)) for x in todo.values()]
        found = self._map(_repair, genomes, lambda g: _repaired(self.worker, g))
        for k, (genome, d, parcel) in zip(todo, found):
            new = np.array(genome, dtype=float)
            self._repair[k] = self._repair[new.tobytes()] = new
            self._digest[new.tobytes()] = d
            self._keep(d, parcel)
        return np.array([self._repair[k] for k in keys])

    def _map(self, fn, items: list, local) -> list:
        if self._pool is None or len(items) < 2:
            return [local(x) for x in items]
        chunk = max(1, len(items) // (4 * self.workers))
        results = []
        for result, spent in self._pool.map(partial(_profiled, fn), items, chunksize=chunk):
            self._profile.add(spent)
            results.append(result)
        return results

    # ---- evaluation -------------------------------------------------------
    def _evaluate(self, X, out, *args, **kwargs):
        digests = self.digests(X)
        new: dict[str, np.ndarray] = {}
        for d, x in zip(digests, X):
            if d not in self.cache and d not in new:
                new[d] = x
        genomes = [list(map(float, x)) for x in new.values()]
        jobs = [(g, self._parcel.get(d)) for d, g in zip(new, genomes)]
        results = self._map(_evaluate_job, jobs, partial(_evaluated, self.worker))
        for d, g, o in zip(new, genomes, results):
            if o.digest != d:
                raise AssertionError("the design evaluated for a genome is not the one it was "
                                     "decoded to before")
            self.cache[d] = o
            self.genome[d] = tuple(g)
        self._parcel.clear()
        seen: set[str] = set()
        for d in digests:
            self.log.append(LogEntry(len(self.log) + 1, self._batches, d,
                                     d in seen or d not in new))
            seen.add(d)
        self._batches += 1
        out["F"] = np.array([self.cache[d].objectives for d in digests], dtype=float)
        out["G"] = np.array([self.cache[d].constraints for d in digests], dtype=float)

    # ---- pool ---------------------------------------------------------------
    def close(self) -> None:
        if self._pool is not None:
            self._pool.shutdown()
            self._pool = None

    def __enter__(self) -> SearchProblem:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def __getstate__(self):
        raise TypeError("a SearchProblem holds a process pool and is not copied")

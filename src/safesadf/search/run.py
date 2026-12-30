"""Seeded search runs and their result files.

:func:`run` searches one problem with the chosen algorithm (NSGA-II by
default) for a budget of evaluations,
collects the non-dominated feasible designs of everything it evaluated (the
reported front), re-evaluates each of them, has every one re-validated by
the independent checker, and writes the result files
(docs/inputs.md#search-results).
"""
from __future__ import annotations

import csv
import json
import math
import time
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from pymoo.core.algorithm import Algorithm
from pymoo.operators.sampling.rnd import FloatRandomSampling
from pymoo.optimize import minimize

from safesadf.decode.layout import CONSTRAINT_HANDLING, RECOVERY_CHOICES, SYMMETRY_CHOICES
from safesadf.design import Design
from safesadf.evaluate.cost import Costs
from safesadf.search.algorithms import ALGORITHMS, build_algorithm
from safesadf.search.objectives import (CONSTRAINTS, DEFAULT_OBJECTIVES, Figures, Outcome,
                                        metric_names)
from safesadf.search.operators import (DEFAULT_MUTATION, BlockCrossover, BlockMutation,
                                       DesignDuplicates, GenomeRepair)
from safesadf.search.problem import BackendFactory, SearchProblem
from safesadf.search.profile import Profile

__all__ = ["FrontMember", "RunResult", "Settings", "non_dominated", "run"]

RUN_FORMAT = "safesadf-search-run"
RUN_VERSION = 1
COST_COLUMNS = ("hardware_cost", "development_cost", "partitioning_cost", "pattern_cost",
                "promotion_cost")


@dataclass(frozen=True)
class Settings:
    """The parameters of a run (docs/usage.md#searching).

    ``evaluations`` is the budget: genomes evaluated, a design evaluated
    before in the same run included. The run stops at the end of the first
    generation that reaches it. ``analysis_cache`` saves time and changes no
    result (docs/design.md#cache-of-analysis-results). ``recovery`` selects
    how the slots of recovering nodes are found, by their genes or by a fixed
    rule (docs/design.md#recovery-genes); it changes nothing when no actor
    recovers.

    The remaining fields are switches for comparisons, each at the tool's
    method by default: ``algorithm`` (docs/design.md#algorithms),
    ``constraint_handling`` (docs/design.md#other-constraint-handling),
    ``symmetry`` (docs/design.md#interchangeable-core-slots) and
    ``always_firing`` (docs/design.md#always-firing-baseline).
    """
    evaluations: int = 10_000
    pop_size: int = 50
    seed: int = 1
    objectives: tuple[str, ...] = DEFAULT_OBJECTIVES
    workers: int = 1
    crossover: float = 0.9
    mutation: Mapping[str, float] = field(default_factory=lambda: dict(DEFAULT_MUTATION))
    sigma: float = 0.1
    join: float = 0.5
    analysis_cache: bool = True
    recovery: str = "genes"
    algorithm: str = "nsga2"
    constraint_handling: str = "decoder"
    symmetry: str = "none"
    always_firing: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "objectives", metric_names(self.objectives))
        object.__setattr__(self, "mutation", {**DEFAULT_MUTATION, **self.mutation})
        if self.pop_size < 2 or self.evaluations < self.pop_size:
            raise ValueError(f"population {self.pop_size} and budget {self.evaluations}: the "
                             f"population needs at least 2 members and the budget at least "
                             f"one population")
        if self.workers < 1:
            raise ValueError(f"workers must be at least 1, not {self.workers}")
        if not 0.0 <= self.crossover <= 1.0:
            raise ValueError(f"crossover probability {self.crossover} outside [0, 1]")
        for name, value, choices in (
                ("recovery", self.recovery, RECOVERY_CHOICES),
                ("algorithm", self.algorithm, tuple(ALGORITHMS)),
                ("constraint handling", self.constraint_handling, CONSTRAINT_HANDLING),
                ("symmetry", self.symmetry, SYMMETRY_CHOICES)):
            if value not in choices:
                raise ValueError(f"{name} {value!r} is not one of {list(choices)}")
        if self.algorithm != "nsga2" and len(self.objectives) < 2:
            raise ValueError(f"{ALGORITHMS[self.algorithm]} needs at least two objectives")


@dataclass(frozen=True)
class FrontMember:
    """A reported design: ``rank`` its position in the front (by the
    objectives), ``evaluation`` the number of the evaluation that first gave
    it, ``check_ok`` the verdict of the independent checker (``None`` when
    not checked)."""
    rank: int
    digest: str
    evaluation: int
    objectives: tuple[float, ...]
    design: Design
    figures: Figures
    check_ok: bool | None = None


@dataclass(frozen=True)
class RunResult:
    settings: Settings
    problem: str
    front: tuple[FrontMember, ...]
    evaluations: int          # genomes evaluated
    analysed: int             # distinct designs (each decoded and evaluated once)
    feasible: int             # distinct feasible designs
    seconds: float
    out: Path | None
    profile: Profile = field(default_factory=Profile)   # of the same span as ``seconds``
    check_seconds: float | None = None                  # in the checker, after the search

    def best(self, objective: str) -> float:
        """The least value of ``objective`` on the front (``inf`` if empty)."""
        k = self.settings.objectives.index(objective)
        return min((m.objectives[k] for m in self.front), default=math.inf)

    @property
    def checked(self) -> bool:
        """Every reported design was checked and passed."""
        return all(m.check_ok for m in self.front)


def non_dominated(points: Sequence[tuple[float, ...]]) -> list[int]:
    """Indices of the points that no other point dominates (all objectives
    minimised), keeping only the first of equal points, sorted by the points."""
    order = sorted(range(len(points)), key=lambda i: (points[i], i))
    kept: list[int] = []
    for i in order:
        p = points[i]
        if any(points[j] == p or all(a <= b for a, b in zip(points[j], p)) for j in kept):
            continue
        kept.append(i)
    return kept


def _algorithm(sp: SearchProblem, s: Settings) -> Algorithm:
    layout = sp.worker.decoder.layout
    operators = {"sampling": FloatRandomSampling(),
                 "crossover": BlockCrossover(layout, prob=s.crossover),
                 "mutation": BlockMutation(layout, s.mutation, s.sigma, s.join),
                 "eliminate_duplicates": DesignDuplicates(sp.digests)}
    if s.constraint_handling == "repair":
        operators["repair"] = GenomeRepair(sp.repaired)
    return build_algorithm(s.algorithm, len(s.objectives), s.pop_size, **operators)


def run(problem: str | Path, settings: Settings = Settings(), out: str | Path | None = None,
        backend: BackendFactory | None = None, check: bool = True) -> RunResult:
    """Search ``problem`` (a problem file) with ``settings``. The front's
    designs are checked by the independent checker when ``check`` is true;
    with ``out``, the result files are written there (the directory must be
    empty or absent)."""
    out_dir = None if out is None else Path(out)
    if out_dir is not None:
        if out_dir.exists() and any(out_dir.iterdir()):
            raise FileExistsError(f"{out_dir} is not empty")
        out_dir.mkdir(parents=True, exist_ok=True)
    s = settings
    started = datetime.now(UTC)
    t0 = time.perf_counter()
    with SearchProblem(problem, s.objectives, backend, s.workers, s.analysis_cache,
                       recovery=s.recovery, constraint_handling=s.constraint_handling,
                       symmetry=s.symmetry, always_firing=s.always_firing) as sp:
        minimize(sp, _algorithm(sp, s), ("n_eval", s.evaluations), seed=s.seed,
                 copy_algorithm=False, verbose=False)
        front = _front(sp)
        seconds = time.perf_counter() - t0
        result = RunResult(settings=s, problem=sp.problem.name, front=front,
                           evaluations=len(sp.log), analysed=len(sp.cache),
                           feasible=sum(o.feasible for o in sp.cache.values()),
                           seconds=seconds, out=out_dir, profile=sp.profile)
        if check or out_dir is not None:
            result = _report(result, sp, Path(problem), out_dir, check, started, backend)
    return result


def _front(sp: SearchProblem) -> tuple[FrontMember, ...]:
    first: dict[str, int] = {}
    for e in sp.log:
        first.setdefault(e.digest, e.evaluation)
    feasible = sorted((d for d, o in sp.cache.items() if o.feasible), key=first.__getitem__)
    points = [sp.cache[d].objectives for d in feasible]
    members = []
    for rank, i in enumerate(non_dominated(points)):
        d = feasible[i]
        decoded = sp.worker.decode(sp.genome[d])
        figures = sp.worker.evaluate(decoded, full=True)
        again = sp.worker.judge(decoded, figures)
        if again.digest != d or again.objectives != sp.cache[d].objectives:
            raise AssertionError(f"design {d[:12]} gave different figures when evaluated again: "
                                 f"{again.objectives} and {sp.cache[d].objectives}")
        members.append(FrontMember(rank, d, first[d], again.objectives, decoded.design, figures))
    return tuple(members)


def _report(result: RunResult, sp: SearchProblem, problem_path: Path, out_dir: Path | None,
            check: bool, started: datetime, backend: BackendFactory | None) -> RunResult:
    import tempfile

    from safesadf.check.checker import Checker

    start = time.perf_counter()
    checker = Checker(problem_path) if check else None
    checking = time.perf_counter() - start
    with tempfile.TemporaryDirectory(prefix="safesadf-front-") as tmp:
        where = out_dir / "front" if out_dir is not None else Path(tmp)
        where.mkdir(exist_ok=True)
        members = []
        for m in result.front:
            design_file = where / f"{m.rank}.design.json"
            figures_file = where / f"{m.rank}.evaluation.json"
            m.design.save(design_file)
            m.figures.save(figures_file)
            ok = None
            if checker is not None:
                start = time.perf_counter()
                report = checker.check(design_file, figures_file)
                checking += time.perf_counter() - start
                report.save(where / f"{m.rank}.check.json")
                ok = report.ok
            members.append(FrontMember(m.rank, m.digest, m.evaluation, m.objectives, m.design,
                                       m.figures, ok))
    result = replace(result, front=tuple(members),
                     check_seconds=None if checker is None else checking)
    if out_dir is not None:
        _write_evaluations(out_dir / "evaluations.csv", sp)
        _write_front(out_dir / "front.csv", result)
        _write_run(out_dir / "run.json", result, problem_path, started, sp, backend)
    return result


def _number(x: float) -> str:
    return "" if math.isinf(x) else repr(x)


def _violations(o: Outcome) -> str:
    return ";".join(f"{v.kind}:{v.subject}={v.amount!r}" for v in o.violations)


def _write_evaluations(path: Path, sp: SearchProblem) -> None:
    with path.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["evaluation", "generation", "digest", "cached", "feasible",
                    *sp.objectives, "violation", "violations"])
        for e in sp.log:
            o = sp.cache[e.digest]
            w.writerow([e.evaluation, e.generation, e.digest, int(e.cached), int(o.feasible),
                        *map(_number, o.objectives), repr(o.violation), _violations(o)])


def _write_front(path: Path, result: RunResult) -> None:
    with path.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["rank", "digest", "evaluation", *result.settings.objectives,
                    *COST_COLUMNS, "cores", "check", "design"])
        for m in result.front:
            c = m.figures.costs
            verdict = {None: "", True: "ok", False: "failed"}[m.check_ok]
            w.writerow([m.rank, m.digest, m.evaluation, *map(_number, m.objectives),
                        *cost_terms(c),
                        len(m.design.used_slots()), verdict, f"front/{m.rank}.design.json"])


def cost_terms(c: Costs | None) -> list:
    """The cost columns of a result table, empty without a cost model."""
    return [""] * len(COST_COLUMNS) if c is None else \
        [c.hardware, c.development, c.partitioning, c.patterns, c.promotion]


def _version(package: str) -> str | None:
    try:
        return version(package)
    except PackageNotFoundError:
        return None


def _write_run(path: Path, result: RunResult, problem_path: Path, started: datetime,
               sp: SearchProblem, backend: BackendFactory | None) -> None:
    s = result.settings
    analyser = type(sp.worker.kernel)
    doc = {
        "format": RUN_FORMAT, "version": RUN_VERSION,
        "problem": {"file": str(problem_path), "name": result.problem},
        "algorithm": ALGORITHMS[s.algorithm],
        "settings": {**asdict(s), "objectives": list(s.objectives)},
        "constraints": list(CONSTRAINTS),
        "backend": f"{analyser.__module__}.{analyser.__qualname__}",
        "genes": sp.n_var,
        "evaluations": result.evaluations,
        "designs_analysed": result.analysed,
        "designs_feasible": result.feasible,
        "front": len(result.front),
        "best": {o: (None if math.isinf(b) else b)
                 for o, b in ((o, result.best(o)) for o in s.objectives)},
        "checked": [m.check_ok for m in result.front],
        "started": started.isoformat(timespec="seconds"),
        "seconds": round(result.seconds, 3),
        "profile": {k: round(v, 3) for k, v in asdict(result.profile).items()},
        "check_seconds": None if result.check_seconds is None else round(result.check_seconds, 3),
        "versions": {p: _version(p) for p in ("safesadf", "pymoo", "numpy")},
    }
    path.write_text(json.dumps(doc, indent=2) + "\n")

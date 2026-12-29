"""Exhaustive enumeration of the designs of a tiny problem.

:func:`enumerate_designs` lists every design that the decoder can give without
breaking a rule: every combination of pattern and variant per actor, core slot
per node, operating mode per used slot, and static order per core.
:func:`exhaustive` evaluates them all and reports their non-dominated front,
which is the exact reference for the search on that problem
(docs/design.md#exhaustive-reference).

The enumeration does not go through genomes. It walks over the bindings that
meet the decoder's rules (SIL ceiling, WCET entries, placement relations,
promotion) and over the static orders that do not deadlock. The number of
designs grows exponentially with the nodes; ``limit`` stops a run that is too
large for it.
"""
from __future__ import annotations

import csv
import itertools
import json
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from safesadf.check.checker import Checker
from safesadf.decode.decoder import Decoded, Decoder
from safesadf.design import Design, PatternChoice
from safesadf.model.errors import InputError
from safesadf.model.problem import Problem, load_problem
from safesadf.search.objectives import DEFAULT_OBJECTIVES, Figures, Outcome, digest, metric_names
from safesadf.search.problem import BackendFactory, Worker, _rate, _start
from safesadf.search.run import COST_COLUMNS, cost_terms, non_dominated

__all__ = ["ExhaustiveMember", "ExhaustiveResult", "LimitExceeded", "enumerate_designs",
           "exhaustive"]

FORMAT = "safesadf-exhaustive"
VERSION = 1
DEFAULT_LIMIT = 200_000


class LimitExceeded(ValueError):
    """The problem has more designs than the limit allows."""


# ---------------------------------------------------------------------------
# Enumeration
# ---------------------------------------------------------------------------
def enumerate_designs(problem: Problem | Decoder, symmetry: bool = True) -> Iterator[Design]:
    """Every design of ``problem`` (or of a decoder of it), each once, in a
    fixed order.

    With ``symmetry``, designs that differ only by a renumbering of
    interchangeable cores (one type on one card) or cards (one template)
    count as one, and the one that opens cards and cores in index order is
    given. All of a class have the same figures. Without it, every member is
    given.

    Raises :class:`~safesadf.model.errors.InputError` when an application has
    scenarios of its own: their orders would have to be enumerated per
    combination of the scenarios. The same holds when an actor recovers after
    a loss: every binding would have to be combined with every recovery
    binding of each fault unit.
    """
    stated = problem.problem if isinstance(problem, Decoder) else problem
    stated.require_static("the exhaustive enumeration")
    if stated.recovers:
        raise InputError("the exhaustive enumeration does not list recovery bindings: state "
                         "another loss reaction than 'recover' in the safety specification")
    decoder = problem if isinstance(problem, Decoder) else Decoder(problem)
    seen: set[str] = set()
    alleles = decoder.layout.alleles()
    for chosen in itertools.product(*alleles.values()):
        choice = dict(zip(alleles, chosen))
        active = decoder.active(choice)
        nodes = [i for i, a in enumerate(active) if a]
        succ: dict[int, set[int]] = {i: set() for i in nodes}
        for src, dst in decoder.dependencies(choice, active):
            succ[src].add(dst)
        after = _reachable(succ)
        for placed, mode in _bindings(decoder, choice, nodes, symmetry):
            hosted: dict[int, list[int]] = {}
            for i in nodes:
                hosted.setdefault(placed[i], []).append(i)
            health = None
            for orders in _orders(hosted, succ, after):
                named = {s: [decoder.layout.nodes[i].name for i in o]
                         for s, o in sorted(orders.items())}
                if decoder.problem.modal and health is None:
                    health = decoder.health(choice, {n: s for s, o in named.items() for n in o})
                design = decoder.assemble(choice, mode, {(): named}, health)
                # orders that differ only between nodes that never fire
                # together give one design
                key = digest(design)
                if key not in seen:
                    seen.add(key)
                    yield design


def _reachable(succ: dict[int, set[int]]) -> dict[int, set[int]]:
    """The nodes that depend, directly or not, on each node."""
    out: dict[int, set[int]] = {}

    def visit(i: int) -> set[int]:
        if i not in out:
            found = set(succ[i])
            for j in succ[i]:
                found |= visit(j)
            out[i] = found
        return out[i]

    for i in succ:
        visit(i)
    return out


def _bindings(decoder: Decoder, choice: dict[str, PatternChoice], nodes: Sequence[int],
              symmetry: bool) -> Iterator[tuple[dict[int, int], list[str]]]:
    """Every binding of ``nodes`` that breaks no rule, with every combination
    of modes of the slots it uses. Unused slots keep their first mode, which
    no design records."""
    platform = decoder.problem.platform
    slots = platform.slots
    template = {f.index: f.template for f in platform.fcrs}
    mode = [s.core_type.modes[0].name for s in slots]
    placing = decoder.placement(choice, mode)               # reads mode as it changes

    def walk(k: int) -> Iterator[None]:
        if k == len(nodes):
            yield
            return
        used = set(placing.placed.values())
        cards = {slots[s].fcr for s in used}
        tried: set[tuple] = set()
        for s in slots:
            new = s.index not in used
            if symmetry and new:
                kind = (s.core_type.model,
                        s.fcr if s.fcr in cards else ("new", template[s.fcr]))
                if kind in tried:
                    continue
                tried.add(kind)
            before = mode[s.index]
            for m in ([m.name for m in s.core_type.modes] if new else [before]):
                mode[s.index] = m
                if placing.admits(nodes[k], s.index):
                    placing.place(nodes[k], s.index)
                    yield from walk(k + 1)
                    placing.unplace(nodes[k])
            mode[s.index] = before

    for _ in walk(0):
        yield dict(placing.placed), list(mode)


def _orders(hosted: dict[int, list[int]], succ: dict[int, set[int]],
            after: dict[int, set[int]]) -> Iterator[dict[int, tuple[int, ...]]]:
    """Every combination of static orders, one per slot, that forms no cycle
    with the dependencies."""
    slots = sorted(hosted)
    for combination in itertools.product(*(list(_extensions(hosted[s], after)) for s in slots)):
        if _acyclic(succ, combination):
            yield dict(zip(slots, combination))


def _extensions(nodes: Sequence[int], after: dict[int, set[int]]) -> Iterator[tuple[int, ...]]:
    """The orders of ``nodes`` in which no node precedes one it depends on."""
    if not nodes:
        yield ()
        return
    for i in nodes:
        if not any(i in after[j] for j in nodes if j != i):
            for rest in _extensions([j for j in nodes if j != i], after):
                yield (i, *rest)


def _acyclic(succ: dict[int, set[int]], orders: Sequence[Sequence[int]]) -> bool:
    edges = {i: set(s) for i, s in succ.items()}
    for order in orders:
        for a, b in zip(order, order[1:]):
            edges[a].add(b)
    indegree = dict.fromkeys(edges, 0)
    for s in edges.values():
        for j in s:
            indegree[j] += 1
    ready = [i for i, n in indegree.items() if n == 0]
    done = 0
    while ready:
        done += 1
        for j in edges[ready.pop()]:
            indegree[j] -= 1
            if indegree[j] == 0:
                ready.append(j)
    return done == len(edges)


# ---------------------------------------------------------------------------
# Evaluation and front
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class ExhaustiveMember:
    """A reported design. ``rank`` is its position in the result; ``equal``
    the number of enumerated feasible designs with the same objectives, this
    one included; ``figures`` and ``check_ok`` are ``None`` when the design
    was not evaluated in full or not checked."""
    rank: int
    digest: str
    outcome: Outcome
    equal: int
    design: Design
    figures: Figures | None = None
    check_ok: bool | None = None

    @property
    def objectives(self) -> tuple[float, ...]:
        return self.outcome.objectives


@dataclass(frozen=True)
class ExhaustiveResult:
    """``designs`` counts the enumerated designs, ``feasible`` those that
    meet every constraint; ``members`` are the reported ones."""
    problem: str
    objectives: tuple[str, ...]
    symmetry: bool
    designs: int
    feasible: int
    members: tuple[ExhaustiveMember, ...]
    out: Path | None

    @property
    def front(self) -> tuple[tuple[float, ...], ...]:
        """The non-dominated objective vectors, sorted."""
        points = [m.objectives for m in self.members if m.outcome.feasible]
        return tuple(points[i] for i in non_dominated(points))

    @property
    def checked(self) -> bool:
        """Every reported design was checked and passed."""
        return all(m.check_ok for m in self.members)


def exhaustive(problem: str | Path, objectives: Sequence[str] = DEFAULT_OBJECTIVES,
               out: str | Path | None = None, keep: str = "front", symmetry: bool = True,
               workers: int = 1, backend: BackendFactory | None = None, check: bool = True,
               analysis_cache: bool = True, limit: int | None = DEFAULT_LIMIT
               ) -> ExhaustiveResult:
    """Evaluate every design of ``problem`` (a problem file) and report the
    non-dominated feasible ones (``keep="front"``, one per objective vector)
    or all of them (``keep="all"``).

    The result is stable: the members are sorted by feasibility, objectives
    and digest, and of designs with equal objectives the front holds the one
    with the smallest digest, whatever ``workers`` is. With ``out``, an empty
    or absent directory, the result files are written there
    (docs/inputs.md#exhaustive-reference). With ``check``, the independent
    checker re-validates the reported designs; infeasible designs, which
    ``keep="all"`` reports too, fail it. Raises :class:`LimitExceeded` when
    there are more than ``limit`` designs (``None``: no limit).
    """
    if keep not in ("front", "all"):
        raise ValueError(f"keep must be 'front' or 'all', not {keep!r}")
    if workers < 1:
        raise ValueError(f"workers must be at least 1, not {workers}")
    names = metric_names(objectives)
    out_dir = None if out is None else Path(out)
    if out_dir is not None and out_dir.exists() and any(out_dir.iterdir()):
        raise FileExistsError(f"{out_dir} is not empty")
    loaded = load_problem(problem)
    worker = Worker(loaded, names, backend, analysis_cache)

    texts: list[str] = []
    for design in enumerate_designs(worker.decoder, symmetry):
        if limit is not None and len(texts) >= limit:
            raise LimitExceeded(f"problem {loaded.name!r} has more than {limit} designs; reduce "
                                f"the problem or raise the limit")
        texts.append(design.to_json())
    outcomes = _outcomes(worker, texts, str(problem), names, workers, backend, analysis_cache)

    index = sorted(range(len(texts)), key=lambda i: (
        not outcomes[i].feasible, outcomes[i].violation, outcomes[i].objectives,
        outcomes[i].digest))
    equal: dict[tuple[float, ...], int] = {}
    for o in outcomes:
        if o.feasible:
            equal[o.objectives] = equal.get(o.objectives, 0) + 1
    if keep == "front":
        good = [i for i in index if outcomes[i].feasible]
        index = [good[k] for k in non_dominated([outcomes[i].objectives for i in good])]

    members = tuple(ExhaustiveMember(rank, outcomes[i].digest, outcomes[i],
                                     equal.get(outcomes[i].objectives, 0)
                                     if outcomes[i].feasible else 0,
                                     Design.from_json(texts[i]))
                    for rank, i in enumerate(index))
    members = _report(members, worker, Path(problem), out_dir, check)
    result = ExhaustiveResult(loaded.name, names, symmetry, len(texts),
                              sum(o.feasible for o in outcomes), members, out_dir)
    if out_dir is not None:
        _write(result, keep, out_dir)
    return result


def _outcomes(worker: Worker, texts: Sequence[str], problem: str, objectives: tuple[str, ...],
              workers: int, backend: Callable | None, analysis_cache: bool) -> list[Outcome]:
    if workers == 1 or len(texts) < 2:
        return [worker.rate(Decoded(Design.from_json(t))) for t in texts]
    with ProcessPoolExecutor(max_workers=workers, initializer=_start,
                             initargs=(problem, objectives, backend, analysis_cache)) as pool:
        return list(pool.map(_rate, texts, chunksize=max(1, len(texts) // (8 * workers))))


def _report(members: tuple[ExhaustiveMember, ...], worker: Worker, problem: Path,
            out: Path | None, check: bool) -> tuple[ExhaustiveMember, ...]:
    import tempfile
    from dataclasses import replace

    if not check and out is None:
        return members
    checker = Checker(problem) if check else None
    done = []
    with tempfile.TemporaryDirectory(prefix="safesadf-exhaustive-") as tmp:
        where = (out if out is not None else Path(tmp)) / "designs"
        where.mkdir(parents=True)
        for m in members:
            figures = worker.evaluate(Decoded(m.design), full=True)
            if worker.judge(Decoded(m.design), figures).objectives != m.objectives:
                raise AssertionError(f"design {m.digest[:12]} gave different figures when "
                                     f"evaluated again")
            design_file = where / f"{m.rank}.design.json"
            figures_file = where / f"{m.rank}.evaluation.json"
            m.design.save(design_file)
            figures.save(figures_file)
            ok = None
            if checker is not None:
                report = checker.check(design_file, figures_file)
                report.save(where / f"{m.rank}.check.json")
                ok = report.ok
            done.append(replace(m, figures=figures, check_ok=ok))
    return tuple(done)


def _write(result: ExhaustiveResult, keep: str, out: Path) -> None:
    with (out / "designs.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["rank", "digest", "feasible", *result.objectives, "violation", "equal",
                    *COST_COLUMNS, "cores", "check", "design"])
        for m in result.members:
            verdict = {None: "", True: "ok", False: "failed"}[m.check_ok]
            w.writerow([m.rank, m.digest, int(m.outcome.feasible), *map(repr, m.objectives),
                        repr(m.outcome.violation), m.equal, *cost_terms(m.figures.costs),
                        len(m.design.used_slots()), verdict, f"designs/{m.rank}.design.json"])
    doc = {"format": FORMAT, "version": VERSION, "problem": result.problem,
           "objectives": list(result.objectives), "keep": keep, "symmetry": result.symmetry,
           "designs": result.designs, "feasible": result.feasible,
           "reported": len(result.members), "front": [list(p) for p in result.front]}
    (out / "exhaustive.json").write_text(json.dumps(doc, indent=2) + "\n")

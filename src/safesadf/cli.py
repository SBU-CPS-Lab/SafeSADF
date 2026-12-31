"""The ``safesadf`` command (docs/usage.md).

``safesadf search`` runs the search on a problem file, once per seed, and
writes the result files of each run (docs/inputs.md#search-results). Every
reported design is re-validated by the independent checker; the exit status
is 1 if one of them fails, 2 for a usage or input error, 0 otherwise.

``safesadf analyse`` reports the figures of one design: the guaranteed
period and the period of every health mode, the takeover latency per fault
unit, the costs, the memory and the risk figure (docs/usage.md#analysing-a-design).
The exit status is 1 when the design breaks a constraint or fails the
checker, 2 for a usage or input error, 0 otherwise.
"""
from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from safesadf.decode.layout import (BLOCKS, CONSTRAINT_HANDLING, RECOVERY_CHOICES,
                                    SYMMETRY_CHOICES)
from safesadf.model.errors import InputError
from safesadf.search.algorithms import ALGORITHMS
from safesadf.search.objectives import DEFAULT_OBJECTIVES, METRICS
from safesadf.search.operators import DEFAULT_MUTATION
from safesadf.search.run import RunResult, Settings, run

__all__ = ["main"]


def _seeds(text: str) -> list[int]:
    """``3``, ``1-10`` or ``1,4,7``."""
    out: list[int] = []
    try:
        for part in text.split(","):
            lo, sep, hi = part.partition("-")
            out.extend(range(int(lo), int(hi) + 1) if sep else [int(lo)])
    except ValueError:
        raise argparse.ArgumentTypeError(f"seeds {text!r}: expected 3, 1-10 or 1,4,7") from None
    if not out or len(set(out)) != len(out):
        raise argparse.ArgumentTypeError(f"seeds {text!r}: empty or repeated")
    return out


def _rate(text: str) -> tuple[str, float]:
    block, sep, value = text.partition("=")
    if not sep or block not in BLOCKS:
        raise argparse.ArgumentTypeError(f"{text!r}: expected BLOCK=RATE with BLOCK one of "
                                         f"{', '.join(BLOCKS)}")
    try:
        return block, float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r}: the rate is not a number") from None


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="safesadf", description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="command", required=True)
    s = sub.add_parser("search", help="search a problem",
                       description="Search a problem with an evolutionary algorithm and "
                                   "report the non-dominated feasible designs.")
    s.add_argument("problem", type=Path, help="problem file (docs/inputs.md#problem-file)")
    s.add_argument("--out", type=Path, required=True,
                   help="directory for the result files; with several seeds one "
                        "subdirectory seed-<k> per seed")
    s.add_argument("--seeds", type=_seeds, default=[1], help="3, 1-10 or 1,4,7 (default 1)")
    s.add_argument("--evaluations", type=int, default=Settings.evaluations,
                   help=f"evaluation budget per run (default {Settings.evaluations})")
    s.add_argument("--pop-size", type=int, default=Settings.pop_size,
                   help=f"population size (default {Settings.pop_size})")
    s.add_argument("--objectives", default=",".join(DEFAULT_OBJECTIVES),
                   help=f"comma-separated, from {', '.join(METRICS)} "
                        f"(default {','.join(DEFAULT_OBJECTIVES)})")
    s.add_argument("--workers", type=int, default=1,
                   help="evaluation processes (default 1)")
    s.add_argument("--crossover", type=float, default=Settings.crossover,
                   help=f"crossover probability (default {Settings.crossover})")
    s.add_argument("--mutation", type=_rate, action="append", default=[], metavar="BLOCK=RATE",
                   help="expected mutated genes per block and offspring; repeatable "
                        f"(default {', '.join(f'{b}={r:g}' for b, r in DEFAULT_MUTATION.items())})")
    s.add_argument("--sigma", type=float, default=Settings.sigma,
                   help=f"step of a priority mutation (default {Settings.sigma})")
    s.add_argument("--join", type=float, default=Settings.join,
                   help="probability that a mutated binding or recovery gene copies another "
                        f"one's key (default {Settings.join})")
    s.add_argument("--recovery", choices=RECOVERY_CHOICES, default=Settings.recovery,
                   help="where nodes continue that recover after a loss: evolved by genes or "
                        f"set by a fixed rule (default {Settings.recovery})")
    s.add_argument("--algorithm", choices=tuple(ALGORITHMS), default=Settings.algorithm,
                   help=f"default {Settings.algorithm}")
    s.add_argument("--constraint-handling", choices=CONSTRAINT_HANDLING,
                   default=Settings.constraint_handling,
                   help="how the rules on bindings are kept: by the decoder's candidates, by "
                        "repairing the genome, or only by penalising broken rules "
                        f"(default {Settings.constraint_handling})")
    s.add_argument("--symmetry", choices=SYMMETRY_CHOICES, default=Settings.symmetry,
                   help="count interchangeable unused core slots as one candidate "
                        f"(default {Settings.symmetry})")
    s.add_argument("--always-firing", action="store_true",
                   help="baseline without standby: use the variants in which every role fires "
                        "where a pattern has one")
    s.add_argument("--no-analysis-cache", action="store_true",
                   help="analyse every scenario model again (same results, slower)")
    s.add_argument("--no-check", action="store_true",
                   help="do not re-validate the reported designs")
    s.add_argument("--quiet", action="store_true", help="print nothing but errors")
    _analyse_parser(sub)
    return p


def _summary(seed: int, r: RunResult) -> str:
    best = ", ".join(f"{o} {r.best(o):g}" for o in r.settings.objectives)
    if not r.front:
        verdict = "no feasible design"
    elif r.front[0].check_ok is None:
        verdict = "not checked"
    else:
        ok = sum(bool(m.check_ok) for m in r.front)
        verdict = f"{ok} of {len(r.front)} pass the checker"
    return (f"seed {seed}: {r.evaluations} evaluations, {r.analysed} designs, {r.feasible} "
            f"feasible; front {len(r.front)} ({verdict}); best {best}; {r.seconds:.1f} s"
            + (f" -> {r.out}" if r.out is not None else ""))


def search(args: argparse.Namespace) -> int:
    try:
        settings = [Settings(evaluations=args.evaluations, pop_size=args.pop_size, seed=k,
                             objectives=tuple(o.strip() for o in args.objectives.split(",")),
                             workers=args.workers, crossover=args.crossover,
                             mutation=dict(args.mutation), sigma=args.sigma,
                             join=args.join, analysis_cache=not args.no_analysis_cache,
                             recovery=args.recovery, algorithm=args.algorithm,
                             constraint_handling=args.constraint_handling,
                             symmetry=args.symmetry, always_firing=args.always_firing)
                    for k in args.seeds]
    except ValueError as e:
        print(f"safesadf search: {e}", file=sys.stderr)
        return 2
    status = 0
    for s in settings:
        out = args.out if len(settings) == 1 else args.out / f"seed-{s.seed}"
        try:
            r = run(args.problem, s, out, check=not args.no_check)
        except (InputError, FileExistsError, ValueError) as e:
            print(f"safesadf search: {e}", file=sys.stderr)
            return 2
        if not args.quiet:
            print(_summary(s.seed, r))
        if r.front and r.front[0].check_ok is not None and not r.checked:
            print(f"safesadf search: seed {s.seed}: a reported design fails the checker; see "
                  f"{out}/front/*.check.json", file=sys.stderr)
            status = 1
    return status


def _analyse_parser(sub) -> None:
    a = sub.add_parser("analyse", help="report the figures of one design",
                       description="Report the guaranteed period, the period of every health "
                                   "mode, the takeover latency per fault unit, the costs, the "
                                   "memory and the risk figure of a design.")
    a.add_argument("problem", type=Path, help="problem file (docs/inputs.md#problem-file)")
    a.add_argument("design", type=Path, help="design file (docs/inputs.md#design-file)")
    a.add_argument("--evaluation", type=Path,
                   help="write the evaluation file (docs/inputs.md#evaluation-file) here")
    a.add_argument("--json", type=Path, help="write the report as JSON here")
    a.add_argument("--check", action="store_true",
                   help="re-validate the design and its evaluation with the independent checker")
    a.add_argument("--no-latency", action="store_true", help="leave out the takeover latency")
    a.add_argument("--no-risk", action="store_true", help="leave out the risk figure")


def _report(analysis, problem) -> list[str]:
    t = analysis.timing
    lines = [f"problem {problem.name!r}: {len(t.health.scenarios)} scenarios, "
             f"{len(t.health.health_modes)} health modes, {len(t.health.units)} fault units "
             f"({problem.safety.fault_unit})"]
    for g in t.groups:
        for app in g.applications:
            lines.append(f"application {app}: guaranteed period {t.period(app):.6g}")
            for mode, value in t.mode_periods(app).items():
                service = t.health.service(mode, app)
                bound = None if service == "takeover" else problem.period_bound(app, service)
                lines.append(f"  {mode:<24} {service:<12} period {value:<10.6g}"
                             + ("" if bound is None else f" bound {bound}"))
            pst = problem.process_safety_time(app)
            for unit, value in t.latency(app).items():
                lines.append(f"  loss of {unit:<16} latency {value:.6g}"
                             + ("" if pst is None else f" (process safety time {pst})"))
    for unit, moved in t.health.moves.items():
        lines.append(f"recovery from loss of {unit}: " + ", ".join(
            f"{n} slot {t.health.home[n]} -> {s}" for n, s in sorted(moved.items())))
    if analysis.costs is not None:
        c = analysis.costs
        lines.append(f"costs: total {c.total} = hardware {c.hardware} + development "
                     f"{c.development} + partitioning {c.partitioning} + patterns {c.patterns} "
                     f"(promotion {c.promotion} of development)")
    else:
        lines.append("costs: not computed (the problem has no cost model)")
    lines.append("memory: " + ", ".join(f"slot {s} {u}/{cap}"
                                        for s, (u, cap) in sorted(analysis.memory.items())))
    if analysis.risk is not None:
        r = analysis.risk
        lines.append(f"risk: PFH {r.pfh:.4g} per hour over {r.mission_time:g} h ("
                     + ", ".join(f"{a} {x.pfh:.4g}"
                                 + ("" if x.safety_related else " not safety-related")
                                 for a, x in r.applications.items()) + ")")
        for a, x in r.applications.items():
            if x.service is not None:
                s = x.service
                lines.append(f"service {a}: operational {s.operational:.6g}, degraded "
                             f"{s.degraded:.6g} of the mission; safe stops {s.stop_rate:.4g} per "
                             f"hour")
    if analysis.violations:
        lines.append("violations: " + "; ".join(f"{v.kind} {v.subject} by {v.amount:.6g}"
                                               for v in analysis.violations))
    else:
        lines.append("no violation")
    return lines


def analyse(args: argparse.Namespace) -> int:
    import json
    import tempfile

    from safesadf.check.checker import check
    from safesadf.design import Design, DesignError, DesignMismatch
    from safesadf.evaluate.analysis import analyse as run_analysis
    from safesadf.model import load_problem

    try:
        problem = load_problem(args.problem)
        design = Design.load(args.design)
        analysis = run_analysis(problem, design, latency=not args.no_latency,
                                with_risk=not args.no_risk)
    except (InputError, DesignError, DesignMismatch, ValueError) as e:
        print(f"safesadf analyse: {e}", file=sys.stderr)
        return 2
    for line in _report(analysis, problem):
        print(line)
    status = 0 if analysis.feasible else 1
    evaluation = analysis.to_dict()
    report = {"evaluation": evaluation,
              "violations": [{"kind": v.kind, "subject": v.subject, "amount": v.amount}
                             for v in analysis.violations]}
    if "risk" in evaluation:
        report["risk"] = evaluation["risk"]
    if args.evaluation is not None:
        analysis.save(args.evaluation)
    if args.check:
        with tempfile.TemporaryDirectory() as tmp:
            path = args.evaluation or Path(tmp) / "evaluation.json"
            if args.evaluation is None:
                analysis.save(path)
            result = check(args.problem, args.design, path)
        failed = result.failed()
        print(f"checker: {'pass' if result.ok else 'FAIL'}, {len(result.records)} records"
              + ("" if result.ok else f", {len(failed)} failed"))
        for r in failed:
            print(f"  {r.kind} {r.subject}: {r.detail}")
        report["check"] = {"ok": result.ok, "records": len(result.records),
                           "failed": [r.to_dict() for r in failed]}
        if not result.ok:
            status = 1
    if args.json is not None:
        args.json.write_text(json.dumps(report, indent=2) + "\n")
    return status


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "search":
        return search(args)
    if args.command == "analyse":
        return analyse(args)
    raise AssertionError(args.command)


if __name__ == "__main__":
    sys.exit(main())

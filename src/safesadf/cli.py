"""The ``safesadf`` command (docs/usage.md#searching).

``safesadf search`` runs the search on a problem file, once per seed, and
writes the result files of each run (docs/inputs.md#search-results). Every
reported design is re-validated by the independent checker; the exit status
is 1 if one of them fails, 2 for a usage or input error, 0 otherwise.
"""
from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from safesadf.decode.layout import BLOCKS
from safesadf.model.errors import InputError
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
    s = sub.add_parser("search", help="search a problem with NSGA-II",
                       description="Search a problem with NSGA-II and report the "
                                   "non-dominated feasible designs.")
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
                   help="probability that a mutated binding gene copies another one's key "
                        f"(default {Settings.join})")
    s.add_argument("--no-check", action="store_true",
                   help="do not re-validate the reported designs")
    s.add_argument("--quiet", action="store_true", help="print nothing but errors")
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
                             join=args.join)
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


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "search":
        return search(args)
    raise AssertionError(args.command)


if __name__ == "__main__":
    sys.exit(main())

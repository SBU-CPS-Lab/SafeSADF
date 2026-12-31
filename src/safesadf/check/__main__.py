"""Command line of the independent checker.

    python -m safesadf.check --problem P --design D [--evaluation E] [--json-report R]

Prints the figures the checker computed and every failing record. The exit
status is 0 when every record is ok, 1 otherwise (docs/usage.md).
"""
from __future__ import annotations

import argparse
import sys

from .checker import check


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m safesadf.check",
                                 description="Re-validate a design from the input files alone.")
    ap.add_argument("--problem", required=True, help="the problem file (YAML)")
    ap.add_argument("--design", required=True, help="the design file (JSON)")
    ap.add_argument("--evaluation", help="the figures the tool reported for the design (JSON); "
                                         "compared with the checker's own")
    ap.add_argument("--json-report", help="write the check log here")
    ap.add_argument("--quiet", action="store_true", help="print the verdict only")
    a = ap.parse_args(argv)

    report = check(a.problem, a.design, a.evaluation)
    if a.json_report:
        report.save(a.json_report)
    if not a.quiet:
        for app, p in report.figures.get("period", {}).items():
            print(f"period {app}: {p} ({float(p):.6g})")
        costs = report.figures.get("costs")
        if costs:
            print("costs: " + ", ".join(f"{k} {v}" for k, v in costs.items()))
        risk = report.figures.get("risk")
        if risk and risk["pfh"] is not None:
            print(f"risk: PFH {risk['pfh']:.6g} per hour over {risk['mission_time']:g} h ("
                  + ", ".join(f"{a} {x['pfh']:.6g}"
                              + ("" if x.get("safety_related", True) else " not safety-related")
                              for a, x in risk["applications"].items())
                  + ")")
            for a, x in risk["applications"].items():
                if "service" in x:
                    s = x["service"]
                    print(f"service {a}: operational {s['operational']:.6g}, degraded "
                          f"{s['degraded']:.6g} of the mission; safe stops {s['stop_rate']:.6g} "
                          f"per hour")
        for r in report.failed():
            print(f"FAIL {r.kind} {r.subject}: {r.detail}")
    failed = len(report.failed())
    print(f"check {'OK' if report.ok else 'FAILED'}: {len(report.records) - failed} of "
          f"{len(report.records)} records ok")
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())

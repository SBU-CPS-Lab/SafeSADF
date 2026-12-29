# SafeSADF

SafeSADF models the operating modes of safety architecture patterns as
scenarios of a scenario-aware dataflow graph (FSM-SADF), analyses mapped
designs, and searches for designs.

- **Modelling.** Hot, warm and cold standby, takeover, degraded and fail-safe
  operation become scenarios; the pattern's fault detector (comparator,
  checker, monitor) is the detector that selects the next scenario, and the
  fault hypothesis is the scenario state machine.
- **Analysis** of a design mapped onto a multiprocessor platform: guaranteed
  throughput in every mode, worst-case takeover latency against a process
  safety time, cost, and a risk figure that depends on the mapping.
- **Search.** A multi-objective evolutionary algorithm chooses, together, the
  pattern and its mode for each actor, the binding of actors to cores and the
  static order on each core.

An independent checker re-validates every reported design. SafeSADF succeeds
[SafeDSE](https://github.com/SBU-CPS-Lab/SafeDSE), an exact constraint-based
tool for the static case, and reuses its input formats, pattern catalogue and
cost model.

## Status

Early development. Implemented: the FSM-SADF model, SDF to HSDF unfolding,
binding-aware scenario graphs (one static-order cycle per core, each firing
copy bound and ordered), the analysis interface with its SDF3 implementation,
the timing part of the evaluator (guaranteed throughput and per-scenario
period), an exact max-plus analysis in rational arithmetic that SDF3's
results are checked against, the readers of SafeDSE's input formats with
the problem file that combines them (`safesadf.model.load_problem`, example
inputs in `data/`), the design data model with its JSON file
(`safesadf.design`), two patterns modelled by hand on two cores
(`examples/`), SafeDSE's pattern catalogue with its guarded
superposition (`safesadf.patterns.superpose`), and the evaluation of a static
design: period per application, cost terms with SIL promotion and
partitioning, memory and constraint violations (`Evaluator.evaluate`; it
reproduces three of SafeDSE's verified optima), and the independent checker
of static designs (`python -m safesadf.check`), which re-validates a design
from the input files with its own readers and exact analysis, and the genome
layout and decoder of the search (`safesadf.decode`), which turns every
genome within bounds into a design that the checker accepts, and the search
(`safesadf search`): NSGA-II (or NSGA-III or SMS-EMOA) over that genome with operators per gene block,
evaluation in worker processes, result files, and every reported design
re-validated by the checker; it finds SafeDSE's total-cost optima of two
instances. Pattern templates with operating modes, a library of six with
their sources (`data/patterns_modes.yaml`, [docs/patterns.md](docs/patterns.md)),
are composed into the health scenarios of a design under the single-fault
hypothesis (`safesadf.patterns.modes`); the throughput of every mode is
analysed against per-mode bounds, and the takeover latency of every
application on the loss of every fault unit against its process safety time
(`safesadf.evaluate.timing`). The risk figure, a Markov chain over the health
modes with failure rates per fault unit, coverage and common cause, gives
the average frequency of a dangerous failure; a takeover beyond the process
safety time counts as one, so the figure depends on the mapping
(`safesadf.evaluate.risk`). Applications may have scenarios of their own,
read from SDF3's FSM-SADF files (`safesadf.model.parse_scenario_app`), which
are combined with the health scenarios. `safesadf analyse` reports the
periods per mode, latencies, costs, memory and risk of one design, and the
independent checker re-validates designs with health scenarios with its own
composition and exact analysis, and recomputes their risk figure by its own
method. `data/case_study/` is a UAV with
mixed-criticality modes and TMR patterns after Medina et al. (SIES 2016). The
search also chooses the variant of a pattern (hot, warm or cold standby),
takes the per-mode periods and takeover latencies as constraints and the
risk figure as an objective, and on a tiny problem its front can be compared
with that of every design (`safesadf.search.exhaustive`). The search over
applications with scenarios is designed (see
[docs/architecture.md](docs/architecture.md)) but not yet implemented.

## Quick start

Requirements: Linux, Python 3.12 or later, and for SDF3 git, CMake 3.22 or
later, make, a C++17 compiler and network access.

```bash
tools/build_sdf3.sh                      # fetch and build SDF3 into third_party/sdf3
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
.venv/bin/pytest                         # all tests, including those that call SDF3
.venv/bin/safesadf search data/problems/rasta_fm_both3.yaml --out runs/both3 \
    --evaluations 20000 --workers 8      # result files and checked front in runs/both3
.venv/bin/safesadf analyse data/case_study/case_study.yaml \
    data/case_study/uav.design.json --check   # periods per mode, latency, cost, risk
```

```python
from safesadf.evaluate.bag import AppChannel, MappedScenario, build
from safesadf.evaluate.evaluator import Evaluator

# Three actors on one core; execution times are illustrative.
s = MappedScenario("run", {"a": 2, "b": 3, "c": 1},
                   [AppChannel("a", "b"), AppChannel("b", "c")],
                   {"core0": ["a", "b", "c"]})
model = build("example", [s], {"run": ["run"]}, initial="run")
timing = Evaluator().timing(model)
print(f"{timing.period['run']:.4f}")     # 6.0000; SDF3 reports six significant digits
```

## Documentation

| Document | Content |
|---|---|
| [docs/architecture.md](docs/architecture.md) | packages, responsibilities and interfaces, implemented and planned |
| [docs/design.md](docs/design.md) | design decisions and their reasons, assumptions, limitations |
| [docs/inputs.md](docs/inputs.md) | input formats: what is reused from SafeDSE and what is added for modes |
| [docs/patterns.md](docs/patterns.md) | the pattern library: structure, modes, reactions and source of every pattern |
| [docs/usage.md](docs/usage.md) | installation, the SDF3 build, the Python interface, tests |
| [docs/development.md](docs/development.md) | rules for contributors |

## License

BSD 3-Clause, see [LICENSE](LICENSE). SDF3 (GNU GPL version 3) is fetched and
built separately and is not part of this repository; see [NOTICE](NOTICE).

## Acknowledgments

The timing analysis uses SDF3 by Eindhoven University of Technology. The
treatment of scenario detection and binding-aware FSM-SADF graphs follows
R. van Kampenhout, *A Scenario-Aware Dataflow Programming Model with support
for Fault-Tolerance*, PhD thesis, Eindhoven University of Technology, 2019,
Chapter 3.

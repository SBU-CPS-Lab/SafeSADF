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

Version 0.1.0. SafeSADF is a research tool: the parts below are implemented
and tested, and [Limits](#limits) says what they do not cover.

| Part | What it does |
|---|---|
| Inputs | SafeDSE's input formats, applications with scenarios of their own (SDF3's FSM-SADF files), and a problem file that names them ([docs/inputs.md](docs/inputs.md)) |
| Patterns | SafeDSE's catalogue with its guarded superposition, and a library of six templates with operating modes and their sources ([docs/patterns.md](docs/patterns.md)) |
| Health scenarios | the modes of the chosen patterns, composed under the single-fault hypothesis; recovery of unprotected actors on other cores |
| Analysis | guaranteed period per application and per mode, takeover latency against the process safety time, cost terms with SIL promotion and partitioning, memory, and a risk figure (average frequency of a dangerous failure) from a Markov chain over the health modes |
| Search | pattern, variant, binding, static orders, core modes and recovery targets, with NSGA-II, NSGA-III or SMS-EMOA; every reported design is re-validated |
| Independent checker | recomputes a design's figures from the input files with its own readers, exact max-plus analysis and risk solution |
| Reference tools | every design of a tiny problem with its exact front, quality indicators, a seeded graph generator |

### Limits

- Communication is ideal: no bus delay and no buffer sizing.
- One fault of one unit; the detector and the mode manager are trusted.
- Designs with health scenarios are slow to evaluate (seconds to tens of
  seconds per design from 16 to 128 actors), so long searches on large graphs
  are not yet practical.
- A search cannot be resumed, and one analysis that exceeds its time limit
  ends it.

The full list, with reasons, is in
[docs/design.md](docs/design.md#known-limitations).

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
| [docs/architecture.md](docs/architecture.md) | the pipeline, packages, modules and their interfaces |
| [docs/design.md](docs/design.md) | design decisions and their reasons, assumptions, limitations |
| [docs/inputs.md](docs/inputs.md) | input formats: what is reused from SafeDSE and what is added for modes |
| [docs/patterns.md](docs/patterns.md) | the pattern library: structure, modes, reactions and source of every pattern |
| [docs/usage.md](docs/usage.md) | installation, the SDF3 build, the Python interface, tests |
| [docs/development.md](docs/development.md) | where to start reading, how to extend the tool, rules for contributors |

## License

BSD 3-Clause, see [LICENSE](LICENSE). SDF3 (GNU GPL version 3) is fetched and
built separately and is not part of this repository; see [NOTICE](NOTICE).

## Acknowledgments

The timing analysis uses SDF3 by Eindhoven University of Technology. The
treatment of scenario detection and binding-aware FSM-SADF graphs follows
R. van Kampenhout, *A Scenario-Aware Dataflow Programming Model with support
for Fault-Tolerance*, PhD thesis, Eindhoven University of Technology, 2019,
Chapter 3.

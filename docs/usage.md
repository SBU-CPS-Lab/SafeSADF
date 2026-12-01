# Usage

Commands are run from the repository root.

## Requirements

- Linux, Python 3.12 or later.
- For SDF3: git, CMake 3.22 or later, make, a C++17 compiler, and network
  access during the build. With the libxml2 development package installed
  (`libxml2-dev` on Debian and Ubuntu), SDF3 uses the system libxml2.

## Build SDF3

```bash
tools/build_sdf3.sh
```

The script fetches SDF3 at the commit SafeSADF is tested with, builds all its
tools into `third_party/sdf3` (about 4 minutes with 8 jobs, about 115 MB),
runs a one-line self-check and records the build in
`third_party/sdf3/BUILD_INFO`. Running it again reuses the sources and the
build tree.

| Variable | Meaning |
|---|---|
| `JOBS` | parallel compile jobs (default: number of CPUs) |
| `SDF3_TARGETS` | build only these CMake targets, e.g. `"sdf3analyze-fsmsadf sdf3analyze-sdf"` |
| `LIBXML2_SO` | path of the system libxml2 library, if the script does not find it |

An argument installs elsewhere: `tools/build_sdf3.sh /opt/sdf3`. SafeSADF
finds the tools in `third_party/sdf3/bin`, in the directory named by
`SAFESADF_SDF3_BIN`, or on the `PATH`, in this order after an explicit
`bin_dir` argument.

If the link step fails with `cannot find -lLibXml2`, the system libxml2 was
used but not found by the script; set `LIBXML2_SO` and run it again.

## Install

```bash
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
```

## Tests

```bash
.venv/bin/pytest                    # everything
.venv/bin/pytest -m "not sdf3"      # only tests that do not call SDF3
.venv/bin/pytest tests/test_inputs.py   # the input readers
```

Tests marked `sdf3` fail, rather than skip, when the SDF3 tools are missing.

## Reading inputs

```python
from safesadf.model import load_problem

problem = load_problem("data/problems/rasta_mixed.yaml")
app = problem.applications[0]
app.name, len(app.actors), len(app.channels)            # ('c_rasta', 7, 15)
len(problem.platform.slots), len(problem.platform.fcrs)  # 22 candidate cores on 7 candidate cards
problem.required_sil("c_rasta", "frontEnd")              # 3
problem.wcet_of("c_rasta", "backEnd", "cortexR", "standard")   # 133; None would forbid the binding
```

The format of the problem file and of the files it names is in
[inputs.md](inputs.md). A malformed input raises `InputError` with the file and
the element at fault. Every file in `data/` and every problem in
`data/problems/` loads in the test suite. To also check that every XML input of
a SafeDSE checkout loads, run `SAFEDSE=/path/to/SafeDSE .venv/bin/pytest tests/test_inputs.py`.

## Python interface

```python
from safesadf.evaluate.bag import AppChannel, MappedScenario, build
from safesadf.evaluate.evaluator import Evaluator

# Execution times are illustrative.
normal = MappedScenario("normal", {"Src": 1, "P": 10, "D": 2, "K": 1},
                        [AppChannel("Src", "P"), AppChannel("P", "D"), AppChannel("D", "K")],
                        {"core0": ["Src", "P", "D", "K"]})
takeover = MappedScenario("takeover", {"Src": 1, "B": 25, "D": 2, "K": 1},
                          [AppChannel("Src", "B"), AppChannel("B", "D"), AppChannel("D", "K")],
                          {"core0": ["Src", "B", "D", "K"]})
active = MappedScenario("active", {"Src": 1, "B": 10, "D": 2, "K": 1},
                        [AppChannel("Src", "B"), AppChannel("B", "D"), AppChannel("D", "K")],
                        {"core0": ["Src", "B", "D", "K"]})
model = build("duplex", [normal, takeover, active],
              {"normal": ["normal", "takeover"], "takeover": ["active"], "active": ["active"]},
              initial="normal", detector="D")
timing = Evaluator().timing(model)
timing.throughput        # 0.0714286: one takeover at most, so 1/14 in the long run
timing.period            # {'normal': 14.0..., 'takeover': 29.0..., 'active': 14.0...}
```

- `MappedScenario.exec_time` lists the actors that fire in the scenario with
  their execution times on the cores they are bound to; `schedule` gives the
  static order per core. Every actor is in exactly one order.
- `build` adds the static-order cycles and core tokens and parks unused tokens
  ([design.md](design.md#binding-aware-scenario-graphs)). Actor, channel,
  core and scenario names are identifiers without a leading `_` and without
  `__`, which are reserved for generated elements.
- `Evaluator.timing` raises `Deadlock` when a static order contradicts a data
  dependency, and `AnalysisTimeout` when SDF3 exceeds its time limit
  (`Sdf3Backend(timeout=...)`, default 60 s).
- `Sdf3Backend(keep_dir="some/dir")` also writes every generated SDF3 model
  there, for inspection with the SDF3 tools.

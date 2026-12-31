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

The whole suite takes about an hour in one process on 4 cores, half of it
`tests/test_search.py`. The tests that compare with a SafeDSE checkout are
skipped unless `SAFEDSE` names one.

```bash
.venv/bin/pytest                    # everything
.venv/bin/pytest -m "not sdf3"      # only tests that do not call SDF3
.venv/bin/pytest tests/test_inputs.py   # the input readers
.venv/bin/pytest tests/test_hsdf.py tests/test_oracle.py   # unfolding; exact analysis against SDF3
.venv/bin/pytest tests/test_design.py tests/test_examples.py   # design file; two-core examples
.venv/bin/pytest tests/test_catalogue.py tests/test_superpose.py   # pattern catalogue; superposition
.venv/bin/pytest tests/test_modes_schema.py   # pattern templates with modes
.venv/bin/pytest tests/test_health_scenarios.py   # health scenarios and per-mode timing
.venv/bin/pytest tests/test_library.py   # the pattern library on its reference chain
.venv/bin/pytest tests/test_static_optima.py tests/test_cost.py     # static evaluation; cost terms
.venv/bin/pytest tests/test_check.py         # independent checker
.venv/bin/pytest tests/test_decoder.py       # genome layout and decoder (about 2 minutes)
SAFESADF_DECODER_GENOMES=500 .venv/bin/pytest tests/test_decoder.py   # fewer random genomes
.venv/bin/pytest tests/test_decoder_scenarios.py   # decoder and search over applications with scenarios (about 7 minutes)
.venv/bin/pytest tests/test_search.py        # search (about 25 minutes, 22 of them in the exit test)
.venv/bin/pytest tests/test_exhaustive.py    # variants, analysis cache, search against the exact front (about 2.5 minutes)
.venv/bin/pytest tests/test_scale.py         # graph generator, run profile, a 128-actor run
SAFESADF_SEARCH_SEEDS=2 .venv/bin/pytest tests/test_search.py   # fewer seeds in the exit test
```

`tests/test_decoder.py` decodes 10,000 random genomes per instance and checks
each design with the independent checker; `SAFESADF_DECODER_GENOMES` sets a
smaller count for routine runs. `tests/test_search.py` runs the search ten
times on each of two instances with 30,000 evaluations each;
`SAFESADF_SEARCH_SEEDS` sets fewer seeds for routine runs.
`tests/test_decoder_scenarios.py` decodes `SAFESADF_DECODER_GENOMES` genomes on
the case study and `SAFESADF_MP3_GENOMES` (default 200) on a problem that it
generates from SDF3's `mp3decoder`, in `SAFESADF_TEST_WORKERS` processes
(default: one per CPU, at most 8).
`tests/test_recovery.py` decodes `SAFESADF_RECOVERY_GENOMES` genomes (default
60) on each of seven problems with recoveries, with genes and with the fixed
rule; 10,000 take about 35 minutes on four physical cores.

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

### Multi-rate graphs

A multi-rate application is unfolded first; each firing copy is then bound
and ordered on its own.

```python
from safesadf.model.sdf import parse_sdf
from safesadf.model.hsdf import unfold
from safesadf.evaluate.bag import HsdfScenario, build
from safesadf.evaluate.evaluator import Evaluator

h = unfold(parse_sdf("data/apps/d_jpegEnc1.sdf.xml"))
[n.name for n in h.copies("DCT")]       # ['DCT__0', ..., 'DCT__5']: DCT fires 6 times
times = {n.name: 5 if n.parent == "DCT" else 1 for n in h.nodes}   # illustrative
order = [n.name for n in h.nodes]       # a valid order: the actors form a chain
schedule = {"c0": [n for n in order if h.node(n).parent != "DCT"],
            "c1": ["DCT__0", "DCT__2", "DCT__4"],
            "c2": ["DCT__1", "DCT__3", "DCT__5"]}
model = build("jpeg", [HsdfScenario("run", h, times, schedule)], {"run": ["run"]},
              initial="run")
Evaluator().timing(model).throughput    # 0.047619 = 1/21
```

`HsdfScenario.exec_time` names the copies that fire in the scenario; an actor
fires all its copies or none, and the tokens of the edges of an actor that
does not fire are parked. Copy names are `actor__k` for actors that fire more
than once per iteration, edge names `channel__k` likewise
([design.md](design.md#sdf-to-hsdf-unfolding)).

### Exact analysis

`safesadf.check.maxplus` computes the same figures exactly, in fractions, from
plain data. It is the reference for the SDF3 results and the timing analysis
of the checker ([design.md](design.md#exact-reference-analysis)).

```python
from safesadf.check import maxplus

# one actor (illustrative time 3) with a self-loop holding two tokens, head first
model = {"scenarios": {"s": {"actors": {"x": 3},
                             "channels": [{"src": "x", "dst": "x", "tokens": ["t0", "t1"]}]}},
         "states": {"q": {"scenario": "s", "next": ["q"]}},
         "initial": "q"}
maxplus.scenario_matrix(model["scenarios"]["s"])   # {'t0': {'t1': 0}, 't1': {'t0': 3}}
maxplus.throughput(model)                          # Fraction(2, 3)
maxplus.period(model, "s")                         # Fraction(3, 2)
```

To compute several figures of one model, read it once with
`maxplus.Model(model)` and pass that instead: each scenario is then executed
once.

### Designs

A `Design` holds the decisions of a mapped design: pattern and variant per
actor, mode, provisioned SIL and partitioning per core slot in use, and the
static order per core slot and health scenario
([design.md](design.md#design), file format in
[inputs.md](inputs.md#design-file)).

```python
from safesadf.design import CoreConfig, Design, PatternChoice

# names, slots and SILs are illustrative
d = Design(patterns={"app.a": PatternChoice("low_sil_doer_checker"),
                     "app.b": PatternChoice("none")},
           cores={0: CoreConfig("default", sil=2), 1: CoreConfig("default", sil=2)},
           scenarios={"nominal": {0: ["app.a"], 1: ["app.a_chk", "app.b"]},
                      "fail_safe": {1: ["app.a_chk", "app.b"]}})
d.binding("nominal")          # {'app.a': 0, 'app.a_chk': 1, 'app.b': 1}
d.save("design.json")
Design.load("design.json") == d    # True
```

A malformed design, built in memory or read from a file, raises `DesignError`
with the element at fault.

### Patterns

A problem file may name a pattern catalogue (key `patterns`). Superposition
adds every admissible pattern of every actor to the application graph, each
added node and channel guarded by the pattern choices under which it exists
([design.md](design.md#guarded-superposition)).

```python
from safesadf.model import load_problem
from safesadf.patterns import superpose

problem = load_problem("data/problems/rasta_patterns.yaml")
s = superpose(problem).application("c_rasta")
s.applicable["frontEnd"]      # ('two_of_two_high_sil', 'high_sil_isolated_checker',
                              #  'mixed_sil_doer_checker', 'dual_two_of_two')
len(s.graph.actors), len(s.slots), len(s.channel_guards), len(s.placements)   # (26, 19, 107, 28)
s.node_of("frontEnd", "two_of_two_high_sil", "channel_b")                     # 'frontEnd_c0'
choice = {a: ps[0] for a, ps in s.applicable.items()}   # first admissible pattern per actor
g = s.active_graph(choice)                               # the SdfGraph of this choice
len(g.actors), len(g.channels)                           # (10, 26)
[(p.u, p.v, p.relation) for p in s.active_placements(choice)]
# [('frontEnd', 'frontEnd_c0', 'DIFFERENT_FCR'), ('compJah', 'compJah_c0', 'DIFFERENT_FCR'),
#  ('backEnd', 'backEnd_c0', 'DIFFERENT')]
```

`s.copy_placements()` gives the placement relations per firing copy, for
multi-rate graphs. Patterns that an actor's SIL or the fault model exclude
are not offered; patterns that cannot be placed on the platform are dropped
with a note in `s.notes`. An actor left with no pattern is an `InputError`.

### Evaluating a static design

`Evaluator.evaluate` evaluates a design with one health scenario against its
problem: the period of every application, the cost terms, the memory of every
used core and the constraint violations
([design.md](design.md#static-evaluation)). The design below is SafeDSE's
total-cost optimum of the same problem (`tests/designs/README.md`).

```python
from safesadf.design import Design
from safesadf.evaluate.evaluator import Evaluator
from safesadf.model import load_problem

problem = load_problem("data/problems/rasta_nvp.yaml")
design = Design.load("tests/designs/v_nvp.design.json")
e = Evaluator().evaluate(problem, design)
e.period            # {'c_rasta': 1184.9997985500343}: 1185 to SDF3's six digits
e.groups            # (('c_rasta',),): applications that share cores are analysed together
e.costs             # Costs(hardware=624, development=5046, partitioning=0, patterns=10, promotion=0)
e.objectives        # (5680, 1184.9997985500343): total cost, worst period
e.violations        # (): no period bound broken, every core's memory suffices
```

A design that does not fit its problem (a node bound where the WCET table has
no entry, a SIL below a node's requirement, ...) raises `DesignMismatch`.
`safesadf.decode.provision` gives the provisioning of a core, its SIL
and whether partitioning is cheaper than promotion
([design.md](design.md#cost-terms-and-sil-provisioning)).

### Health scenarios and per-mode timing

A design whose patterns have modes has several health scenarios. `compose`
gives them for a pattern choice and a binding: the nominal scenario, and per
fault unit a takeover and a post-fault scenario, with the state machine of
the single-fault hypothesis
([design.md](design.md#health-scenarios-and-the-fault-hypothesis)).
`scenario_orders` restricts one static order per core slot to each scenario,
and `mode_timing` analyses the design
([design.md](design.md#per-mode-timing)). The duplex below runs on two cards
with a cold spare; its problem is in `data/modes/` (illustrative times).

```python
from safesadf.design import CoreConfig, Design, PatternChoice
from safesadf.evaluate.timing import mode_timing
from safesadf.model import load_problem
from safesadf.patterns.modes import compose, scenario_orders

problem = load_problem("data/modes/duplex.yaml")
patterns = {"duplex.Src": PatternChoice("none"), "duplex.K": PatternChoice("none"),
            "duplex.P": PatternChoice("duplex_standby", "cold")}
base = {0: ["duplex.P"], 1: ["duplex.Src", "duplex.P_c0", "duplex.P_c1", "duplex.K"]}
health = compose(problem, patterns, {n: s for s, o in base.items() for n in o})
health.names                  # ('nominal', 'takeover_f0', 'post_f0'): card 0 lost
dict(health.transitions)      # {'nominal': ('nominal', 'takeover_f0'), 'takeover_f0': ('post_f0',),
                              #  'post_f0': ('post_f0',)}
dict(health.scenario("takeover_f0").firing)   # the spare takes over with 'takeover_P'
design = Design(patterns, {0: CoreConfig("default", 2), 1: CoreConfig("default", 2)},
                scenario_orders(health, base), problem=problem.name)
t = mode_timing(problem, design)
t.period("duplex")            # 13.99999440000224: guaranteed, 14 to SDF3's six digits
t.mode_periods("duplex")      # {'nominal': 13.99..., 'takeover_f0': 28.99..., 'post_f0': 13.99...}
t.violations                  # (): every mode but the takeover meets its bound (30)
```

The loss of card 1 (source, spare, detector, sink) stops the application
(`fail_safe`, the default loss reaction), so it has no scenario. The fault
unit, the loss reactions and the per-mode bounds are set in the safety
specification and the constraints
([inputs.md](inputs.md#fault-units-loss-reactions-and-per-mode-bounds)).
`hypothesis="unrestricted"` lets every scenario follow every other; it gives
1/29 here, because the takeover may then repeat.

The other patterns of the library ([patterns.md](patterns.md)) are used the
same way. Their reference problem is `data/library/chain.yaml`: a chain
`Src -> P -> K` whose WCET table has every key the library selects for `P`.
A pattern is admissible for `P` only at a SIL and under a fault model that it
claims (SIL 3 for TMR and the dual 2-of-2, `systematic_sw` for the recovery
block). `tests/test_library.py` sets them per pattern and builds each design
as above.

### Risk figure

`risk` turns the health scenarios into a Markov chain per application and
gives the average frequency of a dangerous failure over the mission time
([design.md](design.md#risk-figure)). The failure rates come from the
platform, the coverage, common-cause factors, mission time, repair time and
proof-test interval from the safety specification
([inputs.md](inputs.md#risk-parameters)). A takeover whose latency exceeds
the process safety time counts as a dangerous failure, so `risk` runs
`mode_timing` when an application has one, or takes its result. In
`data/risk/` (illustrative values) the cold duplex's spare has a card of its
own; its core runs in mode `default` or in the slower mode `slow`:

```python
from safesadf.design import CoreConfig, Design, PatternChoice
from safesadf.evaluate.risk import risk
from safesadf.evaluate.timing import mode_timing
from safesadf.model import load_problem
from safesadf.patterns.modes import compose, scenario_orders

problem = load_problem("data/risk/chain.yaml")
patterns = {"chain.Src": PatternChoice("none"), "chain.K": PatternChoice("none"),
            "chain.P": PatternChoice("duplex_standby", "cold")}
base = {0: ["chain.Src", "chain.P_c1", "chain.K"], 1: ["chain.P"], 2: ["chain.P_c0"]}
health = compose(problem, patterns, {n: s for s, o in base.items() for n in o})
for spare in ("default", "slow"):
    cores = {0: CoreConfig("default", 2), 1: CoreConfig("default", 2), 2: CoreConfig(spare, 2)}
    design = Design(patterns, cores, scenario_orders(health, base), problem=problem.name)
    timing = mode_timing(problem, design)
    r = risk(problem, design, timing)
# default: timing.latency("chain") == {'f1': 43.0001...}, within the PST of 50
#          r.pfh == 5.37e-07 per hour; r.applications["chain"].chain.states ==
#          ('nominal', 'post_f1', 'latent_f2', 'safe', 'unsafe')
# slow:    {'f1': 78.00003...}, timing.late("chain") == {'f1'}
#          r.pfh == 4.05e-06: the detected loss of P's card now leads to 'unsafe'
```

`r.applications["chain"]` also gives `unsafe`, the probability of a
dangerous failure by the mission time, `safe`, and the `chain` itself
(`chain.rate(a, b)`, `chain.distribution(t)`). A problem without failure
rates or without `<risk>` raises an `InputError` that names what is missing.

The safety specification can state options that refine the figure: a lower
failure rate for spares that are off, takeovers that fail to start, a coverage
per card or core type, imperfect proof tests, an application that is not safe
when it stops, and a measure of the service
([inputs.md](inputs.md#options-of-the-risk-figure)). `chain_options.yaml` is
the same problem with all of them (illustrative values):

```python
problem = load_problem("data/risk/chain_options.yaml")
cores = {s: CoreConfig("default", 2) for s in base}
design = Design(patterns, cores, scenario_orders(health, base), problem=problem.name)
r = risk(problem, design)
# r.pfh == 1.311e-06 per hour; the states now include 'hidden_f2'
# r.applications["chain"].service == Service(operational=0.9414..., degraded=0.0, stop_rate=0.0)
```

`safesadf analyse` and the checker print the service in a line of its own.

The same element `<application>` can name the outputs that are safety-related
(`outputs="Stab"`), so that a wrong value of an actor that only records data
is not dangerous, and exclude an application without a safety function from
the design's sum (`safety_related="false"`). What this does to the case study
is shown in [design.md](design.md#safety-related-outputs).

### Decoding a genome

A `Decoder` turns genomes, vectors of random keys in [0, 1], into designs
([design.md](design.md#genome-and-decoder)). Build it once per problem; it
superposes the catalogue and lays out the genome.

```python
import random
from safesadf.decode import Decoder
from safesadf.evaluate.evaluator import Evaluator
from safesadf.model import load_problem

problem = load_problem("data/problems/rasta_fm_both3.yaml")
decoder = Decoder(problem)
layout = decoder.layout
layout.size                   # 64: 6 pattern, 18 binding, 18 priority and 22 mode genes
layout.blocks["binding"]      # slice(6, 24, None)
layout.names[6]               # 'binding[c_rasta.frontEnd]'
rng = random.Random(1)
decoded = decoder.decode([rng.random() for _ in range(layout.size)])
decoded.violations            # (): every rule of the decoder holds
decoded.design.cores[2]       # CoreConfig(mode='eco', sil=3, partitioned=False)
decoded.design.save("design.json")       # can be checked with python -m safesadf.check
Evaluator().evaluate(problem, decoded.design, decoder.superposition).objectives
                              # (4506, 764.0003...): total cost, worst period
```

`decode` raises `ValueError` for a genome of the wrong length or with a gene
outside [0, 1]. `layout.lower` and `layout.upper` are the bounds for pymoo.

### Checking a design

The independent checker re-validates a design from the input files alone and
writes a check log ([design.md](design.md#independent-checker), formats in
[inputs.md](inputs.md#check-log)). It needs no SDF3: its periods are exact.

```bash
.venv/bin/python -m safesadf.check --problem data/problems/rasta_fm_both3.yaml \
    --design tests/designs/f_both3.design.json --json-report check.json
# period c_rasta: 1130 (1130)
# costs: hardware 426, development 2974, partitioning 0, patterns 6, promotion 0, total 3406
# check OK: 56 of 56 records ok
```

The exit status is 0 when every record is ok and 1 otherwise; failing records
are printed with their reason. `--evaluation E` also compares the figures that
the evaluator reported for the design, written by `Evaluation.save`
([inputs.md](inputs.md#evaluation-file)):

```python
from safesadf.check.checker import Checker
from safesadf.design import Design
from safesadf.evaluate.evaluator import Evaluator
from safesadf.model import load_problem

problem = load_problem("data/problems/rasta_nvp.yaml")
Evaluator().evaluate(problem, Design.load("tests/designs/v_nvp.design.json")).save("evaluation.json")
report = Checker("data/problems/rasta_nvp.yaml").check("tests/designs/v_nvp.design.json",
                                                       "evaluation.json")
report.ok                       # True: SDF3's 1184.9998 agrees with the exact 1185 within 1e-5
report.figures["period"]        # {'c_rasta': Fraction(1185, 1)}
report.failed()                 # (): every record is ok
```

A `Checker` reads its problem once and can check many designs. For a problem
with pattern modes or applications with scenarios, it composes the health
scenarios itself and checks every scenario, the period of every mode and the
takeover latencies. When the problem states `<risk>` and failure rates, it
also recomputes the risk figure of every application by its own method and
compares it with the evaluation file's `risk`, if there is one
([design.md](design.md#independent-checker)).

### Analysing a design

`safesadf analyse` reports what one design achieves: the guaranteed period of
every application, the period of every health mode with the bound of the
service delivered there, the takeover latency on the loss of every fault
unit against the process safety time, the costs, the memory and the risk
figure ([design.md](design.md#analysis-of-a-design)). On the case study
(`data/case_study/README.md`), with SDF3:

```bash
.venv/bin/safesadf analyse data/case_study/case_study.yaml data/case_study/uav.design.json --check
# problem 'uav': 10 scenarios, 5 health modes, 4 fault units (fcr)
# application uav: guaranteed period 45
#   nominal                  nominal      period 45         bound 50
#   post_f1                  operational  period 45         bound 50
#   post_f2                  degraded     period 45         bound 50
#   post_f3                  operational  period 45         bound 50
#   loss of f1               latency 45.0005 (process safety time 100)
#   loss of f2               latency 90.0005 (process safety time 100)
#   loss of f3               latency 45.0005 (process safety time 100)
# application video: guaranteed period 45
#   ...
# costs: total 6284 = hardware 60 + development 6216 + partitioning 0 + patterns 8 (promotion 1659 of development)
# memory: slot 0 0/1000, slot 1 0/1000, slot 2 0/1000, slot 3 0/1000
# risk: PFH 1.028e-06 per hour over 87600 h (uav 5.39e-07, video 4.892e-07)
# no violation
# checker: pass, 140 records
```

SDF3's latencies carry the reference period's tolerance (45.0005 for the
exact 45). Options:

- `--evaluation OUT` writes the evaluation file, with the periods per mode,
  the latencies and the risk figure ([inputs.md](inputs.md#evaluation-file));
- `--json OUT` writes the report: the evaluation, the violations, the risk
  figure and the result of the check;
- `--check` re-validates the design and its evaluation with the independent
  checker, which recomputes the risk figure too
  ([design.md](design.md#independent-checker));
- `--no-latency` and `--no-risk` leave those figures out.

The exit status is 0 when the design meets every constraint (and passes the
check), 1 when it breaks one or fails the check, 2 for a usage or input
error. In Python, `safesadf.evaluate.analysis.analyse(problem, design)` gives
the same figures as an `Analysis`.

### Searching

`safesadf search` searches a problem, by default with NSGA-II, for a budget of
evaluations, reports the non-dominated feasible designs, has the independent
checker re-validate each of them and writes the result files
([design.md](design.md#search), formats in
[inputs.md](inputs.md#search-results)). It calls SDF3.

```bash
.venv/bin/safesadf search data/problems/rasta_fm_both3.yaml --out runs/both3 \
    --seeds 1-3 --evaluations 20000 --workers 8
# seed 1: 20000 evaluations, 18603 designs, 18603 feasible; front 15 (15 of 15 pass the checker); best total_cost 3406, period 235; 46.1 s -> runs/both3/seed-1
# seed 2: 20000 evaluations, 18554 designs, 18554 feasible; front 14 (14 of 14 pass the checker); best total_cost 3406, period 235; 43.5 s -> runs/both3/seed-2
# seed 3: 20000 evaluations, 17830 designs, 17830 feasible; front 17 (17 of 17 pass the checker); best total_cost 3406, period 246; 42.5 s -> runs/both3/seed-3
```

| Option | Meaning |
|---|---|
| `--out DIR` | directory of the result files; with several seeds, one subdirectory `seed-<k>` per seed; must be empty or absent |
| `--seeds S` | `3`, `1-10` or `1,4,7` (default `1`) |
| `--evaluations N` | budget per run: genomes evaluated, repeats of a design included (default 10000) |
| `--pop-size N` | population size (default 50) |
| `--objectives A,B` | from `total_cost`, `period`, `hardware_cost`, `development_cost`, `promotion_cost`, `cores` and `pfh` (default `total_cost,period`) |
| `--workers N` | evaluation processes (default 1); the results do not depend on it |
| `--crossover P` | crossover probability (default 0.9) |
| `--mutation BLOCK=R` | expected mutated genes per block and offspring, repeatable (default 1 for each block) |
| `--join P` | probability that a mutated binding (or recovery) gene copies the key of another one (default 0.5) |
| `--recovery genes\|rule` | where the nodes continue that recover after a loss: evolved by genes, or set by a fixed rule (default `genes`); no effect when no actor recovers ([design.md](design.md#recovery-genes)) |
| `--sigma S` | standard deviation of a priority mutation (default 0.1) |
| `--algorithm A` | `nsga2` (default), `nsga3` or `sms-emoa`; the last two need at least two objectives ([design.md](design.md#algorithms)) |
| `--constraint-handling H` | `decoder` (default), `repair` or `penalty` ([design.md](design.md#other-constraint-handling)) |
| `--symmetry S` | `none` (default), `card_type` or `template_type`: which unused core slots count as one candidate ([design.md](design.md#interchangeable-core-slots)) |
| `--always-firing` | baseline without standby: of each pattern the variants in which every role fires, where it has one ([design.md](design.md#always-firing-baseline)) |
| `--no-analysis-cache` | analyse every scenario model again; the results are the same ([design.md](design.md#cache-of-analysis-results)) |
| `--no-check` | do not re-validate the reported designs |
| `--quiet` | print only errors |

The exit status is 0 when every reported design passes the checker, 1 when
one fails (its `front/<rank>.check.json` says why), and 2 for a usage or input
error. "best" is the least value of each objective on the front, not one
design: the cheapest design of seed 1 above, total cost 3406 (SafeDSE's
optimum), has period 1079. SafeDSE's objectives map to these names as `TOTALCOST` → `total_cost`,
`THROUGHPUT` → `period`, `HWCOST` → `hardware_cost`, `DEVCOST` →
`development_cost`, `PROMOTION` → `promotion_cost`, `NPROCS` → `cores`.

From Python:

```python
from safesadf.search import Settings, run

if __name__ == "__main__":          # needed with workers > 1: the worker processes import the script
    r = run("data/problems/rasta_fm_both3.yaml",
            Settings(evaluations=20000, seed=1, workers=8), out="runs/both3-seed1")
    r.best("total_cost")            # least total cost on the front
    r.checked                       # True: every reported design passed the checker
    [m.objectives for m in r.front] # (total cost, worst period) per reported design
```

`safesadf.search.SearchProblem` is the pymoo problem itself, for other pymoo
algorithms; `safesadf.search.Worker` decodes and evaluates a single genome.
Both take the decoder's switches as keyword arguments. An algorithm of your own
with `constraint_handling="repair"` also needs
`repair=GenomeRepair(problem.repaired)`.

### Comparing methods

The last four options of the table above, `--recovery` and `--join` select
what a comparison varies. Each is a field of `Settings` with the same name
(`--constraint-handling` is `constraint_handling`), and `run.json` records all
of them. Every run is reproducible from its settings:

```bash
for h in decoder repair penalty; do
  .venv/bin/safesadf search data/problems/rasta_fm_both3.yaml --out runs/$h \
      --constraint-handling $h --seeds 1-30 --evaluations 30000 --workers 8
done
```

```python
from safesadf.search import hypervolume, igd_plus, read_front, reference_front

runs = {h: [read_front(f"runs/{h}/seed-{k}")[1] for k in range(1, 31)]
        for h in ("decoder", "repair", "penalty")}
reference = reference_front(front for fronts in runs.values() for front in fronts)
for h, fronts in runs.items():
    print(h, [hypervolume(f, reference) for f in fronts], [igd_plus(f, reference) for f in fronts])
```

`read_front(run_dir, 5000)` gives the front of the first 5000 evaluations, and
the share of feasible designs per generation follows from the columns
`generation` and `feasible` of `evaluations.csv`
([design.md](design.md#quality-indicators)).

With a catalogue of patterns with modes, the search also chooses the variant
of every pattern, and the period bounds of the post-fault modes and the
process safety times are constraints. `pfh`, the risk figure, needs `<risk>`
and failure rates ([inputs.md](inputs.md#risk-parameters)):

```bash
.venv/bin/safesadf search data/risk/chain.yaml --out runs/risk \
    --objectives total_cost,period,pfh --evaluations 3000 --workers 8
```

Applications with scenarios of their own are searched in the same way. All
their scenarios share the binding, and each combination of them has static
orders of its own
([design.md](design.md#genome-of-an-application-with-scenarios)):

```bash
.venv/bin/safesadf search data/case_study/case_study.yaml --out runs/case_study \
    --evaluations 2000 --workers 8
# seed 1: 2000 evaluations, 1903 designs, 1876 feasible; front 4 (4 of 4 pass the checker); best total_cost 4664, period 25; 82.6 s -> runs/case_study
```

An actor with the loss reaction `recover` continues on another core after the
loss of its own ([design.md](design.md#recovery-bindings), input in
[inputs.md](inputs.md#recovery)). The search chooses that core too:

```bash
.venv/bin/safesadf search data/recovery/chain.yaml --out runs/recovery \
    --evaluations 1000 --workers 8
# seed 1: 1000 evaluations, 939 designs, 562 feasible; front 4 (4 of 4 pass the checker); best total_cost 328, period 10; 18.2 s -> runs/recovery
.venv/bin/safesadf analyse data/recovery/chain.yaml runs/recovery/front/1.design.json --check
# ...
#   takeover_f1              takeover     period 25
#   post_f1                  operational  period 12         bound 40
#   loss of f1               latency 37.0001 (process safety time 50)
# recovery from loss of f1: chain.P slot 1 -> 3
# ...
# checker: pass, 58 records
```

### Generated problems

`tools/generate_graph.py` writes a random graph and the problem around it from
a seed ([design.md](design.md#generated-graphs), files in
[inputs.md](inputs.md#generated-problems)). Every value in it is illustrative.

```bash
for n in 16 32 64 128; do
  .venv/bin/python tools/generate_graph.py --actors $n --seed 1 --out runs/graphs/n$n
done
.venv/bin/python tools/generate_graph.py --actors 16 --seed 1 --scenarios 3 \
    --out runs/graphs/n16_k3
.venv/bin/safesadf search runs/graphs/n128/static.yaml --out runs/n128 \
    --evaluations 30000 --workers 4
```

| Option | Meaning |
|---|---|
| `--actors N`, `--seed S`, `--out DIR` | size, seed, and an empty or absent directory |
| `--scenarios K` | `K` application scenarios, written as an FSM-SADF file; 0 (default) writes an SDF graph |
| `--mean-degree D`, `--max-degree M` | channels at an actor, on average (default 3) and at most (default 5) |
| `--max-repetition R` | repetition counts drawn from 1 to `R` (default 1: single-rate) |
| `--time-min`, `--time-max` | range of the nominal execution times (default 10 to 100) |
| `--sil3`, `--sil2` | share of actors with SIL 3 and SIL 2 (default 0.25 each); the rest has SIL 1 |
| `--fault-model` | `random_hw` (default), `systematic_sw` or `both` |
| `--loss` | `drop` (default), `fail_safe` or `recover` ([design.md](design.md#generated-graphs)) |
| `--restart T` | migration delay with `--loss recover` (default 10) |
| `--pst-factor F` | process safety time as a multiple of the sum of the nominal times, or `none` (default 2) |
| `--platform FILE` | default `data/platform/mixed_3type.xml` |

`static.yaml` of a directory uses SafeDSE's catalogue and `modes.yaml` the
library of patterns with modes, on the same graph, platform and SILs. With
`--loss recover` the static one has health scenarios too.

`run.json` of a search says where its time went
([design.md](design.md#profile-of-a-run)).

### Evaluating every design of a tiny problem

`exhaustive` gives the exact front that a search result can be compared with
([design.md](design.md#exhaustive-reference), files in
[inputs.md](inputs.md#exhaustive-reference)):

```python
from safesadf.search import exhaustive

if __name__ == "__main__":
    r = exhaustive("data/tiny/duplex.yaml", ("total_cost", "period", "pfh"),
                   out="runs/tiny", workers=8)      # keep="all" reports every design
    r.designs, r.feasible           # (600, 500)
    len(r.front)                    # 9 non-dominated objective vectors
    r.checked                       # True
```

`enumerate_designs(problem)` yields the designs alone, without evaluating
them. A problem with more than `limit` designs (200,000 by default) raises
`LimitExceeded`.

### Examples

`examples/` holds two patterns modelled by hand on two cores, each stated as a
`Design` from which the static orders of the scenario graphs are taken. Run
them from the repository root (they call SDF3):

```bash
.venv/bin/python examples/duplex_standby.py   # design JSON; cold standby 1/14 and 1/29, hot 1/14
.venv/bin/python examples/doer_checker.py     # design JSON; nominal 15, fail_safe 5, 1/15
```

Each module docstring derives its values by hand; `tests/test_examples.py`
checks them against the exact analysis and SDF3
([design.md](design.md#hand-built-examples)).

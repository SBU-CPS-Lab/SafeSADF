# Design decisions

This document records the design decisions behind SafeSADF, with their
reasons, and the assumptions and limitations that follow from them. Source
comments point here with links of the form `docs/design.md#<section>`.
Decisions for parts that are not yet implemented are marked *planned*.

Contents

- [Modelling approach](#modelling-approach)
  - [Pattern modes as scenarios](#pattern-modes-as-scenarios)
  - [Health scenarios and the fault hypothesis](#health-scenarios-and-the-fault-hypothesis)
  - [Switching at iteration boundaries](#switching-at-iteration-boundaries)
  - [Bindings per scenario](#bindings-per-scenario)
- [Timing analysis](#timing-analysis)
  - [Binding-aware scenario graphs](#binding-aware-scenario-graphs)
  - [Persistent tokens and parking](#persistent-tokens-and-parking)
  - [Analysis kernel](#analysis-kernel)
  - [Period of a scenario](#period-of-a-scenario)
  - [Takeover latency](#takeover-latency)
- [Search](#search)
- [Independent checker](#independent-checker)
- [Reuse from SafeDSE](#reuse-from-safedse)
- [Known limitations](#known-limitations)

---

## Modelling approach

### Pattern modes as scenarios

A safety architecture pattern has operating modes that a static dataflow model
cannot express: a standby replica that does not run until it is needed, a
takeover that costs start-up and state-restore time, a degraded mode with
fewer functions, a fail-safe state. In a scenario-aware dataflow graph with a
finite state machine over scenarios (FSM-SADF), each mode is a scenario:

| Element of a pattern | FSM-SADF construct |
|---|---|
| channel, module, software version | actor |
| comparator, acceptance test, monitor, watchdog | detector: its verdict selects the next scenario |
| switch between channels | scenario-dependent graphs; an actor absent from a scenario does not fire |
| hot, warm or cold standby | scenarios in which the standby actor has full, reduced or no activity |
| switch-over | a takeover scenario with start-up and state-restore time |
| fail-safe state | an absorbing scenario in which only the safe-state actors fire |
| degraded operation | a scenario with lower rates or without low-criticality actors |
| fault hypothesis | the scenario state machine: which scenario sequences are allowed |

The guaranteed throughput over all allowed sequences then reflects the
pattern's modes, and the state machine decides the guarantee: the same graphs
give a different worst case when takeovers may repeat than when only one
fault is assumed (`tests/test_duplex_standby.py`).

### Health scenarios and the fault hypothesis

*Planned.* A health scenario is a system-wide combination of pattern modes.
SafeSADF assumes a single-fault hypothesis: at most one fault unit (by default
a fault containment region of the platform) fails, and after the takeover the
system stays in the post-fault mode. The number of health scenarios therefore
grows linearly with the number of fault units the design uses (nominal, plus
one takeover and one post-fault scenario per unit), not exponentially. The
long-run throughput of a post-fault mode is a per-mode requirement; the
takeover matters only for latency.

The mode manager that switches scenarios is assumed to be trusted: faults of
the detector itself are outside the model.

### Switching at iteration boundaries

A fault that occurs during an iteration takes effect in the next iteration.
This is delayed scenario detection in the sense of van Kampenhout (PhD thesis,
TU Eindhoven, 2019, Chapter 3): the next scenario is decided during the
current iteration. It bounds the reaction time by whole iterations. Immediate
detection, where a detector actor decides within the iteration, would allow a
shorter reaction but constrains the graphs (an identical prefix graph before
the detector in every scenario) and needs switch and select actors; it is not
modelled. The throughput analysis is the same for both, because it ranges
over all allowed scenario sequences.

### Bindings per scenario

*Planned.* Application scenarios (input-dependent behaviour) may change every
iteration, so moving actors between cores when they change is unrealistic:
all application scenarios share one binding. Health scenarios change rarely
and persist, so each failure scenario may have its own recovery binding, with
a one-time migration delay.

---

## Timing analysis

### Binding-aware scenario graphs

The throughput of an application graph alone does not depend on the mapping:
it is the same whether all actors share one core or each has its own. To make
the analysis see binding and schedule, each scenario graph is extended: the
actors bound to a core form a cycle in the core's static order, and the edge
that closes the cycle carries one token, the core's availability. The period
of a core is then at least the sum of the execution times on it, and a static
order that contradicts a data dependency shows up as a deadlock (a cycle
without tokens). `tests/test_one_core.py` checks both sides: all actors on one
core give the sum of the execution times; one core per actor gives the
critical cycle of the graph.

The current builder (`evaluate/bag.py`) takes homogeneous scenario graphs, in
which each actor fires once per iteration. Multi-rate graphs will be unfolded
to homogeneous graphs before this step, with each firing copy bound and
ordered separately.

Communication is ideal: a channel between cores adds no delay. The bus
described in a platform file is not modelled yet.

### Persistent tokens and parking

In an FSM-SADF model, initial tokens have names, and a token with the same
name in two scenarios is the same token: it keeps its production time across
the switch. The core token has the same name in every scenario, so a core
that finishes late in one scenario starts late in the next.

SDF3 requires that a scenario end with exactly the named tokens with which the
next scenario starts. A token that a scenario does not use, such as the token
of a core that is idle in that scenario, or the initial token of a channel
whose actors do not fire in it, would break this rule. SafeSADF parks such a
token: it adds an actor with execution time 0 and a self-loop that holds the
token. The parked token keeps its production time and is available
immediately when a later scenario uses it again; the parking actor adds no
time to any cycle. `FsmSadf` rejects a model that breaks the rule before it
reaches the tool.

### Analysis kernel

SDF3 (Eindhoven University of Technology, GPL-3.0) computes the guaranteed
throughput of an FSM-SADF model with a max-plus automaton
(`sdf3analyze-fsmsadf --algo throughput-mpautomaton`). SafeSADF calls its
command-line tool behind the `AnalysisBackend` interface, so that an
in-process analysis can replace it without changes elsewhere. SDF3 is fetched
and built by `tools/build_sdf3.sh` at a fixed commit; it is not linked or
redistributed (see NOTICE). A call takes a few milliseconds on small models.

Properties of the tool that the back end handles:

| Property | Handling |
|---|---|
| Results are printed with six significant digits | values carry a relative error of at most 5e-6; `rel_tol = 1e-5` bounds the error of a value and of its inverse. Exact rational values will come from the checker's own analysis |
| A deadlocked model is reported as throughput 0 | raised as `Deadlock` |
| An inconsistent model is reported on standard output, with exit status 0 | raised as `InconsistentModel` |
| The eigenvector analysis (`--algo mpeigen`) did not terminate on models with parked tokens | not used; see [Period of a scenario](#period-of-a-scenario) |

Every call runs in its own temporary directory under a time limit
(`AnalysisTimeout`), so parallel evaluations cannot overwrite each other's
files.

### Period of a scenario

The period of a scenario is the time per iteration when that scenario repeats
on its own. SafeSADF computes it as the inverse of the throughput of the model
restricted to that scenario with a self-loop in the state machine
(`FsmSadf.isolated`). Parking actors form separate cycles with zero weight
and do not change it.

### Takeover latency

*Open.* The quantity to compare with the process safety time is the
worst-case time from a fault to the first correct output after it. With
switching at iteration boundaries, the iteration in which the fault occurs
may be lost as well, so this time is more than the lengthening of the
takeover iteration alone. The definition, and whether SDF3's latency analysis
or the checker's max-plus analysis computes it, will be fixed before it is
implemented.

---

## Search

*Planned.*

- **Fixed-length genome** (see [architecture.md](architecture.md#genome)).
  Patterns do not change the topology at run time: every candidate component
  is instantiated once in a superposed graph and activated by the pattern
  gene, as in SafeDSE's guarded superposition. A fixed-length genome then
  suffices.
- **Decoder for structural constraints.** Placement relations, SIL limits,
  core compatibility and valid static orders hold by construction: a binding
  gene indexes the cores that are still admissible, and list scheduling by
  priority yields an order that cannot deadlock. An empty candidate list
  counts as a violation. Modulo repair is not used: it reassigns actors
  arbitrarily and destroys what crossover inherited.
- **Constrained dominance for timing constraints.** Throughput per mode,
  takeover latency and memory become violations; a feasible design dominates
  an infeasible one, and among infeasible designs the smaller violation wins.
- **The platform follows from the binding.** A core is bought if something is
  bound to it, which removes allocation genes that disagree with the binding.
- **Core modes are genes** when a core type has more than one operating mode,
  because the mode changes execution times and price, and SafeDSE's optima
  depend on it.
- **pymoo** provides the algorithms (NSGA-II for two or three objectives),
  constraint handling and quality indicators behind one problem definition.

---

## Independent checker

*Planned.* Every reported design is re-validated by a checker that shares no
code with the decoder and the evaluator: it has its own parsers and its own
exact max-plus analysis in rational arithmetic, and it recomputes every
derived quantity (bindings against placement relations and SIL limits, static
orders, activation of pattern components, periods per mode, costs) instead of
reading it from the design. A failure of the decoder or the evaluator then
shows up as a disagreement instead of a plausible number. Each check appends a
record to a check log.

---

## Reuse from SafeDSE

SafeDSE's input formats (SDF3 application graphs, both platform dialects, WCET
table, design constraints, safety specification, cost model) and its pattern
catalogue are reused; the catalogue is extended with modes
([inputs.md](inputs.md)). Its well-formedness checks, guarded superposition
and SDF-to-HSDF unfolding are carried over. Its verifier is not reused: the
checker of SafeSADF is written independently, for the same reason as above.

---

## Known limitations

- Communication is ideal (no bus delay, no buffer sizing).
- The binding-aware graph builder accepts homogeneous scenario graphs only.
- Analysis results carry six significant digits.
- Scenario switches happen at iteration boundaries (delayed detection).
- The detector and mode manager are trusted.

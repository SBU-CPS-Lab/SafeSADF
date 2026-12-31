# Design decisions

This document records the design decisions behind SafeSADF, with their
reasons, and the assumptions and limitations that follow from them. Source
comments point here with links of the form `docs/design.md#<section>`.
Everything described is implemented unless the text says otherwise.

Contents

- [Modelling approach](#modelling-approach)
  - [Pattern modes as scenarios](#pattern-modes-as-scenarios)
  - [Health scenarios and the fault hypothesis](#health-scenarios-and-the-fault-hypothesis)
  - [Fault units](#fault-units)
  - [Loss reactions](#loss-reactions)
  - [Applications with scenarios](#applications-with-scenarios)
  - [Switching at iteration boundaries](#switching-at-iteration-boundaries)
  - [Bindings per scenario](#bindings-per-scenario)
  - [Recovery bindings](#recovery-bindings)
  - [Migration delay](#migration-delay)
  - [Hand-built examples](#hand-built-examples)
- [Timing analysis](#timing-analysis)
  - [Binding-aware scenario graphs](#binding-aware-scenario-graphs)
  - [SDF to HSDF unfolding](#sdf-to-hsdf-unfolding)
  - [Persistent tokens and parking](#persistent-tokens-and-parking)
  - [Analysis kernel](#analysis-kernel)
  - [Exact reference analysis](#exact-reference-analysis)
  - [Period of a scenario](#period-of-a-scenario)
  - [Periods of several applications](#periods-of-several-applications)
  - [Takeover latency](#takeover-latency)
- [Inputs](#inputs)
  - [Input checks](#input-checks)
  - [Platform and fault containment](#platform-and-fault-containment)
  - [WCET table and forbidden bindings](#wcet-table-and-forbidden-bindings)
  - [Cost profiles](#cost-profiles)
- [Patterns](#patterns)
  - [Pattern catalogue](#pattern-catalogue)
  - [Pattern templates with modes](#pattern-templates-with-modes)
  - [Pattern library](#pattern-library)
  - [Guarded superposition](#guarded-superposition)
  - [Admissible patterns](#admissible-patterns)
  - [Names of pattern components](#names-of-pattern-components)
- [Design](#design)
  - [What a design records](#what-a-design-records)
  - [Idle nodes](#idle-nodes)
  - [What is derived, not stored](#what-is-derived-not-stored)
  - [Names and slots](#names-and-slots)
  - [JSON form](#json-form)
- [Evaluation](#evaluation)
  - [Static evaluation](#static-evaluation)
  - [Per-mode timing](#per-mode-timing)
  - [Analysis of a design](#analysis-of-a-design)
  - [Costs and memory of a recovery](#costs-and-memory-of-a-recovery)
  - [Risk figure](#risk-figure)
  - [Risk figure options](#risk-figure-options)
  - [Safety-related outputs](#safety-related-outputs)
  - [Cost terms and SIL provisioning](#cost-terms-and-sil-provisioning)
- [Genome and decoder](#genome-and-decoder)
  - [Genome](#genome)
  - [Genome of an application with scenarios](#genome-of-an-application-with-scenarios)
  - [Static orders per combination](#static-orders-per-combination)
  - [Variants of a pattern](#variants-of-a-pattern)
  - [Placement](#placement)
  - [Recovery genes](#recovery-genes)
  - [Fixed recovery rule](#fixed-recovery-rule)
  - [Interchangeable core slots](#interchangeable-core-slots)
  - [Violations of the decoder](#violations-of-the-decoder)
  - [Provisioning, platform and static orders](#provisioning-platform-and-static-orders)
  - [Health scenarios of a decoded design](#health-scenarios-of-a-decoded-design)
  - [Tests of the decoder](#tests-of-the-decoder)
- [Search](#search)
  - [Algorithm and objectives](#algorithm-and-objectives)
  - [Algorithms](#algorithms)
  - [Constraint handling](#constraint-handling)
  - [Other constraint handling](#other-constraint-handling)
  - [Always-firing baseline](#always-firing-baseline)
  - [Operators](#operators)
  - [Evaluation in the search](#evaluation-in-the-search)
  - [Cache of analysis results](#cache-of-analysis-results)
  - [Reported designs and result files](#reported-designs-and-result-files)
  - [Reference runs](#reference-runs)
  - [Exhaustive reference](#exhaustive-reference)
  - [Quality indicators](#quality-indicators)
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

*Implemented* (`patterns/modes.py`, `compose` and `health_model`;
`tests/test_health_scenarios.py`). A health scenario is a system-wide
combination of pattern modes. SafeSADF assumes a single-fault hypothesis: at
most one fault unit fails ([Fault units](#fault-units)), and after the
takeover the system stays in the post-fault mode. The composition takes the
pattern and variant of every actor, the binding and the safety specification,
and gives:

- `nominal`: every actor in the nominal mode of its variant.
- For every fault unit that the binding uses and whose loss leaves an
  application running: `takeover_<unit>`, when a reaction of an affected
  actor has a transition mode or a node recovers on another core, and
  `post_<unit>`, which is absorbing.

The **lost roles** of an actor are the roles of its pattern whose node has a
firing copy bound to the unit (for an actor without a pattern, the actor). The
reaction whose `when_lost` *equals* that set applies. A reaction for a smaller
set would run a lost role, and one for a larger set assumes the loss of a role
that still works and may still drive the output, so neither is taken. An actor
without a matching reaction follows its loss reaction
([Loss reactions](#loss-reactions)). In the takeover scenario, actors whose
reaction has a transition are in that mode. The other actors that react are
already in their post-fault mode: a hot spare, the doer/checker's fail-safe
mode, a dropped actor. An actor that recovers is in its nominal mode in both
scenarios; its moved nodes carry the migration delay in the takeover
([Recovery bindings](#recovery-bindings)). Actors that lose nothing stay in
their nominal mode.
Actors that lose roles on the same unit share one takeover iteration.

The number of health scenarios is therefore at most 1 + 2 × (fault units the
binding uses): it grows linearly, not exponentially, because only one unit
fails. For chains of 1 to 6 duplexed actors, each owner on a card of its own,
the count is 1 + 2k at every granularity of fault unit.

Each scenario records the **service** of every application that runs. It is
`nominal` if no actor of the application is affected; otherwise it is the
worst outcome of the reactions of its affected actors (`operational` <
`degraded` < `fail_safe`), a dropped actor counts as `degraded`, and an actor
that recovers as `operational`. In the
takeover scenario it is `takeover`. An application that has stopped is
absent. The period bound of every mode follows from the service
([Per-mode timing](#per-mode-timing)).

**State machine.** The fault hypothesis is the scenario state machine
(`hypothesis`):

- `single_fault` (default): `nominal` repeats or moves to the first scenario
  of any unit; a takeover lasts one iteration and moves to its post-fault
  scenario; a post-fault scenario repeats for ever. The only cycles are the
  self-loops of `nominal` and of the post-fault scenarios. So the guaranteed
  throughput is set by the slowest of their periods, and a takeover affects
  latency only.
- `unrestricted`: every health scenario may follow every other, so faults may
  recur and recover without limit. It is a comparison case, not a hypothesis
  of the tool. It reproduces the hand-built example in which the takeover
  repeats (1/29).

The health machine is composed with each application's own state machine by
a synchronous product (`product`). Every machine switches at the same
iteration boundary ([below](#switching-at-iteration-boundaries)), and only
the states reachable from the initial ones are kept. A product state is named
by the health mode and the scenario of every application that has scenarios
of its own, joined with `__`. An SDF application has a one-state machine that
is never named, so the health scenarios keep their names. Applications with
scenarios of their own ([below](#applications-with-scenarios)) make every
health mode a family of combined scenarios such as `post_f1__hi`. The health
mode is named even when it is the only one (every fault stops the
application): `nominal__hi`, not `hi`. Otherwise the names of a design's
scenarios would change with its binding, and a name would not tell whether
its first part is a health mode.

**Validation.** The duplex and the doer/checker of
`data/patterns_modes.yaml` give exactly the values of the hand-built examples
([Hand-built examples](#hand-built-examples)), with the problems in
`data/modes/`. The exact analysis gives them and SDF3 agrees within its six
digits:

| Composed design | Fault unit | Scenarios (period) | Guaranteed throughput |
|---|---|---|---|
| duplex, hot, one core | node | nominal (24), post (14) | 1/24 |
| duplex, cold, one core, single fault | node | nominal (14), takeover (29), post (14) | 1/14 |
| duplex, cold, one core, unrestricted | node | the same | 1/29 |
| duplex, warm (standby 3), one core | node | nominal (17), takeover (29), post (14) | 1/17 |
| duplex, hot, two cards | fcr | nominal (14), post (14) | 1/14 |
| duplex, cold or warm, two cards, single fault | fcr | nominal (14), takeover (29), post (14) | 1/14 |
| duplex, cold, two cards, unrestricted | fcr | the same | 1/29 |
| doer/checker, two cards | fcr | nominal (15), post (5) | 1/15 |

On one core the fault unit is the node, the primary channel: with card or
core units, the loss of the only core would stop everything. The one-core
designs bind all nodes to one core of the two-card platform. This breaks the
duplex's `DIFFERENT_FCR` relation on purpose, to reproduce the one-core model
of `tests/test_duplex_standby.py`. Composition and timing do not check
placement relations; the decoder and the checker do.

The mode manager that switches scenarios is assumed to be trusted: faults of
the detector itself are outside the model.

### Fault units

*Implemented* (`fault_unit` on the safety specification,
[inputs.md](inputs.md#fault-units-loss-reactions-and-per-mode-bounds)). A fault
unit is what one fault takes away. The specification chooses the granularity:

| `fault_unit` | Unit | Name |
|---|---|---|
| `fcr` (default) | a fault containment region: a card of the platform, with all its cores | `f<index>` |
| `core` | one core slot | `s<slot>` |
| `node` | one node of the superposed graph (an actor or a pattern component) with all its firing copies | `<application>_<node>` |

The default is the card, because a random hardware fault takes down the
cores that share a supply, a clock and a board. This is what the catalogue's
`DIFFERENT_FCR` relations protect against. A flat platform (the DeSyDe
dialect) makes every processor its own region, so there `fcr` and `core`
coincide. `core` suits platforms whose cores fail independently within a card.
`node`, the loss of one software channel, is the fault of the hand-built
one-core model.

The units are those the binding uses, in index order (node units in the
order of the applications and of their graphs). A card or core that holds
nodes only after a recovery is a unit too
([Recovery bindings](#recovery-bindings)): it can fail before it is needed. A
unit with nothing bound to it changes nothing. Node unit names that would
collide, or that are not identifiers, are an input error that asks for a
rename.

Not taken: units chosen per actor, and combinations of units (common-cause
faults). Both depart from the single-fault hypothesis, which the research
question fixes, and the second makes the scenario count exponential.

### Loss reactions

*Implemented* (`loss` on `<default>` and `<actor>` of the safety
specification). A loss reaction says what an actor does when it loses roles
that no reaction of its pattern covers. That happens to an actor without a
pattern (`none`), and to a protected actor that loses roles its pattern has
no reaction for, such as the duplex's standby channel or detector, or the
doer/checker's checker.

- `fail_safe` (default): the application stops at the next iteration
  boundary and stays in its safe state, which the trusted mode manager holds.
  It has no scenario after the loss and no period bound. If one actor of an
  application takes `fail_safe` on a unit, the whole application stops for
  that unit, and the takeovers of its other actors there do not happen.
- `drop`: the actor and every role of its pattern stop. Their output
  channels are removed (their tokens parked), and their consumers run on a
  default value. The application continues with service `degraded`. An
  application left with no node that fires counts as stopped.
- `recover`: the lost nodes of the actor continue on surviving cores after a
  one-time migration ([Recovery bindings](#recovery-bindings)). The
  application continues with service `operational`.

A unit whose loss stops every application has no health scenario: the
system is then in its safe state, which has no timing requirement.

`fail_safe` is the default because it is the conservative reading of a loss
that the design does not handle: without a stated continuation, the function
is not assumed to go on. `drop` is for functions whose loss the application
tolerates, for example an output that only informs. A stop that the pattern
itself defines, such as the doer/checker's fail-safe reaction, is not a loss
reaction: there the checker keeps the safe value, so the application keeps a
scenario (`post_<unit>`, service `fail_safe`) with a bound of its own.

A consequence: SafeDSE's records have no reactions, so for a problem with one
application every loss of a used card stops it. The composition of a static
design is then the nominal scenario alone, with the static period. The three
verified SafeDSE optima give 1130, 1079 and 1185. With several applications,
the loss of a card that only some of them use leaves the others in service
`nominal` on fewer nodes. That is a post-fault scenario of its own, whose
period is not above the nominal one: restricting a static order removes nodes
and keeps the order of the rest, so every cycle of the restricted graph has a
cycle of the full graph with the same tokens and at least its weight.
`tests/test_health_scenarios.py` checks this on random static designs of
five SafeDSE problems.

### Applications with scenarios

*Implemented* (`model/fsmsadf_input.py`, `patterns/superpose.py`,
`patterns/modes.py`, `evaluate/timing.py`;
[inputs.md](inputs.md#applications-with-scenarios)). An application may
have scenarios of its own, such as the criticality modes of a
mixed-criticality application: an SDF3 file of `type="fsmsadf"` in the
problem's `applications`. Health scenarios and application scenarios are
then combined.

- **Input.** Each FSM state executes one scenario and each scenario is
  executed by one state, so that states can be named by their scenarios and
  design keys stay readable. Each scenario graph is consistent and connected.
  A channel in several graphs has the same initial tokens in each, and its
  tokens persist across scenarios by the channel's name, as SDF3's persistent
  token names do. Execution times come from the WCET table, not from the
  file's `actorProperties`: the table is the only source of times, as for SDF
  applications. An actor's key in a scenario is SafeDSE's rule applied to the
  scenario's graph (its name if the table has it, else its type in that
  graph), so a file gives an actor a type per scenario to give it times per
  scenario (`Nav_LO`, `Nav_HI`). Scenario names exclude `__`, the separator of
  combined names.
- **Patterns.** An actor's admissible patterns are those admissible in every
  graph that holds it, and every graph is superposed with that common set.
  Node names are then the same in every scenario, so a node has one slot and
  one gene: a pattern chosen for an actor protects it in every scenario.
- **Composition.** The health logic is unchanged: lost roles, reactions, loss
  reactions, services and fault units come from the binding over all
  scenarios. The product of the health machine with every application
  machine gives the combined scenarios. In each, an application's nodes that
  fire are those of the health mode within the graph of its application
  scenario, with that scenario's WCET keys. An output role keeps the output
  of the iteration of the fault only if it does so in every application
  scenario.
- **Period of a mode.** A health mode now has several scenarios. Its period
  is the guaranteed period of the group's model restricted to them, with the
  application transitions among them: the worst rate that the application
  sustains while the system stays in that mode. With one scenario per mode
  (SDF applications) this is the period of that scenario, as before. A
  takeover has no cycle within its mode; its period, which no bound applies
  to, is the largest period of its scenarios.
- **Latency.** Every step of the sequence of
  [Takeover latency](#takeover-latency) becomes the alternation of the
  combined scenarios of its health mode (SDF3's regular expression `(a+b)`;
  `check/maxplus.latency` takes sets): `(N1+N2)*, (L1+L2), (T1+T2), (P1+P2),
  end^ω`. The reference period `mu` is the guaranteed period of the nominal
  scenarios when any may follow any, so that the latency of repeated nominal
  iterations is defined for every sequence of the alternation. The figure is
  exact when the application's state machine allows every scenario to follow
  every other (the case study, SDF3's `mp3decoder`) and an upper bound
  otherwise.

Not taken: a scenario per pattern choice of each application scenario (a
gene per actor and scenario). It would let a pattern protect an actor in one
scenario only, but a protected function that loses its protection in some
mode has no safety argument in that mode, and node names would differ
between scenarios, which the fixed binding forbids.

The decoder and the search take such applications with one genome for all
their scenarios
([Genome of an application with scenarios](#genome-of-an-application-with-scenarios)).
The objectives use the guaranteed period over every sequence of the
application scenarios. The static evaluator and the
[exhaustive enumeration](#exhaustive-reference) refuse them
(`Problem.require_static`, an input error).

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

*Implemented* (the design holds a binding per health scenario,
[Design](#design)). Application scenarios (input-dependent behaviour) may
change every iteration, so moving actors between cores when they change is
unrealistic: all application scenarios share one binding. Health scenarios
change rarely and persist, so each failure scenario may have its own recovery
binding, with a one-time migration delay.

A node keeps its core slot in every health scenario that binds it, unless it
recovers from the loss of that slot ([below](#recovery-bindings)). A design in
which another node moves raises `DesignMismatch` (`health_model`). The static
orders of the health scenarios can be derived from one base order per slot, or
from one sequence of all nodes: `scenario_orders` restricts it to the copies
that fire in each scenario. The restriction keeps
the base order's freedom from deadlock, because a scenario keeps a subset of
the nodes and of the edges between them, in the same relative order. With
application scenarios this needs a base order that respects the dependencies
of all their graphs, which may not exist; the decoder uses a base order per
combination of them
([Static orders per combination](#static-orders-per-combination)).

### Recovery bindings

*Implemented* (`patterns/modes.py`, `decode/decoder.py`). An actor with the
loss reaction `recover` ([Loss reactions](#loss-reactions)) survives the loss
of a fault unit without a redundant channel: its lost nodes continue on
surviving cores. This is what a standby is compared with. A recovery needs no
second channel in nominal operation, but it needs time for the migration and
capacity on the cores that take the nodes over.

- **When it applies.** At the place of `fail_safe` and `drop`: when no
  reaction of the actor's pattern matches the roles that the unit takes. A
  matching reaction takes precedence, so a duplex still switches to its
  spare. An actor with `fail_safe` on the same unit stops the application, and
  then nothing of it moves.
- **Which nodes move.** The firing copies of the actor that are on the lost
  unit and fire in the nominal mode of its pattern. The actor then continues
  in that mode, so its service is `operational`. A cold spare that is lost
  does not move, because it has no task in the nominal mode and the
  hypothesis has no second fault that would call it.
- **Nodes on healthy cores never move.** The nodes that a fault does not touch
  keep running without interruption, and only the lost ones pay a delay. One
  recovery slot per node is then enough for all units, because a node is on
  one unit only. The price is that the load cannot be rebalanced after a
  fault: a core that takes nodes over keeps its own.
- **Scenarios.** `takeover_<unit>`, one iteration in which every moved node
  carries its migration delay, then `post_<unit>`. Both, and all application
  scenarios, share one binding. The output of the iteration of the fault
  counts as lost.
- **Static orders.** The orders of a scenario are taken from one sequence of
  all nodes that respects every dependency, split by the scenario's binding.
  They cannot deadlock, because all of them follow that sequence. Orders per
  slot would not do: they do not say where a moved node comes among the nodes
  of its new slot.
- **Placement relations hold after the move**, between a moved node and
  every partner that survives or has moved, firing or not. The pattern
  continues in its nominal mode and claims the same protection as before, so
  its channels must still be apart.
- **Cards that hold only recovered nodes** are bought, and they can fail
  before they are needed. They are fault units with *guests* and no members
  (`FaultUnit.guests`). Their loss changes no mode, but it takes the recovery
  away, which the [risk figure](#risk-figure) counts.
- **Fault unit.** `fcr` or `core`. With `node` the fault is in the software
  and would move with it, so `recover` is an input error there.
- **Hypothesis.** Single fault only. Under `unrestricted` a node could move
  back without a delay, so a composition with moves refuses it.

Assumptions: the state of a node comes from a checkpoint that survives the
fault (on another card or in shared memory); writing the checkpoints costs no
time in nominal operation; the program of the node is present on its recovery
core.

### Migration delay

*Implemented* (`RecoverySpec` of the safety specification,
[inputs.md](inputs.md#recovery)). A moved node takes

    execution time on the new core + restart + ⌈transfer × state size⌉

in the takeover iteration, and its execution time alone afterwards. `restart`
is the time to start a task from a checkpoint, and `transfer` the time to
fetch one unit of state. The state size is that of the application graph, the
largest over the scenario graphs that hold the node.

- **Why these two parts.** The state size is already an input, and it is what
  distinguishes the nodes: a small stateless actor moves fast, a large one
  slowly. One constant per problem would hide this. A model of the bus would be
  more precise, but communication is ideal everywhere else in the model
  ([Known limitations](#known-limitations)).
- **Charged to the node, on its new core.** The core fetches the state itself.
  Several nodes that move to one core pay one after the other, and nodes that
  move to different cores pay in parallel. The delay does not depend on the
  core's mode.
- **No default.** A problem in which an actor recovers must state both values.
  A silent zero would make a recovery look like a hot standby for free.
- **Exact rounding.** `transfer` is read as an exact fraction of its decimal
  text, and the product is rounded up. Execution times stay integers, and the
  tool and the checker cannot differ by a rounding of binary fractions (0.1 ×
  10 is 1, not 2).
- **Graphs without state sizes** have a state of 0, and their nodes pay the
  restart alone. Of the graphs in `data/`, those from SafeDSE and that of
  `data/recovery` state sizes.

The takeover latency follows from the scenarios, with no rule of its own
([Takeover latency](#takeover-latency)). In `data/recovery` with `Src` and `K`
on card 0 and `P` on card 1 (times 1, 1 and 10, delay 13 for `P`), the period
is 12, the takeover iteration on card 0 takes 1 + 23 + 1 = 25, and the latency
is 12 + 25 = 37.

### Hand-built examples

*Implemented* (`examples/duplex_standby.py`, `examples/doer_checker.py`,
`tests/test_examples.py`). Two patterns are modelled by hand on two cores,
each core its own fault containment region. Both state their mapping as a
`Design`, and the static orders of the scenario graphs are taken from it. The
fault considered is the loss of the core that holds the protected
computation. The source, the detector and the sink sit on the other core, so
under the single-fault hypothesis they survive. All execution times are
illustrative. The exact analysis gives the values worked out by hand in each
example, and SDF3 agrees with it.

| Example | Scenarios (period) | Guaranteed throughput |
|---|---|---|
| duplex, cold standby, single fault | nominal (14), takeover (29), standby_active (14) | 1/14 |
| duplex, cold standby, takeovers unrestricted | the same | 1/29 |
| duplex, hot standby | nominal (14; 24 on one core) | 1/14 |
| doer/checker, fail-safe | nominal (15), fail_safe (5) | 1/15 |

- **Duplex structure.** SafeDSE's record `two_of_two_high_sil` folds the
  comparison into the second channel: the replica compares its result with
  the owner's and returns the verdict. A standby replica that does not fire
  cannot compare, so a duplex with standby needs a detector of its own. The
  example therefore keeps the structure of the one-core model in
  `tests/test_duplex_standby.py`: primary `P`, backup `B` and detector `D`,
  with source and sink (times 1, 10, 10, 2, 1; takeover 25). It takes the record's placement relation (`P` and `B` in
  different fault containment regions).
- **Doer/checker** follows SafeDSE's record `low_sil_doer_checker`: the
  checker receives the doer's inputs and result, and returns its verdict over
  a channel with one initial token. After the fault the pair goes to an
  absorbing fail-safe scenario. There the doer does not fire, and the sink
  emits the safe value that the checker holds. There is no takeover
  scenario.
- On two cores hot standby costs no throughput in this example. The second
  core's work, 1 + 10 + 2 + 1, equals the chain through the primary. On one
  core the hot replica adds its 10 to the period.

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

*Implemented* (`evaluate/bag.py`). Scenario graphs are homogeneous: every
node fires once per iteration. A multi-rate application is unfolded first
([SDF to HSDF unfolding](#sdf-to-hsdf-unfolding)), and each firing copy of an
actor is bound and ordered on its own, so that the copies of a data-parallel
actor can run on different cores (`tests/test_hsdf.py`: the six DCT copies of
the JPEG encoder). A homogeneous graph can also be written down directly, as
in the hand-built examples.

A scenario names the nodes that fire in it. An edge of the unfolded graph
belongs to the scenario when both its nodes fire; an actor that does not fire
neither produces nor consumes, and the tokens of its edges are parked. An
actor fires all its copies or none, because a partial iteration of an actor
has no meaning.

Names come in two families that cannot collide. Names from the input never
start with `_` and never contain `__`; names derived from them (copies
`actor__k`, edges `channel__k`, tokens `edge__t<j>`) keep the first property.
The elements that the builder adds (core tokens `_core__<core>`, static-order
edges, parking actors) always start with `_`. Without this rule a channel
named `core` and a core named `t0` would both produce a token `core__t0`, and
across scenarios the two would silently become one token.

Applications that share a core are analysed in one model
([Periods of several applications](#periods-of-several-applications)), and
their graphs may use the same names. Their unfolded graphs are merged with
every name qualified by the application's position in the group:
`A<k>_<name>` (`bag.merge`). The index ends at the first `_`, so the name and
its application can be read back, and a qualified name never starts with
`_`, so it stays apart from the generated names. A group of one application
keeps its plain names.

Communication is ideal: a channel between cores adds no delay. The bus
described in a platform file is not modelled yet.

### SDF to HSDF unfolding

*Implemented* (`model/hsdf.py`, ported from SafeDSE). A channel with
production rate `p`, consumption rate `c` and `d` initial tokens carries
`T = q[src]·p` tokens per iteration. Token `k` is produced by copy `⌊k/p⌋` of
its source and consumed by copy `⌊((k+d) mod T)/c⌋` of its destination, and the
HSDF edge that carries it holds `⌊(k+d)/T⌋` initial tokens. Each node records
its provenance, the SDF actor (`parent`) and the copy (`copy_index`), which
placement relations and the design refer to. Three properties are checked
(`check_unfolding`): the node count is the sum of the repetition vector, every
channel's initial tokens are kept, and every channel has `T` edges.

- **Names.** A copy is `actor` when the actor fires once per iteration and
  `actor__k` otherwise; an edge is `channel` when it carries one token per
  iteration and `channel__k` otherwise. A single-rate graph therefore unfolds
  to itself, with the same names. Input names that start with `_` or contain
  `__` are rejected, because the generated names rely on them. In an
  application with scenarios of its own, an actor that fires more than once
  in some scenario has the copies `actor__k` in every scenario
  (`indexed_actors`), also where it fires once. A copy then has one name, by
  which the scenarios share its core and its development cost is counted
  once. SDF3's `susan` has such an actor: `susan_thin` fires twice in one
  scenario and once in the other.
- **No auto-concurrency self-loops.** SafeDSE adds a self-loop with one token
  to every copy. In a binding-aware graph every node lies on the cycle of its
  core, which holds one token, so a node can never overlap with its own next
  firing anyway; the self-loops would add tokens and nothing else. SDF3 does
  not add them either, so an unbound graph keeps unlimited auto-concurrency
  in both the multi-rate and the unfolded form, and the two have the same
  throughput (`tests/test_oracle.py`).
- **Parallel edges are kept.** Two edges between the same pair of copies are
  not merged into the one with fewer tokens. Merging is exact for throughput
  but would remove tokens and lose the provenance of the merged edge; the cost
  of keeping them is a larger token set, which matters only if analysis time
  becomes a problem.

### Persistent tokens and parking

In an FSM-SADF model, initial tokens have names, and a token with the same
name in two scenarios is the same token: it keeps its production time across
the switch. The core token has the same name in every scenario, so a core
that finishes late in one scenario starts late in the next.

The names of an application edge's tokens depend on the edge alone
(`<edge>__t<j>`), so the same edge holds the same tokens in every scenario. A
name is a position in the edge's queue, head first, before and after an
iteration: after an iteration the token named `t0` is the one that was at the
head of the queue then, which is how SDF3 maps names to tokens.

SDF3 requires that a scenario end with exactly the named tokens with which the
next scenario starts. A token that a scenario does not use, such as the token
of a core that is idle in that scenario, or the initial token of a channel
whose actors do not fire in it, would break this rule. SafeSADF parks such a
token: it adds an actor with execution time 0 and a self-loop that holds the
token. The parked token keeps its production time and is available
immediately when a later scenario uses it again; the parking actor adds no
time to any cycle. `FsmSadf` rejects a model that breaks the rule before it
reaches the tool.

SDF3's own files may also hold initial tokens without a name (`initialTokens`
above the number of `persistentTokenNames`, as in its `mp3decoder`). SDF3
leaves them out of a scenario's max-plus matrix, so they constrain no firing
and are not carried over to the next scenario. `Channel.free` counts them, the
writer gives them back to SDF3 in the same form, and the exact analysis
treats them as SDF3 does, so that a file read and written back gives SDF3's
own throughput.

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
| Cycles through FSM states that cannot be reached from the initial state do not count, but a deadlock in a scenario that only such states execute gives throughput 0 (`tests/test_sdf3_backend.py`) | `FsmSadf` rejects states that cannot be reached from the initial state: such a state is a modelling mistake, such as a forgotten transition, and would otherwise turn into a deadlock that no allowed sequence reaches |

Every call runs in its own temporary directory under a time limit
(`AnalysisTimeout`), so parallel evaluations cannot overwrite each other's
files.

### Exact reference analysis

*Implemented* (`check/maxplus.py`). SDF3's results carry six significant
digits and come from a program that SafeSADF cannot inspect at run time. An
exact analysis in rational arithmetic, written from the definitions and
importing nothing from the rest of SafeSADF, serves as the reference for the
tests and as the timing analysis of the independent checker. Its input is
plain data (dictionaries and lists), so the checker can build it from its own
parsers.

- **Scenario matrix.** One iteration of a scenario is executed symbolically:
  every initial token starts as its own unit vector, a firing takes its tokens
  from the heads of its input queues and starts at their maximum, and its
  result is appended to its output queues. An actor without inputs starts at
  minus infinity. The final tokens, named by queue position, give the max-plus
  matrix `M[r][c]` (delay from initial token `c` to final token `r`). An
  iteration that cannot complete is a deadlock. The firing order does not
  matter: dataflow is determinate. An actor can only become able to fire when
  a token arrives, so after a firing only the consumers of its tokens are
  tried again.
- **Guaranteed throughput.** The max-plus automaton has a node per pair of an
  FSM state reachable from the initial state and a token, and for every
  transition `q1 → q2` and every entry `M[r][c]` of the matrix of `q2`'s
  scenario an edge `(q1, c) → (q2, r)` with that weight. Every scenario counts
  as one iteration, so the maximum cycle mean of the automaton is the
  guaranteed period, the worst long-run time per iteration over all allowed
  scenario sequences; its inverse is the guaranteed throughput.
- **Algorithm.** Karp's maximum cycle mean (1978), on each strongly connected
  component, in integers and fractions: exact, short enough to verify by
  reading, and a different algorithm from SDF3's (Young, Tarjan and Orlin,
  in floating point), so that agreement between the two is evidence and not a
  shared mistake. It takes time proportional to nodes times edges of the
  automaton, which is fine for the sizes tested (up to 38 tokens and three
  states); a policy-iteration algorithm can replace it if the checker becomes
  slow on large automata.
- **Regions.** `region_period` is the same maximum cycle mean over a set of
  states with transitions of their own, any of which may start: the period of
  a health mode, and the reference period of the latency. It equals the
  largest guaranteed period over the start states taken one by one, because a
  cycle can be reached from each of its own states; one automaton therefore
  replaces one per start state. `tests/test_oracle.py` compares the two on
  100 random models with random regions; in 36 of them the result depends on
  the start state.
- **One execution per scenario.** `Model` is the plain data read once; it
  keeps the matrix of each scenario it has executed, and every function takes
  either form. The checker reads one model per group, so the periods of the
  group and of its modes use the same matrices, and one more per application
  with that application's outputs, for its latencies: the reference period
  and the latency without a fault do not depend on the lost unit. Nothing is
  kept between two checks, so a design cannot influence the check of another.
  Executing a scenario again for every figure costs far more: the
  `mp3decoder` problem (5 scenarios, 1,661 nodes) needed 30 executions
  instead of 5 and 2.4 s per check instead of 0.29 s, the UAV case study
  39 ms instead of 18 ms. The reports are the same, character by character,
  on 5,532 checks of 37 problems, of which 2,342 fail.
- **Agreement with SDF3.** The semantics above were read in SDF3's source
  (token queues and naming in its max-plus exploration of the SDF analysis
  library, the automaton in its FSM-SADF throughput analysis) and are checked
  by running both: on 200 seeded random mapped models (multi-rate graphs,
  random bindings and valid static orders, FSMs with one scenario and with
  three scenarios that park tokens) the guaranteed throughput and every
  scenario's period agree within SDF3's six digits; both report the same
  deadlocks; and the exact values of the duplex example (1/24, 1/14, 1/29)
  are reproduced (`tests/test_oracle.py`). An oracle that names the final
  tokens of a queue in reverse order disagrees with SDF3 on 17 of the 200
  models, so the random models do exercise the token order.

### Period of a scenario

The period of a scenario is the time per iteration when that scenario repeats
on its own. SafeSADF computes it as the inverse of the throughput of the model
restricted to that scenario with a self-loop in the state machine
(`FsmSadf.isolated`). Parking actors form separate cycles with zero weight
and do not change it. The exact analysis computes it as the max-plus
eigenvalue of the scenario's matrix (the maximum cycle mean of the matrix as a
graph over tokens).

### Periods of several applications

*Implemented* (`evaluate/evaluator.py`). One iteration of a scenario graph
fires every node once, and the static order of a core links all nodes bound
to it in one cycle. Applications that share a core therefore advance in
lockstep and have one common period, whatever their own graphs would allow.
Applications on disjoint cores do not interact and have periods of their
own. SafeDSE couples applications in the same way (one period per connected
component of its mapping-aware graph), and SafeSADF reports the periods as it
does:

- Applications that share a core slot, in any health scenario, form a group
  (the relation is closed transitively). Each group is analysed as a model of
  its own, and every application reports the period of its group.
- The period objective is the largest period over the applications
  (SafeDSE's worst period); each application's period bound is a constraint
  of its own.

Analysing the groups separately is exact, not an approximation. The tokens of
two groups never meet in a scenario graph, so every cycle of the max-plus
automaton (pairs of FSM state and token) stays within one group, and the
maximum cycle mean of the whole model is the largest of the groups'. The
smaller models are also faster to analyse. `tests/test_cost.py` checks the
grouping: disjoint cores give separate periods, a shared core gives one
common period, and coupling through a chain of shared cores is transitive.

Not taken: one period for the whole system, which would charge an
application on its own cores with another's slow period; applications on a
shared core at a fixed ratio of iterations, which needs a rate input that the
formats lack and departs from SafeDSE; and time budgets per application on a
shared core, which would replace the static-order model. The first is wrong
for per-application bounds; the other two are possible extensions.

SafeDSE's period is an integer variable, the least integer at or above the
maximum cycle mean. SafeSADF reports the maximum cycle mean itself (SDF3 to
six digits, the checker exactly), so comparisons with SafeDSE round up.

### Takeover latency

*Implemented* (`evaluate/timing.py`, `latency` of the back ends,
`check/maxplus.py`). The takeover latency of an application on the loss of a
fault unit is a **bound on the lateness of the first correct output after
the loss**, measured from the instant at which the last output before the
loss is due in the nominal output schedule; the iteration in which the unit
fails is included. It is compared with the application's process safety time
(PST): a takeover succeeds when this figure is within the PST.

The figure is not the observed interval between those two outputs. It bounds
that interval when three conditions hold: the execution is self-timed (every
actor, the sources included, starts as soon as its inputs and its core are
free), every execution takes its WCET, and the last output before the loss
completes at its due instant. Self-timed execution at the WCETs keeps every
output at or before its bound, so the first correct output after the loss
is never later than the figure says. But it does not give the third
condition, because an output can also come *before* its due instant. When
the output's own cycle is faster than `mu`, the outputs run ahead of the
nominal schedule while a slower core of the group falls behind, and a
takeover onto that core then gives an observed interval that grows with the
number of iterations before the loss. For example, take an output actor of
time 1 on one core, and another application's actor of time 10 plus a cold
standby on a second core (illustrative times). The figure is 20, but an
exact max-plus execution gives an observed interval of 29 after 2 nominal
iterations and 911 after 100. Alternation over application scenarios also lets outputs
run ahead (in `data/case_study` the observed intervals still stay within the
figures). Execution times below the WCETs, or sources released at fixed
instants, can likewise make the observed interval longer than the figure.

- **Output.** The output of an application in an iteration is complete when
  its last sink firing completes. A sink is an actor without a channel to
  another actor (`SdfGraph.sinks`); for a protected sink, its pattern's
  output role (`output_from`, the owner by default) counts. An application
  that declares [safety-related outputs](#safety-related-outputs) has those
  actors instead of its sinks. In the analysis model a zero-time actor joins
  these firings, so the output of one iteration is one firing.
- **Frame.** SDF3's latency analysis of FSM-SADF (`--algo latency-regex`)
  starts every initial token at time 0 and compares the k-th output firing
  (counted from 0) with the reference time `k·mu`; the latency of a set of
  scenario sequences, written as a regular expression, is the largest
  lateness of any output. A scenario without an output firing does not
  advance the count. With `mu` the group's nominal period, the nominal
  output schedule puts output `k` at `k·mu + lat(nominal^ω)`, and
  `lat(nominal*, F)` is the largest lateness when the fault's sequence `F`
  follows any number of nominal iterations. If the last output before the
  loss is the (k-1)-th, it is due at `(k-1)·mu + lat(nominal^ω)`, and the
  first correct one after it, the k-th, comes at `k·mu + lat(nominal*, F)` at
  the latest. The figure is the difference of the two instants:

      mu + lat(nominal*, [lost,] [takeover_u,] post_u, end^ω) − lat(nominal^ω)

  `mu` is the nominal period of the application's group, raised by the back
  end's relative tolerance (SDF3 rejects a reference below the cycle time,
  and its period carries six digits). The evaluation file states this
  reference per application (`latency_reference`); its excess over the
  exact period enters the figure once through `mu` and once more through
  the difference of the two latencies, so the checker allows twice that
  excess ([Independent checker](#independent-checker)). With applications
  that have scenarios of their own, each step is the alternation of the
  combined scenarios of its health mode
  ([Applications with scenarios](#applications-with-scenarios)).
- **Iteration of the fault.** The iteration in which the unit fails runs
  with nominal timing: a failed node is fail-silent, and the detector notices
  the missing result by timeout at its WCET. Its output is *kept* if the
  reaction switches without a takeover iteration, the pattern's output role
  survives, and every role that fires after the switch already fired in
  nominal operation with the same execution-time key (the survivor has the
  result). Otherwise it is *lost* (`lost`: the nominal graph whose output does
  not count). An application loses it when any of its affected actors does
  (with declared outputs, any affected actor that one of them depends on);
  a loss without a matching reaction (`drop`, or a pattern without one)
  loses it, except that a recovery which moves no node (only a cold spare was
  lost) keeps it. Hot standby keeps the output; warm and cold standby, the
  doer/checker, dropped actors and recoveries lose it (`HealthScenario.lost`).
- **Cut.** The sequence ends after the first post-fault iteration with `end`,
  the nominal graph with zero execution times and no output, which repeats
  for ever and adds nothing (one `end` serves the sequences of all units:
  every scenario of a group holds the same persistent tokens). Later
  outputs belong to the post-fault mode, whose period is bounded on its own
  ([Per-mode timing](#per-mode-timing)); without the cut, a post-fault mode
  slower than `mu` would make the latency undefined.
- **Which applications.** Every application that runs after the loss and has
  a sink firing there, in at least one scenario of the post-fault mode, gets
  a figure, also when the lost unit holds none of its actors: a takeover on
  a shared core delays the other applications of the group. An application
  that stops, or has no sink firing in any scenario after the loss (a
  dropped sink), gets none: its service ends and its loss reaction is a
  question of risk ([Risk figure](#risk-figure)), not of timing. The
  sequences do not depend on the fault hypothesis, which only adds
  sequences that recover.
- **A dropped sink in some application scenarios.** With application
  scenarios, a loss can drop the only output of one application scenario
  while another keeps one. In `data/case_study`, the loss of card 2 drops
  Shar, the only output of `uav` in `lo`, while in `hi` the voter of Stab
  remains. The application still gets a figure, because the alternation over
  the post-fault step takes the scenario with an output. A post-fault
  iteration without an output adds none for the analysis to count. That
  figure bounds nothing. If the application stays in the scenario without an
  output, no correct output follows the loss at all, and an output that
  follows a first post-fault iteration without one lies beyond the cut. The
  figure is still reported and compared with the PST like any other;
  neither the evaluator nor the checker marks the case. Declaring which
  outputs are safety-related resolves it
  ([Safety-related outputs](#safety-related-outputs)).
- **Process safety time.** `process_safety_time` on `<constraint>`, per
  application ([inputs.md](inputs.md#fault-units-loss-reactions-and-per-mode-bounds)),
  since the latency is measured at the application's output. A latency above
  it (beyond the back end's tolerance) is the violation `latency`, subject
  `<application> on loss of <unit>`, amount the excess. An application with a
  PST must have a sink, or a declared output, in each of its scenarios.

Values on the duplex of `data/patterns_modes.yaml` (Src 1, P 10, D 2, K 1,
takeover 25, standby 3; illustrative) and the doer/checker
(`tests/test_latency.py`), exact and from SDF3 within its six digits:

| Design | `mu` | lost | latency |
|---|---|---|---|
| duplex, cold, one core or two cards | 14 | yes | 43 = 14 + 29 |
| duplex, warm, one core | 17 | yes | 46 = 17 + 29 |
| duplex, warm, two cards | 14 | yes | 43 |
| duplex, hot, one core | 24 | no | 24 |
| duplex, hot, two cards | 14 | no | 14 |
| doer/checker, two cards | 15 | yes | 20 = 15 + 5 |

**Exact analysis.** `check/maxplus.latency` executes the scenario sequence
in rational max-plus arithmetic: per scenario, the matrix of an iteration and
the completion vectors of its output firings, both shifted by `−mu` per
output. A repeated scenario is closed with the Kleene star of its shifted
matrix, which exists when the scenario's maximum cycle mean is at most its
number of outputs times `mu` and is undefined otherwise, as in SDF3. The
star is reached by iterating to a fixed point, which takes at most as many
steps as there are tokens. On 60 seeded random models with three scenarios
and random sequences, SDF3 and the exact analysis agree on all of them
(50 defined within six digits, 10 undefined in both), and on 40 random
designs of the duplex and the doer/checker sharing cards (183 figures).

Not taken:

- *The lengthening of the takeover iteration alone*,
  `lat(nominal*, takeover_u, post_u) − lat(nominal^ω)` (15 for the cold
  duplex): it ignores the iteration in which the fault happens, whose output
  is lost too when the switch waits for the iteration boundary.
- *From the fault instant to the first correct output* (46 for the cold
  duplex: the primary fails just after its last good firing). It needs a
  bound on the instant of the fault within an iteration, which SDF3's
  analysis does not give, and an explicit periodic source with an
  enumeration of states in the exact analysis, which is not finite in
  general. The chosen interval is measured at the plant's side, where the
  process safety time applies.

---

## Inputs

The inputs are SafeDSE's formats ([inputs.md](inputs.md)). The parsers live in
`safesadf.model`; each module says in its docstring which SafeDSE code it is
derived from.

### Input checks

*Implemented.* An input is checked when it is read, not when it is first used:
a wrong input then fails with the file and the element at fault, instead of
producing a plausible number far from its cause. Concretely:

- Data classes are immutable and validate their structure on construction
  (unique names, channel endpoints that exist, positive rates), so a problem
  built in memory meets the same rules as one
  read from files. Errors that the data class raises are completed with file
  and element by the parser that read the file.
- A graph must be consistent and connected. The repetition vector of a
  disconnected graph is defined only up to a scale factor per component, so
  accepting it would let an arbitrary factor into the analysis.
- A safety specification may name an actor plainly (it then applies to the
  actor of that name in every application, as in SafeDSE, where the names are
  one flat namespace) or as `application.actor`, which takes precedence. An
  actor that exists nowhere is an error: a misspelt name would silently leave
  the default SIL in force.
- A design-constraints file may name applications that a problem does not
  contain, because SafeDSE's files serve several instances; one that names
  none of the problem's applications is an error.
- Without a safety specification every actor has SIL 0 and the fault model is
  `random_hw`, as in SafeDSE. Without a cost model there is no cost profile;
  SafeDSE's built-in fallback table is not carried over, so that the sourced
  `cost_model.xml` stays the one place where multipliers are written down.
- SafeDSE's latency constraints and tactic table are not read. The process
  safety time is an attribute of SafeSADF's own
  ([Takeover latency](#takeover-latency)).

### Platform and fault containment

*Implemented.* A platform is read into the cards (fault containment regions,
FCRs) that may be bought and the flat tuple of candidate core slots they
expand to; the search decides which are used. The flat DeSyDe dialect has no
notion of fault containment, so each processor becomes its own single-core
FCR: the conservative reading, which never asserts an independence that the
input did not claim, and which keeps results comparable with published DeSyDe
numbers.

Two defaults come from SafeDSE: a core type without `max_sil` can be certified
to SIL 4 (a default of 0 would make every SIL requirement unsatisfiable on a
DeSyDe platform, which has no such attribute), and the memory of a core type
whose modes carry different values (DeSyDe puts it on the modes) is the
largest of them. A core model that appears twice must be declared identically.
The symmetry classes of slots that SafeDSE computes for its constraint model
are not carried over: by default the decoder offers interchangeable slots as
separate candidates ([Interchangeable core slots](#interchangeable-core-slots)).

### WCET table and forbidden bindings

*Implemented.* The WCET table is the only source of execution times for
analysis. An entry is keyed by task type, core type and mode; the core type
`default` serves every core type that has no entry of its own. A missing entry
forbids that binding, which is a restriction of the mapping and not an error:
an accelerator with an entry for one actor excludes every other actor. It is
an error for an actor to have no entry on any core type, because the actor
could not be bound anywhere; the message names the element to add.
Substituting a scaled nominal time for a missing entry is not offered: it is
how unpublishable numbers get into results.

The key of an actor is its name when the table has that key, else its type.
DeSyDe's tables key on actor names, the components that patterns add on task
types.

### Cost profiles

*Implemented (reading and pricing, see
[Cost terms and SIL provisioning](#cost-terms-and-sil-provisioning)).* The per-SIL development
cost multipliers differ greatly between published sources (up to a factor of 3
at SIL 3), so the profile is an experimental variable: the question to ask is
whether the best architecture changes when the profile changes. The cost model
holds several profiles with their sources in the comments of
`data/cost_model.xml`; the safety specification names the one to use, else the
profile marked as default applies.

---

### Generated graphs

*Implemented* (`tools/generate_graph.py`, `tests/test_scale.py`; files in
[inputs.md](inputs.md#generated-problems)). Scale is measured on random graphs
of any size, each written as a whole problem.

- **A generator of its own.** SDF3 has two, and neither serves. At the pinned
  commit `sdf3generate-sdf` seeds itself from `/dev/urandom` and takes no seed,
  so a graph cannot be produced again from recorded settings, and
  `sdf3generate-fsmsadf` ends with an uncaught `std::out_of_range` while it
  chooses the channels for initial tokens, on every run. The files are written
  in SDF3's format.
- **Reproducible from the seed.** Every draw comes from Python's
  `Random.random()`, whose sequence for a seed is stable across versions, and
  each purpose (topology, times, repetition counts, SILs) has a stream of its
  own, so a change of one parameter does not shift the others' draws.
- **A problem directory is self-contained.** It holds copies of the platform,
  the cost model and both catalogues, with their SHA-256 in `generator.json`,
  so that the same files result wherever it is written.
- **The graph.** A random spanning tree over actors in a fixed order, plus
  channels from earlier to later actors up to a mean degree of 3 and at most 5
  channels per actor: connected and acyclic, without initial tokens. With
  application scenarios, the actors and channels are the same in every
  scenario; execution times and, for multi-rate graphs, repetition counts
  differ, and every scenario may follow every other.
- **Times and SILs.** Nominal times are uniform in 10 to 100; the time on a
  core type and mode is the nominal one times the mode's cycle factor, rounded
  up. A pattern component takes its owner's time multiplied by the ratio of the
  [library's reference chain](patterns.md) (`data/library/WCETs.xml`); the
  generator takes the component keys from the catalogues. A quarter of the
  actors requires SIL 3, a quarter SIL 2, the rest SIL 1. All of this is
  illustrative.
- **The loss reaction is `drop` by default**, not the tool's `fail_safe`. A
  generated problem has one application, and with `fail_safe` the loss of a
  card that holds any unprotected actor stops all of it
  ([Loss reactions](#loss-reactions)). With random designs on the default
  platform, 64 actors then gave no design with a takeover at all, and the modal
  problem measured nothing but its nominal period; dropping only SIL 1 actors
  gave none either. `--loss recover` keeps every function by migration, but it
  makes the static-catalogue problem modal too. All three can be chosen.
- **The process safety time** is twice the sum of the nominal times of one
  iteration (`--pst-factor`), which some random designs miss and most meet. No
  period is bounded. The fault model is `random_hw`, under which the library's
  patterns are admissible: under `both` none of them covers every fault class.

## Patterns

### Pattern catalogue

*Implemented* (`model/catalogue.py`). The catalogue is SafeDSE's, as data:
claims about patterns and standards can then be argued and edited without
touching code. A record has structure (components, edges, input fan-out,
output source; after Koopman), placement relations, each with the fault class
that motivates it, and attributes (SIL range, covered faults, failure mode,
costs, tactics and general scenarios; after Armoush and Preschern et al.).
Placement is part of the record because `low_sil_doer_checker` and
`same_cpu_doer_checker` have the same structure and differ only there. The
format is in [inputs.md](inputs.md#pattern-catalogue).

A record is checked when it is constructed, so a pattern built in memory
obeys the same rules as one read from a file, and a malformed record fails
with a message instead of as a plausible design. SafeDSE's checks are kept:

- edges, fan-out and placement name declared roles; relations are known;
- every cycle of the pattern's edges carries an initial token, else the graph
  deadlocks;
- a record that fails silent does not co-locate its channels (Koopman's
  "Attempted High SIL Doer/Checker" anti-pattern), and a record that claims
  SIL 3 or higher adds a redundant component;
- general scenarios have unique ids and text and invoke only declared
  tactics, and a record with components states at least one (a scenario is a
  claim for a safety argument, so silence must not pass for "nothing to
  argue");
- an explicit voter is a component named in `output_from`, receives at least
  two results and none over an edge with initial tokens (it would compare
  results of different iterations); a folded voter's output comes from the
  owner;
- the record is SDF-compatible (every component fires once per iteration and
  always produces: failures live in the value domain, never in the presence
  of tokens).

Added, each because its absence lets a wrong input through silently:

- **Strict keys.** SafeDSE dropped unknown keys, so a misspelt `placement`
  removed a pattern's placement relations without a word. Unknown keys are
  errors; every key that SafeDSE's three files use is known, so they load
  unchanged.
- **Types and ranges**: SILs 0 to 4, known fault classes, failure modes and
  voter kinds, non-negative tokens and costs, unique roles and ids, at least
  one SIL and one fault class (a record without them never applies).
- **Connected components.** Every component is connected to the owner through
  the pattern's edges. An unconnected one would make the superposed graph
  disconnected, and its repetition vector arbitrary.
- **No owner in `input_fanout`**: the owner receives its inputs already; a copy
  would be a parallel channel.

Failure mode `masking` is accepted although SafeDSE's documentation lists
`none`, `active`, `silent` and `operational` only: its explicit-voter record
`nvp_three_version` uses it, and the explicit-voter catalogues must load.
The keys of `dev_cost_multiplier` are not checked against the roles: in that
record they are `version` and `voter`, and `version` names no role. The
multipliers are not priced, as in SafeDSE
([Cost terms and SIL provisioning](#cost-terms-and-sil-provisioning)), so the
question of how such a key applies does not arise yet.

### Pattern templates with modes

*Implemented* (`model/catalogue.py`: the schema and its checks;
`patterns/modes.py`: the [composition into health scenarios](#health-scenarios-and-the-fault-hypothesis)).
A record that states modes is a template: it keeps SafeDSE's fields and adds
`detector`, `variants` and `reactions` ([inputs.md](inputs.md#pattern-template-with-modes)).
The modes of [Pattern modes as scenarios](#pattern-modes-as-scenarios) are
written as data, in the same file format as the static records, so that a
claim about a pattern's behaviour after a fault can be argued and edited
without touching code.

- **One record type.** `PatternTemplate` is the catalogue record with three
  more fields; `Pattern` stays as its name in the static code. A record
  without modes has one variant, `default`, in which every role fires, which
  is the static semantics: SafeDSE's three catalogue files load unchanged and
  designs name the variant `default`. A variant is an allele of the pattern
  gene, so the choice of hot, warm or cold standby is searched, not fixed by
  the catalogue.
- **A mode is a map from roles to states.** A role is `on`, `off` or fires with
  the execution time of another WCET key. The last form carries what Armoush
  describes in prose: a warm spare runs in an idle state, and the time to
  replace the active channel depends on the fault detection and the
  replacement. Execution times stay in the WCET table, where every other
  time is (`standby_<owner>`, `takeover_<owner>`), so the template names no
  number. A role that a mode does not name is `on`, so a mode lists only its
  difference from full operation.
- **Reactions are keyed by the lost roles.** A fault unit takes away the roles
  placed on it. The reaction says what the pattern does then, and its
  `when_lost` is matched against the roles on the failed unit
  ([composition](inputs.md#composition-into-health-scenarios)). A variant may
  carry reactions of its own, which replace the record's: a hot spare already
  works and takes over at the next iteration boundary without a takeover
  iteration, where a warm or cold spare needs one. One list for all variants
  would price the hot spare like a cold one.
- **Takeover and absorption.** A reaction has at most one `transition` mode,
  which the state machine runs for one iteration (switching happens at
  iteration boundaries, [above](#switching-at-iteration-boundaries)), and one
  `post` mode, which it never leaves: the fault is permanent and a second
  fault is outside the hypothesis. The schema enforces what this needs:
  `transition` is one mode and not a sequence; the lost roles stay off in
  both modes, because a mode that fires a failed role would revive it, and
  then the post-fault mode would not be absorbing.
- **A role that is off leaves no starving consumer.** An off role's channels
  are removed, so a role whose every input comes from off roles would wait
  for tokens that never come, and its analysis would report a deadlock for a
  mistake in the record. The check is per role that fires: it needs one live
  input, from a role that fires, or the application's own inputs (the owner,
  and the roles in `input_fanout`, receive them). The same reasoning applies
  to the actors outside the pattern: the role named in `output_from` must fire
  in every mode, because the consumers of the pattern's output would starve.
  The exception is the outcome `fail_safe`, where the consumers run on the
  safe value that the checker holds (the doer/checker of
  [Hand-built examples](#hand-built-examples)). A folded voter produces its
  output at the owner, so a pattern whose owner can be lost and which keeps
  operating needs an explicit voter that produces the output: this is why the
  duplex has its detector produce the output, as in the hand-built example.
- **The detector** is a role. It must fire in every nominal mode, because a
  role that never fires detects nothing, and the owner must too, because the
  pattern protects a function that runs. The loss of the detector's own unit
  has no reaction in the records; it is covered by the loss reaction of the
  safety specification, under the trusted mode manager of
  [Health scenarios](#health-scenarios-and-the-fault-hypothesis).
- **WCET keys of modes are checked against the table by the problem**, not by
  the template, because only the problem has both. The check applies to an
  actor only if the template's components have entries for it: a template
  without them is dropped by admissibility
  ([Admissible patterns](#admissible-patterns)), and reporting every actor
  that a pattern cannot protect would hide the mistakes that matter. Once the
  components have entries, a missing mode key is an error and not a
  dropped pattern: the pattern would be admitted with a mode that has no time.
  A key counts as present if the table has an entry for any core type; which
  core types may run the role in that mode is a question for the decoder.
- **YAML 1.1.** An unquoted `on` and `off` become booleans in PyYAML. The
  reader accepts the booleans and the strings, so that a template can be
  written as the research notation has it.

The records of `data/patterns_modes.yaml` that the schema was first written
for (the whole library: [Pattern library](#pattern-library)):

| Record | Variants | Reactions | Source |
|---|---|---|---|
| `none` | `default` | none: the actor follows its loss reaction | SafeDSE's record, unchanged, so that actors that need no protection have a pattern |
| `duplex_standby` | hot, warm, cold | loss of the owner: takeover (warm, cold) or direct switch (hot), then `backup` runs; outcome operational | Armoush, Sec. 7.3: structure and the three arrangements of the spare; Koopman |
| `doer_checker_failsafe` | `default` | loss of the owner: absorbing fail-safe mode without the doer; outcome fail_safe | Koopman: Low SIL Doer/Checker Pair; the checker implements the failsafes |

Two numbers in the records are assumptions and say so in the file: the SIL
range 1 to 2 of the duplex (Armoush's entry gives recommendations per SIL,
WR, R, MR, MR in his Table 7.3, not a range), and the costs of the duplex's
components. The structure of `doer_checker_failsafe` is that of
`low_sil_doer_checker` in SafeDSE's catalogue, and so are its placement and
claims. The loss of the standby channel has no reaction in the duplex: the
actor then follows the loss reaction of the safety specification, which is
pessimistic. A reaction for it is a modelling choice that Armoush's entry
does not make.

The records are in their own file, not in `data/patterns.yaml`. That file is
SafeDSE's, unchanged, and the static tests take it as the reference: they pin
its list of records and compare the superposed graphs with SafeDSE's
instances. The static pipeline also ignores modes and treats every role of a
record as always firing, so a template in that file would be offered to the
search as a pattern whose standby always runs. SafeDSE keeps its explicit-voter
catalogue apart for the same kind of reason
([Pattern catalogue](#pattern-catalogue)). The WCET tables of SafeDSE's
instances have no entries for the duplex's keys, so the duplex would be
dropped by admissibility there; the file keeps that from depending on them.

### Pattern library

*Implemented* (`data/patterns_modes.yaml`, [patterns.md](patterns.md),
`tests/test_library.py`). Six patterns with modes, each with its source,
besides SafeDSE's `none`: duplex standby (hot, warm, cold), doer/checker with
a fail-safe reaction, triple modular redundancy that degrades to a compared
pair, recovery block, dual 2-of-2 with a hot or cold standby pair, and a
degraded fallback channel. Together they cover each kind of mode of
[Pattern modes as scenarios](#pattern-modes-as-scenarios): standby with
full, reduced or no activity, takeover, masking without a takeover,
fail-safe, and degraded operation. They are written in the schema as it
stands; none needed a change to it.

- **One file with the two first records.** The library extends
  `data/patterns_modes.yaml` rather than `data/patterns.yaml`, for the
  reasons of [Pattern templates with modes](#pattern-templates-with-modes):
  that file is SafeDSE's, the static tests pin it, and the static pipeline
  would offer a template there as a pattern whose roles always fire.
- **A reference problem of its own** (`data/library/`): the chain
  `Src -> P -> K` with a WCET table that has every key the records select.
  `data/modes/` stays as it is, because the health-scenario and latency tests
  pin its values. The table's keys for the new records are absent from
  `data/modes/WCETs.xml`, so the new records are not admissible there, and the
  component slots and scenario names of those tests do not change. The test
  sets the SIL and the fault model of `P` per pattern, and takes two layouts:
  one core with node units, where a period is the sum of what fires (a rule
  independent of the composition), and one card per role with card units,
  where every placement relation holds.
- **SIL ranges** follow SafeDSE's convention, after Koopman. Same-SIL
  redundancy that votes or cross-checks admits SIL 3 and 4 (TMR, dual 2-of-2);
  detection without it admits SIL 1 and 2 (duplex, doer/checker, recovery
  block, degraded fallback). Armoush's tables give recommendations per SIL
  (from weakly recommended to highly recommended), not admissibility, so
  they are quoted beside the range and not used as it. Where a range is not
  Koopman's own, the record marks it as an assumption.
- **Degraded fallback, not actor shedding.** A degraded mode that sheds a
  low-criticality actor cannot be a pattern: a reaction switches only the
  roles of its own pattern, and the actor to shed is another one. Shedding an
  actor is the `drop` loss reaction ([Loss reactions](#loss-reactions)), and
  the capacity it frees helps only nodes that recover onto the freed core
  ([Recovery bindings](#recovery-bindings)). The degraded mode of the library
  is therefore a fallback channel with a reduced function (Armoush's Safety
  Executive with its fail-safe processing channel; the Degradation tactic of
  Preschern et al.). Its outcome is `degraded`, so `degraded_period` bounds it.
- **Recovery block under a permanent fault.** The composition has absorbing
  post-fault modes only. The recovery block is modelled as the permanent loss
  of the primary version (fault unit `node`, fault model `systematic_sw`): one
  recovery iteration with `recovery_<owner>`, then the alternate. The
  per-execution reading, in which the primary runs again after a failed
  test, is not absorbing. Its worst-case timing is the `unrestricted`
  hypothesis, in which the recovery iteration may follow any iteration
  (on the reference chain: 1/20 instead of 1/16). The risk figure does not
  model it either, because its failures are permanent losses of hardware
  ([Risk figure](#risk-figure)). A kind of scenario that recurs within one
  health mode would be a change of the composition, and nothing else needs
  it yet.
- **Explicit output roles.** Every pattern that keeps operating after the
  loss of its owner has a role that produces the output: the duplex's
  detector, TMR's voter, the recovery block's acceptance test, the dual
  2-of-2's selector, the fallback's executive. Koopman's dual 2-of-2 has no
  selector. There each pair drives the output and the standby holds its data
  back until the primary pair has failed. The selector models that switch, at
  the price of one more single point of failure, in the same way as the
  duplex's detector.
- **Losses without a reaction.** The records react to the loss of one role.
  The loss of a detector, voter, selector or executive, and the loss of two
  roles on one unit, follow the loss reaction of the safety specification,
  which stops the application by default. Reactions for them would be
  modelling choices that the sources do not make. The placement relations
  keep the channels apart (the dual 2-of-2 over all four, as Koopman's four
  processors), so a single fault takes one channel at most.
- **The two first records are unchanged**, so the values that earlier tests
  pin stay as they are. The comment on the duplex's SIL range is corrected
  (see above).

### Guarded superposition

*Implemented* (`patterns/superpose.py`). Topology is a parameter, selection is
a variable. For every actor, each component of each admissible pattern is
instantiated once, in a component slot, and every added node and channel has
a guard: the pattern choices under which it exists. The search then needs one
pattern gene per actor and a genome of fixed length, and the decoder activates
slots instead of rewriting the graph.

- **At SDF level.** A pattern is a decision about a function, not about one
  firing, so it is applied to the SDF actor. Pattern edges carry one token per
  firing at each end and fan-out copies keep the rates of the channel they
  copy, so a component fires as often as its owner and the superposed graph
  needs no new balance equations. Unfolding then wires copies of pattern
  channels by the same rule as every other channel.
- **Slots.** An actor's patterns share slots, but only between components of
  the same WCET type, first fit in catalogue order (SafeDSE's `slot_layout`).
  An actor gets, per WCET type, as many slots as its most demanding pattern
  needs. A checker is then never priced as a replica, and a voter never shares
  a slot with the replicas it votes on. A slot's actor type is its resolved
  WCET key (`checker_<owner>` with the owner's key).
- **Guards** are conjunctions of terms (actor, set of patterns). A slot or a
  pattern channel has one term, its owner's patterns that use it; an
  application channel has none, unless an explicit voter reroutes it.
- **Explicit voters.** With a folded voter the owner produces the pattern's
  output and the channels leaving it stand. With an explicit voter the voter
  produces it: each channel leaving the owner is copied to leave the voter,
  guarded by the owner's explicit-voter patterns, and the original keeps only
  the owner's folded-voter patterns. Leaving the original unguarded would let
  the output bypass the voter. A fan-out copy that feeds a downstream actor's
  pattern from such an owner then depends on both actors' choices: its guard
  has two terms (SafeDSE's second guard). Rerouted channels are created per
  voter node, not per voter role name as in SafeDSE, so two explicit-voter
  patterns whose voters lie in different slots cannot share a channel.
- **Placement relations** are recorded at SDF level, between the nodes that
  play the related roles, guarded by the pattern. They apply pairwise across
  firing copies: copy k of a component with copy k of its partner
  (`copy_placements`). The set-wise reading (no copy of the checker with any
  copy of the doer) is stronger and forbids safe interleavings. A placement
  relation whose `for` names a fault class outside the fault model is not
  recorded.
- **Multi-rate owners.** By the unfolding rule an edge with one initial token
  between owner and component connects copy k to copy k + 1 (mod the
  repetition count): the verdict of a checker's copy k reaches the owner's
  next firing, not the next iteration. Pairwise placement concerns copies k
  and k of the related nodes regardless.

The test compares the result with the MiniZinc instances that SafeDSE's front
end built from the same inputs: for nine instances (RASTA under three fault
models on four platforms, including the explicit-voter catalogue) the counts
of nodes, slots, guarded channels and placement relations are equal, and with
`SAFEDSE` set every admissible set, slot guard, guarded channel and placement
relation is equal. For random pattern choices, the active graph equals the
chosen patterns applied directly to the application graph, and is
consistent, connected and free of cycles without tokens.

### Admissible patterns

*Implemented.* A pattern may protect an actor when it achieves the actor's
required SIL, covers every fault class of the fault model, and can be placed
on the platform. Placeability is decided exactly, per actor and pattern: a
search for a placement of all roles on the platform's core slots such that
every role's core type can be certified to the actor's SIL and has a WCET
entry for the role's key, and the placement relations that apply hold
pairwise. Every role carries the actor's SIL, as in SafeDSE (`sil_offset` is
recorded, not used); this is conservative for the owner of a doer/checker.
Cores may be shared with other actors, so each actor is decided on its own.
The search is exhaustive up to symmetry (slots of one type in one used card
are interchangeable, and so are unused cards of one template); a test
compares it with a search without symmetry reduction on 450 cases.

SafeDSE checked `DIVERSE` groups by counting the core types certifiable to
the SIL and dropped unplaceable patterns, but stopped the whole build when a
`DIFFERENT` or `DIFFERENT_FCR` relation found fewer than two cores or cards;
its documentation states the dropping rule for all relations. SafeSADF applies
that rule to every reason a pattern cannot be placed: patterns are
alternatives, so one that does not fit is dropped with a note, and only an
actor left with no admissible pattern is an error, which names the excluded
patterns and the SILs reachable under the fault model. The exact check also
catches what pairwise counting misses: a relation over three members, which
needs three cores or cards, types capped below the SIL, and a component whose WCET key
has no entry on any core type that the SIL allows. Without it, such a pattern
would reach the decoder as a gene whose candidate cores are always empty. On
the SafeDSE instances above it drops nothing that SafeDSE kept.

### Names of pattern components

Node and channel names become names in the FSM-SADF model, which are
identifiers, and generated names use `__` as a separator
([SDF to HSDF unfolding](#sdf-to-hsdf-unfolding)). SafeDSE's names (`a~k`,
`PAT:a:p:e0`) are neither. SafeSADF names:

| Element | Name |
|---|---|
| component slot k of actor `a` | `a_c<k>` |
| edge i of pattern `p` of actor `a` | `a_p_e<i>` |
| copy of input channel `ch` to role `r` of pattern `p` of actor `a` | `a_p_in_ch_r` |
| channel `ch` rerouted to leave voter node `v` | `v_out_ch` |

Pattern ids and roles are identifiers without `__` that neither start nor end
with `_`. A generated name that equals a name of the application, or contains
`__`, is an error that names the element to rename, rather than a silent
renaming that would make names depend on the order of elements.

---

## Design

### What a design records

*Implemented* (`design.py`). A `Design` holds the decisions that the search
makes and the checker re-validates, and nothing else:

| Field | Content |
|---|---|
| `patterns` | per actor, the pattern that protects it and the pattern's variant; `none` for an unprotected actor, variant `default` for a catalogue record without variants |
| `cores` | per core slot in use, its operating mode, the SIL it is provisioned to, and whether it runs certified partitioning |
| `scenarios` | per health scenario, per core slot that the scenario uses, the static order of the nodes that fire there |
| `idle` | per core slot, the nodes bound to it that fire in no health scenario (optional, [Idle nodes](#idle-nodes)) |
| `problem` | the name of the problem the design was made for (optional) |

Bindings and static orders belong to health scenarios, because a failure
scenario may have a binding of its own: the slot of a node differs between the
scenarios of a lost unit and the others exactly when the node
[recovers](#recovery-bindings). The file needs no field for it. All application scenarios
share the binding of their health scenario, but each may have static orders of
its own ([Static orders per combination](#static-orders-per-combination)).
Core mode, provisioned SIL and partitioning are per design, not per
scenario: they describe hardware that is bought and certified once.

### Idle nodes

A component may fire in no health scenario. The usual case is a cold spare
whose primary shares a card with an unprotected actor of the application:
the loss of that card stops the application, so the takeover is never
reached. No static order holds such a node, and without a record of its slot
the design would be ambiguous. Its card would be missing among the fault
units when the design is composed again, and its core, card and development
would cost nothing, which a search would exploit.

A design therefore records these nodes with their slots in `idle`. They count
like every other node for the used slots, the costs, the memory, the
placement relations, the SILs and the fault units; they only have no
execution time and no place in an order. The pattern still demands them: it
earns its SIL by having the spare. The risk figure shows what such a design
is worth, because its chain stops at the loss of the shared card.

The field is left out when it is empty, so a design file without idle nodes
is the same as before the field existed. The checker verifies that an idle
node fires in no scenario of its own composition and that its core has a WCET
entry for it (record `idle`), and rejects idle nodes in a static design,
where every node fires. A component that is bound nowhere, neither in an
order nor as idle, is not an error of a design file: the checker composes the
design without it, as it did before.

### What is derived, not stored

A quantity that follows from the decisions is not stored. A stored copy could
disagree with its source, and then one of them would be wrong silently.

- **The binding** follows from the static orders: a node is bound to the slot
  whose order holds it (`Design.binding(scenario)`). SafeDSE's solutions
  store both a processor and a successor per node; with orders alone the two
  cannot disagree.
- **The platform** follows from the binding. The cores to buy are the slots
  in `cores`, which must be exactly the slots that some node is bound to. The
  cards to buy are the cards of those slots.
- **The implemented SIL of a node** follows from the provisioned SIL of its
  core and from partitioning
  ([Cost terms and SIL provisioning](#cost-terms-and-sil-provisioning)).
- **Execution times** come from the WCET table, for the core type, mode and
  role state of each node.
- **The scenario state machine** is the fault hypothesis, which follows from
  the patterns and the safety specification. It is not a decision.

The checker recomputes all of these
([Independent checker](#independent-checker)). The provisioned SIL is stored
although the decoder computes it by a rule. It records the decoder's choice
between promotion and partitioning, which the checker then verifies against
the required SILs.

### Names and slots

An actor or a node is named `<application>.<node>`, because applications are
separate graphs whose actors may share names (the same convention as in the
safety specification). A node is an actor's firing copy (`actor`, or
`actor__k` for an actor that fires several times per iteration) or a
component that a pattern adds ([names](#names-of-pattern-components)). Node names contain no `.`, so a name splits
at its last `.`. A core slot is an index into the platform's expanded slot
list (`Problem.platform.slots`), as in SafeDSE's solutions. Scenario names
are identifiers, because they become scenario names of the FSM-SADF model.

A design is validated for structure when it is built. Each node is bound at
most once per scenario, orders are not empty, every slot in an order has a
core entry and every core entry is used, SILs lie in 0 to 4, and a node
belongs to an application that has actors in the design. Whether the design
fits a problem is checked by the decoder, which builds it, and by the
checker, which reads it independently. The checks include that every actor is
present, slots and modes exist, the right nodes are active, and placement
relations and SIL limits hold.

### JSON form

The JSON form is the interface between the search, which writes it, and the
checker, which reads it with its own parser ([inputs.md](inputs.md#design-file)).
It names its format and version, so that a file from another version is
rejected rather than misread. Reading is strict: unknown and duplicate keys,
booleans in place of numbers and the reverse are errors.

The text is canonical: actors sorted by name, cores and orders sorted by
slot, scenarios by name, fixed indentation. The same design therefore always
gives the same text, and designs can be compared and versioned as files. The
tests check the round trip in both directions on 200 random designs: design
to text to design, and canonical text to design to text.

---

## Evaluation

### Static evaluation

*Implemented* (`evaluate/evaluator.py`, `Evaluator.evaluate`). A static design
has one health scenario. Its evaluation against a problem gives the period of
every application ([Periods of several applications](#periods-of-several-applications)),
the cost terms, the memory of every used core and the constraint violations.
The objectives are total cost and the worst period. Designs with several
health scenarios are rejected here; their timing is the
[per-mode timing](#per-mode-timing).

The nodes that fire follow from the pattern choice (the active graph of the
superposition, unfolded). The design must bind exactly these nodes. The
execution time of a node is the WCET table's entry for its key (an actor's
key, or a component's resolved key) on the core type and mode of its slot.

- **Errors and violations are kept apart.** A design that does not fit its
  problem raises `DesignMismatch`. Examples: an actor without a pattern
  choice, a node that fires but is not bound or one that is bound but does
  not fire, a slot or mode that does not exist, a binding that the WCET table
  forbids, a SIL above the core type's ceiling or below a node's
  requirement, partitioning that the core type does not offer, promotion that
  the safety specification forbids. The decoder guarantees all of these
  unless it reports a violation of its own
  ([Violations of the decoder](#violations-of-the-decoder)), so such a design
  is otherwise a bug to report, not a candidate to rank. A constraint
  that a well-formed design may break is a violation, with the amount by
  which the bound is exceeded: a period above the application's bound, or a
  core whose nodes need more memory than its type has. Constrained dominance
  then ranks infeasible designs by that amount ([Search](#search)).
- **Tolerance.** SDF3's periods carry six significant digits, so a period
  within `rel_tol` above its bound counts as meeting it. The checker decides
  the borderline cases on the exact period
  ([Independent checker](#independent-checker)).
- **Evaluation file.** `Evaluation.save` writes the figures (period per
  application, cost terms, memory per slot, execution time per node) as the
  evaluation file ([inputs.md](inputs.md#evaluation-file)), which the checker
  compares with its own.
- **Memory** is the sum of the state sizes of the nodes bound to a core,
  against the memory of its core type, as in SafeDSE. A component slot has
  its owner's state size (superposition copies it). A core type whose modes declare different memory
  sizes has the largest ([Platform and fault containment](#platform-and-fault-containment)).
- **Reference.** `tests/test_static_optima.py` evaluates three total-cost
  optima of SafeDSE, which SafeDSE's verifier accepted (`tests/designs/`):
  RASTA under both fault classes on three core types, under random hardware
  faults without isolation, and with the explicit-voter catalogue on four
  core types. The exact periods are 1130, 1079 and 1185, SafeDSE's periods.
  Hardware, development, partitioning, pattern, total and promotion cost are
  equal to SafeDSE's in each case.

### Per-mode timing

*Implemented* (`evaluate/timing.py`, `mode_timing`). A design with health
scenarios is checked against its composition, and then analysed:

- **Checks.** These raise `DesignMismatch`. The design must name exactly the
  composed scenarios, and each scenario must bind exactly the copies that
  fire in it. Every copy needs a WCET entry for its key in that scenario on
  the core type and mode of its slot (a cold spare in the takeover
  scenario fires with `takeover_<owner>`). The core configurations must
  exist, as in the static case.
- **Models.** Applications that share a core slot in any health scenario
  form a group ([Periods of several applications](#periods-of-several-applications)).
  Each group's model has the scenarios in which some node of the group fires.
  Its state machine is the composed one, restricted to those scenarios
  (`bag.group_models`). A transition into a scenario without the group ends
  the group's sequence there, because its applications have stopped; a
  scenario that then has no successor is removed too, because no infinite
  sequence of the group passes through it.
- **Figures.** For each group: the guaranteed throughput over every sequence
  that its state machine allows, and the period of every scenario when it
  repeats on its own ([Period of a scenario](#period-of-a-scenario)). An
  application's period in a health mode is its group's period in that mode:
  the period of the mode's scenario, or the guaranteed period of the region
  of its scenarios ([Applications with scenarios](#applications-with-scenarios)).
- **Bounds per mode.** Every scenario except the takeovers is compared with
  the bound of the service that the application delivers in it. `period`
  bounds the nominal and the operational service. `degraded_period` and
  `fail_safe_period` bound the other two, and without them `period` does.
  A violation is `period` in the nominal mode, as in the static case, and
  `mode_period` with subject `<application> in <mode>` in the others; the
  amount and the tolerance are those of the static evaluation. A takeover
  lasts one iteration: its effect is on latency, which is compared with the
  process safety time ([Takeover latency](#takeover-latency)), not on the
  period.
- **Takeover latency.** For every application of the group that runs after
  the loss of a unit, the bound on the lateness of the first correct output
  after the loss ([Takeover latency](#takeover-latency)), as
  `ModeTiming.latencies`, and the violation `latency` where it exceeds the process safety time.
  `mode_timing(..., latency=False)` leaves it out.

`operational` shares the nominal bound because the outcome claims full
service after the fault. A degraded or fail-safe service may run at a slower
rate, which the specification states per application, or it takes the
nominal bound when it states none.

`ModeTiming.period(app)` is the group's guaranteed period. It includes
scenarios of the group in which the application itself has stopped, so for an
application that shares cores with others it can be pessimistic; the bounds
are therefore checked per mode. The costs and the memory of a modal design come
from [Analysis of a design](#analysis-of-a-design).

### Analysis of a design

*Implemented* (`evaluate/analysis.py`, `safesadf analyse`;
[usage.md](usage.md#analysing-a-design)). `analyse(problem, design)` gives
everything known about one design: the timing above, the takeover latency,
the cost terms, the memory per slot and the risk figure. The costs and the
memory are those of the nodes it binds, [idle](#idle-nodes) ones included,
priced as in the static case; nodes with a recovery slot are treated
[below](#costs-and-memory-of-a-recovery):

- A node's development cost takes the largest baseline over the graphs that
  hold it, and a slot's memory the largest state size of each node, because
  an actor of an application with scenarios may have a type and a state per
  scenario, and the node has to be developed and stored for the most
  demanding one.
- Without a cost model the costs are not computed (`None`); timing and risk
  are.

The evaluation file of a modal design adds `mode_periods` (per application
and health mode) and `latency` (per application and fault unit) to the
static keys, and `risk` when the risk figure was computed
([inputs.md](inputs.md#evaluation-file)); its `period` is the group's
guaranteed period. The checker recomputes all of them
([Independent checker](#independent-checker)).

### Costs and memory of a recovery

*Implemented* (`evaluate/analysis.py`, `evaluate/cost.py`). A node that
recovers has two slots, one before and one after the fault:

- **Hardware.** Both cores are bought, also one that is used only after a
  loss. Otherwise a design could rely on a card that it does not pay for.
- **Memory.** The node's state is reserved on both cores. The recovery core
  must have room when the fault comes, and the reservation is static, as
  everything else in the design.
- **SIL.** Each core is provisioned for its own nodes and for the nodes that
  recover on it. Rule 2 holds after a fault as well.
- **Development.** The node is one piece of software, developed once, to the
  higher of the two SILs that its cores implement it at.

The decoder chooses promotion or partitioning per core
([Cost terms and SIL provisioning](#cost-terms-and-sil-provisioning)). For a
node on two cores the two choices interact: partitioning one core saves
nothing if the other one promotes the node anyway. The decoder does not look
for the best combination, so its choice can cost more than necessary. The price
it reports is right for the choice it made, and the checker verifies it.

### Risk figure

*Implemented* (`evaluate/risk.py`, `risk`). The risk figure says how often a
design fails dangerously. It depends on the mapping in two ways. The binding
decides which nodes one hardware failure takes together (the fault units).
The binding, the static orders and the core modes decide the takeover
latency, and a takeover that misses the process safety time counts as a
dangerous failure.

- **Metric.** IEC 61508's average frequency of a dangerous failure (PFH)
  over a mission time T: PFH = F(T)/T, where F(T) is the probability that
  the application has reached its unsafe state by T (IEC 61508-6:2010,
  B.2.3.2 and B.5.2.2). PFH is the measure of the continuous and
  high-demand modes and can be compared with the SIL bands of
  IEC 61508-1. For a fixed T it ranks designs as F(T) does, the probability
  of unsafe failure that Armoush uses (thesis, Sec. 4.5.2). `AppRisk`
  reports F(T) as `unsafe` and the probability of the safe state at T as
  `safe`. A design's figure is the sum over its applications (over the
  safety-related ones, if some are declared not to be:
  [Safety-related outputs](#safety-related-outputs)). By the union
  bound it is an upper bound on the frequency of a dangerous failure of any
  of them, and close to it when failures are rare.
- **Time scale.** Hardware fails on a scale of hours; an iteration takes
  microseconds to milliseconds. At the scale of hours a takeover is
  instantaneous. The health modes of the composition become states of a
  continuous-time Markov chain, and the takeover is part of a transition:
  its latency decides where the transition goes.
- **States.** There is one chain per application, IEC's reliability Markov
  graph with absorbing states (B.5.2.2), with at most 3 + 2·|units| states:

  | State | Meaning |
  |---|---|
  | `nominal` | every unit works |
  | `post_<u>` | unit u was lost, the loss was detected, and the application kept its function (operational or degraded service in the composed `post_<u>`) |
  | `latent_<u>` | unit u failed undetected, and the failure does not reach the output |
  | `safe` | the application stopped (loss reaction `fail_safe`) or runs in its fail-safe mode |
  | `unsafe` | a dangerous failure; absorbing |

- **First failure.** A unit u fails at the rate λ_u of the platform. A
  failure is detected with the probability c (`coverage`).
  - *Detected* (rate c·λ_u). If the application's latency on u exceeds its
    process safety time (the violation `latency` of
    [Per-mode timing](#per-mode-timing)), the chain goes to `unsafe`. This
    includes an application that loses nothing on u but is delayed by a
    takeover on a shared core
    ([Takeover latency](#takeover-latency)), and a switch to the fail-safe
    mode that comes too late (IEC 61508-6, B.3.1: the safe state must be
    reached within the process safety time). Otherwise the chain goes to
    `safe` if the application stops or switches to its fail-safe mode, and
    to `post_<u>` if it has a node on u, or one that would recover on u.
    Otherwise nothing changes.
  - *Undetected* (rate (1 − c)·λ_u), when u holds a node of the
    application or would take one over in a recovery. If a node on u fires in
    nominal operation and drives the output, the chain goes to `unsafe`,
    because the wrong result reaches the output. Otherwise it goes to
    `latent_<u>`.
- **Driving the output.** A node drives the output if it is an actor
  without a pattern, the role that produces its pattern's output
  (`output_from`: a detector, a voter or the owner), or the owner of a
  pattern that does not mask a faulty channel (`failure_mode` other than
  `masking`). The duplex's detector forwards the primary's result, so an
  undetected wrong result of the primary passes it; a doer/checker pair
  fails active. Spares, checkers, outvoted channels and nodes that do not
  fire are latent. The rule reads `output_from` and `failure_mode`, which
  the records already state, so the catalogue needs no new field.
- **Second failure.** From `post_<u>` and `latent_<u>`, a failure of any
  other unit that holds a node firing in that state goes to `safe` when it
  is detected and to `unsafe` when it is not. After a recovery, the nodes are
  where the recovery put them. Under the single-fault
  hypothesis no reaction covers a second loss. This is also the convention
  of IEC's formulas: only an undetected failure of the remaining channel is
  dangerous (B.3.3.2.2). It is optimistic where the reaction would switch
  to a channel with a latent failure. An example is a hot duplex whose
  spare failed silently, followed by a detected loss of the primary. That
  case is of second order, about (1 − c)·c·λ²·T²/2. The option `failed_spare`
  counts it as dangerous ([Risk figure options](#risk-figure-options)).
- **Common cause.** Common-cause failures follow the β-factor model
  (IEC 61508-6, Annex D).
  - *Groups.* For every actor with at least two identical channels (the
    owner and the roles whose WCET key is `<owner>`), the units that hold
    them form a group, if there are at least two such units. Groups that
    share a unit are merged.
  - *Rates.* Every unit of a group keeps (1 − β)·(1 − c)·λ_u and
    (1 − β_D)·c·λ_u as its own rates. The group adds an event at
    β·(1 − c)·λ_max to `unsafe` and at β_D·c·λ_max to `safe`. λ_max is the
    largest rate of the group's units, IEC's convention for unequal
    channels.
  - *Which states.* The event applies in every state in which the group
    still holds a node of the application that fires. That includes an
    application that only shares a card with the channels: a conservative
    reading.
  - *Not grouped.* Diverse versions (`alternate_<owner>`), checkers,
    detectors and voters run other programs, so they are not grouped.
- **Repair and proof tests.** Both are optional.
  - *Repair.* With `repair_time` (MTTR), `post_<u>` and `safe` return to
    `nominal` at 1/MTTR.
  - *Proof tests.* With `proof_test_interval` (T1), every multiple of T1
    moves each `latent_<u>` to `post_<u>`, or to `safe` if the application
    does not survive u. This is IEC's multiphase Markov model: a linking
    matrix at each test (B.5.2.1, Figures B.24 and B.29). IEC's mean repair
    time after a test is taken equal to MTTR, as in Tables B.10 to B.13.
    The switch after a proof test is a planned repair, not a takeover under
    demand, so the process safety time does not apply to it.
  - *Without either.* The figure is the mission-time unreliability of
    B.2.3.2.
- **Computation.** The transient distribution at T is
  p(0)·(e^{Q·T1}·L)^k·e^{Q·r}, with T = k·T1 + r, the generator Q and the
  linking matrix L, computed with `scipy.linalg.expm`. The chains are small,
  so one figure takes milliseconds: the 288 points of one architecture in
  the test below take 0.2 s. The checker recomputes the figure by another
  method, uniformisation in decimal arithmetic
  ([Independent checker](#independent-checker)).
- **Inputs.** The rates come from the platform: `failure_rate` per card
  template for `fcr` units, and per core type for `core` units and for the
  flat dialect. The parameters come from the `<risk>` element of the safety
  specification ([inputs.md](inputs.md#risk-parameters)). Fault unit `node`
  is refused: the loss of one software channel models a systematic fault,
  which a rate per hour does not describe. A missing rate or a missing
  `<risk>` is an `InputError` that names the element.

**Validation** (`tests/test_risk.py`).

- *IEC closed forms.* The chain is compared with IEC 61508-6:2010 B.3.3.2.2
  (1oo2) and B.3.3.2.5 (2oo3), with the channel down time t_CE of
  B.3.3.2.1.
  - *The closed forms.* They reproduce all 144 entries of Table B.10 for
    1oo2 and 2oo3 to the table's two digits.
  - *The designs.* 2oo3 is the library's triple modular redundancy. 1oo2 is
    a record defined in the test only: two identical channels and a voter
    that masks a faulty one (Figure B.6). The library's duplex is not a
    1oo2 group, because its detector forwards the primary's result.
  - *The grid.* The grid is that of Tables B.10 to B.13: λ_D from 0.5E-07
    to 2.5E-05 per hour (six values), DC 0, 60, 90 and 99 %, β 2, 10 and
    20 % with β_D = β/2, and T1 = 730, 2190, 4380 and 8760 h, with
    MTTR = 8 h. That makes 288 points per architecture.
  - *The setting.* The mission time is one proof-test interval. The card
    with the source, the sink and the voter does not fail, because IEC's
    group holds only the channels.

  | | 1oo2 | 2oo3 |
  |---|---|---|
  | λ_D·T1 ≤ 0.01 (180 points): largest deviation | 0.38 % | 0.96 % |
  | all 288 points: largest excess over the closed form | 2.8E-07 (relative) | 6.8E-07 |
  | λ_D = 2.5E-05, T1 = 8760 h: chain below the closed form by | 17.8 % | 29.0 % |

  The closed forms are first-order approximations for rare events, which
  B.3.1 states for PFH < 1E-05. Where λ_D·T1 is not small they overestimate.
  The test therefore states two tolerances: 2 % where λ_D·T1 ≤ 0.01, and,
  everywhere, the closed form as an upper bound. Over ten proof-test
  intervals the multiphase chain stays within 2 % of the closed form.
- *Exact forms without repair.* Each agrees within a relative 1E-09:
  - 1oo1: (1 − c)·(1 − e^{−λT});
  - TMR: 1 − (3R² − 2R³) with R = e^{−λT} (Armoush, eq. 7.19), of which the
    fraction 1 − c is dangerous;
  - a 1oo2 group with common cause: 1 − e^{−βλT}·(1 − (1 − e^{−(1−β)λT})²)
    (IEC 61508-6, Figure B.31).
- *The mapping.* The example is the cold duplex standby of `data/risk`,
  with illustrative rates. With its spare's core in mode `default`, the
  takeover latency is 43, within the process safety time of 50, and the
  PFH is 5.37E-07 per hour (ten years, yearly proof tests, 8 h
  restoration). With the core in mode `slow`, the latency is 78 and the PFH
  is 4.05E-06. Units, rates and coverage are the same; only the detected
  loss of the primary's card changes from `post_f1` to `unsafe`.

**Not modelled.**

- *Coverage.* A coverage belongs to a unit, not to a pattern: a checker that
  raises the coverage of its doer is open.
- *Failures.* Failures are permanent losses of hardware. Per-execution
  failures (the transient error that a recovery block's acceptance test
  rejects) and systematic faults are outside the chain.
- *Separate chains.* The chains of the applications are separate. The loss
  of a unit that another application uses changes this application's chain
  only through the latency, not through its later states.
- *Use.* The figure is part of `safesadf analyse` and its evaluation file,
  and the checker recomputes it. It can be an objective of the search
  ([Algorithm and objectives](#algorithm-and-objectives)); the static
  evaluator does not compute it. It is not compared with SIL
  bands.

### Risk figure options

*Implemented* (`evaluate/risk.py`, `risk_chain`, `service_measure`). The rules
of [Risk figure](#risk-figure) have one coverage, treat a spare that is off
like one that runs, assume that every takeover starts and every proof test
finds every failure, and count every stop as safe. The options replace these
assumptions one by one. Each has a default that leaves the figure as it is
without it, to the last digit. The inputs are listed in
[inputs.md](inputs.md#options-of-the-risk-figure).

- **Dormancy** (`dormancy` α, default 1). A unit is dormant in a health mode
  when no node of any application fires on it there. A dormant unit fails at
  α·λ_u. This is the dormancy factor of standby redundancy: α = 1 is a hot
  spare, α = 0 a spare that cannot fail before it is used. Three points:
  - A warm spare fires (its idle state is an execution with a WCET key of its
    own), so it is not dormant. One factor cannot describe both the cold and
    the warm arrangement.
  - Dormancy ends with the takeover: in `post_<u>` the spare fires and fails
    at λ_u.
  - The failed unit itself counts with λ_u where a common-cause rate takes
    the largest rate of its group.
- **Failed start** (`startup_failure` q, default 0). A detected loss starts a
  reaction. With n nodes that must start, the reaction succeeds with
  probability (1 − q)^n. Otherwise the chain goes to `unsafe`: no correct
  output follows the loss, and no further reaction exists whose latency
  could be compared with the process safety time. The n nodes are those of
  the application that
  - fire after the loss and did not fire before (a cold spare),
  - take another WCET key in the takeover iteration than before (a warm spare
    that restores its state), or
  - move to another core in a [recovery](#recovery-bindings).

  A spare or a channel that has run all along starts nothing (n = 0), and the
  cold dual 2-of-2 pair starts two channels. The switch after a proof test is
  planned; it does not fail. One q holds for all patterns.
- **Coverage per unit** (`coverage` on a card template or a core type;
  `dormant_coverage`). A unit's own coverage replaces the one of `<risk>`.
  `dormant_coverage` replaces both while the unit is dormant: on a unit where
  nothing runs, there is no output to compare. The common-cause rates of a
  group become the largest β·(1 − c_u)·λ_u and the largest β_D·c_u·λ_u of its
  units, which may be different units.
- **Coverage of the proof test** (`proof_test_coverage` θ, default 1). A
  proof test finds the fraction θ of the undetected failures. The others
  "remain for the life of the equipment" (IEC 61508-6, B.3.2.5). It is a
  property of the failure, not of the test: with probability 1 − θ, an
  undetected failure of u leads to the state `hidden_<u>` instead of
  `latent_<u>`. It behaves like `latent_<u>`, but no test empties it. The
  other reading, a chance θ at every test, would find nearly every failure
  after a few tests, which is optimistic.
- **Takeover onto a failed spare** (`failed_spare`, default `safe`). When a
  unit has failed silently and another one is then lost, the chain goes to
  `safe` ([Second failure](#risk-figure)). With `unsafe`, it goes to `unsafe`
  if the reaction relies on the failed unit: an actor that loses a role with
  the second unit has a node that fires on the failed one after the loss, and
  its pattern does not mask a faulty channel. Two channels of a majority that
  remain are compared, so the wrong one is noticed; that case stays `safe`.
  It is the certain case of a failed start.
- **Applications without a safe state** (`<application safe_state="false">`).
  An aircraft in flight is not safe when its controller stops. For such an
  application every detected loss that ends its function, and the switch to a
  fail-safe mode, leads to `unsafe`: first and second failures and common
  causes alike. Only the stop that follows a proof test stays `safe`, because
  it is planned.
- **Service** (`service`, default off). `safe` hides a cost: a design that
  stops at every failure has a low PFH and is of little use. The service
  measure states it per application, over the mission time:
  - `operational`, the expected fraction of the mission at full function: the
    time in `nominal`, `latent_<u>`, `hidden_<u>` and those `post_<u>` whose
    service is not degraded;
  - `degraded`, the expected fraction at degraded service;
  - `stop_rate`, the expected number of safe stops per hour. A stop that a
    proof test plans is not counted.

  It is off by default so that evaluation files without it stay as they are.
  It is not an objective of the search. The evaluator integrates the
  transient distribution with a matrix exponential of twice the size, per
  proof-test interval.

**What they do** to the cold duplex of `data/risk` (illustrative inputs,
PFH per hour, one option at a time):

| Option | with a safe state | without |
|---|---|---|
| none | 5.369E-07 | 4.364E-06 |
| `dormancy="0.1"` | 5.370E-07 | 1.398E-06 |
| `dormancy="0"` | 5.370E-07 | 9.987E-07 |
| `dormant_coverage="0.6"` | 5.652E-07 | 3.415E-06 |
| `startup_failure="0.01"` | 5.792E-07 | 4.392E-06 |
| `startup_failure="0.1"` | 9.524E-07 | 4.634E-06 |
| `proof_test_coverage="0.9"` | 5.369E-07 | 4.364E-06 |
| `failed_spare="unsafe"` | 5.459E-07 | 4.364E-06 |

- *Dormancy matters only without a safe state.* With one, the loss of the
  spare is a safe stop, and a stop costs nothing in PFH. The figure cannot
  credit a cold spare there, whatever α is.
- *The proof-test coverage needs a second channel that counts.* In the cold
  duplex a spare that failed silently leads to a safe stop in any case. For
  the triple modular redundancy on the same cards, the PFH rises from
  6.602E-08 to 7.008E-08 with θ = 0.9 and to 1.056E-07 with θ = 0, the value
  without proof tests.

**Validation** (`tests/test_risk_extensions.py`). Each closed form below is
met by the evaluator within a relative 1E-09 and by the checker within 1E-12:

- *Standby pair* (dormancy, failed start, `dormant_coverage`):
  F(T) = 1 − e^{−λT}·[1 + (1 − q)·(1 − e^{−αλT})/α], the hot pair for α = 1
  and the textbook cold standby 1 − e^{−λT}·(1 + λT) in the limit α → 0,
  q = 0.
- *Series system* (coverage per unit):
  F(T) = (Σ (1 − c_u)·λ_u / Λ)·(1 − e^{−ΛT}) with Λ = Σ λ_u.
- *Imperfect proof test:* the cold duplex with undetected failures only,
  F(K·T1) = Σ_{k<K} e^{−λ₁kT1}·(1 − e^{−λ₁T1})·[1 − θ·(1 − e^{−λ₂kT1})].
  Besides, a 1oo2 group agrees within 2 % with IEC's first-order PFH formula
  (B.3.3.2.2) with the channel down time of B.3.2.5, for rare failures.
- *No safe state:* 1 − e^{−λT} for one channel and 1 − (3R² − 2R³) for triple
  modular redundancy, whatever the coverage.
- *Service:* a repairable unit is up for the fraction
  μ/(λ+μ) + λ·(1 − e^{−(λ+μ)T})/((λ+μ)²·T) of the mission and stops λ times
  that often per hour. Without repair, `stop_rate` is P(safe)/T.

### Safety-related outputs

*Implemented* (`Problem.output_actors`, `Problem.safety_actors`,
`patterns/modes.py`, `evaluate/risk.py`). By default the output of an
application is that of its sinks, and every actor counts: a wrong or late
value anywhere is dangerous. Many graphs also hold actors that only record or
share data. `<application outputs="...">` names the actors whose output is
safety-related, and `<application safety_related="false">` an application that
has no safety function. The inputs are listed in
[inputs.md](inputs.md#options-of-the-risk-figure).

With declared outputs:

- **Output.** The application's output is that of the declared actors, in
  each scenario of the application those that its graph has. A declared actor
  need not be a sink.
- **Actors that count.** An output depends on the actors from which channels
  lead to it, in any scenario of the application. Channels with initial
  tokens count too: a wrong value arrives an iteration later. All roles of
  such an actor's pattern count with it.
- **Takeover latency.** It is measured at the declared outputs, and the
  iteration of the fault loses its output only through an affected actor that
  counts ([Takeover latency](#takeover-latency)).
- **Risk figure.** Undetected failures, failures in a later state, nodes that
  must start and common causes are taken over the nodes that count. A
  detected loss that leaves a declared output without a producer, in a
  scenario of the application in which it is due, leads to `unsafe`: the
  application goes on without an output that is safety-related.
- **What stays.** The loss reactions do. A detected loss of an actor that
  does not count, but whose reaction is `fail_safe`, still stops the
  application, also as a second failure or by a common cause. That is
  dangerous when the application has no safe state. State `drop` for an actor
  whose loss is tolerated. The service is degraded after a loss that drops
  actors, as before.

An application that is not safety-related keeps its figure, marked in the
report and the evaluation file, and the design's sum leaves it out. The loss
of such an application's actors can still delay the others; that is part of
their latency. At least one application must be safety-related.

**What it does** to the design of `data/case_study`, in which Stab holds the
aircraft and Log and Shar, which are dropped with card 2, record and share
data (illustrative rates; the declaration is an assumption of this example,
not part of the case study):

| Declaration for `uav` | latency on loss of card 2 | PFH of `uav` |
|---|---|---|
| none: Shar in `lo`, Stab in `hi` | 90 | 5.390E-07 |
| `outputs="Stab"` | 45 | 6.602E-08 |
| `outputs="Stab Shar"` | 90 | 4.041E-06 |

- With Stab alone, the loss of card 2 costs no output, and a wrong value of
  Log or Shar is harmless. The figure is that of the triple modular
  redundancy that Avoid and Stab use, and its card for input and output. The
  90 of the first row bounds nothing
  ([Takeover latency](#takeover-latency)); the 45 of the second is a bound,
  because Stab has an output in both scenarios.
- With Shar as well, the loss of card 2 silences a safety-related output in
  `lo`, which is dangerous however fast the takeover is.
- With `safety_related="false"` for `video` in addition to `outputs="Stab"`,
  the design's sum falls from 5.552E-07 to 6.602E-08.

**Validation** (`tests/test_safety_outputs.py`), for the evaluator within a
relative 1E-09 and for the checker within 1E-12:

- The case study with `outputs="Stab"`, without a safe state and with a card
  for input and output that does not fail, is a triple modular redundancy:
  1 − (3R² − 2R³), whatever the coverage.
- With every failure detected, it spends the fraction
  (1 − e^{−2λT})/(2λT) − (1 − e^{−3λT})/(3λT) of the mission at degraded
  service, after the loss of card 2.
- A chain Src, P, K on a card each, with P as output, fails dangerously with
  the probability (1 − c)·(λ₀ + λ₁)/Λ·(1 − e^{−ΛT}), Λ = λ₀ + λ₁ + c·λ₂: only a
  detected failure of K's card, which stops the chain, plays a part.

### Cost terms and SIL provisioning

*Implemented* (`evaluate/cost.py`). The terms are SafeDSE's, so that costs
can be compared between the two tools:

| Term | Value |
|---|---|
| hardware | price of every card that holds a used core slot, plus the price of every used core in its mode |
| development | `baseline × multiplier[implemented SIL]` summed over the nodes that fire, divided by 100 |
| partitioning | partitioning cost of the core type of every partitioned core |
| patterns | recurring cost of the pattern chosen for every actor |
| total | hardware + development + partitioning + patterns |
| promotion | `baseline × (multiplier[implemented] − multiplier[required])` summed and divided by 100; part of development, reported on its own |

- **Division by 100 once, on the total.** Multipliers are percentages so that
  the inputs stay integral. SafeDSE divides the sum, and dividing per node
  would differ by up to one unit per node, enough to break equality with its
  results.
- **Baseline** is the cost model's development cost of the node's task type:
  the actor's type, or a component's resolved WCET key, as in SafeDSE.
- **Promotion is reported separately** because it is the quantity the
  consolidation trade-off is about: buy another core and keep low-SIL
  software cheap, or share a core and develop it to a SIL it does not need.
- **`dev_cost_multiplier` is not priced.** SafeDSE records the per-component
  multipliers of the catalogue but does not price them, and the reference
  optima depend on that. Every node is priced at its baseline.
- **No cost model, no evaluation.** Without a cost model development cannot
  be priced, and a total without it would look like a cost; evaluation then
  raises an error that names the missing key.

The SIL of a node follows Koopman's rule 2: software that shares a processor
without a certified isolation argument is developed to the highest SIL on that
processor. On a core without partitioning a node is implemented at the core's
provisioned SIL; on a partitioned core at its own required SIL, the cheapest
SIL that partitioning allows. The provisioned SIL must lie between the
highest SIL required on the core and the core type's ceiling.

`provision` (`decode/provision.py`) makes the choice that the decoder takes
per core ([Provisioning, platform and static orders](#provisioning-platform-and-static-orders)).
It lives with the decoder because the evaluator only prices a choice. The provisioned
SIL is the highest SIL required on the core, because a higher one only adds
cost. When the core hosts nodes of different SILs, it is partitioned if its
type offers partitioning and partitioning costs less than promoting the
lower-SIL nodes. On a tie it is not partitioned: the cost is equal, and an
unpartitioned core needs no isolation argument. The comparison is made before
the division by 100, so that rounding cannot decide it. When the safety
specification forbids promotion, a core with mixed SILs must be partitioned,
and a type without partitioning cannot host such nodes together.

A design may provision a core above what its nodes require. The evaluator
accepts and prices this: it is wasteful but not unsafe, and the decoder never
produces it. (SafeDSE's model instead pins the provisioned SIL to the highest
implemented SIL, so that its solver cannot raise it for nothing.)

---

## Genome and decoder

*Implemented* (`decode/`). The search varies a genome of fixed length; the
decoder turns every genome within bounds into a `Design` in which placement
relations, SIL limits, WCET entries and deadlock-free static orders hold by
construction, as far as the rules can be kept; when they cannot, it reports
what it broke ([Violations of the decoder](#violations-of-the-decoder)). Modulo
repair is not used: it reassigns actors arbitrarily and destroys what
crossover inherited.

### Genome

| Block | Genes | Decoding |
|---|---|---|
| `pattern` | one per actor with more than one allele: an admissible pattern with one of its variants ([Variants of a pattern](#variants-of-a-pattern)) | the actor's pattern and variant, from its alleles in catalogue order, then in the order of the variants |
| `binding` | one per node of the unfolded superposed graph: every firing copy of every actor and every component slot, active or not | the node's core slot, from the candidates the decoder offers when it places the node ([Placement](#placement)) |
| `priority` | one per node, in the same order | the rank of the node in list scheduling: the lower key goes first |
| `mode` | one per core slot whose type has more than one operating mode | the mode of that slot |
| `recovery` | one per node, in the same order, whose actor has the loss reaction `recover`; none with the [fixed rule](#fixed-recovery-rule) | the core slot on which the node continues after the loss of its own ([Recovery genes](#recovery-genes)) |

- **Random keys.** Every gene is a real number in [0, 1]. A gene `k` that
  picks from a list of `n` entries takes entry `⌊k·n⌋`, and the last one for
  `k = 1` (`key_index`). The list a binding gene picks from depends on the
  nodes placed before it, so its length changes from genome to genome. An
  integer gene over a fixed range would then need modulo, which is ruled
  out, or scaling, which is this rule with fewer values. A key keeps its
  relative position when its list grows or shrinks by an entry. The genome
  is one real vector, so pymoo's real-valued operators apply unchanged, and
  the bounds are 0 and 1 for every gene (`Layout.lower`, `Layout.upper`).
- **Genes only where there is a choice.** An actor with a single
  allele and a core type with a single mode get no gene: such a gene could
  take only one value and would only absorb mutations. Binding and priority
  genes exist for every node, including component slots of patterns that are
  not chosen, so that the length is fixed; the genes of nodes that do not
  fire are not read.
- **Layout.** The blocks follow each other in the order of the table
  (`Layout.blocks`), and every gene has a name (`pattern[c_rasta.frontEnd]`,
  `binding[c_rasta.frontEnd_c0]`, `priority[...]`, `mode[12]`) for result files.

### Genome of an application with scenarios

An application with scenarios of its own
([Applications with scenarios](#applications-with-scenarios)) has one set of
genes for all its scenarios:

- **Pattern.** One gene per actor, whatever the number of scenario graphs that
  hold it. Its alleles are the variants for which *one* placement serves every
  scenario. A pattern can be admissible in each scenario and still have no such
  placement, for example a spare that has WCET entries on one core type in one
  scenario and only on another type in the next. The variant is then left out
  and noted in `Layout.notes`.
- **Binding and priority.** One gene each per node of the union of the unfolded
  scenario graphs. Copy `k` of an actor is the same node in every scenario in
  which the actor fires more than `k` times, so the copies run up to the
  largest number of firings over the scenarios. A node's candidates have WCET
  entries for its keys in all the scenarios that have it, and meet the
  placement relations of all of them. SDF3's `mp3decoder` has scenarios of 405
  to 793 copies and a union of 1661.

This follows from the shared binding
([Bindings per scenario](#bindings-per-scenario)). Genes per scenario would let
a copy change its core at every iteration, which the binding rule and the
checker forbid, and would give `mp3decoder` 3169 binding genes instead of 1661.
One gene per actor would be shorter still, but the copies of a data-parallel
actor could no longer be spread over cores, which SDF applications allow.

### Static orders per combination

The dependencies differ between the scenario graphs, and two scenarios may
order the same nodes in opposite ways. In `mp3decoder`, `AntiAliasLeft`
precedes `Sync2` in scenario `m` and follows it in `ll` and `ls`. No order over
the union of the graphs respects both, so one base order for all scenarios does
not exist in general.

List scheduling therefore runs once per *combination* of application scenarios
(one scenario of every application that has its own) that the health scenarios
contain, over the nodes and dependencies of the graphs of that combination. All
runs read the same priority genes. The orders of a combination are then
restricted per health mode, as before. Every graph is acyclic on its own, which
the decoder checks when it is built, so no order can deadlock. A core may
change its order at every iteration; it needs one schedule table per combined
scenario, which the design file holds anyway, and it switches tables at the
iteration boundary at which the scenario changes. A problem with SDF
applications only has one combination, and its designs are unchanged.

The price is that scenarios cannot be tuned separately: a priority that suits
one scenario also ranks the node in the others. Priority genes per scenario
would remove this, but would nearly double the block for `mp3decoder` and would
dilute the effect of a mutation.

### Variants of a pattern

The variants of a pattern (hot, warm and cold standby) are alleles of the
pattern gene, beside the other patterns: the gene picks from one flat list of
(pattern, variant) pairs. A second gene for the variant would have a list
whose length depends on the first, and would do nothing under a pattern
without variants. The consequence is that a pattern with three variants
takes three shares of a uniformly drawn key. The variants of a pattern have
the same components, so a mutation between them keeps the binding. For a
catalogue without modes every pattern has the one variant `default`, and the
genome is what it was before variants existed.

A component's WCET key may depend on its state: a warm spare idles with one
key, takes over with another and runs with a third. A core can host it only
if the table has an entry, in the core's mode, for *every* key that the
component uses in the nominal mode of the variant and in the takeover and
post-fault modes of its reactions, and for its own key
(`patterns.superpose.mode_keys`). The rule is conservative: under a given
binding some of these states may never be reached. It makes a node's
candidates independent of the nodes placed after it, which the decoder
needs. A variant whose components cannot all be placed under this rule is no
allele and is noted in `Layout.notes`; an actor left without an allele is
an input error.

### Placement

The firing nodes are placed one at a time, in a fixed order: applications in
problem order, actors in the order of the application file, and for each
firing copy `k` of an actor, its copy `k` followed by copy `k` of each of its
component slots. The nodes of one actor copy form a *group*. Placement
relations hold between copy `k` of related nodes
([Guarded superposition](#guarded-superposition)), so every relation joins two
nodes of one group, and related nodes are placed one after the other. The
order is fixed rather than taken from the priority genes, so that changing
the schedule does not change the binding.

The *candidates* of a node are the core slots, in slot order, that meet all
of the following:

- the slot's core type can be certified to the SIL the node's actor requires;
- the WCET table has an entry for the node's key, and for every key it takes
  in a mode of the chosen variant ([Variants of a pattern](#variants-of-a-pattern)),
  in every application scenario that has the node,
  on the slot's core type in the slot's mode (the mode gene of the slot decides the mode before any node
  is placed);
- the placement relations with the partners placed before hold;
- when the safety specification forbids promotion, the slot hosts only nodes
  of the node's SIL or its type offers partitioning.

**Lookahead.** A candidate is kept only if the later members of the node's
group can still be placed after it (a depth-first search over the slots, for
at most the few members of one pattern). Without it, the owner of
`same_cpu_doer_checker` could take a core on which its checker, which must
share that core, has no WCET entry, and the checker would be left with no
candidate. If no candidate lets the group be completed, the lookahead is not
applied, and the member that cannot be placed is reported
([Violations of the decoder](#violations-of-the-decoder)). The relations
inside a group are the only ones, so with promotion allowed the lookahead
guarantees that every node has a candidate whenever the pattern can be
placed at all with the decoded modes.

### Recovery genes

*Implemented* (`Decoder._recover`). After the placement, the decoder goes
through the fault units of the binding in index order. For each unit it places
the nodes that the loss moves ([Recovery bindings](#recovery-bindings)), group
by group in layout order, by the rules of the [placement](#placement) with two
changes: the slots of the lost unit are closed, and the nodes that were on them
are gone. The candidates, the lookahead within a group and the relaxation are
the same code. A recovery slot may be on a core that nothing else uses, which
is then bought.

- **One gene per node, not per unit and node.** A node is on one unit, so only
  one loss moves it, and one gene serves whatever unit that is. A block per
  fault unit would hold units × nodes genes, of which each genome reads one
  per node.
- **Forbidden promotion.** A core is provisioned once, for its own nodes and
  the guests of every loss. The rule that a core holds nodes of one SIL
  therefore counts the guests of the units handled before. The units are
  handled one after the other without looking ahead, so guests of one loss can
  take the only core that a node needs after a later loss, as nodes of other
  actors can at home. On RASTA with promotion forbidden and no partitioning,
  this or a home placement without a core to spare left 6 of 10,003 random
  genomes infeasible with recovery genes and 19 with the fixed rule. The
  decoder reports each of them.
- **No candidate.** The node is bound anyway and the broken rule is reported,
  as at home, with the subject `<node> on loss of <unit>`
  ([Violations of the decoder](#violations-of-the-decoder)). The decoder does
  not fall back to a stop of the application: the specification asks for a
  recovery, and a design without one does not meet it.
- **Patterns that use every card.** A pattern that spreads its channels over
  all cards that can carry them has no card left for a lost channel.
  SafeDSE's records state no reactions, so each lost channel must move. On
  RASTA with these patterns and three cards for SIL 3 nodes, 5,274 of 10,003
  random genomes had such a violation, the same number with genes and with the
  fixed rule. In a sample of 600, every broken relation came from
  `dual_two_of_two` or `mixed_sil_doer_checker`, and brute force on 40 of the
  designs found no placement that the decoder had missed. The home placement
  does not look ahead to the recoveries; the search ranks such designs by
  their violation.
- **Actors that cannot recover.** If all cores that can host a node of a
  recovering actor are on one unit, no genome can place it after the loss of
  that unit. This is an input error that names the actor and the pattern.

### Fixed recovery rule

*Implemented* (`Decoder(problem, recovery="rule")`, `--recovery rule`). The
alternative without genes: of the candidates of a lost node, take a core that
is already in use before one that would have to be bought, then the one with
the least load after the fault, then the lowest slot. The load is the sum of
the execution times of the nodes that fire on the core after the fault,
counting those moved before.

The rule makes the genome shorter and never spends money on a core while one
in use can take the node. It cannot buy a card to shorten a takeover, and it
does not consider the orders. Whether evolved recovery slots are worth their
genes is a question for experiments; both ways use the same candidates, so a
comparison isolates the choice.

### Interchangeable core slots

The cores of one type on identical cards (the six `cortexR` cores of three
R-cards) are interchangeable: two designs that differ only by a renumbering of
them have the same cost and period. By default the decoder nevertheless offers
every admissible slot as a separate candidate (`symmetry="none"`). Offering one
representative per class of interchangeable free slots shortens the candidate
lists and opens cards in index order, but it makes the candidates of a node
depend on which slots and cards every node placed before it used. A change of
one binding gene then reassigns nodes of other actors as well. Without merging,
the candidates of a node depend only on the nodes of its own group (with
promotion allowed), so changing one binding gene moves no node outside that
group, which `tests/test_decoder.py` checks. A preliminary comparison of both
variants, with a simple evolutionary algorithm on total cost, found SafeDSE's
optima more often without merging. Equivalent designs remain distinct
genotypes; the search can recognise them by their figures.

The reduction is kept as a switch, to be compared properly
(`--symmetry`, `Settings.symmetry`):

| Value | Unused slots that count as one candidate |
|---|---|
| `none` (default) | none |
| `card_type` | those of one core type on one card |
| `template_type` | those of one core type on one card, and those of one core type on the unused cards of one template |

- **Only unused slots.** A slot that hosts a node, at home or after a loss, is
  a candidate of its own.
- **The first admissible one stands for the class**, after the lookahead, so
  that the reduction removes no kind of core that was on offer. Cards and
  cores are then opened in index order.
- **Modes are not part of the class.** The mode gene of a slot decides its
  mode, and the gene of the slot that stands for a class takes every mode, so
  no design is lost over all genomes. Where the WCET table has an entry for
  one mode of a core type only, the first *admissible* slot is not always the
  first unused one, and a few genomes give a renumbered twin of a design.
- **Checked against the enumeration.** On `data/tiny/duplex.yaml`, 20,000
  random genomes with `template_type` reach the 600 designs that the
  [exhaustive reference](#exhaustive-reference) lists with symmetry, and no
  other; without reduction they reach all 1200.

### Violations of the decoder

When a node has no candidate, the decoder relaxes its rules in two steps and
binds the node anyway, so that every genome within bounds still gives a
design:

1. the placement relations and the promotion rule are dropped: the
   candidates are the slots whose type can be certified to the node's SIL and
   whose mode has a WCET entry for it;
2. if there are none, the WCET entry may be in another mode of the slot's
   type than the decoded one.

The SIL ceiling of a core type is never relaxed. Every node can be bound to
some slot that meets it, which the decoder checks when it is built, together
with the absence of dependency cycles without initial tokens; a problem that
fails either check is an input error. The broken rules are reported as
`Violation`s of the node: `placement` (amount: the number of relations
broken), `promotion` and `wcet` (amount 1); `sil`, a core type that cannot be
certified to the node's SIL, occurs only with the constraint handling
[`penalty`](#other-constraint-handling). A design with violations is
infeasible: the search ranks it by its violations and does not evaluate it,
since the evaluator rejects a binding without WCET entry or a forbidden
promotion. Random genomes on the problems in `data/` gave no violation; the
tests produce each kind on small problems built for the purpose. With
recoveries, violations are common for some patterns
([Recovery genes](#recovery-genes)).

### Provisioning, platform and static orders

- **Provisioning.** Each used core is provisioned by `provision`: the highest
  SIL required on it, partitioned if that is cheaper than promoting the
  lower-SIL nodes ([Cost terms and SIL provisioning](#cost-terms-and-sil-provisioning)).
  SIL promotion and partitioning therefore get no genes. A core on which a
  `promotion` violation put mixed SILs is provisioned with promotion.
- **Platform.** The cores to buy are the used slots, the cards those that
  hold them; nothing in the genome allocates hardware that the binding does
  not use.
- **Static orders by list scheduling.** The dependencies are the edges
  without initial tokens of the unfolded active graph. They are taken from
  the unfolded superposed graph, an edge kept when its channel's guard holds;
  this equals unfolding the active graph, because unfolding treats each
  channel on its own and a component fires as often as its owner, which a
  test checks. Of the nodes whose predecessors are scheduled, the one with
  the lowest priority key, then the lowest position in the layout, comes
  next. The order of a core is this order restricted to the core. The
  orders cannot deadlock, because they all follow one topological order of
  the dependencies. Every set of orders that does not deadlock is reachable:
  its dependencies and order edges have a topological order, and priorities
  that increase along it reproduce it.
- **Determinism.** Decoding iterates over lists and insertion-ordered
  dictionaries only, never over sets, so the same genome gives the same
  design in every process (a test decodes in processes with different hash
  seeds).

### Health scenarios of a decoded design

When the catalogue has patterns with modes (`Problem.modal`), the decoder
composes the health scenarios of the chosen patterns under the binding
([Health scenarios](#health-scenarios-and-the-fault-hypothesis)). List
scheduling runs once (once per combination when applications have scenarios
of their own, [above](#static-orders-per-combination)), over all nodes of the
chosen patterns, whether they fire in the nominal mode or not. The order of a
core in a scenario is this base order restricted to the nodes that fire
there. One priority block thus
serves all scenarios, and no order can deadlock, because the dependencies of
a scenario are among those of the base graph. The price is that a scenario
cannot have an order of its own, for example one that favours the spare only
after a takeover. Nodes that fire in no scenario are recorded as
[idle](#idle-nodes). Problems without modes take the path above unchanged.

### Tests of the decoder

The exit test decodes 10,000 random genomes on each of three instances
(SafeDSE's f_both3, f_random_hw and v_nvp: RASTA under both fault classes on
three core types, under random hardware faults, and with the explicit-voter
catalogue on four core types). Every genome decodes twice to the same
design, and the independent checker accepts every design. Further tests
recompute every binding and every static order from the genome with code of
their own, check the evaluator on decoded designs of seven problems, and
check that each core takes the cheaper of promotion and partitioning.

`tests/test_decoder_scenarios.py` does the same for applications with scenarios:
10,000 genomes on the case study, and 200 by default on a problem around SDF3's
`mp3decoder`, whose designs take the checker seconds each. It recomputes
bindings and orders with the checker's structure of the active graphs. The
`mp3decoder` problem is generated from SDF3's file when the test runs: times per
scenario from the file, and an illustrative platform and SILs.

`tests/test_recovery.py` does it for recoveries, with genes and with the fixed
rule, on seven problems: the chain of `data/recovery`, the same chain with a
standby pattern, the case study, RASTA with patterns without modes and with
forbidden promotion, and a multi-rate JPEG encoder with cards and with cores as
fault units. It recomputes the recovery slots from the genome with code of its
own.

---

## Search

*Implemented* (`search/`, `safesadf search`). NSGA-II (pymoo) varies the decoder's genome ([Genome and decoder](#genome-and-decoder)),
every genome is decoded and the design evaluated
([Static evaluation](#static-evaluation),
[Analysis of a design](#analysis-of-a-design)), and the run reports the
non-dominated feasible designs, each re-validated by the independent checker.

- **Fixed-length genome and decoder.** Patterns do not change the topology:
  every candidate component is instantiated once in a superposed graph and
  activated by the pattern gene ([Guarded superposition](#guarded-superposition)).
- **The platform follows from the binding.** A core is bought if something is
  bound to it, which removes allocation genes that disagree with the binding.
- **Core modes are genes** when a core type has more than one operating mode,
  because the mode changes execution times and price, and SafeDSE's optima
  depend on it.
- **pymoo** provides the algorithm, constraint handling and quality
  indicators behind one problem definition. Version 0.6.2 or later is
  required, because the operators draw from the random generator that pymoo
  passes them; that makes a run reproducible from its seed.

### Algorithm and objectives

- **NSGA-II** for two or three objectives, as is usual in this community;
  two other [algorithms](#algorithms) can be chosen to compare.
- **Objectives.** Total cost and the worst period over the applications by
  default; any of total, hardware, development and promotion cost, period and
  number of used cores can be chosen (`METRICS`), which covers the metric
  pairs of SafeDSE's instances. For a design with health scenarios the
  period is the guaranteed one, over every scenario sequence; the periods of
  the single modes are constraints.
- **Risk as an objective.** `pfh` is the design's risk figure
  ([Risk figure](#risk-figure)). It is an objective rather than a constraint,
  because its absolute value rests on assumed rates and coverage, while the
  order of the designs is informative. It needs a catalogue with modes, the
  element `<risk>`, a fault unit of hardware and every failure rate of the
  platform. A problem that lacks one of them is an input error when the
  search starts, not a failure of the first design that uses the card
  without a rate. Cost objectives need a cost model in the same way.
- **Budget in evaluations.** A run stops at the end of the first generation
  that reaches its budget of evaluated genomes. A genome whose design was
  evaluated before in the run counts, although its figures come from the
  cache: the budget measures the search's effort, not the analysis time, and
  stays comparable with algorithms that do not cache.

### Algorithms

*Implemented* (`search/algorithms.py`, `--algorithm`, `Settings.algorithm`):
`nsga2` (default), `nsga3` and `sms-emoa`, pymoo's implementations. All three
use the same [operators](#operators), remove duplicates the same way, breed as
many offspring per generation as the population holds, and handle the
constraints by dominance ([below](#constraint-handling)). Their selection of
parents and survivors is pymoo's, with these exceptions and choices:

- **NSGA-III's tournament** is written anew, with pymoo's rule: the smaller
  violation wins, anything else is drawn at random. pymoo 0.6.2 draws equal
  violations from a new, unseeded generator, so that a run would not repeat
  from its seed. Violations tie often, because a broken rule counts 1.
- **SMS-EMOA's normalisation** takes ideal and nadir from the feasible members
  that are ranked (`normalize=False`). With `True`, pymoo takes them from the
  whole population. A design that was not evaluated has infinite objectives;
  the nadir is then infinite, every feasible design maps to 0, all hypervolume
  contributions are equal and the selection degenerates.
- **SMS-EMOA is generational** here, as pymoo's default is, and not the
  steady-state form of the original algorithm: a generation of offspring is
  evaluated at once by the worker processes.
- **NSGA-III's reference directions** are Das and Dennis's, in the finest
  partitioning with no more directions than the population (50 for two
  objectives and a population of 50, 45 for three).
- **One objective** is allowed for NSGA-II only; the other two are
  multi-objective methods.

### Constraint handling

pymoo's constrained dominance: a feasible design dominates an infeasible one,
and of two infeasible designs the one with the smaller total violation wins
(binary tournament and survival). Each design has a constraint vector with
one entry per kind of violation (`CONSTRAINTS`), feasible when all are 0:

| Entry | Value |
|---|---|
| `placement`, `promotion`, `wcet` | the decoder's violations ([Violations of the decoder](#violations-of-the-decoder)): rules broken |
| `period` | sum over the applications of `(period − bound) / bound` where the period exceeds its bound by more than the back end's tolerance |
| `memory` | sum over the used cores of `(used − capacity) / capacity` where the memory is exceeded |
| `mode_period` | sum over the applications and post-fault modes of `(period − bound) / bound`, with the bound of the service that the application delivers in the mode ([Per-mode timing](#per-mode-timing)) |
| `latency` | sum over the applications and fault units of `(latency − T) / T`, with the process safety time T, where the takeover comes too late ([Takeover latency](#takeover-latency)) |
| `sil` | nodes on a core type that cannot be certified to their SIL; only with the handling [`penalty`](#other-constraint-handling) |

- **Relative excess** makes periods and memory sizes of different
  magnitudes comparable, so that pymoo's sum of the entries does not let
  one unit dominate. A broken decoder rule counts like a bound exceeded by
  100%.
- **A design with decoder violations is not evaluated.** The evaluator
  rejects a binding without WCET entry or a forbidden promotion, so the
  figures do not exist; its objectives are infinite, and it is ranked only
  by its violations. No problem in `data/` produces one; the tests make one
  on a small problem built for the purpose.
- **One entry per kind, not per mode.** The number of health modes and fault
  units changes from binding to binding, while pymoo needs a vector of fixed
  length; the sum also counts how many modes miss their bound.
  `mode_period` and `latency` are 0 for static designs.

### Other constraint handling

*Implemented* (`--constraint-handling`, `Settings.constraint_handling`). The
decoder's candidates keep the placement relations, the SIL ceilings, the WCET
table and the promotion rule. Two common alternatives can be run instead, to
measure what the decoder is worth:

| Value | A binding or recovery gene | A broken rule |
|---|---|---|
| `decoder` (default) | picks among the candidates of the node | only when a node has no candidate ([Violations of the decoder](#violations-of-the-decoder)) |
| `repair` | picks among all slots; a pick that is no candidate is replaced by the nearest candidate, and the gene is rewritten to it | as with `decoder` |
| `penalty` | picks among all slots, and the node stays there | counted |

- **The same genome, operators and algorithm**, and the same static orders by
  list scheduling (no encoding here can give a deadlocking order). "All slots"
  means all that exist: after a loss, the surviving ones. With a
  [symmetry reduction](#interchangeable-core-slots), an unused slot stands for
  its class.
- **Timing and memory bounds** are handled alike in all three, by constrained
  dominance. The comparison is about the rules on bindings only.
- **Repair** takes, of the candidates, the one picked, else one that is
  interchangeable with it (under a symmetry reduction), else the one with the
  smallest distance in slot number, the lower of two. No modulo: a gene that
  is admissible stays, and one that is not moves as little as possible. The
  rewritten gene is the centre of the slot's share of [0, 1], and the genome
  with it replaces the offspring before it is evaluated (`GenomeRepair`), so
  that children inherit the slot their parent used. A repair that does not
  write back would only be another decoder, which counts from another end.
  Repair uses the decoder's candidates, lookahead included.
- **Penalty without a weight.** A node on a core without a WCET entry has no
  execution time, so the design has no period to which a penalty could be
  added. A design that breaks a rule is therefore not analysed, has infinite
  objectives, and is ranked by the sum of its violations alone, behind every
  design that breaks none: the parameter-less penalty of Deb (2000). The
  violations are the relations broken (each counted once), and 1 per node for
  the promotion rule, the SIL ceiling or a missing WCET entry. Random genomes
  then almost never give a valid design on larger problems (none of 150 on
  `rasta_fm_both3`), so the search has to find its way there by the count of
  broken rules.
- **Recovery by the [fixed rule](#fixed-recovery-rule)** has no genes and
  stays constructive under every handling.
- **The checker agrees.** A test decodes random genomes under every handling
  and symmetry, and the independent checker rejects exactly the designs with
  violations, timing bounds aside.

### Always-firing baseline

*Implemented* (`--always-firing`, `Settings.always_firing`). To measure what
standby buys, the same search without it: a pattern that has variants in
which every role fires with its own execution time offers only those (the hot
standby of the duplex, the dual 2-of-2 and the degraded fallback). The warm and
cold variants are left out. The patterns and their placement rules are the
same, so the coverage is equal. A pattern that has no such variant keeps what
it has: the recovery block's alternate never runs before a fault, and dropping
the pattern would change what protects the actor, not how.

### Operators

The genome is a vector of random keys in [0, 1], but its genes are not real
parameters: pattern, binding, mode and recovery genes pick an entry from a
list, and only the order of the priority genes matters. pymoo's default operators for
real vectors (simulated binary crossover, polynomial mutation) move keys by
small steps, which mostly changes nothing or jumps to an arbitrary entry.
The operators work per block instead:

- **Crossover** (`BlockCrossover`, probability 0.9): uniform crossover over
  *units*, each taken from one parent with probability one half, the two
  offspring complementary. A unit is an actor's pattern gene together with
  the binding and recovery genes of all its nodes (its firing copies and
  component slots), or a single priority gene, or a single mode gene. The binding gene
  of a component picks from candidates that depend on the pattern and on its
  group placed before it ([Placement](#placement)); taken without the rest of
  its actor it would pick from a different list.
- **Mutation** (`BlockMutation`): each gene is mutated with probability
  `rate / length of its block`, so that a block's expected number of mutated
  genes is its rate (default 1 for each block), independent of the problem's
  size. A pattern, binding, mode or recovery gene gets a new key drawn uniformly; a
  priority key moves by a normal step (standard deviation 0.1, clipped to
  [0, 1]), which changes the order with its neighbours.
- **Join.** A mutated binding gene copies, with probability 0.5, the key of
  another binding gene of the same genome instead of drawing a new key; a
  recovery gene likewise copies another recovery gene. Nodes with the same
  candidate list (the same SIL ceiling, WCET entries and no
  relation between them) and the same key go to the same core, so a join
  moves a node onto a core that another node already uses. Sharing cores is
  how designs get cheaper, and it often needs two nodes moved together: a
  first move that leaves the core count unchanged keeps the cost and usually
  worsens the period, so the design is dominated and dropped. With a fresh
  key a node lands on a used core with probability of about one in the
  number of slots; with a join, much more often. On SafeDSE's f_both3 and
  f_random_hw, joins were the largest single factor in finding the
  total-cost optimum ([Reference runs](#reference-runs)).
- **Duplicates by design.** Offspring that decode to a design already in the
  population, or to one of their siblings, are replaced (pymoo's duplicate
  elimination, comparing digests of the decoded designs). Many genomes give
  the same design (keys of nodes that do not fire, keys that pick the same
  entry), and without this the population fills with copies.

### Evaluation in the search

- **Cache.** The digest of a design is the SHA-256 of its canonical JSON
  text. A run keeps the outcome of every design it evaluated; a genome that
  decodes to a known design is not analysed again.
- **Decoded once.** A genome is decoded to find duplicates before it is known
  whether its design will be evaluated. The design and the decoder's violations
  are kept until the end of the batch and handed, as JSON text, to the process
  that evaluates them.
- **Process pool.** Decoding (for the digests) and evaluation run in worker
  processes, each with its own decoder and SDF3 back end; the main process
  keeps the cache and pymoo. The results do not depend on the number of
  workers: decoding and evaluation are deterministic and results are taken
  in submission order (a test compares the result files of one and three
  workers). The worker processes import the calling script, so a script
  that runs a search with workers needs the `if __name__ == "__main__":`
  guard.
- **Designs with health scenarios** are analysed as `safesadf analyse` does,
  but only as far as the search needs: the takeover latency when some
  application states a process safety time, the risk figure when it is an
  objective. The risk figure uses
  the timing that the constraints have already paid for. The reported
  designs are analysed in full, so that the checker compares every figure
  the problem defines, the risk figure included, also in a run that did not
  optimise it.
- **SDF3, not the checker's analysis.** The search uses the same back end as
  the evaluator. The checker's exact analysis would be faster on these sizes,
  but the evaluator must share no code with the checker
  ([Independent checker](#independent-checker)).

### Profile of a run

*Implemented* (`search/profile.py`). Each process counts the time it spends
decoding, evaluating, within that in the analysis back end, and within that in
the SDF3 processes, with the number of questions asked and answered from the
cache; `run.json` holds the sums ([inputs.md](inputs.md#search-results)) and
the time of the checker. The difference of the last two times is the back
end's own work, mostly the writing of the model file. The sums are over
processes, so the share of a run spent in SDF3 is
`tool_seconds / (workers × seconds)`, and its share of the work of the
processes `tool_seconds / (decode_seconds + evaluation_seconds)`. The times are
wall-clock times and differ from run to run. With several workers the split
between calls and cache hits does too, because each process has its own cache.
The CSV files do not.

### Time at scale

Measured on [generated problems](#generated-graphs) (seed 1, default
parameters) on the development machine, 4 cores with 8 hardware threads.
Per design, one process, means of 20 random genomes (static catalogue) and 3
(library with modes); no cache:

| Actors | Static: evaluation (in SDF3) | Checker | Modes: evaluation (in SDF3), calls | Checker |
|---|---|---|---|---|
| 16 | 0.011 s (0.006) | 0.006 s | 1.5 s (0.8), 28 | 0.33 s |
| 32 | 0.022 s (0.012) | 0.018 s | 3.6 s (2.0), 32 | 1.1 s |
| 64 | 0.050 s (0.029) | 0.062 s | 8.5 s (4.9), 33 | 2.8 s |
| 128 | 0.128 s (0.086) | 0.283 s | 20 s (13), 33 | 6.8 s |

Decoding takes 1 to 11 ms (static) and 9 to 87 ms (modes) on top. The checker
times are for its whole check.

Two runs of 128 actors with 8 worker processes, both with every reported
design passing the checker:

| | Static catalogue | Library with modes |
|---|---|---|
| evaluations, wall time | 30,000 in 768 s | 200 in 1343 s |
| in SDF3, of workers × wall time | 42 % | 54 % |
| work of the processes: in SDF3 | 48 % | 58 % |
| the back end's own work, mostly writing the model file | 24 % | 34 % |
| the rest of the evaluation | 20 % | 7 % |
| decoding | 8 % | 0.4 % |

At this rate a modal run of 30,000 evaluations would take more than two days.

- **Workers.** 1000 evaluations of the static problem took 126, 72, 47 and 40 s
  with 1, 2, 4 and 8 processes. The work of one process grows with their
  number, so beyond the 4 cores little is gained.
- **Two costs that profiling removed**, both with result files unchanged byte
  for byte: the WCET table collected its keys again at every lookup, which took
  about half the time of a single-process run on 128 actors, and every new
  genome was decoded twice, to find duplicates and again to evaluate it. The
  same 1000 evaluations took 187 s before and 126 s after with 1 process, 69 s
  and 47 s with 4.

**Making evaluation cheaper** (proposed, not implemented). SDF3 and the writing
of its input take most of the time, so:

1. **Write the model file without ElementTree.** Its serialiser runs in Python;
   on modal models of 16 actors, building and serialising the file was about
   45 % of the time in the back end. SDF3 would read the same content, so
   equal result files are the test. This is the cheapest step.
2. **Fewer latency calls.** A modal design asks about 33 questions, and the
   latencies are the long ones: on 16 actors 106 ms each against 14 ms for a
   throughput, so most of the time although not most of the calls. Leaving them
   out for a design that already breaks another constraint would save time on
   infeasible designs, but changes how they are ranked, and so what a search
   finds.
3. **An analysis in the process**, behind `AnalysisBackend`, to save both the
   file and the tool's process. It has to be written separately from the
   checker: an evaluator that used the checker's analysis would agree with it
   by construction, and the [check](#independent-checker) would show nothing.
   Whether it would be faster depends on the instance. The checker's exact
   analysis in Python takes a third of the SDF3 route on the problems above,
   and also on 64 actors on a platform with 24 cards of each type (108 s
   against 345 s, 126 cores used). With that platform and `--loss fail_safe`,
   where few health scenarios remain, it is slower: 20 s against 13 s at 64
   actors and 52 s against 17 s at 128. A prototype would have to be measured
   on both kinds.

### Cache of analysis results

*Implemented* (`evaluate/cache.py`). The cache by digest saves the analysis of
a design seen before. Most new designs still pose questions that were
answered: a change of one core's mode leaves the scenario graphs of the other
cores alone, two bindings that differ by the card number give the same graph,
and the loss of either of two spares leaves the same nodes running. A second
cache answers these. It sits around the analysis back end
(`CachingBackend`), so the timing code does not know of it.

- **Key: the content of the model.** A model is brought into a canonical form
  first. Scenarios, states, channels, tokens and parking actors get names by
  position, channels are sorted, and the parked tokens of a model with one
  scenario are dropped, since nothing else uses them. Execution times,
  rates, dependencies, static orders and the state machine stay. The key is
  the hash of this form with the question asked (throughput, or latency with
  its sequence, reference period and output).
- **The canonical model is what is analysed.** SDF3 prints six digits, and two
  isomorphic models might differ in the last one. If the first model to come
  were analysed as it is, the value for the second would depend on which
  design was evaluated first, and so on the number of workers. Analysing the
  canonical form makes the answer a function of the key alone. Without
  the cache the models are analysed as they come, and the tests compare
  both.
- **Per worker process, for one run.** Sharing entries between processes would
  cost more than the few milliseconds of a call. Entries are a hash and a
  number, so the cache is not bounded. An analysis that raises an error is
  not remembered.
- **Effect.** Results are equal with and without the cache on every design of
  the tiny problem below and in seeded runs. The gain depends on the
  problem: on `rosvall_sobel` a run of 3000 evaluations took 5 s instead of
  9.5 s; on `rasta_fm_both3`, where a design is one large graph that rarely
  repeats, 8 to 10 s against 8 s, no gain (two runs each, 4 workers, on the
  development machine). It is on by default; `--no-analysis-cache` turns it
  off.

### Reported designs and result files

- **The front of the run.** The reported designs are the non-dominated
  feasible designs among *all* designs evaluated in the run, not only the
  last population: NSGA-II's population is bounded and may drop a design
  that a later one only ties. Of designs with equal objective vectors (for
  example the same design on interchangeable cores) the first found is
  reported.
- **Evaluated again and checked.** Each reported design is decoded from its
  stored genome and evaluated again in the main process; different figures
  would be a bug and stop the run. The design and its evaluation file are
  written and the independent checker checks both; the verdict is part of
  the results, and `safesadf search` exits with status 1 when a reported
  design fails.
- **Result files** ([inputs.md](inputs.md#search-results)): an evaluation
  log (CSV, one row per evaluation), the front (CSV), a design, evaluation
  and check file per front member, and the run's settings and summary
  (JSON). The CSV files depend only on the problem, the settings and the back
  end.

### Reference runs

The operator settings were chosen by a comparison on SafeDSE's two
instances of the exit test (`rasta_fm_both3`, total-cost optimum 3406;
`rasta_fm_random_hw`, 3349; `tests/designs/README.md`), five seeds (1 to 5)
per setting, 20,000 evaluations per run, SDF3 as back end. A hit is a run
whose front contains a feasible design of the optimal total cost; the
evaluations to hit count from the start of the run. Other settings at their
defaults.

| Instance | Population | Join | Rates changed | Hits | Evaluations to hit |
|---|---|---|---|---|---|
| f_both3 | 100 | 0 | | 0 of 4 | (best 3414 to 3419) |
| f_both3 | 100 | 0 | binding 2 | 1 of 5 | 19,306 |
| f_both3 | 100 | 0.5 | | 4 of 5 | 8,271 to 9,359 |
| f_both3 | 100 | 0.5 | binding 2 | 2 of 5 | 9,066, 19,795 |
| f_both3 | 100 | 0.8 | binding 2, mode 2 | 4 of 5 | 6,006 to 13,732 |
| f_both3 | 50 | 0.5 | | 5 of 5 | 3,978 to 18,073 |
| f_random_hw | 100 | 0.5 | | 3 of 5 | 9,736 to 18,356 |
| f_random_hw | 50 | 0 | | 1 of 5 | 18,621 |
| f_random_hw | 50 | 0.5 | | 4 of 5 | 5,136 to 18,211 |
| f_random_hw | 50 | 0.8 | | 2 of 5 | 2,579, 11,503 |

Without joins the search stalls one core above the optimum: the 3414
designs of f_both3 spread the four SIL-1 actors over two `cortexM` cores
where the optimum puts them on one, 8 units of hardware. More binding
mutations do not replace joins, and a smaller population (more generations
for the same budget) helps. The defaults are therefore a population of 50,
join 0.5 and one expected mutation per block, and the exit test gives each
run 30,000 evaluations, half again the latest hit above. A run of 20,000
evaluations took 41 to 44 s with 8 worker processes on the development
machine.

The exit test (`tests/test_search.py`) uses seeds 101 to 110, which played
no part in choosing the settings: population 50, 30,000 evaluations, 8
worker processes. SafeDSE's optimum was found in 10 of 10 runs on f_both3
and 9 of 10 on f_random_hw (the tenth run ended at 3374); no run reported a
design cheaper than the optimum, and the independent checker accepted every
reported design of the 20 runs. The test took 22 minutes.

The third instance with a pinned optimum, `rasta_nvp` (explicit-voter
catalogue, four core types, total-cost optimum 5680), is harder: with the
same settings and seeds, 5 of 10 runs found the optimum (after 16,873 to
29,450 evaluations), the other five ended 3 to 8 units above it, at 77 s per
run. A larger budget or other settings for that instance remain to be
measured.

The cheapest reported design is not always SafeDSE's design: on f_both3 the
search also reports total cost 3406 with period 1079, against 1130 for
SafeDSE's design, which minimised total cost alone and leaves the period
unoptimised.

---

### Exhaustive reference

*Implemented* (`search/exhaustive.py`). Whether a search finds the true front
can only be told where the front is known. `exhaustive(problem, objectives,
out)` evaluates every design of a tiny problem and reports the
non-dominated ones, or all of them, as design files and a table
([inputs.md](inputs.md#exhaustive-reference)).

- **What "every design" means.** The designs that the decoder can give
  without a violation: every allele per actor, every binding that meets the
  SIL ceilings, WCET entries, placement relations and the promotion rule,
  every mode of the used slots, and every combination of static orders that
  forms no cycle with the dependencies. Provisioning follows the decoder's
  rule. The enumeration uses the decoder's own placement rules but not its
  genes, its lookahead or its list scheduling. A test confirms that it lists
  the decoder's range: 20,000 random genomes reach each of the 1200 designs
  of the tiny problem and no other design.
- **No recoveries.** With the loss reaction `recover`, every binding would have
  to be combined with every recovery binding; the enumeration refuses such a
  problem.
- **SDF applications only.** With scenarios of an application, the static
  orders would have to be enumerated per combination of scenarios, which
  multiplies the designs; such problems are an input error.
- **Symmetry.** Designs that differ only in the numbers of interchangeable
  cores or cards have the same figures. By default one of each class is
  evaluated: a new core or card is taken only if it is the first unused one
  of its kind. `symmetry=False` lists them all.
- **Stable output.** The members are sorted by feasibility, objectives and
  digest, and of several designs with equal objectives the front holds the
  one with the smallest digest; the column `equal` counts them. The files do
  not depend on the number of workers.
- **Limits.** The number of designs grows exponentially with the nodes, so a
  run stops with an error beyond `limit` designs (200,000 by default).

`data/tiny/` holds two such problems, the chain `Src -> P -> K` on three
single-core cards. In `duplex.yaml` the variants of the duplex standby
compete: 600 designs, of which 100 miss the process safety time; the
independent checker passes the other 500 and fails these 100. In
`static.yaml` patterns without modes compete (1380 designs). The exit test
(`tests/test_exhaustive.py`) runs the search with 3000 evaluations and a
population of 50 on seeds 1 and 2; the search front equals the exhaustive
front in every run: 4 points for (total cost, period) and 9 for (total cost,
period, PFH) on `duplex.yaml`. The objectives are compared for equality, not
within a tolerance.

With 3000 evaluations of at most 1200 designs these runs show that the parts
fit together, not that the search is efficient; for that see the
[reference runs](#reference-runs).

### Quality indicators

*Implemented* (`search/indicators.py`). Methods are compared by pymoo's
hypervolume and IGD+ of their fronts against one reference front: the exact
front where the [enumeration](#exhaustive-reference) gives one, else the
non-dominated union of all runs compared (`reference_front`).

- **Normalised objectives.** The reference front's least value of each
  objective maps to 0 and its largest to 1; otherwise a cost in thousands would
  hide a risk figure of 1e-6. An objective with one value on the whole
  reference front is measured relative to that value.
- **Reference point** of the hypervolume: 1.1 in every objective, so that the
  ends of the reference front count. Points beyond it contribute nothing.
- **At a budget.** `read_front(run_dir, evaluations)` gives the front of the
  first evaluations of a run, from its evaluation log, so that one long run
  yields the figures at every smaller budget.
- **Not in the result files of a run**, because the reference front is a
  property of the comparison, not of the run.

---

## Independent checker

*Implemented* (`check/`; designs with health scenarios: `check/modes.py`;
the risk figure: `check/risk.py`). Every reported design is
re-validated by a checker that shares no code with the decoder and the
evaluator. A failure of either then shows up as a disagreement instead of a
plausible number. The checker reads three things only:

* the problem file and the files it names;
* the design file;
* optionally, the evaluation file, in which the tool reports the design's
  figures ([inputs.md](inputs.md#evaluation-file)).

It recomputes every derived quantity, and each check appends a record to a
check log ([inputs.md](inputs.md#check-log)). The design passes when every
record is ok. `tests/test_check.py` checks the rule that keeps it apart: an
AST scan finds no import from another subpackage, and importing the checker
loads none.

- **Own readers.** `check/inputs.py` and `check/files.py` read the XML, YAML
  and JSON formats themselves. They keep only what the checks use, but read
  it strictly: a missing attribute, a number that is not whole or a
  duplicated entry is an error. They do not repeat the catalogue's
  well-formedness checks: the checker checks designs, not inputs. A test
  compares what they read with `safesadf.model` for every problem in `data/`.
- **Own derivation, by other routes.** Where an independent formulation
  exists, the checker uses it, so that agreement is evidence:
  - The chosen patterns are applied directly to the application graph, not
    by filtering a superposition.
  - The unfolding traces each consumed token back to its producer: stream
    position `s` of copy `j`, iteration offset `⌊(s − d)/T⌋`. The evaluator
    traces each produced token forward.
  - Placeability is a plain backtracking search over all slots, without
    symmetry reduction. It takes milliseconds on the platforms in `data/`.
  - Applications are grouped by the weakly connected components of the
    binding-aware graph, not by shared slots.
  - Periods come from the exact max-plus analysis in fractions.

  The slot layout and the names of component slots follow the rules of
  [Guarded superposition](#guarded-superposition) and
  [Names of pattern components](#names-of-pattern-components). Tests compare
  each step with the main code on the data problems and on random graphs and
  designs.
- **Records** (kinds, one per subject):

  | Kind | Subject | What is checked |
  |---|---|---|
  | `input` | each file | it was read |
  | `design` | the design | names its problem; one health scenario; nodes bound at most once; no empty order; core entries exactly for the slots used |
  | `pattern` | each actor | it has a pattern; the pattern exists; it is admissible (SIL, fault classes, placeability); the variant is `default` |
  | `core` | each used slot | the slot exists; the mode is one of its type's |
  | `activation` | the scenario | every bound node fires under the chosen patterns |
  | `order` | the scenario | every firing node is bound; static orders and dependencies leave no cycle without tokens |
  | `wcet` | each node | the table has an entry for the node on its core type and mode, otherwise the binding is forbidden; if reported, the time equals it |
  | `placement` | each relation and firing copy | the relation holds on the bound slots |
  | `sil` | each node | its SIL does not exceed the core's provisioned SIL; implemented SIL by rule 2; promotion allowed |
  | `isolation` | each used slot | provisioned SIL within the type's ceiling; partitioning only where offered |
  | `memory` | each used slot | the nodes' state fits; equals the reported figure |
  | `period` | each group of applications | the exact period; every bound holds; the reported period agrees |
  | `load_bound` | each group | the period is at least the busiest core's load |
  | `cost` | the design | the cost terms; equal to the reported ones |

- **Designs with health scenarios.** A problem is *modal* when a catalogue
  template states modes, an application has scenarios of its own, or an actor
  recovers. The
  checker then composes the health scenarios itself, from the rules of
  [Health scenarios](#health-scenarios-and-the-fault-hypothesis),
  [Fault units](#fault-units), [Loss reactions](#loss-reactions) and
  [Applications with scenarios](#applications-with-scenarios), under the
  single-fault hypothesis, and computes every figure exactly. It reads the
  template modes, fault units, loss reactions, per-mode bounds, process
  safety times and FSM-SADF applications with its own readers. Its own
  routes:
  - the composition works on the firing copies of the checker's own
    unfolding, per scenario graph, not on the nodes of a superposed graph;
  - groups are the weakly connected components of the union of the
    binding-aware graphs of every scenario;
  - the period of a mode is one maximum cycle mean over its whole region,
    any state of which may start
    ([Exact reference analysis](#exact-reference-analysis)), not the largest
    result of models that start in one state each;
  - which nodes must move after a loss follows from the composition, and
    where they went is read from the orders of the design; the checker does
    not know how the decoder chose the slots
    ([Recovery bindings](#recovery-bindings));
  - tokens are named after their channel (application channels by name,
    pattern edges by actor and roles), so they persist across application
    scenarios as the documented rule says.

  The records of a modal design differ from the static ones:

  | Kind | Subject | What is checked |
  |---|---|---|
  | `design` | the design | as above, with any number of scenarios |
  | `pattern` | each actor | as above; the variant is one of the template's |
  | `scenarios` | the design | it names exactly the composed scenarios; every node keeps one slot in all of them, unless it recovers |
  | `recovery` | each fault unit whose loss moves nodes | exactly the lost nodes of recovering actors that fire in the nominal mode move, to a slot outside the unit, the same in all scenarios of the unit |
  | `idle` | each [idle node](#idle-nodes) | it is a node of the chosen patterns, fires in no composed scenario, and its core has a WCET entry for it |
  | `activation`, `order` | each scenario | as above, per scenario |
  | `wcet` | each node and scenario | with the key of the node's role state in that scenario; plus the migration delay of a moved node in the takeover |
  | `placement`, `sil`, `isolation`, `memory`, `cost` | as above | over every node bound in some scenario or listed as idle, on both slots of a node that recovers; the placement relations of the moved nodes also after each loss; a placement member bound in no scenario is recorded as such |
  | `period` | each group | the exact guaranteed period over every scenario sequence; the reported period agrees |
  | `mode_period` | each group and health mode | the exact period; the bound of every application's service holds; the reported value agrees |
  | `latency` | each application and fault unit | the exact takeover latency; the process safety time holds; the reported value agrees |
  | `risk` | each application, and the design | the checker's own risk figure (PFH, probabilities of `unsafe` and `safe` at the mission time); the reported figure agrees |

  A reported latency must agree with the exact one within twice the excess
  of its reference period over the exact nominal period, plus twice the
  period's tolerance for SDF3's six digits in the two latencies whose
  difference it is (`latency_tolerance`). The tool measures latencies
  against SDF3's period raised by the back end's tolerance, and SDF3's
  period may itself lie up to that tolerance above the exact one: on the
  UAV case study with a dual 2-of-2 standby pair, a period of 55 read
  55.00005, the reference was 55.000605 and a latency of 58 was reported
  as 58.001205, twice the excess, beyond twice the period's tolerance
  alone. The reference is taken from the evaluation file
  (`latency_reference`) and must itself lie within the tolerance of both
  steps, `(1 + 1e-5)^2 − 1` relative, of the exact nominal period, or the
  record fails; a file without it is allowed the largest such excess.
  `load_bound` is not recorded for modal designs, because a region of
  several scenarios has no single load.

- **The risk figure** (`check/risk.py`). When the problem states `<risk>`
  and every fault unit of the design has a failure rate, the checker builds
  the chain of every application itself, from the rules of
  [Risk figure](#risk-figure). Its own routes:
  - *Inputs.* The chain comes from the checker's composition, its own
    readers (rates per card and core type, `<risk>`, `failure_mode` and the
    WCET types of the records) and its own exact latencies. A detected loss
    is unsafe when the exact latency exceeds the process safety time, with
    no tolerance, as in the `latency` record. Rates and parameters are exact
    fractions of their decimal text.
  - *States.* They are found by a breadth-first search over the documented
    events from `nominal`.
  - *Options.* The nodes that a reaction starts are counted copy by copy,
    against the nominal scenario with the same scenario of the application,
    and a reaction that relies on a failed unit is found from the copies that
    fire there and their slots
    ([Risk figure options](#risk-figure-options)).
  - *Safety-related outputs.* The evaluator searches the actor graphs of the
    application for the actors that count. The checker traces firing copies
    backwards from the output copies, through its own unfolded graphs with
    their patterns
    ([Safety-related outputs](#safety-related-outputs)). An evaluation that
    marks another set of applications as not safety-related fails the record.
  - *Solution.* The evaluator uses a matrix exponential in floating point;
    the checker uses uniformisation. It solves e^{Qt} = Σ_k Poisson(k; Λt)·P^k,
    with P = I + Q/Λ and Λ the largest exit rate, in 50-digit decimal
    arithmetic. Every step has Λh ≤ 8, so the Poisson weights start at
    e^{-8} or above and never underflow. Each series is cut where the
    Poisson mass it leaves out, bounded by its tail, is below 1E-35 over
    the whole solution.
  - *Error bound.* Every term is non-negative, so nothing cancels. The
    checker states an absolute bound on every probability: the mass left
    out plus the rounding, below 1E-30 on every problem of the tests. A
    chain of 3 to 10 states takes 1 to 20 ms.
  - *Service.* The time in every state comes from the integral of the same
    series, ∫₀ʰ e^{Qs} ds = (1/Λ)·Σ_j Poisson(j; Λh)·(P⁰ + … + P^{j−1}), not
    from the evaluator's larger matrix exponential. It has a bound too: the
    terms left out after j = k are at most h·P(N ≥ k). A reported service
    must agree as a probability does. A service that the problem does not ask
    for, or that is missing although it does, fails the record.
  - *Agreement.* On the problems of the tests, the evaluator's figures agree
    with the checker's within 4.2E-13 relative. A reported figure must agree
    within a relative 1E-9, or an absolute 1E-15 on a probability (divided
    by the mission time on a PFH), plus the checker's bound. A changed rate,
    coverage or common-cause factor moves the figure by far more.

  The record of an application holds its figure, the error bound, the units
  whose loss misses the process safety time (`late`), the states, the
  common-cause groups and the rates. The record `design` holds the sum and
  the mission time. Which records are made:
  - *No claim.* An evaluation file without `risk` is not an error: the
    records are ok, say "not reported", and carry the checker's figure, as
    without an evaluation file. No PFH was claimed, so none rests on the
    evaluator alone, and an evaluation made with `--no-risk` stays valid.
  - *No figure.* Without `<risk>`, with a unit without a rate, or with fault
    unit `node` (systematic faults), there is no `risk` record, unless the
    evaluation reports a figure, which then fails.
  - *Blocked figures.* An application with a process safety time needs its
    exact latencies; when they cannot be computed, its record is not
    computed.
  - *Static designs.* For static designs the checker composes nothing, so
    an evaluation file that reports a risk figure for one gets a failing
    record.

- **The log records what was checked, not what is true.** This follows
  SafeDSE's verifier. A figure whose prerequisites failed is not computed,
  and gets a failing record that says why (`computed: false`); it is not
  left out:
  - the period needs design, a valid pattern choice, cores, activation,
    orders and WCET entries;
  - the cost needs design, patterns, cores, activation, every firing node
    bound, SIL, isolation and a cost model;
  - memory needs design, cores and activation.

  A claim without a record is then visibly undischarged.
- **Constraint violations fail the check.** Results enter a table only if
  they pass the checker, so a design that breaks a period bound or a core's
  memory fails. The bound is decided on the exact period, with no
  tolerance. A design that the evaluator accepts because SDF3's six digits
  leave it within `rel_tol` of the bound fails here if it exceeds the bound
  exactly.
- **Comparison with the evaluation file.**
  - Execution times, memory and every cost term must be equal.
  - A reported period must agree with the exact one within a relative
    1e-5, the precision of SDF3's six printed digits.
  - The file must report exactly the applications, slots and nodes of the
    design.

  The file is optional. Without it, the checker validates the design and
  reports its own exact figures. Violations are not in the file: they
  follow from the figures and the bounds, and the checker decides them
  itself.
- **Explicit voters and self-loops.** The checker follows the documented
  rule. Every channel that leaves an owner whose pattern has an explicit
  voter leaves the voter instead, fan-out copies included; only the
  pattern's own edges still leave the owner. For a self-loop on such an
  owner, this gives every version the voted state. The superposition
  deviates in one case: it keeps the fan-out copies of the owner's own
  self-loop leaving the owner. No graph in `data/` has a self-loop, so the
  two agree on every test. The deviation is open; a test states the
  checker's rule.
- **Limits.** Only the single-fault hypothesis is composed, and the risk
  figure is checked for designs with health scenarios only. The order of node fault units is not compared, only
  their names.

`tests/test_check.py` covers the following:

- **SafeDSE's three verified optima pass**, with exact periods 1130, 1079
  and 1185 and SafeDSE's cost terms. They pass with or without the
  evaluation files that the evaluator writes for them, with exact analysis
  or with SDF3.
- **Each class of mutation is rejected by its matching record:**
  - a placement relation broken (`placement`);
  - a core provisioned below a node's SIL (`sil`);
  - a node missing from the orders (`order`);
  - an inactive component bound (`activation`);
  - a wrong execution time (`wcet`) or cost (`cost`) in the evaluation file.

  No other record rejects them, apart from the figures that could not be
  computed because of them.
- **Every design that the evaluator refuses as a mismatch** fails the
  checker's matching record.
- **Random designs that fit their problem.** On 90 such designs over six
  problems, one of them with four applications, the checker's exact periods
  equal the max-plus analysis of the evaluator's models. Its costs, memory
  and groups equal the evaluator's, and it fails exactly the constraints the
  evaluator reports as violated.

`tests/test_check_modes.py` covers designs with health scenarios:

- The duplex (hot, warm, cold), the doer/checker, every record of the
  pattern library and the case study pass, with and without the evaluation
  files of the exact analysis and of SDF3. The checker's figures are the
  hand values of [Health scenarios](#health-scenarios-and-the-fault-hypothesis)
  and [Takeover latency](#takeover-latency).
- Each class of mutation fails its matching record: a missing scenario or a
  node that changes slot (`scenarios`), a bound node that does not fire
  (`activation`), a wrong execution time (`wcet`), a wrong mode period or a
  broken degraded bound (`mode_period`), a wrong latency or a missed process
  safety time (`latency`), an unknown variant (`pattern`). A missing
  scenario, a wrong figure, a missed process safety time and a broken bound
  fail no other record (figures that could not be computed aside).
- On 30 random designs of two applications sharing cards, with random fault
  units and loss reactions, the checker composes the same scenarios, its
  exact guaranteed periods, mode periods and latencies equal the tool's, and
  it fails the bounds of the modes that the tool reports as violated.

`tests/test_check_risk.py` covers the risk figure:

- *Agreement.* The checker's figure equals the evaluator's within its
  tolerance on:
  - the case study (PFH 1.028E-06 per hour);
  - the cold duplex of `data/risk` (5.369E-07, and 4.046E-06 when the slow
    spare misses the process safety time);
  - every record and variant of the library on cards with rates, with and
    without a process safety time that four of them miss;
  - 15 random designs of two applications with card or core units.
- *IEC comparison.* On 48 points per architecture of the IEC grid (T1 of 730
  and 8760 h, every λ_D and DC, β 10 %), the checker stays within 0.24 % of
  the closed forms where λ_D·T1 ≤ 0.01 and below them everywhere, as
  [Risk figure](#risk-figure) requires of the evaluator.
- *Mutations.* Each fails the `risk` record and no other: a misreported
  PFH, `unsafe` or `safe`; a card rate, the coverage, β or β_D changed after
  the evaluation was made; the latency coupling flipped.
- *Solution.* The uniformisation meets closed forms within its stated bound:
  1oo1, a stiff repairable pair over 11,000 expected repairs, and proof
  tests.

`tests/test_risk_extensions.py` covers the options of the risk figure:

- *Hand values.* The checker meets each closed form of
  [Risk figure options](#risk-figure-options) within a relative 1E-12.
- *Agreement.* With every option on, it agrees with the evaluator on the case
  study, every record and variant of the library, designs that recover on
  another card, and random designs of two applications.
- *Mutations.* An evaluation made with another value of an option, or with a
  misreported service, fails the `risk` record and no other.

`tests/test_safety_outputs.py` does the same for
[safety-related outputs](#safety-related-outputs): hand values, agreement on
random and on decoded designs, and an evaluation made with another
declaration, which fails `risk` and, where the outputs differ, `latency`.

---

## Reuse from SafeDSE

SafeDSE's input formats (SDF3 application graphs, both platform dialects, WCET
table, design constraints, safety specification, cost model) and its pattern
catalogue are reused, and pattern templates with modes extend the catalogue's
records ([inputs.md](inputs.md)). Its well-formedness checks, guarded superposition
([Patterns](#patterns)) and SDF-to-HSDF unfolding are carried over (the unfolding without
auto-concurrency self-loops, see [SDF to HSDF unfolding](#sdf-to-hsdf-unfolding)).
Its verifier and its exact period computation are not reused: the checker of
SafeSADF and its max-plus analysis are written independently, for the same
reason as above.

---

## Known limitations

- Communication is ideal (no bus delay, no buffer sizing).
- A search cannot be resumed, and an analysis that exceeds its time limit (60 s
  per SDF3 call) ends the whole run.
- Designs with health scenarios are costly to evaluate, mostly because of the
  SDF3 calls and the files written for them ([Time at scale](#time-at-scale)).
- Generated graphs have no feedback channels and no initial tokens, and their
  actors have no state ([Generated graphs](#generated-graphs)).
- SDF3's results carry six significant digits; exact values come from the
  reference analysis, whose run time grows with nodes times edges of the
  max-plus automaton.
- Parallel edges of an unfolded graph are kept, so a model may hold more
  persistent tokens than its throughput needs.
- Scenario switches happen at iteration boundaries (delayed detection).
- The detector and mode manager are trusted.
- Health scenarios assume a single fault of one unit
  ([Health scenarios](#health-scenarios-and-the-fault-hypothesis)).
- A recovery moves the lost nodes only, so the load cannot be rebalanced. It
  assumes a checkpoint that survives the fault and that costs nothing to
  write ([Recovery bindings](#recovery-bindings)). The choice between promotion
  and partitioning is not optimal for nodes with two cores
  ([Costs and memory of a recovery](#costs-and-memory-of-a-recovery)), and the
  exhaustive enumeration does not take problems with recoveries.
- Applications with scenarios: all scenarios share one binding and one set of
  priority genes, and the exhaustive enumeration does not take them. The
  takeover latency is an upper bound when an application's state
  machine does not let every scenario follow every other. Tokens of a channel
  that changes its rates between scenarios are carried over by name; a
  multi-rate switch with tokens in transit is approximated
  ([Applications with scenarios](#applications-with-scenarios)).
- The risk figure leaves out per-execution and systematic failures
  ([Risk figure](#risk-figure)). A coverage belongs to a card or a core type,
  not to a pattern, and one start-up failure probability and one dormancy
  factor hold for all patterns. Unless its options are used, it ignores the
  dormancy of cold spares, assumes that takeovers start and proof tests find
  every failure, and counts a stop as safe
  ([Risk figure options](#risk-figure-options)). Unless the problem declares
  its safety-related outputs, a wrong value of any actor is dangerous
  ([Safety-related outputs](#safety-related-outputs)).
- The takeover latency assumes fail-silent failures detected by timeout at
  the WCET, and stops at the first post-fault iteration
  ([Takeover latency](#takeover-latency)).
- A design file that leaves out a component which fires in no health
  scenario, instead of listing it as [idle](#idle-nodes), is accepted, and
  its cost lacks that component. The decoder always lists it.
- The evaluator can reject a design whose exact takeover latency *equals* the
  process safety time. Its figure is measured against a reference period
  raised by the back end's tolerance, and for periods above half the process
  safety time the excess can be larger than the tolerance on the bound: in
  the case study with a process safety time of 45, the exact latency 45 is
  reported as 45.0005 and counted as late. The checker decides exactly and
  accepts it. The error is on the safe side: a design that is late is never
  accepted. A bound stated slightly above the intended value avoids it.
- Pattern modes are absorbing after a single permanent fault. A
  per-execution recovery (the recovery block's retry) has its worst case only
  under the `unrestricted` hypothesis, and a reaction cannot shed another
  actor ([Pattern library](#pattern-library)).
- Every role of a pattern carries the actor's required SIL; `sil_offset`
  (a doer developed below its checker's SIL) is not used yet.
- The per-component development multipliers of the catalogue are not priced
  ([Cost terms and SIL provisioning](#cost-terms-and-sil-provisioning)).
- Partitioning is priced per core; a one-off cost of the isolation argument
  would change the economics when several cores are partitioned.
- Applications that share a core have one common period
  ([Periods of several applications](#periods-of-several-applications)).
- The checker composes health scenarios under the single-fault hypothesis
  only, and checks the risk figure of designs with health scenarios only.
  For a self-loop on an owner with
  an explicit voter, the superposition and the documented rule differ
  ([Independent checker](#independent-checker)).
- By default the decoder offers interchangeable core slots separately, so equivalent
  designs are distinct genotypes
  ([Interchangeable core slots](#interchangeable-core-slots)). Its lookahead
  stays within one actor copy; a node whose candidates are removed by the
  nodes of other actors (forbidden promotion, modes without WCET entries) is
  bound against a rule and reported as a violation.
- All health scenarios of a decoded design share one base order per core
  ([Health scenarios of a decoded design](#health-scenarios-of-a-decoded-design)).
- The operator
  settings were chosen for NSGA-II with the decoder on two SafeDSE instances
  ([Reference runs](#reference-runs)); they are defaults, not tuned per
  problem, and find the optimum of `rasta_nvp` in only half of the runs at
  30,000 evaluations. A cached design is not analysed again within a run, but nothing
  is cached across runs.

# Architecture

SafeSADF is a Python package with an external analysis kernel (SDF3). This
document describes its parts and their interfaces. The
reasons behind the choices are in [design.md](design.md), the input formats
in [inputs.md](inputs.md), the patterns of the library in
[patterns.md](patterns.md), the commands in [usage.md](usage.md).

## Pipeline

```
 inputs (XML, YAML)        model          patterns              decode
 ------------------        -----          --------              ------
 application graphs  ─┐                   superposed graph,     genome ──► Design
 platform, WCETs      ├──► Problem   ──►  pattern templates, ──►  (decoder: placement,
 safety specification │    (immutable)    health scenarios         SIL limits, static
 cost model           │                                            orders by construction)
 pattern catalogue   ─┘                                                │
                                                                       ▼
 search (pymoo) ◄── objectives, constraint violations ◄── evaluate: binding-aware
                                                          FSM-SADF model per design
                                                          ──► AnalysisBackend (SDF3)
 reported designs (JSON) ──► check (independent) ──► check log
```

1. **model** reads the inputs into one immutable `Problem`.
2. **patterns** superposes every admissible pattern on the application graph
   (each actor gets component slots guarded by its pattern choice) and turns
   the chosen patterns' modes into the system's health scenarios and the
   scenario state machine.
3. **decode** turns a fixed-length genome into a `Design`: pattern and
   variant per actor, binding and static order per health scenario, core
   modes. The platform follows from the binding.
4. **evaluate** builds the binding-aware FSM-SADF model of a design, has it
   analysed through the `AnalysisBackend` interface, and computes the
   objectives (cost, nominal period, risk) and the constraint violations
   (throughput per mode, takeover latency, memory).
5. **search** wraps decode and evaluate as a pymoo problem.
6. **check** re-validates a reported design from the input files and the
   design file alone, and compares the figures that the tool reports (the
   evaluation file) with its own.

## Packages and modules

Status: **done** means implemented and tested; a remark in brackets says
what the module leaves out or where that part lives.

| Module | Responsibility | Status |
|---|---|---|
| `model/fsmsadf.py` | FSM-SADF model: scenarios, channels with named persistent tokens, FSM; validation on construction (token sets match across transitions, every state reachable) | done |
| `model/{sdf,platform,wcet,safety,cost,constraints}.py` | parsers into immutable data: SDF application graphs with repetition vector, platform with slot expansion, WCET table, safety specification (with fault unit, loss reactions and migration delay), cost model, design constraints (with per-mode bounds) | done |
| `model/problem.py` | `Problem` and `load_problem`: the problem file, and the checks across inputs | done |
| `model/errors.py` | `InputError`: file, element and reason of a malformed input | done |
| `model/catalogue.py` | pattern catalogue: SafeDSE's records, strict reading, well-formedness checks on construction; templates with modes (`detector`, `variants`, `reactions`; `RoleState`, `LocalMode`, `Reaction`, `Variant`, `PatternTemplate`) and their checks | done |
| `data/patterns_modes.yaml` | the pattern library: six templates with modes and their sources ([patterns.md](patterns.md)) | done |
| `model/fsmsadf_input.py` | SDF3's FSM-SADF files: the whole file (`read_fsmsadf`, `FsmSadfFile.to_model` for analysis; free initial tokens kept) and applications with scenarios of their own (`ScenarioApplication`: a graph per scenario, the state machine over the scenarios) | done |
| `patterns/superpose.py` | guarded superposition at SDF level: admissible patterns per actor (SIL, fault model, exact placeability; for an application with scenarios, those admissible in every graph that holds the actor), component slots, guards, explicit-voter rerouting, placement relations at SDF level and per firing copy; one superposition per scenario graph | done |
| `patterns/modes.py` | composition of pattern modes into health scenarios: fault units, lost roles, matching reactions and loss reactions, nominal, takeover and post-fault scenarios with their firing nodes, services and the applications that lose the output of the iteration of the fault; output nodes per application; the state machine of the fault hypothesis and its product with the applications' machines (combined scenarios `<health>__<application scenario>`); the nodes that a loss moves to other slots, and their slots (recovery bindings); static orders per scenario from base orders | done |
| `design.py` | the explicit design (pattern and variant per actor; mode, provisioned SIL and partitioning per used core slot; static order per core slot and health scenario; the slots of idle nodes) and its canonical, versioned JSON form; structural validation; the types that decoder and evaluator share (`DesignMismatch`, `Violation`) | done |
| `decode/layout.py` | genome layout: pattern, binding, priority, core-mode and recovery blocks of random keys, bounds, gene names, placement order of the nodes; the pattern gene picks a pattern and its variant; one set of genes for all scenarios of an application, over the union of its scenario graphs | done |
| `decode/decoder.py` | decoder from genome to design: activation, placement with candidates and lookahead, provisioning, list scheduling (per combination of application scenarios), recovery slots by genes or by a fixed rule, health scenarios and idle nodes, violations | done |
| `decode/provision.py` | SIL provisioning of a core: promotion versus partitioning | done |
| `evaluate/bag.py` | binding-aware scenario graphs on unfolded graphs (each firing copy bound and ordered) or hand-written homogeneous graphs: one static-order cycle and one token per core, token parking; merging the graphs of applications that share cores; one model per group of applications for a mapped design with one or more scenarios (each taking the graph of its application scenario), its state machine restricted to the group | done |
| `model/hsdf.py` | SDF to HSDF unfolding with provenance (`parent`, `copy_index`), copy names that are the same in every scenario of an application, and the three unfolding checks (used by `patterns`, `decode` and `evaluate`) | done |
| `evaluate/backend.py` | analysis interface and its exceptions | done |
| `evaluate/sdf3_xml.py`, `evaluate/sdf3_backend.py` | SDF3 XML writer (with output actors and scenario sequences); analysis by the SDF3 command-line tools | done (throughput, latency) |
| `evaluate/cache.py` | `CachingBackend`: answers of an analysis back end, kept by the canonical content of the analysed model | done |
| `evaluate/evaluator.py` | timing of a model (guaranteed throughput, period per scenario); evaluation of a static design against its problem: period per application (applications that share cores grouped), costs, memory, violations; the evaluation file | done (static designs) |
| `evaluate/cost.py` | cost terms (hardware, development, partitioning, patterns, promotion), implemented SIL by rule 2 | done |
| `evaluate/timing.py` | per-mode timing of a design with health scenarios: checks against the composition, guaranteed throughput per group, period per health mode (the region of its scenarios), takeover latency per application and fault unit (alternation over application scenarios), violations of the per-mode bounds and process safety times | done |
| `evaluate/analysis.py` | analysis of one design with health scenarios: timing, costs and memory over the bound nodes, idle ones included, risk; the evaluation file with mode periods, latencies and the risk figure | done |
| `evaluate/risk.py` | risk figure: a Markov chain per application over the health modes (failure rates per fault unit, coverage, common cause, takeover latency against the process safety time, optional repair and proof tests), PFH over the mission time | done |
| `search/objectives.py` | metrics that can be objectives, the constraint vector (one entry per kind of violation, normalised), `Outcome`, design digest | done |
| `search/operators.py` | block crossover (actor units, priority and mode genes), block mutation with join, duplicates by decoded design, write-back of repaired genes | done |
| `search/problem.py` | `Worker` (decode and evaluate one genome), `SearchProblem` (the pymoo problem: per-run cache by design digest, process pool) | done |
| `search/exhaustive.py` | every design of a tiny problem, its exact front and result files | done |
| `search/algorithms.py` | NSGA-II, NSGA-III and SMS-EMOA with the shared operators | done |
| `search/indicators.py` | hypervolume and IGD+ against a reference front; the front of a run at a budget | done |
| `search/run.py` | seeded runs and their switches: reported front, re-evaluation and checker of every reported design, result files | done |
| `search/profile.py` | time spent decoding, evaluating and in the analysis back end, per process and summed | done |
| `tools/generate_graph.py` | random SDF and FSM-SADF graphs from a seed, each with its WCET table, safety specification, constraints and problem files | done |
| `check/maxplus.py` | exact max-plus analysis in rationals: scenario matrices, guaranteed period and throughput, period of a region, per-scenario period, deadlock, latency of a scenario sequence against a reference period; plain-data input | done |
| `check/inputs.py`, `check/files.py` | the checker's own readers of the problem file and every input format (templates with modes, fault units, loss reactions, per-mode bounds, FSM-SADF applications), of the design file and of the evaluation file | done |
| `check/structure.py` | the checker's own admissibility, slot layout, direct application of the chosen patterns, repetition vector and unfolding | done |
| `check/modes.py` | the checker's own composition of health scenarios (single fault) and exact timing: groups, period per health mode, takeover latency | done |
| `check/risk.py` | the checker's own risk figure: the chain per application from its composition, rates and exact latencies, solved by uniformisation in decimal arithmetic with a stated error bound | done |
| `check/checker.py`, `check/__main__.py` | the independent checker: records per check, exact periods per group of applications, periods per mode, latencies and the risk figure of designs with health scenarios, comparison with the evaluation file, check log; `python -m safesadf.check` | done (risk of designs with health scenarios only) |
| `cli.py` | `safesadf search`, `safesadf analyse` | done (the checker is `python -m safesadf.check`) |

## Import rule

Imports go one way: `model` ← `patterns` ← `decode`, `evaluate` ← `search`.
`decode` and `evaluate` do not import each other; what both need lies below
them: the unfolding in `model/hsdf.py`, and `DesignMismatch` and `Violation`
in `design.py`. `design.py` imports nothing from the package, and every
subpackage except `check` may import it. `check` imports nothing from the other subpackages, so
that agreement between checker and evaluator is evidence rather than a shared
mistake ([design.md](design.md#independent-checker)). `search` may import every
other subpackage, `check` included: it has the checker re-validate the designs
it reports. Nothing imports `search` except `cli.py`.

## Interfaces

The main names of every module, as a map into the code; the docstrings are
the reference:

```python
# model/fsmsadf.py
Channel(name, src, dst, tokens=(), prod=1, cons=1, free=0)   # tokens: persistent token names;
                                                         # free: initial tokens without a name
Scenario(name, exec_time: Mapping[str, int], channels)
State(name, scenario, successors)
FsmSadf(name, scenarios, states, initial, detector=None)
FsmSadf.isolated(scenario) -> FsmSadf                    # one scenario repeating forever
FsmSadf.region(scenarios, complete=False) -> (FsmSadf, ...)  # restricted, one per start state

# model/fsmsadf_input.py (docs/inputs.md#applications-with-scenarios)
read_fsmsadf(path) -> FsmSadfFile(name, scenarios, states, initial, path).to_model() -> FsmSadf
parse_scenario_app(path) -> ScenarioApplication(name, graphs: {scenario: SdfGraph},
                                                successors, initial)
ScenarioApplication.scenarios, .actors, .actor_names, .actor(name), .graph(scenario)
is_fsmsadf(path) -> bool

# model/hsdf.py
unfold(g: SdfGraph) -> HsdfGraph(name, nodes, edges, repetition)
HsdfNode(name, parent, copy_index, type, exec_time, state_size)  # name: actor or actor__k
HsdfEdge(name, src, dst, tokens, channel, index, token_size)    # name: channel or channel__k
HsdfGraph.node(name), .copies(parent), .node_names
check_unfolding(g, h) -> list[str]                              # empty: the three properties hold

# evaluate/bag.py
AppChannel(src, dst, tokens=0, name=None)
MappedScenario(name, exec_time, channels, schedule: Mapping[core, Sequence[actor]])
HsdfScenario(name, graph: HsdfGraph, exec_time: Mapping[node, int],
             schedule: Mapping[core, Sequence[node]])
build(name, scenarios, transitions, initial, detector=None) -> FsmSadf
core_token(core), token_names(edge, tokens)                      # generated token names
merge(name, graphs) -> HsdfGraph; qualify(k, name) -> "A<k>_<name>"   # applications sharing cores
BoundScenario(name, orders: {slot: (app.node, ...)}, exec_time: {app.node: int},
              graphs: {app: application scenario})
group_models(graphs: {app: HsdfGraph | {scenario: HsdfGraph}}, scenarios, transitions, initial)
    -> (GroupModel, ...)
GroupModel(applications, model: FsmSadf); core_name(slot) -> "c<slot>"   # core of a slot

# evaluate/backend.py
class AnalysisBackend(Protocol):
    rel_tol: float
    def throughput(self, model: FsmSadf) -> float        # raises Deadlock, never returns 0
    def latency(self, model: FsmSadf, sequence: ScenarioSequence, period: float,
                output: str) -> float                     # raises LatencyUndefined, Deadlock
ScenarioSequence(repeat, then: (element, ...), forever)  # repeat* then forever^omega; an element
                                                        # is a scenario or a tuple of them
ScenarioSequence.regex() -> "repeat*,a,(b+c).forever@", .scenarios
# exceptions: AnalysisError > Deadlock, InconsistentModel, AnalysisTimeout, ToolNotFound,
#             LatencyUndefined

# evaluate/cache.py (docs/design.md#cache-of-analysis-results)
CachingBackend(backend).hits, .misses                    # an AnalysisBackend; one question, one analysis
canonical(model) -> (FsmSadf, {scenario: new name})

# evaluate/evaluator.py
Evaluator(backend=None).timing(model) -> Timing(throughput, period: Mapping[str, float])
Evaluator.evaluate(problem, design, superposition=None)          # static designs (one health scenario)
    -> Evaluation(period: {app: float}, groups: ((app, ...), ...), costs: Costs,
                  memory: {slot: (used, capacity)}, violations: (Violation(kind, subject, amount), ...))
Evaluation.objectives -> (total cost, worst period); .worst_period, .feasible
Evaluation.exec_time -> {scenario: {app.node: int}}, .problem
Evaluation.to_dict(), .to_json(), .save(path)                    # the evaluation file
Evaluator.models(problem, design, superposition=None) -> (GroupModel(applications, model), ...)
# raises DesignMismatch when the design does not fit the problem

# evaluate/timing.py (docs/design.md#per-mode-timing, #takeover-latency)
mode_timing(problem, design, backend=None, superposition=None, hypothesis="single_fault",
            latency=True)
    -> ModeTiming(health: HealthModel, groups: (GroupTiming, ...), exec_time, violations,
                  latencies: (Latency, ...), with_latency: bool)
ModeTiming.period(app), .mode_periods(app) -> {health mode: float}, .group(app), .feasible
ModeTiming.latency(app) -> {unit: float}; .late(app) -> {unit}    # latency above the PST
checked_health(problem, design, superposition=None, hypothesis=...) -> HealthModel
GroupTiming(applications, throughput, period: {scenario: float},
            mode_period: {health mode: float}).guaranteed_period
Latency(application, unit, value, reference, nominal, fault, output_lost, sequence)
mode_models(problem, design, superposition=None, hypothesis=...) -> (GroupModel, ...)
latency_queries(health, group: GroupModel) -> (LatencyQuery(application, model, sequences:
    {unit: ScenarioSequence}, lost: {unit: bool}), ...)  # model: with OUTPUT "_out", LOST, END
# violations: Violation("period", app, amount), Violation("mode_period", "<app> in <mode>", amount),
#             Violation("latency", "<app> on loss of <unit>", amount)

# evaluate/analysis.py (docs/design.md#analysis-of-a-design)
analyse(problem, design, backend=None, superposition=None, latency=True, with_risk=True)
    -> Analysis(problem, timing: ModeTiming, costs: Costs | None, memory, violations, risk)
Analysis.worst_period, .feasible, .to_dict(), .to_json(), .save(path)   # the evaluation file with
                                                         # mode_periods, latency and risk

# evaluate/risk.py (docs/design.md#risk-figure)
risk(problem, design, timing: ModeTiming | None = None, backend=None, superposition=None)
    -> Risk(pfh, applications: {app: AppRisk}, mission_time)     # raises InputError
AppRisk(application, pfh, unsafe, safe, chain: Chain,             # unsafe, safe: at mission time
        service: Service(operational, degraded, stop_rate) | None)
risk_chain(problem, health, app, rates: {unit: float}, late=(), params: RiskSpec | None = None)
    -> Chain(states, rates: {(from, to): float}, initial, tests: {state: state}, test_interval)
Chain.rate(a, b), .generator(), .distribution(t) -> {state: probability},
     .occupancy(t) -> {state: expected fraction of the time}
risk_obstacle(problem) -> str | None                      # why the figure is undefined for the problem
unit_rates(problem, health) -> {unit: float}; ccf_groups(problem, health) -> (frozenset, ...)
drives_output(problem, health, app.node) -> bool
unit_coverage(problem, health, params) -> {unit: float}
starting(health, app, unit) -> {app.node}                 # what the reaction to a loss must start
service_measure(health, app, chain, mission) -> Service
# states: nominal, post_<unit>, latent_<unit>, hidden_<unit>, safe, unsafe

# evaluate/cost.py
Costs(hardware, development, partitioning, patterns, promotion).total
NodeDemand(node, slot, required, baseline)
costs(problem, cores, demands, patterns) -> Costs
implemented_sil(demand, core_config, allow_promotion=True) -> int

# decode/ (docs/design.md#genome-and-decoder)
Decoder(problem, superposition=None, recovery="genes" | "rule",
        constraint_handling="decoder" | "repair" | "penalty",
        symmetry="none" | "card_type" | "template_type", always_firing=False)
                                                       # raises InputError if no genome can be decoded
Decoder.layout -> Layout; Decoder.decode(genome) -> Decoded(design, violations, genome)
                                              # genome: the repaired one, with "repair" only
decode(problem, genome, superposition=None, recovery="genes", **switches) -> Decoded
# genome: a sequence of layout.size reals in [0, 1]; ValueError otherwise; never fails within bounds
Layout(patterns: (PatternGene(actor, options), ...), nodes: (NodeSlot, ...),
       modes: (ModeGene(slot, modes), ...), fixed: {actor: PatternChoice}, notes,
       recovery: (index of a node with a recovery gene, ...))
# options: (PatternChoice(pattern, variant), ...); Layout.alleles() -> {actor: options}
Layout.size, .lower, .upper, .names, .actors,
      .blocks: {"pattern"|"binding"|"priority"|"mode"|"recovery": slice}
NodeSlot(name, app, node, parent, owner, copy, key, task_type, required, baseline, patterns, group)
build_layout(problem, superposition=None, recovery="genes", always_firing=False) -> Layout; key_index(key, n) -> int   # floor(key * n), capped
Decoder.placement(alleles, mode), .dependencies(alleles, active), .assemble(alleles, mode, orders)
                                                       # the decoder's steps, used by the enumeration
provision(problem, slot, mode, demands) -> CoreConfig  # rule 2; promotion versus partitioning
SCENARIO = "nominal"                                   # the health scenario of a static design

# check/maxplus.py (plain-data input, imports nothing from safesadf; exact Fractions)
scenario_matrix(scenario) -> {final_token: {initial_token: delay}}
Model(data)                     # the plain data read once, each scenario executed once;
                                # every `model` below is plain data or a Model
period(model, scenario), guaranteed_period(model), throughput(model) -> Fraction
region_period(model, {state: (next state, ...)}) -> Fraction   # any of these states may start
max_cycle_mean(succ) -> Fraction | None
latency(model, {"repeat", "then", "forever"}, period: int | Fraction, output) -> Fraction
# raises InvalidModel, Deadlock, Unbounded, Undefined (latency: reference below a cycle time)

# check/ (imports nothing from the other subpackages)
Checker(problem_path)                                            # raises CheckInputError
Checker.check(design_path, evaluation_path=None) -> Report
check(problem_path, design_path, evaluation_path=None) -> Report # an unreadable problem is a failing record
Report(records, inputs, figures).ok, .failed(kind=None), .records_of(kind), .to_json(), .save(path)
Record(kind, ok, subject, detail, data)                          # one entry of the check log
python -m safesadf.check --problem P --design D [--evaluation E] [--json-report R] [--quiet]
                                                                 # exit status 0 or 1
# check/modes.py: the checker's composition (single fault) and exact timing
compose(problem, patterns, choice: {app: {actor: (pattern, variant)}}, binding, others=())
    -> Composition(scenarios: {name: Combined}, transitions, initial, units, actives, outputs)
Composition.moving: {unit: {app.copy}}, .settled: {unit: {app.copy: slot}}   # who must move, and where to
Composition.held(health, unit), .awaited(unit) -> {(app, node)}
groups(problem, composition, orders, times) -> [Group(apps, copies, model, load, exact, observed)]
mode_period(group, scenarios), reference(group, nominal) -> Fraction
latency(composition, group, app, unit) -> (value, mu, nominal, fault, lost) | None
Composition.roles: {(app, node): (actor, pattern | None, role)}, .node_of: {app.copy: (app, node)}
# check/risk.py: the checker's risk figure (docs/design.md#independent-checker)
unit_rates(problem, composition) -> {unit: Fraction}      # raises NoRates (node units, missing rate)
ccf_groups(problem, composition) -> (frozenset[unit], ...)
chain(problem, composition, app, rates, groups, late, risk) -> Chain(states, rates: {(a, b): Fraction},
                                                                     tests: {state: state})
solve(chain, mission, interval=None) -> Solution(probability: {state: Decimal}, bound: Decimal)
time_spent(chain, mission, interval=None) -> Solution     # the expected fraction of the mission
beginning(composition, app, unit) -> {(app, node)}        # what the reaction to a loss must start
leans_on(problem, composition, app, unit, failed) -> bool
app_figure(problem, composition, app, rates, groups, late) -> AppFigure(application, pfh, unsafe,
    safe, bound, chain, late, service: ServiceFigure | None)

# design.py (imports nothing from the package; a malformed design raises DesignError)
DesignMismatch(ValueError)                                       # a design that does not fit its problem
Violation(kind, subject, amount)                                 # a constraint a design breaks
PatternChoice(pattern, variant="default")
CoreConfig(mode, sil, partitioned=False)
Design(patterns: {app.actor: PatternChoice}, cores: {slot: CoreConfig},
       scenarios: {health scenario: {slot: (app.node, ...)}}, problem=None)
Design.binding(scenario) -> {app.node: slot}, .used_slots() -> frozenset[slot]
Design.to_json() -> str, Design.from_json(text), .save(path), Design.load(path)
split_node("app.node") -> ("app", "node")

# model/ (all immutable; a malformed input raises InputError)
load_problem(path) -> Problem(name, applications, platform, wcet, constraints, safety, cost_model,
                              catalogue)
Problem.required_sil(app, actor), .period_bound(app, mode="nominal"), .loss_reaction(app, actor),
        .process_safety_time(app) -> int | None,
        .cost_profile,
        .wcet_key(app, actor, scenario=None), .wcet_of(app, actor, core_type, mode, scenario=None),
        .graphs(app) -> ((scenario | None, SdfGraph), ...), .has_scenarios, .modal, .recovers,
        .output_actors(app, scenario=None) -> (actor, ...), .safety_actors(app) -> {actor},
        .require_static(what)      # InputError for scenario applications: static evaluator, enumeration
# applications: SdfGraph or ScenarioApplication (an SDF3 file of type "fsmsadf")
SdfGraph(name, actors, channels).repetition_vector() -> {actor: int}, .sinks -> (actor, ...)
Platform(name, templates, fcrs, slots, core_types, bus)       # slots: one per candidate core
Platform.template(name) -> FcrTemplate(..., failure_rate, coverage);
CoreType(..., failure_rate, coverage)
WcetTable.get(task_type, core_type, mode) -> int | None       # None: the binding is forbidden
SafetySpec(..., risk: RiskSpec | None, recovery: RecoverySpec | None,
           applications: {app: ApplicationSpec}).application(app) -> ApplicationSpec
ApplicationSpec(safe_state=True, outputs=(), safety_related=True)   # docs/design.md#safety-related-outputs
CostModel, CostProfile, DesignConstraints                     # docs/inputs.md
RecoverySpec(restart: int, transfer: Fraction).delay(state_size) -> int
RiskSpec(coverage, beta, mission_time, beta_detected=beta, repair_time=None,
         proof_test_interval=None,                            # hours
         dormancy=1.0, dormant_coverage=None, startup_failure=0.0, proof_test_coverage=1.0,
         failed_spare="safe", service=False)                  # docs/design.md#risk-figure-options

# model/catalogue.py
load_catalogue(path) -> Catalogue(patterns, path); Catalogue.ids, .pattern(id)
Pattern(id, components, edges, input_fanout, output_from, placement, achieves_sil,
        covers_faults, failure_mode, voter, ...)              # construction runs check_pattern
Pattern.roles, .component(role), .placements(faults), .admits(sil, faults)
Component(role, wcet_type, sil_offset).wcet_key(owner_key)
PatternEdge(src, dst, tokens), Placement(relation, members, fault), GeneralScenario(...)
check_pattern(p) -> list[str], faults_of(fault_model) -> frozenset[str]

# patterns/superpose.py
superpose(problem, catalogue=None) -> Superposition(catalogue, faults, applications,
                                                     scenario_apps: {app: {scenario: AppSuperposition}})
Superposition.application(name) -> AppSuperposition; .scenario(app, scenario) -> AppSuperposition
AppSuperposition(base, graph, applicable, slots, channel_guards, placements, role_nodes, notes)
    .owner(node), .node_of(actor, pattern, role), .guard(channel) -> Guard
    .node_active(node, choice), .active_graph(choice) -> SdfGraph       # choice: {actor: pattern id}
    .active_placements(choice), .copy_placements() -> (CopyPlacement(u, v, copy, relation, owner, patterns), ...)
ComponentSlot(name, owner, index, wcet_type, wcet_key, roles: {pattern: role}).patterns
relation_holds(relation, slot_a, slot_b) -> bool                      # SAME, DIFFERENT, DIFFERENT_FCR, DIVERSE
Guard(terms: ((actor, frozenset[pattern]), ...)).holds(choice), .conjoin(actor, patterns)
PlacementPair(u, v, relation, owner, patterns)
admissible(problem, catalogue, app, actor, scenario=None) -> (pattern ids, notes)
placement_obstacle(problem, app, actor, pattern, faults, scenario=None) -> str | None
slot_layout(patterns) -> (wcet types of slots, slot of each component per pattern)

# patterns/modes.py (docs/design.md#health-scenarios-and-the-fault-hypothesis)
compose(problem, patterns: {app.actor: PatternChoice}, binding: {app.copy: slot},
        superposition=None, hypothesis="single_fault",
        recover: (Loss) -> {app.copy: slot} = None) -> HealthModel   # raises DesignMismatch
Loss(unit: FaultUnit, closed: {slot}, copies: (app.copy, ...), firing: {app.copy: {wcet key}})
health_model(problem, design, superposition=None, hypothesis="single_fault") -> HealthModel
HealthModel(scenarios, machine: StateMachine, units, hypothesis,
            graphs: {app: HsdfGraph | {scenario: HsdfGraph}},
            copies: {app.node: (app.copy, ...)}, outputs: {app: (app.node, ...)},
            roles: {app.node: NodeRole(actor, pattern, role)},
            scenario_copies, scenario_outputs,
            home: {app.copy: slot}, moves: {unit: {app.copy: slot}}).names,
            .binding(scenario), .moved(scenario), .recovery -> {app.copy: slot},
            .held(health, unit) -> {app.node},
            .transitions, .initial, .scenario(name), .firing_copies(name) -> {app.copy: wcet key},
            .health_modes, .in_mode(health), .service(health, app), .mode_firing(health, app),
            .node_copies(node, name), .output_nodes(app, name)
HealthScenario(name, kind: nominal|takeover|post, unit, firing: {app.node: wcet key},
               modes: {app: nominal|takeover|operational|degraded|fail_safe},
               lost: {app},                     # apps that lose the output of the fault iteration
               health, app_scenarios: {app: scenario})   # name: <health>__<app scenario>...
FaultUnit(name, members: {app.node}, slots, guests: {app.node})
fault_units(problem, binding, copies, granularity=None, guests={}) -> (FaultUnit, ...)
StateMachine(transitions, initial).states; product(machines) -> (StateMachine, {state: parts})
scenario_orders(model, base: {slot: (app.copy, ...)} | (app.copy, ...))
    -> {scenario: {slot: (app.copy, ...)}}               # moved copies need the one sequence

# search/ (docs/design.md#search)
Settings(evaluations=10000, pop_size=100, seed=1, objectives=("total_cost", "period"),
         workers=1, crossover=0.9, mutation={block: rate}, sigma=0.1, join=0.5,
         analysis_cache=True, recovery="genes", algorithm="nsga2",
         constraint_handling="decoder", symmetry="none", always_firing=False)
run(problem_path, settings=Settings(), out=None, backend=None, check=True) -> RunResult
RunResult(settings, problem, front: (FrontMember, ...), evaluations, analysed, feasible,
          seconds, out).best(objective), .checked
FrontMember(rank, digest, evaluation, objectives, design: Design,
            figures: Evaluation | Analysis, check_ok)
SearchProblem(problem_path | Problem, objectives, backend=None, workers=1, analysis_cache=True,
              **switches)                                # pymoo; switches: the Decoder's
    .cache: {digest: Outcome}, .genome: {digest: genome}, .log: [LogEntry], .digests(X), .close(),
    .repaired(X) -> X
Worker(problem, objectives, backend=None, analysis_cache=True, **switches).decode(g),
    .evaluate(decoded, full=False), .rate(decoded) -> Outcome, .outcome(g) -> Outcome
Outcome(digest, objectives, constraints, violations, evaluated).feasible, .violation
METRICS: {name: (Evaluation | Analysis, Design) -> float}   # total_cost, period, pfh, ...
CONSTRAINTS = (placement, promotion, wcet, period, memory, mode_period, latency, sil)
check_metrics(problem, names)                         # InputError when an objective lacks its inputs
enumerate_designs(problem | Decoder, symmetry=True) -> Iterator[Design]
exhaustive(problem_path, objectives, out=None, keep="front" | "all", symmetry=True, workers=1,
           backend=None, check=True, analysis_cache=True, limit=200000) -> ExhaustiveResult
ExhaustiveResult(problem, objectives, symmetry, designs, feasible,
                 members: (ExhaustiveMember, ...), out).front, .checked   # LimitExceeded beyond limit
constraint_vector(problem, decoder_violations, evaluation) -> tuple[float, ...]
BlockCrossover(layout, prob, swap=0.5), BlockMutation(layout, rates, sigma, join),
DesignDuplicates(keys), GenomeRepair(repaired), crossover_units(layout),
non_dominated(points) -> [index]
# search/profile.py (docs/design.md#profile-of-a-run)
Profile(decode_seconds, evaluation_seconds, analysis_seconds, tool_seconds, analysis_calls,
        analysis_cache_hits).add(other)                  # SearchProblem.profile, RunResult.profile
TimedBackend(backend).seconds, .tool_seconds, .calls     # an AnalysisBackend; Sdf3Backend.tool_seconds
Worker.take_profile() -> Profile                         # since the last call
# tools/generate_graph.py (docs/design.md#generated-graphs)
generate(Parameters(actors, seed, ...), out, platform=None) -> Path
# search/algorithms.py, search/indicators.py (docs/design.md#algorithms, #quality-indicators)
build_algorithm(name, n_obj, pop_size, **operators), ALGORITHMS: {name: shown name}
read_front(run_dir, evaluations=None) -> (objective names, points), reference_front(fronts)
hypervolume(points, reference, margin=0.1), igd_plus(points, reference)
# backend: a picklable callable without arguments returning an AnalysisBackend; None: SDF3
safesadf search PROBLEM --out DIR [--seeds 1-10] [--evaluations N] [--pop-size N]
                [--objectives a,b] [--workers N] [--mutation BLOCK=R] [--join P] [--no-check]
                [--no-analysis-cache] [--recovery genes|rule] [--algorithm nsga2|nsga3|sms-emoa]
                [--constraint-handling decoder|repair|penalty]
                [--symmetry none|card_type|template_type] [--always-firing]
safesadf analyse PROBLEM DESIGN [--evaluation OUT] [--json OUT] [--check] [--no-latency]
                 [--no-risk]                     # exit status 0, 1 (violation, check), 2 (input)
```

### Genome

Fixed length; one block per kind of decision; every gene a random key in
[0, 1] that picks entry `⌊k·n⌋` of its list ([design.md](design.md#genome)).

| Block | Gene | Decoding |
|---|---|---|
| Pattern | one per actor with more than one allele (admissible pattern with one of its variants, such as hot, warm or cold standby) | the pattern and variant; activates the pattern's component slots |
| Binding | one per node of the unfolded superposed graph (firing copy of an actor or a component slot), active or not; for an application with scenarios, of the union of its scenario graphs | index into the node's candidates: the slots, in slot order, whose type can be certified to the node's SIL and has, in the slot's mode, a WCET entry for every key the node takes in the chosen variant, that meet the placement relations with the nodes placed before it, and after which the rest of its group can still be placed |
| Priority | one per node | static order per core by priority-driven list scheduling, once per combination of application scenarios, which cannot deadlock |
| Core mode | one per core slot of a type with more than one operating mode | the mode (execution-time factor and price) of the core |
| Recovery | one per node whose actor has the loss reaction `recover`; none with the fixed rule ([design.md](design.md#fixed-recovery-rule)) | index into the node's candidates among the slots that survive the loss of its own unit, by the same rules as its binding ([design.md](design.md#recovery-genes)) |

SIL promotion and partitioning get no genes: the decoder takes, per core, the
cheaper of the two. A node without candidates is bound against a rule and
reported as a decoder violation
([design.md](design.md#violations-of-the-decoder)). Constraints that the
decoder cannot guarantee (throughput per mode, takeover latency, memory)
become violations of the evaluation; both kinds are handled by constrained
dominance ([design.md](design.md#search)).

### Design

A design (`design.py`) records, per actor, the pattern and its variant; per
health scenario, the static order of the nodes on every core slot it uses,
from which the binding follows; per core slot in use, its mode, provisioned
SIL and partitioning; and the slot of every node that fires in no scenario.
The platform (bought cards and cores), the implemented
SILs, execution times and the scenario state machine follow from these and
are not stored ([design.md](design.md#design)). The JSON form of a design
([inputs.md](inputs.md#design-file)) is the interface between search and
checker. `design.py` sits at the top of the package and imports nothing from
it, so `decode`, `evaluate` and `search` can share it. The checker does not
import it: it reads the JSON form with its own parser.

## Repository layout

```
src/safesadf/   the package
data/           input files for tests and examples (SafeDSE's inputs, problem files; the pattern
                library patterns_modes.yaml; modes/: the problems of the duplex and the
                doer/checker; library/: the reference chain of the pattern library)
examples/       hand-built models: duplex standby and doer/checker on two cores
tests/          pytest suite; tests marked sdf3 call the SDF3 tools
tools/          build_sdf3.sh, generate_graph.py
docs/           this documentation
third_party/    SDF3 sources and build (created by tools/build_sdf3.sh, not tracked)
```

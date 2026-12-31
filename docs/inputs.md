# Inputs

SafeSADF reads the input formats of [SafeDSE](https://github.com/SBU-CPS-Lab/SafeDSE)
(its `docs/inputs.md` describes them in full) and extends some of them for
pattern modes. Every input file in SafeDSE's `data/` directory that SafeSADF
reads loads (a test checks this when `SAFEDSE` points to a SafeDSE checkout)
and describes the static case: one mode in which every pattern component fires.

*Status: the parsers of the SafeDSE formats, the pattern catalogue
([below](#pattern-catalogue)) and the problem file are implemented
(`safesadf.model`), and so are the design file ([below](#design-file),
`safesadf.design`), the evaluation file and the check log
([below](#evaluation-file), `safesadf.evaluate.evaluator`, `safesadf.check`), and
the result files of a search ([below](#search-results), `safesadf.search`).
The independent checker reads all of these formats with readers of its own.
The extensions for pattern modes are implemented in the tool and in the
checker: the `detector`, `variants` and `reactions` keys, mode-specific WCET
keys, the fault unit, loss reactions, per-mode period bounds, the process
safety time ([below](#fault-units-loss-reactions-and-per-mode-bounds)), failure
rates, the parameters of the risk figure ([below](#risk-parameters)) and
`type="fsmsadf"` applications ([below](#applications-with-scenarios)).*

## Problem file

A small YAML file names the input files of one problem instance, so that a
problem is passed around as one path. Relative paths are relative to the
problem file. `load_problem(path)` reads the file and everything it names into
an immutable `Problem`.

```yaml
name: rasta_mixed                    # optional; default: the file name without extension
applications: [../apps/c_rasta.hsdf.xml]
platform: ../platform/mixed.xml
wcet: ../WCETs_mixed.xml
constraints: ../desConst.xml         # optional: no period bounds
safety: ../safety_rasta.xml          # optional: every actor SIL 0, fault model random_hw
cost_model: ../cost_model.xml        # optional: the cost terms need it
patterns: ../patterns.yaml           # optional: the pattern catalogue; superposition needs it
```

`applications`, `platform` and `wcet` are required; any other key is an error.
`data/problems/` holds one problem file per combination of the shipped inputs.
An application file of SDF3's `type="fsmsadf"` is an application with
scenarios of its own ([below](#applications-with-scenarios)).

What reading checks, beyond each file's own format
([reasons](design.md#input-checks)):

- every application graph is consistent and connected, and application names
  are unique;
- an actor named in the safety specification exists, as `actor` (every
  application's actor of that name) or `application.actor` (which takes
  precedence);
- the cost profile that the safety specification names exists in the cost
  model; without a name, the cost model's default profile applies;
- every actor has a WCET entry for at least one core type and mode of the
  platform; the error names the `<mapping>` element to add;
- a constraints file names at least one application of the problem (names of
  other applications are ignored, so one file can serve several problems).

Whether every actor has an admissible pattern is checked by superposition,
not when the problem is read ([design.md](design.md#admissible-patterns)).

The parsers are stricter than SafeDSE's where SafeDSE assumed a value
silently: a channel's port must exist and have the right direction; port rates
are required; execution times, WCETs and rates must be whole numbers; a second
WCET entry for the same task type, core type and mode is an error, not an
overwrite; boolean attributes are `true` or `false`; a cost profile has a
multiplier for every SIL 0 to 4; a core model that appears twice in a platform
is declared identically both times.

Every malformed input raises `InputError` with a message of the form
`file: <element name='...'>: what is wrong`, for example
`app.xml: <channel name='ch'>: srcPort='x': actor 'a' has no such port`.

## Applications with scenarios

An application with scenarios of its own is an SDF3 FSM-SADF file
(`<sdf3 type="fsmsadf">`), as SDF3 writes and reads it; the reasons are in
[design.md](design.md#applications-with-scenarios). `data/case_study/uav.fsmsadf.xml`
is an example; shortened:

```xml
<sdf3 type="fsmsadf">
  <applicationGraph name="uav">
    <fsmsadf>
      <scenariograph name="g_lo">
        <actor name="Nav" type="Nav_LO"> <port name="to_stab" type="out" rate="1"/> ... </actor>
        <channel name="nav_stab" srcActor="Nav" srcPort="to_stab" dstActor="Stab" dstPort="from_nav"/>
      </scenariograph>
      <scenariograph name="g_hi"> <actor name="Nav" type="Nav_HI"> ... </scenariograph>
    </fsmsadf>
    <fsmsadfProperties>
      <scenarios> <scenario name="lo" graph="g_lo"/> <scenario name="hi" graph="g_hi"/> </scenarios>
    </fsmsadfProperties>
    <fsm initialstate="lo">
      <state name="lo" scenario="lo"> <transition destination="lo"/> <transition destination="hi"/> </state>
      <state name="hi" scenario="hi"> ... </state>
    </fsm>
  </applicationGraph>
</sdf3>
```

| Rule | Reason |
|---|---|
| each state executes one scenario, each scenario is executed by one state | states are named by their scenarios in combined scenario names |
| application and scenario names are identifiers without `__` | `__` joins the parts of a combined scenario (`post_f1__hi`) |
| each scenario graph is consistent and connected | as for SDF applications |
| a channel that several graphs share has the same initial tokens in each; an actor has the same state size in each | its tokens persist across scenarios by the channel's name |
| every scenario is reachable from the initial state | an unreachable scenario is a modelling mistake |

Execution times come from the WCET table. An actor's key in a scenario is
its name if the table has that key, else its type in that scenario's graph,
so a file gives an actor a type per scenario (`Nav_LO`, `Nav_HI`) to give it
times per scenario. The file's `actorProperties` are not used for times;
their `memory/stateSize` and per-scenario `port` rates are read. Port rates
may be stated per scenario under `actorProperties`, under
`defaultProperties`, or on the graph's port. Weakly consistent graphs
(`finalTokens`, `persistentFinalTokenNames`, `repetitions`) are rejected.

`read_fsmsadf(path)` reads any such file, SDF3's testbench models included,
with execution times of the default processor, and `FsmSadfFile.to_model()`
gives its analysis model: initial tokens without a persistent name are kept
as `free` tokens, as SDF3 treats them
([design.md](design.md#persistent-tokens-and-parking)).

A problem with such an application is analysed with `safesadf analyse` and
searched with `safesadf search`; the exhaustive enumeration refuses it. In its
designs and evaluations a scenario is named by the health mode and the scenario
of each such application (`nominal__lo`, `post_f1__hi`), also when `nominal` is
the only health mode. An actor that fires more than once in some scenario has
the copies `actor__0`, `actor__1`, ... in every scenario
([design.md](design.md#sdf-to-hsdf-unfolding)).

## Design file

A design is the output of the search and the input of the checker. It holds
the decisions only; the reasons for its fields are in
[design.md](design.md#design). `Design.save(path)` writes it and
`Design.load(path)` reads it. The JSON text is canonical, so equal designs
give equal files. Values in this example are illustrative.

```json
{
  "format": "safesadf-design",
  "version": 1,
  "problem": "rasta_mixed",
  "patterns": {
    "c_rasta.frontEnd": {"pattern": "two_of_two_high_sil", "variant": "default"},
    "c_rasta.backEnd":  {"pattern": "low_sil_doer_checker", "variant": "default"}
  },
  "cores": [
    {"slot": 0, "mode": "standard", "sil": 3, "partitioned": false},
    {"slot": 4, "mode": "standard", "sil": 3, "partitioned": false}
  ],
  "scenarios": {
    "nominal": [
      {"slot": 0, "order": ["c_rasta.frontEnd", "c_rasta.backEnd"]},
      {"slot": 4, "order": ["c_rasta.frontEnd_c0", "c_rasta.backEnd_c0"]}
    ]
  }
}
```

(`Design.to_json` writes one value per line; the layout above is compressed
for reading. `frontEnd_c0` and `backEnd_c0` are component slots that the
patterns add, named by [superposition](design.md#names-of-pattern-components).)

| Key | Content |
|---|---|
| `format`, `version` | `"safesadf-design"` and `1`; any other value is rejected |
| `problem` | optional: the name of the problem |
| `patterns` | every actor, as `<application>.<actor>`: its pattern (`none` for an unprotected actor) and variant (`default` for a pattern without variants) |
| `cores` | one entry per core slot that holds a node: `slot` (index into the platform's expanded slot list), `mode` (an operating mode of its core type), `sil` (0 to 4, the provisioned SIL), `partitioned` (`true` or `false`) |
| `scenarios` | per health scenario (an identifier), one entry per core slot it uses: `slot` and `order`, the static order of the nodes bound to it, each `<application>.<node>`. A node that recovers is on another slot in `takeover_<unit>` and `post_<unit>` of the unit it was on ([design.md](design.md#recovery-bindings)) |
| `idle` | optional: one entry per core slot with nodes that fire in no health scenario ([design.md](design.md#idle-nodes)): `slot` and `nodes`, sorted; for example `[{"slot": 1, "nodes": ["chain.P_c0"]}]`. Left out when there are none; never present in a static design |

The binding of a node is the slot whose order holds it, or its slot in `idle`. Reading rejects, with
a message naming the element: unknown, missing or duplicate keys; a slot that
is negative or not an integer; a slot listed twice in `cores` or in one
scenario; a SIL outside 0 to 4; a `partitioned` that is not a boolean; a node
bound twice in one scenario; an empty order; a slot in an order without a
`cores` entry, or a `cores` entry that no scenario and no idle node uses; an
idle node that is in an order or bound twice; a node name without
an application part, or of an application that has no actor in `patterns`.

## Evaluation file

The figures that the tool reports for a design, written by `Evaluation.save`
and compared by the checker with its own (`--evaluation`). The example is
the evaluation of `tests/designs/v_nvp.design.json` with SDF3, shortened to one
memory entry and two execution times.

```json
{
  "format": "safesadf-evaluation",
  "version": 1,
  "problem": "rasta_nvp",
  "period": {"c_rasta": 1184.9997985500343},
  "costs": {"hardware": 624, "development": 5046, "partitioning": 0,
            "patterns": 10, "promotion": 0, "total": 5680},
  "memory": [{"slot": 0, "used": 6, "capacity": 64000}],
  "execution_times": {"nominal": {"c_rasta.audspec": 173, "c_rasta.backEnd": 133}}
}
```

| Key | Content |
|---|---|
| `format`, `version` | `"safesadf-evaluation"` and `1` |
| `problem` | optional: the name of the problem |
| `period` | every application's period (a positive number; SDF3's six digits) |
| `costs` | the integer terms `hardware`, `development`, `partitioning`, `patterns`, `promotion`, `total` ([design.md](design.md#cost-terms-and-sil-provisioning)) |
| `memory` | one entry per used slot: `slot`, `used` (state of its nodes), `capacity` (its core type's memory) |
| `execution_times` | per health scenario, the execution time of every bound node on its core |
| `mode_periods` | optional, designs with health scenarios: per application, the period of every health mode in which it runs (`nominal`, `takeover_<unit>`, `post_<unit>`) |
| `latency` | optional, designs with health scenarios: per application, the takeover latency on the loss of every fault unit that it survives with an output |
| `latency_reference` | optional, with `latency`: per application, the period of the nominal output schedule against which its latencies are measured, the nominal period raised by the back end's tolerance ([design.md](design.md#takeover-latency)); the checker allows a latency twice its excess over the exact period |
| `risk` | optional, designs with health scenarios whose problem states `<risk>` and failure rates: `pfh`, the design's average frequency of dangerous failure per hour; `mission_time` in hours; `applications`, per application its `pfh` and the probabilities `unsafe` and `safe` at the mission time ([design.md](design.md#risk-figure)), and, when the problem asks for it, `service`: `operational` and `degraded` (fractions of the mission) and `stop_rate` (safe stops per hour) ([design.md](design.md#risk-figure-options)). An application that is not safety-related has `safety_related: false`, and `pfh` leaves it out ([design.md](design.md#safety-related-outputs)) |

`costs` may be left out when the problem has no cost model; the checker
then fails its `cost` record. For a design with health scenarios, `period`
is each group's guaranteed period over every scenario sequence. `safesadf
analyse --evaluation OUT` writes the file for any design; the example of a
design with health scenarios (the case study, exact) adds:

```json
  "mode_periods": {"uav": {"nominal": 45.0, "post_f1": 45.0, "post_f2": 45.0, "post_f3": 45.0}},
  "latency": {"uav": {"f1": 45.0, "f2": 90.0, "f3": 45.0}},
  "latency_reference": {"uav": 45.0},
  "risk": {"pfh": 1.02814e-06, "mission_time": 87600.0,
           "applications": {"uav": {"pfh": 5.38953e-07, "unsafe": 0.0472123, "safe": 4.33582e-06},
                            "video": {"pfh": 4.89191e-07, "unsafe": 0.0428531, "safe": 3.44562e-05}}}
```

(The risk figures are shortened to six digits here; the file has full
precision.) `analyse` writes `risk` unless it was asked to leave the risk
figure out (`--no-risk`). Reading is as strict as for the design file;
probabilities lie between 0 and 1, and no number may be negative or not
finite. Constraint violations are not part of the file: they follow from the
figures and the problem's bounds.

## Check log

`python -m safesadf.check --json-report R` (or `Report.save`) writes the
check log ([reasons](design.md#independent-checker)). The example is the log
of `tests/designs/f_both3.design.json`, shortened:

```json
{"format": "safesadf-check", "version": 1, "ok": true,
 "inputs": {"problem": "...", "design": "...", "evaluation": null},
 "failed": 0,
 "figures": {"memory": [{"slot": 0, "used": 6, "capacity": 64000}],
             "period": {"c_rasta": {"exact": "1130", "value": 1130.0}},
             "costs": {"hardware": 426, "development": 2974, "...": 0}},
 "checks": [{"kind": "placement", "ok": true, "subject": "c_rasta.frontEnd/c_rasta.frontEnd_c0",
             "detail": "DIFFERENT_FCR between ...", "relation": "DIFFERENT_FCR",
             "slots": [0, 6], "cards": [0, 3], "...": "..."}]}
```

`ok` holds when every record is ok. Exact periods are written as fractions
(`"847/2"`). Each record has:

* `kind`;
* `ok`;
* `subject`: a file, the design, an actor, a node, `slot <n>`, a scenario,
  or a group of applications joined by `+`;
* `detail`: a sentence;
* extra fields that name the nodes, slots, cards, core types, SILs and
  values that were looked at.

A figure that could not be computed has a failing record with
`"computed": false` and the checks that blocked it (`blocked_by`). For a
design with health scenarios the figures add `mode_periods` (per application
and mode) and `latency` (per application and unit), as exact fractions and
values, and the records `scenarios`, `recovery` (per unit whose loss moves
nodes, with `moved`: the slots of each moved node before and after),
`mode_period` and `latency`
([design.md](design.md#independent-checker)). When the problem states
`<risk>` and failure rates, the figures add `risk`. It has the same keys as
in the evaluation file, with each application's `error_bound`, the
checker's bound on the error of its probabilities, and one for its `service`. The log then has one
`risk` record per application (the figure, `error_bound`, the units whose
loss misses the process safety time in `late`, `states`, `groups`, `rates`,
and `claimed` when there is an evaluation file), and one for the design.

## Search results

`safesadf search` (or `safesadf.search.run` with `out`) writes the results of
one seeded run into an empty directory
([reasons](design.md#reported-designs-and-result-files)):

```
run.json                  settings and summary of the run
evaluations.csv           one row per evaluation
front.csv                 one row per reported design
front/<rank>.design.json        the design (design file, above)
front/<rank>.evaluation.json    its figures (evaluation file, above)
front/<rank>.check.json         the checker's log of both (check log, above)
```

`evaluations.csv` has a row for every genome evaluated, in order:

| Column | Content |
|---|---|
| `evaluation` | number of the evaluation, from 1 |
| `generation` | 0 for the initial population, then one per batch of offspring |
| `digest` | SHA-256 of the design file's canonical text: equal designs have equal digests |
| `cached` | 1 if the design had been evaluated before in the run (its figures are reused) |
| `feasible` | 1 if no constraint is violated |
| one column per objective | its value (`pfh` in dangerous failures per hour); empty for a design with decoder violations, which is not evaluated |
| `violation` | the sum of the constraint vector ([design.md](design.md#constraint-handling)) |
| `violations` | `kind:subject=amount`, separated by `;` (for example `period:a_sobel=12.5`) |

`front.csv` lists the reported designs: the non-dominated feasible designs
among all evaluations of the run, one per distinct vector of objectives,
sorted by the objectives. Its columns are `rank` (the file names in
`front/`), `digest`, `evaluation` (the first evaluation that gave the
design), one column per objective, the cost terms `hardware_cost`,
`development_cost`, `partitioning_cost`, `pattern_cost`, `promotion_cost`,
the number of used `cores`, `check` (`ok`, `failed`, or empty when not
checked) and `design` (the path of the design file).

`run.json`:

| Key | Content |
|---|---|
| `format`, `version` | `"safesadf-search-run"` and `1` |
| `problem` | `file` (as given) and `name` |
| `algorithm` | `"NSGA-II"`, `"NSGA-III"` or `"SMS-EMOA"` |
| `settings` | `evaluations` (budget), `pop_size`, `seed`, `objectives`, `workers`, `crossover`, `mutation` (expected mutated genes per block, all five blocks), `sigma`, `join`, `analysis_cache`, `recovery` (`genes` or `rule`), `algorithm` (`nsga2`, `nsga3` or `sms-emoa`), `constraint_handling` (`decoder`, `repair` or `penalty`), `symmetry` (`none`, `card_type` or `template_type`), `always_firing` |
| `constraints` | the kinds of the constraint vector, in order |
| `backend` | the analysis back end's class |
| `genes` | the length of the genome |
| `evaluations`, `designs_analysed`, `designs_feasible` | genomes evaluated, distinct designs among them, distinct feasible designs |
| `front` | number of reported designs |
| `best` | per objective, its least value on the front (`null` without a feasible design) |
| `checked` | per reported design, the checker's verdict (`null` when not checked) |
| `started`, `seconds` | UTC start time, wall time of the search (without the checks) |
| `profile` | `decode_seconds`, `evaluation_seconds`, within the latter `analysis_seconds` (in the back end) and within that `tool_seconds` (in the SDF3 processes), summed over the processes; `analysis_calls` (questions put to the back end) and `analysis_cache_hits` (answered from memory) ([design.md](design.md#profile-of-a-run)) |
| `check_seconds` | wall time of the independent checker on the reported designs (`null` with `--no-check`) |
| `versions` | of `safesadf`, `pymoo` and `numpy` |

`evaluations.csv` and `front.csv` depend only on the problem, the settings
other than `workers` and `analysis_cache`, and the analysis back end.

## Generated problems

`tools/generate_graph.py` writes one problem per directory
([usage.md](usage.md#generated-problems),
[design.md](design.md#generated-graphs)):

```
generator.json          the parameters and the seed, what was copied, with SHA-256
app.sdf.xml             the graph (app.fsmsadf.xml with application scenarios)
WCETs.xml safety.xml desConst.xml
platform.xml cost_model.xml patterns.yaml patterns_modes.yaml     (copies)
static.yaml             problem file with SafeDSE's pattern catalogue
modes.yaml              problem file with the library of patterns with modes
```

`generator.json`:

| Key | Content |
|---|---|
| `format`, `version` | `"safesadf-generated-graph"` and `1` |
| `name` | `gen<actors>_s<seed>`, with `_k<scenarios>`: the application's name |
| `parameters` | every parameter of the generator, the seed included |
| `channels`, `process_safety_time` | the number of channels and the bound that resulted (`null` without one) |
| `copied_from` | per copied file, its source's name and SHA-256 |

## Exhaustive reference

`safesadf.search.exhaustive` with `out` writes the reference front of a tiny
problem, or all its designs, into an empty directory
([reasons](design.md#exhaustive-reference)):

```
exhaustive.json                  summary
designs.csv                      one row per reported design
designs/<rank>.design.json       the design (design file, above)
designs/<rank>.evaluation.json   its figures (evaluation file, above)
designs/<rank>.check.json        the checker's log of both (check log, above)
```

`designs.csv` is sorted by feasibility (feasible first), violation,
objectives and digest. Its columns are `rank`, `digest`, `feasible` (1 or 0),
one column per objective, `violation` (the sum of the constraint vector),
`equal` (the number of enumerated feasible designs with the same objectives,
this one included; 0 for an infeasible design), the cost terms and `cores` as
in `front.csv`, `check` and `design`.

| Key of `exhaustive.json` | Content |
|---|---|
| `format`, `version` | `"safesadf-exhaustive"` and `1` |
| `problem`, `objectives` | the problem's name; the objectives in order |
| `keep` | `"front"` or `"all"` |
| `symmetry` | `true` when one design per renumbering of interchangeable cores and cards was evaluated |
| `designs`, `feasible`, `reported` | designs enumerated, feasible ones among them, rows of `designs.csv` |
| `front` | the non-dominated objective vectors, sorted |

The files other than the check logs, which name the files they read, depend
only on the problem, the objectives, `keep`, `symmetry` and the analysis back
end.

## Pattern catalogue

SafeDSE's catalogue format (its `docs/inputs.md`, "Pattern catalogue"); the
three catalogues in `data/` are SafeDSE's files, unchanged. A catalogue is a
YAML mapping with the single key `patterns`, a list of records in the order in
which superposition lays out component slots. `load_catalogue(path)` reads it;
`Problem.catalogue` holds the one the problem file names.

| Key | Content | Default |
|---|---|---|
| `id` | the pattern's name: an identifier without `__` that neither starts nor ends with `_`; unique in the catalogue | required |
| `components` | the added roles: `role` (identifier, not `owner`, unique), `wcet_type` (WCET-table key, `<owner>` replaced by the owner's key), `sil_offset` (0 to 4; recorded, not used) | none |
| `edges` | channels between roles: `from`, `to` (`owner` or a component), `tokens` (initial tokens, at least 0); one token per firing at each end | none |
| `input_fanout` | components that also receive the owner's inputs (not `owner`) | none |
| `output_from` | `owner`, or the explicit voter component | `owner` |
| `placement` | relations `SAME`, `DIFFERENT`, `DIFFERENT_FCR`, `DIVERSE` over at least two distinct roles (`members`), required pairwise; `for`: the fault class that motivates the relation, which then applies only under a fault model that includes it | none |
| `achieves_sil` | the SILs (0 to 4) the pattern may protect; at least one | required in effect |
| `covers_faults` | fault classes `random_hw`, `systematic_sw` it defends against; at least one | required in effect |
| `failure_mode` | `none`, `active`, `silent`, `operational`, `masking` | `none` |
| `voter` | `folded` or `explicit` | `folded` |
| `dev_cost_multiplier`, `dev_cost_multiplier_diverse` | per role, a non-negative number; read, not yet priced | none |
| `recurring_cost_units` | non-negative integer | 0 |
| `scenarios` | general scenarios for a safety argument: `id`, `text`, `covers` (a fault class), `tactics` | none |
| `tactics`, `source`, `description` | lists of names, and text | none |
| `sdf_compatible` | must be `true` | `true` |
| `detector`, `variants`, `reactions` | operating modes of the pattern ([below](#pattern-template-with-modes)) | none: a static pattern |

Every other key is an error. The well-formedness checks are listed in
[design.md](design.md#pattern-catalogue). A malformed catalogue raises
`InputError` naming the file and, for each malformed record, its id and every
violation, for example
`catalogue.yaml: pattern 'x': cycle owner -> checker carries no initial token
and will deadlock; add tokens to one of its edges`.

## Reused and added

| Input | Reused from SafeDSE unchanged | Added for modes |
|---|---|---|
| Application | SDF3 `type="sdf"` XML | SDF3 `type="fsmsadf"` XML, for applications with scenarios of their own |
| Platform | both dialects: FCR templates, and the flat DeSyDe processor list | an optional failure rate per FCR template and per processor ([below](#risk-parameters)). The bus is read and not yet used: communication is ideal |
| WCET table | format, and the `wcet_type` mechanism for pattern components | keys for mode-specific execution times, for example `takeover_<owner>` and `standby_<owner>` |
| Design constraints | `period` per application | `degraded_period`, `fail_safe_period`, `process_safety_time` ([below](#fault-units-loss-reactions-and-per-mode-bounds)) |
| Safety specification | `fault_model`, `cost_profile`, `allow_promotion`, required SIL per actor | the fault unit and the loss reaction per actor ([below](#fault-units-loss-reactions-and-per-mode-bounds)); coverage, common-cause factors, mission time, repair time and proof-test interval of the risk figure ([below](#risk-parameters)) |
| Cost model | `cost_model.xml` with its sourced profiles | none |
| Pattern catalogue | every field of a record; SafeDSE's three catalogue files load unchanged | `detector`, `variants`, `reactions` ([below](#pattern-template-with-modes)); the library of six records with modes in `data/patterns_modes.yaml`, with SafeDSE's `none` ([patterns.md](patterns.md)) |
| Not reused | latency constraints, tactic table, MiniZinc instances, safety-argument generation | |

## Fault units, loss reactions and per-mode bounds

Attributes added to SafeDSE's safety specification and design constraints
for the [composition into health scenarios](#composition-into-health-scenarios).
Files without them read as before and get the defaults. The reasons are in
[design.md](design.md#fault-units).

```xml
<safety fault_model="random_hw" fault_unit="fcr">
  <default sil="0" loss="fail_safe"/>
  <actor name="P" sil="2"/>              <!-- loss from <default> -->
  <actor name="Log" loss="drop"/>        <!-- SIL from <default> -->
  <actor name="app.K" sil="1" loss="drop"/>
  <actor name="Nav" loss="recover"/>
  <recovery restart="5" transfer="0.7"/>  <!-- needed by loss="recover" -->
</safety>

<designConstraints>
  <constraint app_name="app" period="30" degraded_period="45" fail_safe_period="-1"
              process_safety_time="60"/>
</designConstraints>
```

| Element | Attribute | Meaning | Default |
|---|---|---|---|
| `<safety>` | `fault_unit` | what one fault takes away: `fcr` (a card), `core` (a core slot), `node` (one actor or pattern component) ([design.md](design.md#fault-units)) | `fcr` |
| `<default>`, `<actor>` | `loss` | the reaction of an actor to a loss that its pattern has no reaction for: `fail_safe` (its application stops), `drop` (the actor stops, its consumers run on a default value) or `recover` (its lost nodes continue on surviving cores) ([design.md](design.md#loss-reactions)) | `fail_safe` |
| `<recovery>` | `restart`, `transfer` | the migration delay of a node that recovers ([below](#recovery)) | none |
| `<constraint>` | `degraded_period` | the period bound of the application in a degraded mode; `-1` unconstrained | `period` |
| `<constraint>` | `fail_safe_period` | the period bound in a fail-safe mode (a pattern's fail-safe reaction, for example the doer/checker's); `-1` unconstrained | `period` |
| `<constraint>` | `process_safety_time` | the bound on the takeover latency of the application: the lateness of the first correct output after the loss of any fault unit, from the due instant of the last output before it ([design.md](design.md#takeover-latency)); `-1` unconstrained. An application with one must have a sink actor, or one of its declared [`outputs`](#options-of-the-risk-figure), in each of its scenarios | none |

An `<actor>` names `sil`, `loss` or both, and an actor appears at most once.
As for the SIL, `application.actor` takes precedence over `actor`, and both
over `<default>`. `period` bounds the nominal and the operational modes.
A bound of `0` is an error, as for `period`. The process safety time is given
per application, not per actor, because the latency is measured at the
application's output.

### Recovery

`loss="recover"` lets an actor continue on other cores after a loss that its
pattern does not cover ([design.md](design.md#recovery-bindings)). It needs the
element `<recovery>`, at most one per file, with both attributes:

| Attribute | Meaning |
|---|---|
| `restart` | time units that every moved node pays once, a whole number, at least 0 |
| `transfer` | time units per unit of the node's state size, a decimal number, at least 0 |

The delay is `restart + ⌈transfer × state size⌉`, added to the node's execution
time in the takeover iteration ([design.md](design.md#migration-delay)). The
state size is `memory/stateSize` in the application graph's `sdfProperties`, 0
when it states none. Errors: `recover` without `<recovery>`; `recover` with
`fault_unit="node"`, where the fault is in the software and would move with it;
and, when the decoder is built, an actor that recovers but has a node that only
one card (or core, with `fault_unit="core"`) can host. `data/recovery/` is an
example; its values are illustrative.

## Risk parameters

Attributes and an element added to SafeDSE's platform and safety
specification for the risk figure ([design.md](design.md#risk-figure)).
Files without them read as before; the risk figure then raises an
`InputError` that names what is missing. `data/risk/` is an example; its
values are illustrative.

```xml
<platform name="cards">
  <fcr_template name="channel" max_instances="3" monetary="10" failure_rate="5e-6">
    <processor model="core" count="1" .../>
  </fcr_template>
</platform>

<platform>                                     <!-- the flat dialect -->
  <processor model="cpu" number="4" failure_rate="1e-6"> ... </processor>
</platform>

<safety fault_model="random_hw" fault_unit="fcr">
  <default sil="0"/>
  <risk coverage="0.9" beta="0.02" beta_detected="0.01" mission_time="87600"
        repair_time="8" proof_test_interval="8760"/>
</safety>
```

| Element | Attribute | Meaning | Default |
|---|---|---|---|
| `<fcr_template>` | `failure_rate` | dangerous failures of one card per hour; the rate of an `fcr` fault unit | none |
| `<processor>` | `failure_rate` | dangerous failures of one core per hour; the rate of a `core` fault unit, and in the flat dialect also of the processor's single-core FCR | none |
| `<risk>` | `coverage` | the probability that a failure of a fault unit is detected, IEC 61508's diagnostic coverage DC, for every unit that has none of its own ([options](#options-of-the-risk-figure)); 0 to 1 | required |
| `<risk>` | `beta` | the common-cause factor of undetected failures of identical channels; 0 to 1 | required |
| `<risk>` | `beta_detected` | the common-cause factor of detected failures (IEC's β_D); 0 to 1 | `beta` |
| `<risk>` | `mission_time` | hours over which the figure is computed; positive | required |
| `<risk>` | `repair_time` | the mean time to restoration of a detected loss or a safe stop, in hours; positive | no repair |
| `<risk>` | `proof_test_interval` | hours between proof tests, which find latent failures; positive | no proof test |

A rate is a finite number of at least 0, and a rate of 0 means that the unit
does not fail. A unit takes the rate of its card's template (`fcr`) or of
its core type (`core`); fault unit `node` has no rate. Two processors with
the same `model` must state the same rate, as they must state the same
modes. At most one `<risk>` element is allowed, and an attribute of it that neither
this table nor the next one names is an error.

### Options of the risk figure

They refine the figure ([reasons](design.md#risk-figure-options)). Without
them, or with the defaults, it is the same to the last digit.
`data/risk/chain_options.yaml` uses all of those below but `coverage`,
`outputs` and `safety_related`; its values are illustrative.

```xml
<fcr_template name="channel" monetary="10" failure_rate="5e-6" coverage="0.99">

<safety>
  <risk coverage="0.9" beta="0.02" mission_time="87600" repair_time="8" proof_test_interval="8760"
        dormancy="0.1" dormant_coverage="0.6" startup_failure="0.01"
        proof_test_coverage="0.9" failed_spare="unsafe" service="true"/>
  <application name="uav" safe_state="false" outputs="Stab"/>
  <application name="video" safety_related="false"/>
</safety>
```

| Element | Attribute | Meaning | Default |
|---|---|---|---|
| `<fcr_template>` | `coverage` | the coverage of an `fcr` fault unit; 0 to 1 | that of `<risk>` |
| `<processor>` | `coverage` | the coverage of a `core` fault unit, and in the flat dialect also of the processor's single-core FCR; 0 to 1 | that of `<risk>` |
| `<risk>` | `dormancy` | the factor on the failure rate of a unit while no node of any application fires on it; 0 to 1 | 1 |
| `<risk>` | `dormant_coverage` | the coverage of a unit while nothing fires on it; 0 to 1 | the unit's coverage |
| `<risk>` | `startup_failure` | the probability that a node which the reaction to a loss starts, restores or moves fails to do so; a takeover with such a failure is dangerous; 0 to 1 | 0 |
| `<risk>` | `proof_test_coverage` | the fraction of the undetected failures that a proof test can find (IEC 61508-6, B.3.2.5); no test ever finds the others; without effect when there is no `proof_test_interval`; 0 to 1 | 1 |
| `<risk>` | `failed_spare` | `safe` or `unsafe`: where a detected loss leads when the reaction relies on a unit that has failed silently before | `safe` |
| `<risk>` | `service` | `true` adds the service measure to the figure | `false` |
| `<application>` | `name` | the application that the element describes; at most one element per application | required |
| `<application>` | `safe_state` | `false`: the application is not safe when it has stopped or runs in its fail-safe mode, so a detected loss that ends its function is dangerous | `true` |
| `<application>` | `outputs` | the actors whose output is safety-related, separated by spaces or commas; they need not be sinks. The takeover latency is measured there, and only failures that can make one of them wrong, late or missing are dangerous ([design.md](design.md#safety-related-outputs)) | the sinks, and every actor counts |
| `<application>` | `safety_related` | `false`: the application has no safety function; its figure is reported but left out of the design's sum. At least one application must be safety-related | `true` |

`<application>` is an element of the safety specification. An application
or an output actor that the problem does not have is an error, and so are
`outputs` on an application that is not safety-related. An unknown attribute
of `<risk>` or `<application>` is an error too. `outputs` changes the
takeover latency also when the problem states no `<risk>`.

## Pattern template with modes

A template is a SafeDSE pattern record plus three keys. `load_catalogue` reads
it, with the same strict keys as every record. The library in
`data/patterns_modes.yaml` has six: `duplex_standby` (hot, warm and cold
standby), `doer_checker_failsafe`, `tmr_two_of_three`, `recovery_block`,
`dual_two_of_two_standby` and `degraded_fallback`, each described with its
source in [patterns.md](patterns.md). The example below shortens the first.
Names and values in the example are illustrative.

```yaml
- id: duplex_standby
  # ... SafeDSE fields: components, edges, input_fanout, output_from, placement,
  #     achieves_sil, covers_faults, failure_mode, costs, scenarios, tactics
  detector: detector           # the role whose verdict selects the next scenario
  variants:                    # one allele of the pattern gene per variant
    hot:  {nominal: {backup: on}, reactions: [...]}   # reactions of its own, see below
    warm: {nominal: {backup: {wcet_type: "standby_<owner>"}}}
    cold: {nominal: {backup: off}}
  reactions:                   # single fault, keyed by the roles on the failed unit
    - when_lost: [owner]
      transition: {owner: off, backup: {wcet_type: "takeover_<owner>"}}   # one iteration
      post:       {owner: off, backup: on}                                # absorbing
      outcome: operational     # operational | degraded | fail_safe
```

The SafeDSE field `scenarios` keeps its meaning: the general scenarios of the
pattern used in a safety argument. Pattern modes use the new keys.

| Key | Content | Default |
|---|---|---|
| `detector` | a role of the pattern; its verdict selects the scenario that follows a fault. Required when a reaction exists | none |
| `variants` | a mapping from variant id to `nominal` (a mode) and optionally `reactions` (a list that replaces the record's for this variant). The id is an identifier like a pattern id | one variant, `default`, in which every role fires |
| `reactions` | a list of reactions, applying to the variants that have none of their own | none |

A reaction has the keys `when_lost` (a non-empty list of roles, each at most
once), `transition` (a mode, optional), `post` (a mode) and `outcome`
(`operational`, `degraded` or `fail_safe`). `transition` is one mode: a
takeover lasts one iteration, and a list of modes is rejected. Without
`transition` the pattern goes to `post` at the next iteration boundary, as the
doer/checker does in its fail-safe reaction and a hot standby in a switch. At
most one reaction applies per set of lost roles and variant.

### Role states

A mode is a mapping from a role to a state. YAML 1.1 reads an unquoted `on`
and `off` as booleans; the reader accepts both spellings.

| State | Meaning in a scenario graph |
|---|---|
| `on` | the role fires with its own execution time |
| `{wcet_type: K}` | the role fires with the execution time of WCET key `K`; `<owner>` in `K` stands for the owner's key |
| `off` | the role does not fire; its channels are removed and their tokens parked |

Roles not named in a mode are `on`.

### Data model

| Type | Fields |
|---|---|
| `RoleState` | `kind` (`on`, `off`, `wcet`), `wcet_type` |
| `LocalMode` | role → `RoleState`; `state(role)`, `fires(role)` |
| `Reaction` | `when_lost` (roles), `transition` (`LocalMode`, optional), `post` (`LocalMode`), `outcome` |
| `Variant` | `id`, `nominal` (`LocalMode`), `reactions` (a tuple, or `None` for those of the record) |
| `PatternTemplate` | the SafeDSE fields, `detector`, `variants`, `reactions`; `all_variants`, `reactions_of(variant)`, `mode_wcet_keys(owner_key)`. `Pattern` is the same class under its older name |

A record without the new keys has one variant, `default`, whose nominal mode
fires every role, which is SafeDSE's semantics; `has_modes` tells the two
apart.

### Checks on modes

A record is checked when it is constructed, in memory as from a file; the
reasons are in [design.md](design.md#pattern-templates-with-modes). An error
names the pattern, the variant and the mode.

| Rule | Rejected, for example |
|---|---|
| roles exist | a mode, `when_lost` or `detector` that names a role the pattern does not have |
| a detector exists | reactions without `detector` |
| the nominal mode runs | the owner or the detector `off` in a nominal mode |
| lost roles stay off (absorbing post-fault mode; takeover lasts one iteration) | a lost role `on` in `transition` or `post`; a `transition` that is a list |
| a role that fires has an input | a component that fires while every role that feeds it is `off` and it receives no input of the owner (`input_fanout`) |
| the output has a producer | the role in `output_from` `off` in a nominal mode, or in a reaction whose outcome is not `fail_safe` |
| well-formed reactions | an outcome that is not known, two reactions for the same lost roles, a role named twice, a role state that is not `on`, `off` or `{wcet_type: K}` |
| WCET keys exist | a key that a mode selects for an actor without an entry in the WCET table |

The last rule needs the table, so the problem checks it when it is built: for
every actor that has WCET entries for all components of a template, each key
the template's modes select must have an entry. A template whose components
lack entries for an actor is not admissible for it and is not checked for it.

The static pipeline (superposition, decoder, static evaluator, checker)
treats every role of a template as firing and accepts only the variant
`default`. Only the composition and the per-mode timing read the modes. A
catalogue with modes belongs in its own file, as `data/patterns_modes.yaml`.

### Composition into health scenarios

`safesadf.patterns.modes.compose(problem, patterns, binding)` gives the health
scenarios of a pattern choice and a binding; `health_model(problem, design)`
takes both from a design. The rules and their reasons are in
[design.md](design.md#health-scenarios-and-the-fault-hypothesis).

- Scenarios: `nominal`; for every fault unit that the binding uses and whose
  loss leaves an application running, `takeover_<unit>` (only if a matching
  reaction has a `transition` or a node recovers) and `post_<unit>`. Unit names: `f<index>`
  (card), `s<slot>` (core slot) or `<application>_<node>` (node).
- For a lost unit, each actor's pattern contributes the reaction whose
  `when_lost` equals its roles on that unit. An actor without such a
  reaction follows its loss reaction from the safety specification.
- The state machine under `single_fault` (default): nominal to nominal or to
  a unit's first scenario, takeover to its post-fault scenario, post-fault to
  itself; under `unrestricted`, every scenario to every scenario. It is
  multiplied with each application's own state machine (one state for an SDF
  application, which keeps the names).

A design with health scenarios names them all in `scenarios`
([Design file](#design-file)), each with the static orders of the copies
that fire in it. `scenario_orders(model, base)` derives them from one base
order per core slot, or, when nodes recover, from one sequence of all nodes.
`safesadf.evaluate.timing.mode_timing(problem, design)`
gives the guaranteed throughput per group of applications, the period of
every mode and the violations of the bounds above
([design.md](design.md#per-mode-timing)).

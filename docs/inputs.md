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
The independent checker reads all of these formats with readers of its own. The extensions for pattern modes (the `detector`,
`variants` and `reactions` keys, mode-specific WCET keys, failure rates,
process safety times, `type="fsmsadf"` applications) are the designed format
below; element and field names may still
change when they are implemented, and this document will then be updated.*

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
| `cores` | one entry per core slot used in some scenario: `slot` (index into the platform's expanded slot list), `mode` (an operating mode of its core type), `sil` (0 to 4, the provisioned SIL), `partitioned` (`true` or `false`) |
| `scenarios` | per health scenario (an identifier), one entry per core slot it uses: `slot` and `order`, the static order of the nodes bound to it, each `<application>.<node>` |

The binding of a node is the slot whose order holds it. Reading rejects, with
a message naming the element: unknown, missing or duplicate keys; a slot that
is negative or not an integer; a slot listed twice in `cores` or in one
scenario; a SIL outside 0 to 4; a `partitioned` that is not a boolean; a node
bound twice in one scenario; an empty order; a slot in an order without a
`cores` entry, or a `cores` entry that no scenario uses; a node name without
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

Reading is as strict as for the design file. Constraint violations are not
part of the file: they follow from the figures and the problem's bounds.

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
`"computed": false` and the checks that blocked it (`blocked_by`).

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
| one column per objective | its value; empty for a design with decoder violations, which is not evaluated |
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
| `algorithm` | `"NSGA-II"` |
| `settings` | `evaluations` (budget), `pop_size`, `seed`, `objectives`, `workers`, `crossover`, `mutation` (expected mutated genes per block), `sigma`, `join` |
| `constraints` | the kinds of the constraint vector, in order |
| `backend` | the analysis back end's class |
| `genes` | the length of the genome |
| `evaluations`, `designs_analysed`, `designs_feasible` | genomes evaluated, distinct designs among them, distinct feasible designs |
| `front` | number of reported designs |
| `best` | per objective, its least value on the front (`null` without a feasible design) |
| `checked` | per reported design, the checker's verdict (`null` when not checked) |
| `started`, `seconds` | UTC start time, wall time of the search (without the checks) |
| `versions` | of `safesadf`, `pymoo` and `numpy` |

`evaluations.csv` and `front.csv` depend only on the problem, the settings
other than `workers`, and the analysis back end.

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
| Platform | both dialects: FCR templates, and the flat DeSyDe processor list | an optional failure rate per FCR template. The bus is read and not yet used: communication is ideal |
| WCET table | format, and the `wcet_type` mechanism for pattern components | keys for mode-specific execution times, for example `takeover_<owner>` and `standby_<owner>` |
| Design constraints | `period` per application | an optional period bound per kind of health mode |
| Safety specification | `fault_model`, `cost_profile`, `allow_promotion`, required SIL per actor | per actor: the process safety time and the reaction to its loss (`fail_safe` or `drop`); the fault unit (FCR by default), coverage and common-cause factor |
| Cost model | `cost_model.xml` with its sourced profiles | none |
| Pattern catalogue | every field of a record; SafeDSE's three catalogue files load unchanged | `detector`, `variants`, `reactions` (below) |
| Not reused | latency constraints, tactic table, MiniZinc instances, safety-argument generation | |

## Pattern template with modes

A template is a SafeDSE pattern record plus three keys. Names and values in
this example are illustrative.

```yaml
- id: duplex_standby
  # ... SafeDSE fields: components, edges, input_fanout, output_from, placement,
  #     achieves_sil, covers_faults, failure_mode, costs, scenarios, tactics
  detector: checker            # the role whose verdict selects the next scenario
  variants:                    # one allele of the pattern gene per variant
    hot:  {nominal: {backup: on}}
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

### Role states

| State | Meaning in a scenario graph |
|---|---|
| `on` | the role fires with its own execution time |
| `{wcet_type: K}` | the role fires with the execution time of WCET key `K` |
| `off` | the role does not fire; its channels are removed and their tokens parked |

Roles not named in a mode are `on`.

### Data model

| Type | Fields |
|---|---|
| `LocalMode` | role → state |
| `Reaction` | `when_lost` (roles), `transition` (`LocalMode`, optional), `post` (`LocalMode`), `outcome` |
| `Variant` | `id`, `nominal` (`LocalMode`), the reactions that apply |
| `PatternTemplate` | the SafeDSE fields, `detector`, `variants` |

A record without the new keys has one variant whose nominal mode fires every
role, which is SafeDSE's semantics.

### Composition into health scenarios

The health scenarios of a design are the nominal scenario, and for every fault
unit the design uses, a takeover scenario and an absorbing post-fault
scenario. For a lost unit, each actor's pattern contributes the reaction whose
`when_lost` matches its roles on that unit; an actor that has no matching
reaction follows its loss reaction from the safety specification. The state
machine is the product of the application's own state machine with: nominal to
nominal or to a takeover, takeover to its post-fault scenario, post-fault to
itself.

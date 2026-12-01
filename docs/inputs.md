# Inputs

SafeSADF reads the input formats of [SafeDSE](https://github.com/SBU-CPS-Lab/SafeDSE)
(its `docs/inputs.md` describes them in full) and extends some of them for
pattern modes. Every input file in SafeDSE's `data/` directory that SafeSADF
reads loads (a test checks this when `SAFEDSE` points to a SafeDSE checkout)
and describes the static case: one mode in which every pattern component fires.

*Status: the parsers of the SafeDSE formats and the problem file are
implemented (`safesadf.model`), and so is the design file
([below](#design-file), `safesadf.design`). The extensions for pattern modes (the
`detector`, `variants` and `reactions` keys, mode-specific WCET keys, failure
rates, process safety times, `type="fsmsadf"` applications) and the pattern
catalogue are the designed format below; element and field names may still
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
    "c_rasta.backEnd":  {"pattern": "none", "variant": "default"}
  },
  "cores": [
    {"slot": 0, "mode": "standard", "sil": 3, "partitioned": false},
    {"slot": 4, "mode": "standard", "sil": 3, "partitioned": false}
  ],
  "scenarios": {
    "nominal": [
      {"slot": 0, "order": ["c_rasta.frontEnd", "c_rasta.backEnd"]},
      {"slot": 4, "order": ["c_rasta.frontEnd_b"]}
    ]
  }
}
```

(`Design.to_json` writes one value per line; the layout above is compressed
for reading. The name `frontEnd_b` stands for a pattern component, whose
naming is not fixed yet.)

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

## Reused and added

| Input | Reused from SafeDSE unchanged | Added for modes |
|---|---|---|
| Application | SDF3 `type="sdf"` XML | SDF3 `type="fsmsadf"` XML, for applications with scenarios of their own |
| Platform | both dialects: FCR templates, and the flat DeSyDe processor list | an optional failure rate per FCR template. The bus is read and not yet used: communication is ideal |
| WCET table | format, and the `wcet_type` mechanism for pattern components | keys for mode-specific execution times, for example `takeover_<owner>` and `standby_<owner>` |
| Design constraints | `period` per application | an optional period bound per kind of health mode |
| Safety specification | `fault_model`, `cost_profile`, `allow_promotion`, required SIL per actor | per actor: the process safety time and the reaction to its loss (`fail_safe` or `drop`); the fault unit (FCR by default), coverage and common-cause factor |
| Cost model | `cost_model.xml` with its sourced profiles | none |
| Pattern catalogue | every field of a record; SafeDSE's `patterns.yaml` loads unchanged | `detector`, `variants`, `reactions` (below) |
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

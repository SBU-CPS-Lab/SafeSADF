# Inputs

SafeSADF reads the input formats of [SafeDSE](https://github.com/SBU-CPS-Lab/SafeDSE)
(its `docs/inputs.md` describes them in full) and extends some of them for
pattern modes. Every SafeDSE input file is a valid SafeSADF input and
describes the static case: one mode in which every pattern component fires.

*Status: the parsers are planned. The extensions below are the designed
format; element and field names may still change when they are implemented,
and this document will then be updated.* Until then, models are built in
Python with `evaluate.bag` (see [usage.md](usage.md#python-interface)).

## Problem file

A small YAML file names the input files of one problem instance, so that a
problem is passed around as one path.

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

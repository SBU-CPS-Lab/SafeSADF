# Data

Input files for tests and examples, in the formats described in
[docs/inputs.md](../docs/inputs.md).

## Origin

All files except `problems/`, `modes/`, `library/`, `risk/`, `recovery/`,
`tiny/`, `case_study/`, `patterns_modes.yaml` and this file are copies of the
inputs of [SafeDSE](https://github.com/SBU-CPS-Lab/SafeDSE) (BSD-3-Clause), at the same
relative paths, with their comments unchanged. This means:

- Comments that point to `docs/inputs.md` or `docs/design.md` refer to the
  SafeDSE documentation, not to this repository.
- Files that SafeSADF does not read are not copied: latency constraints and
  the tactic table.
- The pattern catalogues `patterns.yaml`, `patterns_explicit_voter.yaml` and
  `patterns_explicit_voter_demo.yaml` are copied unchanged. Their claims (SIL
  ranges, covered faults, costs) cite Koopman, Armoush and Preschern et al. in
  the records' `source` fields and comments, as in SafeDSE.

`patterns_modes.yaml` is SafeSADF's own: the pattern library, six pattern
templates with operating modes (docs/inputs.md#pattern-template-with-modes,
docs/patterns.md), after SafeDSE's `none` record, copied unchanged from
`patterns.yaml`. The records name their sources; a value that no source
gives is marked as an assumption or as illustrative.

`modes/` is SafeSADF's own: the problems of the patterns with modes, a
duplex (`Src -> P -> K`) and a doer/checker (`Src -> Ctl -> K`) on a platform
of cards with one core each. Every number in it (execution times, including
the standby and takeover times, SILs, prices, period bounds) is illustrative
and says so in the file; the execution times are those of the hand-built
examples in `examples/`.

`library/` is SafeSADF's own: the reference chain `Src -> P -> K` of the
pattern library (docs/patterns.md), with a WCET table that has every key the
library's records select for `P`. Every number in it is illustrative and says
so in the file; the times it shares with `modes/WCETs.xml` are the same.

`risk/` is SafeSADF's own: the reference chain on an input/output card and
up to three channel cards with failure rates, a core mode `slow`, the
parameters of the risk figure and a process safety time
(docs/inputs.md#risk-parameters). Every number in it is illustrative and says
so in the file; the failure rates, coverage, common-cause factors, repair
time and proof-test interval are values of the parameter columns of
IEC 61508-6:2010, Tables B.10 to B.13, not data of real hardware.
`chain_options.yaml` adds the options of the risk figure
(docs/inputs.md#options-of-the-risk-figure), illustrative too.

`recovery/` is SafeSADF's own: the reference chain with a state size per actor
and the loss reaction `recover` for all of them (docs/inputs.md#recovery), on
the platform, execution times and constraints of `risk/`. Every number in it is
illustrative and says so in the file.

`tiny/` is SafeSADF's own: two problems small enough to evaluate every
design (docs/design.md#exhaustive-reference). They use the files of `risk/`
and `library/` with a platform of one input/output card and two channel
cards, whose values are those of `risk/platform.xml`, illustrative.

`modes/`, `library/`, `risk/`, `recovery/` and `tiny/` use SafeDSE's
`cost_model.xml`, so that the costs of their designs are computed too.

`case_study/` is SafeSADF's own: the UAV of Medina, Borde and Pautet (IEEE
SIES 2016) as an application with two criticality scenarios and TMR
patterns, plus its Video task as an application of its own. The graph, the
execution times and the period come from the paper; the platform, the SILs,
the loss reactions, the failure rates, the risk parameters and the process
safety time are illustrative and say so. `case_study/README.md` gives every
source and every deviation from the paper.

The benchmark inputs in `rosvall/` and `apps/` (`c_rasta` and `d_jpegEnc1`) are
derived from DeSyDe (Rosvall and Sander, ACM TODAES 2017); the license notice
is in [NOTICE](../NOTICE). The per-SIL cost multipliers in `cost_model.xml`
cite their sources in its comments.

## Provenance of the numbers

- `rosvall/WCETs.xml`, `rosvall/platform.xml`, `rosvall/desConst.xml`: from the
  DeSyDe benchmark. `WCETs_pat.xml` adds entries for pattern components.
- `WCETs_mixed.xml`, `WCETs_3type.xml`, `WCETs_4type.xml`: generated from
  nominal execution times scaled by the mode's cycle factor. They are
  scaffolding, not measurements, and say so in their headers.
- `platform/`: SafeDSE records no source for the prices, power, areas and
  maximum SILs of its example platforms; treat them as illustrative.
- `safety_*.xml`: SIL requirements without a source; illustrative.

## Problem files

`problems/*.yaml` name the input files of one problem instance each
(docs/inputs.md#problem-file). They combine the inputs as SafeDSE's example
instances do.

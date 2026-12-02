# Pattern library

The safety architecture patterns that SafeSADF models with their operating
modes. Each one is a record of `data/patterns_modes.yaml`, in the format of
[inputs.md](inputs.md#pattern-template-with-modes). This document describes,
per pattern, its structure, modes, reactions to a single fault, placement,
claims and published source, and the periods of its modes on a reference
graph. The reasons for the choice of patterns and for how they are modelled
are in [design.md](design.md#pattern-library).

## Reading a record

- **Roles.** The owner is the actor the pattern protects. The components are
  the roles the pattern adds; each fires with the execution time of a WCET
  key, where `<owner>` stands for the owner's key.
- **Output.** `output_from` is the role whose result reaches the consumers of
  the protected actor. A pattern that keeps operating after the loss of its
  owner needs an explicit role that produces the output
  ([design.md](design.md#pattern-templates-with-modes)).
- **Detector.** The role whose verdict selects the scenario after a fault.
- **Variants** are alternatives of the pattern gene, such as hot or cold
  standby. Each has a nominal mode: which roles fire, and with which
  execution time.
- **Reactions** are keyed by the roles that one fault takes away. A reaction
  has an optional takeover mode, which lasts one iteration, and an absorbing
  post-fault mode. Its outcome (`operational`, `degraded` or `fail_safe`)
  gives the service of the application and so its period bound
  ([design.md](design.md#per-mode-timing)).
- **Losses without a reaction**, such as the loss of a detector or of two
  roles on one unit, follow the loss reaction of the safety specification
  ([design.md](design.md#loss-reactions)): by default the application
  stops in its safe state.

Claims (SIL range, covered fault classes, failure mode) follow the
conventions of SafeDSE's catalogue. A record admits SIL 3 and 4 when it has
same-SIL redundancy that votes or cross-checks (Koopman), and SIL 1 and 2
when it detects a fault without such redundancy. Armoush's recommendation
for each SIL is quoted beside the range. Where the source gives no figure,
the record marks the value as an assumption or as illustrative.

## Overview

| Record | Roles (WCET key) | Variants | Reactions | Outcome | SIL | Faults | Source |
|---|---|---|---|---|---|---|---|
| `none` | owner | `default` | none: loss reaction | | 0, 1 | both | SafeDSE's baseline |
| `duplex_standby` | owner, backup (`<owner>`), detector (`detector_<owner>`) | hot, warm, cold | owner lost | operational | 1, 2 | random_hw | Armoush 7.3; Koopman |
| `doer_checker_failsafe` | owner, checker (`checker_<owner>`) | `default` | owner lost | fail_safe | 1, 2 | random_hw | Koopman |
| `tmr_two_of_three` | owner, replica_2, replica_3 (`<owner>`), voter (`voter_<owner>`) | `default` | any one channel lost | operational | 3, 4 | random_hw | Armoush 7.5; IEC 61508-6 B.30; Koopman |
| `recovery_block` | owner, alternate (`alternate_<owner>`), acceptance_test (`acceptance_<owner>`) | `default` | owner lost | operational | 1, 2 | systematic_sw | Armoush 8.6 |
| `dual_two_of_two_standby` | owner, primary_b, standby_a, standby_b (`<owner>`), selector (`selector_<owner>`) | hot, cold | any one channel lost | operational | 3, 4 | random_hw | Koopman |
| `degraded_fallback` | owner, fallback (`fallback_<owner>`), executive (`executive_<owner>`) | hot, cold | owner lost | degraded | 1, 2 | random_hw | Armoush 7.10; Preschern et al. |

Mode WCET keys: `standby_<owner>` and `takeover_<owner>` (duplex and dual
2-of-2), `recovery_<owner>` (recovery block), `fallback_takeover_<owner>`
(degraded fallback).

## Reference graph

`data/library/` holds a chain `Src -> P -> K` in which a pattern protects `P`.
Its WCET table has every key that the records select for `P`, with
illustrative times: Src 1, K 1, P 10 (also every replica and standby channel),
detector 2, standby 3, takeover 25, checker 3, voter 2, alternate 12,
acceptance test 2, recovery 16, selector 1, fallback 4, fallback takeover 6,
executive 2. `tests/test_library.py` sets the SIL and the fault model of `P` per pattern
and checks two layouts:

- **one core**, fault unit `node`: every node on one core. Each period is
  then the sum of the execution times of the copies that fire. Scenario
  names carry the unit, `chain_<node>`.
- **cards**, fault unit `fcr`: source and sink on card 0, every other node on
  a card of its own, so every placement relation holds. A period is then the
  longest cycle: a core's static-order cycle (card 0's runs through the
  chain, 1 + chain + 1, when the sink waits for the pattern's output), or a
  pattern cycle with an initial token. Scenario names carry the card,
  `f<index>`.

The periods below come from the exact max-plus analysis and match the values
worked out by hand. SDF3 agrees with them within its six significant digits.
Units whose loss stops the application (source, sink, a detector, a voter)
have no scenario. The guaranteed throughput is the inverse of the slowest
period among the self-loops of `nominal` and of the post-fault scenarios. A
takeover lasts one iteration, so it affects latency, not throughput
([design.md](design.md#health-scenarios-and-the-fault-hypothesis)).

## Duplex standby

`duplex_standby`. Two identical channels, the primary (owner) and a standby
spare (`backup`), with a detector that receives the result of every channel
that fires and produces the output (Armoush, Sec. 7.3, Homogeneous Duplex
Pattern; Koopman, standby redundancy for availability).

- **Variants** (Armoush's three arrangements of the spare). `hot`: the spare
  works in parallel. `warm`: the spare runs in an idle state
  (`standby_<owner>`). `cold`: the spare is off.
- **Reactions.** On the loss of the owner: `warm` and `cold` run one takeover
  iteration with `takeover_<owner>` (start-up, state restore and the
  computation), then `backup` runs. `hot` switches at the next iteration
  boundary without a takeover iteration. Outcome `operational`.
- **Placement.** `DIFFERENT_FCR` for owner and backup, and for owner and
  detector (random_hw).
- **Claims.** SIL 1, 2 (an assumption: Armoush's Table 7.3 gives WR, R, MR,
  MR for SIL 1 to 4, and the detector is no same-SIL cross-check);
  random_hw; failure mode `operational`.

| Variant | one core | cards |
|---|---|---|
| hot | nominal 24, post 14; 1/24 | nominal 14, post 14; 1/14 |
| warm | nominal 17, takeover 29, post 14; 1/17 | nominal 14, takeover 29, post 14; 1/14 |
| cold | nominal 14, takeover 29, post 14; 1/14 | nominal 14, takeover 29, post 14; 1/14 |

## Doer/checker with a fail-safe reaction

`doer_checker_failsafe`. The structure, placement and claims of SafeDSE's
`low_sil_doer_checker`. The checker receives the doer's inputs and result
and returns its verdict over a channel with one initial token. When it
detects a fault of the doer, the pair goes to an absorbing fail-safe mode:
the doer does not fire, and the consumers run on the safe value that the
checker holds (Koopman, Low SIL Doer/Checker Pair; the checker implements the
failsafes).

- **Variant** `default`; **reaction** on the loss of the owner: post-fault
  mode without the owner, no takeover iteration; outcome `fail_safe`, bounded
  by `fail_safe_period`.
- **Placement.** `DIFFERENT` for owner and checker (random_hw).
- **Claims.** SIL 1, 2; random_hw; failure mode `active` (Koopman).

| Variant | one core | cards |
|---|---|---|
| default | nominal 15, post 5; 1/15 | nominal 13, post 3; 1/13 |

On cards the nominal period is the cycle doer, checker, doer (10 + 3). In
the fail-safe mode the sink runs on the safe value without waiting, and the
checker's own core (3) sets the period.

## Triple modular redundancy degrading to a compared pair

`tmr_two_of_three`. Three identical channels work in parallel and an
explicit voter takes the majority, which masks a random fault of any one
channel without losing the input data (Armoush, Sec. 7.5; Koopman,
Triplex Modular Redundancy, 2-of-3). After the loss of a channel the two
that remain are compared but can no longer outvote a second fault. IEC
61508-6 (Annex B, Figure B.30) models this as changing the logic from 2oo3
to 1oo2 once the first failure is detected.

- **Variant** `default`: all channels and the voter fire.
- **Reactions.** On the loss of the owner, `replica_2` or `replica_3`: that
  channel is off from the next iteration on. No takeover iteration, because
  the others already run. Outcome `operational`.
- **Placement.** `DIFFERENT_FCR` over the three channels and for owner and
  voter (random_hw), as SafeDSE's `nvp_three_version`.
- **Claims.** SIL 3, 4 (same-SIL redundancy with voting; Armoush's Table 7.7:
  WR, R, MR, MR); random_hw; failure mode `masking`. The voter is a single
  point of failure (Armoush; Koopman): its loss falls to the loss reaction.

| Variant | one core | cards |
|---|---|---|
| default | nominal 34, post (each channel) 24; 1/34 | nominal 14, post (each channel) 14; 1/14 |

## Recovery block

`recovery_block`. A primary version (owner) and an independently developed
alternate version of the same specification, with an acceptance test that
checks the result and produces the output. Only one version runs at a time.
If the test fails, the state is restored from the checkpoint and the
alternate runs (Armoush, Sec. 8.6).

- **Variant** `default`: the alternate is off.
- **Reaction** on the loss of the primary version: one iteration with
  `recovery_<owner>` (checkpoint restore and the alternate), then the
  alternate runs; outcome `operational`.
- **Placement.** None. Armoush's recovery block runs the versions serially
  on one unit, and its diversity lies in the development of the versions.
- **Claims.** SIL 1, 2 (an assumption: detection by a check, as the
  doer/checker records; Armoush's Table 8.5: R, R, R, HR); systematic_sw;
  failure mode `operational`. Development cost of the alternate 0.8 of a
  version (Armoush: 75 to 80%).
- **Reading.** The pattern is modelled under the single permanent fault: the
  loss of the primary version (fault unit `node`) is permanent. Armoush's
  per-execution behaviour, in which the primary runs again in the next
  iteration, has no absorbing mode. Its worst-case timing is the
  `unrestricted` hypothesis, under which the recovery iteration may follow
  any iteration: on one core the guarantee is then 1/20, not 1/16. The risk
  figure does not model it either: it counts permanent losses of hardware
  ([design.md](design.md#risk-figure)).

| Variant | one core | cards |
|---|---|---|
| default | nominal 14, takeover 20, post 16; 1/16 | nominal 14, takeover 20, post 16; 1/16 |

The alternate (12) is slower than the primary (10), so the post-fault mode
sets the guarantee.

## Dual 2-of-2 with a standby pair

`dual_two_of_two_standby`. Two 2-of-2 pairs of cross-checked channels on four
processors (Koopman, Dual Two Channel). The primary pair (owner and
`primary_b`) delivers; the standby pair (`standby_a`, `standby_b`) is ready.
A pair whose channels disagree fails silent and the other pair continues, so
the function fails operational. Each pair compares over a cycle with one
initial token, as in SafeDSE's `dual_two_of_two`. A selector receives each
pair's result and produces the output. It stands for Koopman's rule that the
standby does not place data on the output until the primary is signalled
failed.

- **Variants.** `hot`: both pairs fire (Koopman: fail operational via hot
  standby). `cold`: the standby pair is off.
- **Reactions.** On the loss of `owner` or `primary_b`: the primary pair is
  off and the standby pair delivers. `cold` first runs one takeover
  iteration in which both standby channels fire with `takeover_<owner>`. On
  the loss of `standby_a` or `standby_b`: the standby pair is off and the
  primary pair continues. Outcome `operational`.
- **Placement.** `DIFFERENT_FCR` over the four channels (Koopman: four
  processors) and for owner and selector (random_hw).
- **Claims.** SIL 3, 4 (Koopman); random_hw; failure mode `operational`. The
  selector is a single point of failure: its loss falls to the loss
  reaction.

| Variant | one core | cards |
|---|---|---|
| hot | nominal 43, post (each channel) 23; 1/43 | nominal 20, post (each channel) 20; 1/20 |
| cold | nominal 23, takeover 53, post 23; 1/23 | nominal 20, takeover 50, post 20; 1/20 |

On cards the period is the pair's cycle (10 + 10); the cold takeover's is
the standby pair's cycle with the takeover time (25 + 25).

## Degraded fallback

`degraded_fallback`. An actuation channel (owner), a fallback channel that
provides a reduced function, and an executive that monitors the owner,
switches to the fallback when it fails, and produces the output (Armoush,
Sec. 7.10, Safety Executive Pattern: the safety executive delegates to a
fail-safe processing channel when the system has no fail-safe state). The
executive merges Armoush's watchdog and safety executive. After the switch
the system keeps only its core function, the Degradation tactic of
Preschern et al. (EuroPLoP 2015; IEC 61508-7 C.3.8, degraded function
limitation).

- **Variants.** `hot`: the fallback runs in every iteration. `cold`: it is
  off, and its first iteration runs with `fallback_takeover_<owner>`.
- **Reaction** on the loss of the owner: the fallback delivers; outcome
  `degraded`, bounded by `degraded_period`.
- **Placement.** `DIFFERENT_FCR` for owner and fallback, and for owner and
  executive (random_hw).
- **Claims.** SIL 1, 2 (an assumption: detection without same-SIL
  redundancy; Armoush's Table 7.16: WR, R, R, R); random_hw; failure mode
  `operational`.

| Variant | one core | cards |
|---|---|---|
| hot | nominal 18, post 8; 1/18 | nominal 14, post 8; 1/14 |
| cold | nominal 14, takeover 10, post 8; 1/14 | nominal 14, takeover 10, post 8; 1/14 |

## Not in the library

- **Shedding a low-criticality actor.** A reaction switches only the roles of
  its own pattern, so turning off another actor is not a pattern. It is the
  loss reaction `drop` of the safety specification
  ([design.md](design.md#loss-reactions)).
- **Static records** of SafeDSE's catalogues (`data/patterns.yaml`,
  `data/patterns_explicit_voter.yaml`) have no modes: every role always fires.
  A record of this library whose structure is close to one of them (the
  doer/checker, the dual 2-of-2) says so.

# Case study: a UAV with criticality modes and TMR

The UAV of R. Medina, E. Borde and L. Pautet, "Availability analysis for
synchronous data-flow graphs in mixed-criticality systems", 11th IEEE
Symposium on Industrial Embedded Systems (SIES), 2016,
doi:10.1109/SIES.2016.7509431 (below: *the paper*). In SafeSADF it is a
problem with both kinds of scenarios: the two criticality modes of the
application are scenarios of its own, and the TMR patterns on Avoid and Stab
add the health scenarios of the pattern library.

```bash
.venv/bin/safesadf analyse data/case_study/case_study.yaml data/case_study/uav.design.json --check
```

## Files

| File | Content |
|---|---|
| `case_study.yaml` | the problem: both applications, the pattern library `../patterns_modes.yaml`, SafeDSE's `../cost_model.xml` |
| `uav.fsmsadf.xml` | the application `uav`, SDF3's FSM-SADF format, scenarios `lo` and `hi` |
| `video.sdf.xml` | the application `video`: the Video task alone |
| `WCETs.xml` | execution times in ms |
| `platform.xml` | an input/output card and three channel cards |
| `safety.xml` | SILs, loss reactions, fault unit, risk parameters |
| `desConst.xml` | period bounds and the process safety time |
| `uav.design.json` | one design: TMR on Avoid and Stab, `none` elsewhere |

## Sources

| Element | Value | Source |
|---|---|---|
| tasks and channels of `lo` | Avoid, Nav, Stab, Log, Shar; Avoid→Nav, Nav→Stab, Nav→Log, Stab→Log, Avoid→Log, Log→Shar | the paper, Fig. 1 |
| tasks of `hi` | Nav→Stab: only the HI tasks run in HI mode | the paper, Sec. IV.A (table S_HI) |
| delay on Avoid→Nav | one initial token | the paper, Sec. V.A: delayed communication on the outputs of Avoid that go to a voter |
| execution times, `lo` | Nav and Stab 10; voters 5; every LO task (Avoid, Log, Shar, Video) 5 | the paper, Sec. IV.A, C(LO) |
| execution times, `hi` | Nav and Stab 20; voters 5 | the paper, Sec. IV.A, C(HI) |
| period bound | 50 ms for `uav` and `video` in every mode | the paper, Sec. IV.A |
| TMR on Avoid and Stab, voters VotA and VotHI | the library's `tmr_two_of_three` with its voter | the paper, Fig. 1 and Sec. II.C |
| state machine | `lo` and `hi` may each follow itself or the other | the paper, Sec. IV.B and IV.C: a timing failure event may occur in any LO iteration, and the recovery returns to LO after some HI iterations |

## Deviations from the paper

- **Voters are pattern roles.** The voters VotA and VotHI of Fig. 1 are not
  actors of the graph: they are the voter role of the TMR pattern that a
  design chooses for Avoid and Stab, so that the search can choose another
  pattern for them.
- **No delay on Stab→VotHI.** The library's TMR record has no initial token
  between a replica and its voter, and the voter of Stab feeds no later task
  of the same iteration, so the delay of the paper changes no period here.
- **Avoid's pattern stops in `hi`.** Avoid is a LO task, so in `hi` neither it
  nor its replicas nor VotA fire. The pattern chosen for Avoid holds in every
  scenario that has Avoid ([design.md](../../docs/design.md#applications-with-scenarios)).
- **Video is an application of its own.** It has no channel in Fig. 1, and a
  graph must be connected. It runs in every mode; the paper stops it in HI
  mode. Running it in every mode can only lengthen the periods of `uav` on
  the cards that it shares, so the figures are conservative.
- **Replicas share their owner's key.** A replica of Avoid or Stab takes the
  owner's WCET key (`Avoid`, `Stab_LO`, `Stab_HI`): the same program on an
  identical core. The paper does not say how replicas differ. This is an
  assumption.
- **Schedules.** The paper's static schedule puts every task on one
  processor (Sec. IV.A). Here the static orders are per core and per
  scenario, derived from the base orders below.

## Illustrative values

These are not in the paper and are marked as illustrative in their files:

- the platform: an input/output card and three channel cards with one core
  each, every card its own fault containment region. These are the fewest
  cards on which the three channels of a TMR lie on three cards and the
  voters off their owner's card. Prices and memory are illustrative, as in
  `data/risk/platform.xml`;
- the failure rates (λ_D of IEC 61508-6:2010, Table B.10) and the risk
  parameters (Tables B.10 to B.13), as in `data/risk/`;
- the SILs: 3 for Avoid and Stab, so that TMR (SIL 3 to 4 in the library) is
  admissible for them; 1 for Nav and 0 for the others, so that `none` is;
- the loss reactions: Log and Shar only record and share data, so their loss
  is tolerated (`drop`); the loss of any other unprotected actor stops its
  application (`fail_safe`);
- the process safety time of `uav`: 100 ms, two periods.

## The design

`uav.design.json` is built from one base order per core slot. The health
scenarios and their static orders follow from it with
`safesadf.patterns.modes.compose` and `scenario_orders`:

| Slot | Card | Base order |
|---|---|---|
| 0 | input/output | VotA, Nav, VotHI |
| 1 | channel 1 | Avoid, Stab |
| 2 | channel 2 | replica 2 of Avoid, replica 2 of Stab, Log, Shar |
| 3 | channel 3 | replica 3 of Avoid, replica 3 of Stab, Video |

Every core runs in mode `default`, provisioned for SIL 3.

```python
from safesadf.design import CoreConfig, Design, PatternChoice
from safesadf.model import load_problem
from safesadf.patterns.modes import compose, scenario_orders
from safesadf.patterns.superpose import superpose

p = load_problem("data/case_study/case_study.yaml")
sup = superpose(p)
lo = sup.scenario("uav", "lo")
def node(actor, role):
    return "uav." + lo.node_of(actor, "tmr_two_of_three", role)

patterns = {f"uav.{a}": PatternChoice("tmr_two_of_three") for a in ("Avoid", "Stab")}
patterns |= {f"uav.{a}": PatternChoice("none") for a in ("Nav", "Log", "Shar")}
patterns["video.Video"] = PatternChoice("none")
base = {0: [node("Avoid", "voter"), "uav.Nav", node("Stab", "voter")],
        1: ["uav.Avoid", "uav.Stab"],
        2: [node("Avoid", "replica_2"), node("Stab", "replica_2"), "uav.Log", "uav.Shar"],
        3: [node("Avoid", "replica_3"), node("Stab", "replica_3"), "video.Video"]}
health = compose(p, patterns, {n: s for s, o in base.items() for n in o}, sup)
design = Design(patterns, {s: CoreConfig("default", 3) for s in base},
                scenario_orders(health, base), problem=p.name)
```

## What the analysis gives

The figures come from the exact analysis and the independent checker. SDF3
gives the same within its six digits.

- 10 scenarios: 5 health modes (`nominal`, `post_f0` to `post_f3`; the voters
  take over within the iteration of the fault, so there is no takeover
  scenario), each with the application scenarios `lo` and `hi`.
- `uav` has a guaranteed period of 45 ms in every mode in which it runs,
  within the 50 ms of the paper. It survives the loss of a channel card:
  `post_f1` and `post_f3` are `operational`, and `post_f2` is `degraded`
  because Log and Shar are dropped with card 2. The loss of the input/output
  card (`f0`, Nav and both voters) stops it.
- Takeover latency: 45 ms on the loss of card 1 or 3, within the process
  safety time of 100 ms. On the loss of card 2, the report gives 90 ms, but
  that figure is no bound. Log and Shar are on card 2 and are dropped,
  because their loss is tolerated (`drop`). The output of `uav` in `lo` is
  Shar, the sink of the graph, so after the loss `uav` has no output in
  `lo`; in `hi` its output is the voter of Stab, which remains. The 90 ms is
  the case in which the first iteration after the loss is in `hi`: the
  iteration of the fault loses its output (a dropped actor never keeps it),
  so the output comes one period late. If `uav` stays in `lo`, no correct
  output follows the loss at all
  ([design.md](../../docs/design.md#takeover-latency)). With Stab declared
  as the only safety-related output, the figure is 45 ms
  ([design.md](../../docs/design.md#safety-related-outputs)).
- Cost 6284, of which promotion to SIL 3 is 1659; memory is not used (no
  state sizes in the paper); PFH 1.03e-06 per hour over 10 years. The PFH
  rests on the illustrative rates above.

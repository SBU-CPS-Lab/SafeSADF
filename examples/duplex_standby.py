"""Duplex with a standby replica on two cores, built by hand.

The application is a chain ``Src -> P -> K``. The duplex protects ``P``. It
adds a backup channel ``B``, which receives ``Src``'s output too, and a
detector ``D``, which checks the result of the active channel and passes it
on to ``K``. In cold standby ``B`` does not fire until ``P``'s core fails.
Then ``B`` needs one takeover iteration, in which it starts up and restores
the state, and then runs in place of ``P``. In hot standby both channels
always fire, as in SafeDSE's static model.

Structure. The actors and times are those of the one-core model in
tests/test_duplex_standby.py. SafeDSE's catalogue record
``two_of_two_high_sil`` folds the comparison into the second channel. A
standby replica that does not fire cannot compare, so the duplex keeps the
explicit detector. From the record it takes the placement relation:
``P`` and ``B`` lie in different fault containment regions (see
docs/design.md#hand-built-examples).

Mapping. Two cores, each its own fault containment region. Slot 0 holds
``P``. Slot 1 holds ``Src``, ``B``, ``D`` and ``K``. The fault considered is
the loss of slot 0. The source, detector and sink stay on slot 1, which the
single-fault hypothesis keeps intact.

Scenarios of the cold variant: ``nominal`` (``B`` off), ``takeover`` (``P``
off, ``B`` with its takeover time), ``standby_active`` (``P`` off). Two
state machines state the fault hypothesis:

* single fault: nominal any number of times, one takeover, then
  standby_active forever;
* unrestricted: takeovers may repeat without limit.

Values by hand. Every scenario is the chain ``Src``, channel, ``D``, ``K``,
whose last three actors share slot 1 with ``Src``. The period is therefore
the length of the chain: 1 + 10 + 2 + 1 = 14 in nominal and standby_active,
1 + 25 + 2 + 1 = 29 in takeover. Under a single fault only the nominal and
standby_active loops repeat, so the guaranteed throughput is 1/14. Takeovers
that may repeat give 1/29. The hot variant also has period 14, because
slot 1's work (1 + 10 + 2 + 1) equals the chain through ``P``. On one core it
would be 24.

All execution times, including the takeover time of ``B``, are illustrative,
and so are the SILs of the cores.

Run ``python examples/duplex_standby.py`` to print the design and its timing
(needs the SDF3 tools).
"""
from __future__ import annotations

from safesadf.design import CoreConfig, Design, PatternChoice, split_node
from safesadf.evaluate.bag import AppChannel, MappedScenario, build
from safesadf.model.fsmsadf import FsmSadf

APP = "duplex"
TIME = {"Src": 1, "P": 10, "B": 10, "D": 2, "K": 1}     # illustrative
T_TAKEOVER = 25                                          # B: start-up, state restore, computation
SLOT_PRIMARY, SLOT_SPARE = 0, 1

SINGLE_FAULT = {"nominal": ["nominal", "takeover"],
                "takeover": ["standby_active"],
                "standby_active": ["standby_active"]}
UNRESTRICTED = {"nominal": ["nominal", "takeover"],
                "takeover": ["standby_active", "takeover"],
                "standby_active": ["standby_active", "nominal"]}
HOT = {"nominal": ["nominal"]}


def _q(node: str) -> str:
    return f"{APP}.{node}"


def design(variant: str = "cold") -> Design:
    """The duplex's design; ``variant`` is ``cold`` or ``hot``."""
    if variant == "cold":
        scenarios = {
            "nominal": {SLOT_PRIMARY: ["P"], SLOT_SPARE: ["Src", "D", "K"]},
            "takeover": {SLOT_SPARE: ["Src", "B", "D", "K"]},
            "standby_active": {SLOT_SPARE: ["Src", "B", "D", "K"]},
        }
    elif variant == "hot":
        scenarios = {"nominal": {SLOT_PRIMARY: ["P"], SLOT_SPARE: ["Src", "B", "D", "K"]}}
    else:
        raise ValueError(f"variant {variant!r}: use 'cold' or 'hot'")
    return Design(
        patterns={_q("Src"): PatternChoice("none"),
                  _q("P"): PatternChoice("duplex_standby", variant),
                  _q("K"): PatternChoice("none")},
        cores={SLOT_PRIMARY: CoreConfig("default", sil=3),
               SLOT_SPARE: CoreConfig("default", sil=3)},
        scenarios={name: {slot: [_q(n) for n in order] for slot, order in orders.items()}
                   for name, orders in scenarios.items()},
        problem=None)


def core(slot: int) -> str:
    """The core name of a slot in the scenario graphs."""
    return f"c{slot}"


def schedule(d: Design, scenario: str) -> dict[str, list[str]]:
    """The static orders of a scenario, with the actor names of the graphs."""
    return {core(slot): [split_node(n)[1] for n in order]
            for slot, order in d.scenarios[scenario].items()}


def _graph(channel: str, with_other: bool = False) -> list[AppChannel]:
    chans = [AppChannel("Src", channel), AppChannel(channel, "D"), AppChannel("D", "K")]
    if with_other:
        chans += [AppChannel("Src", "B"), AppChannel("B", "D")]
    return chans


def model(variant: str = "cold", transitions: dict | None = None) -> FsmSadf:
    """The binding-aware FSM-SADF model of the design.

    The cold variant needs ``transitions``, which state the fault hypothesis
    (:data:`SINGLE_FAULT` or :data:`UNRESTRICTED`).
    """
    d = design(variant)
    t = TIME
    if variant == "hot":
        nominal = MappedScenario("nominal", t, _graph("P", with_other=True),
                                 schedule(d, "nominal"))
        return build("duplex_hot", [nominal], HOT, initial="nominal", detector="D")
    if transitions is None:
        raise ValueError("the cold variant needs a fault hypothesis (transitions)")
    without = {a: x for a, x in t.items() if a != "B"}
    backup = {a: x for a, x in t.items() if a != "P"}
    scenarios = [
        MappedScenario("nominal", without, _graph("P"), schedule(d, "nominal")),
        MappedScenario("takeover", backup | {"B": T_TAKEOVER}, _graph("B"),
                       schedule(d, "takeover")),
        MappedScenario("standby_active", backup, _graph("B"), schedule(d, "standby_active")),
    ]
    return build("duplex_cold", scenarios, transitions, initial="nominal", detector="D")


def main() -> None:
    from safesadf.evaluate.evaluator import Evaluator

    evaluator = Evaluator()
    print(design("cold").to_json(), end="")
    for variant, transitions, label in (("cold", SINGLE_FAULT, "cold, single fault"),
                                        ("cold", UNRESTRICTED, "cold, unrestricted"),
                                        ("hot", None, "hot")):
        print(f"--- {label}")
        timing = evaluator.timing(model(variant, transitions))
        periods = ", ".join(f"{s} {p:g}" for s, p in timing.period.items())
        print(f"throughput 1/{timing.guaranteed_period:g}; periods: {periods}")


if __name__ == "__main__":
    main()

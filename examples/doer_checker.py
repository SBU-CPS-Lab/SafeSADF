"""Doer/checker pair with a fail-safe reaction on two cores, built by hand.

The application is a chain ``Src -> Ctl -> K``. The pattern is SafeDSE's
catalogue record ``low_sil_doer_checker`` applied to ``Ctl`` (the doer). It
adds a checker ``Chk``, which receives the doer's inputs too (``input_fanout``)
and the doer's result. Its verdict goes back to the doer over a channel with
one initial token. The output still comes from the doer (``output_from:
owner``). The record's placement relation ``DIFFERENT`` puts doer and checker
on different cores, so that the checker survives a hardware fault of the
doer's processor.

Mapping. Two cores. Slot 0 holds ``Ctl``. Slot 1 holds ``Src``, ``Chk`` and
``K``. The fault considered is the loss of slot 0. When the checker detects
it, the pair goes to its safe state: the absorbing scenario ``fail_safe``.
There the doer does not fire, the checker keeps the output in the safe state,
and ``K`` emits the safe value. ``K`` then has no input channel, and its
place in slot 1's static order alone paces it. There is no takeover
scenario. Detection in one iteration switches to fail_safe at the next
iteration boundary (docs/design.md#switching-at-iteration-boundaries).

Values by hand. Nominal: the cycle ``Src -> Ctl -> Chk -> K`` closed by
slot 1's token has length 1 + 10 + 3 + 1 = 15. The verdict cycle
``Ctl -> Chk -> Ctl`` has length 13 with one token, and slot 1's own work is
5. The period is 15. Fail_safe: slot 1 alone, 1 + 3 + 1 = 5. Under the single-fault
hypothesis (nominal any number of times, then fail_safe forever) the
guaranteed throughput is 1/15.

All execution times and the SILs of the cores are illustrative.

Run ``python examples/doer_checker.py`` to print the design and its timing
(needs the SDF3 tools).
"""
from __future__ import annotations

from safesadf.design import CoreConfig, Design, PatternChoice, split_node
from safesadf.evaluate.bag import AppChannel, MappedScenario, build
from safesadf.model.fsmsadf import FsmSadf

APP = "doer_checker"
TIME = {"Src": 1, "Ctl": 10, "Chk": 3, "K": 1}     # illustrative
SLOT_DOER, SLOT_CHECKER = 0, 1

SINGLE_FAULT = {"nominal": ["nominal", "fail_safe"],
                "fail_safe": ["fail_safe"]}

NOMINAL_CHANNELS = [
    AppChannel("Src", "Ctl"),
    AppChannel("Src", "Chk"),               # input_fanout: the checker sees the doer's inputs
    AppChannel("Ctl", "Chk"),               # the doer's result
    AppChannel("Chk", "Ctl", tokens=1),     # the verdict; the token keeps the cycle live
    AppChannel("Ctl", "K"),                 # output_from: owner
]
FAIL_SAFE_CHANNELS = [AppChannel("Src", "Chk")]


def _q(node: str) -> str:
    return f"{APP}.{node}"


def design() -> Design:
    scenarios = {
        "nominal": {SLOT_DOER: ["Ctl"], SLOT_CHECKER: ["Src", "Chk", "K"]},
        "fail_safe": {SLOT_CHECKER: ["Src", "Chk", "K"]},
    }
    return Design(
        patterns={_q("Src"): PatternChoice("none"),
                  _q("Ctl"): PatternChoice("low_sil_doer_checker"),
                  _q("K"): PatternChoice("none")},
        cores={SLOT_DOER: CoreConfig("default", sil=2),
               SLOT_CHECKER: CoreConfig("default", sil=2)},
        scenarios={name: {slot: [_q(n) for n in order] for slot, order in orders.items()}
                   for name, orders in scenarios.items()})


def core(slot: int) -> str:
    """The core name of a slot in the scenario graphs."""
    return f"c{slot}"


def schedule(d: Design, scenario: str) -> dict[str, list[str]]:
    """The static orders of a scenario, with the actor names of the graphs."""
    return {core(slot): [split_node(n)[1] for n in order]
            for slot, order in d.scenarios[scenario].items()}


def model(transitions: dict = SINGLE_FAULT) -> FsmSadf:
    """The binding-aware FSM-SADF model of the design."""
    d = design()
    safe = {a: t for a, t in TIME.items() if a != "Ctl"}
    scenarios = [
        MappedScenario("nominal", TIME, NOMINAL_CHANNELS, schedule(d, "nominal")),
        MappedScenario("fail_safe", safe, FAIL_SAFE_CHANNELS, schedule(d, "fail_safe")),
    ]
    return build("doer_checker", scenarios, transitions, initial="nominal", detector="Chk")


def main() -> None:
    from safesadf.evaluate.evaluator import Evaluator

    print(design().to_json(), end="")
    timing = Evaluator().timing(model())
    periods = ", ".join(f"{s} {p:g}" for s, p in timing.period.items())
    print(f"throughput 1/{timing.guaranteed_period:g}; periods: {periods}")


if __name__ == "__main__":
    main()

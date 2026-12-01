"""Pattern templates on application graphs.

:mod:`~safesadf.patterns.superpose`: guarded superposition of the pattern
catalogue on the application graphs, with admissibility, component slots,
explicit-voter rerouting and placement relations. Planned: composition of the
patterns' modes into the system's health scenarios and their state machine
(docs/architecture.md#packages-and-modules).
"""
from .superpose import (AppSuperposition, ComponentSlot, CopyPlacement, Guard, PlacementPair,
                        Superposition, admissible, placement_obstacle, relation_holds,
                        slot_layout, superpose)

__all__ = [
    "AppSuperposition", "ComponentSlot", "CopyPlacement", "Guard", "PlacementPair",
    "Superposition", "admissible", "placement_obstacle", "relation_holds", "slot_layout",
    "superpose",
]

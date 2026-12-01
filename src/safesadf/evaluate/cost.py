"""Cost terms and SIL provisioning of a design.

The terms follow SafeDSE (``lib/platform.mzn``, ``lib/safety.mzn``,
``lib/activation.mzn`` and the cost check of ``tools/verify.py``, BSD-3-Clause,
see NOTICE), so that the costs of a design agree with SafeDSE's
(docs/design.md#cost-terms-and-sil-provisioning):

* hardware: the price of every card (fault containment region) that holds a
  used core slot, plus the price of every used core in its mode;
* development: ``baseline * multiplier[implemented SIL]`` summed over the
  nodes that fire, divided by 100 once, on the total;
* partitioning: the partitioning cost of every partitioned core;
* patterns: the recurring cost of the pattern chosen for every actor.

The total is the sum of the four. Promotion, the part of the development cost
paid for SIL that no requirement asked for, is reported on its own and is part
of development, not added to it.

SIL of a node (Koopman's rule 2): on a core without certified partitioning a
node is developed to the core's provisioned SIL; on a partitioned core it is
developed to its own required SIL. :func:`provision` chooses, per core, the
cheaper of promotion and partitioning.

A design that does not fit the problem (a SIL above the core type's ceiling,
a required SIL above the core's provisioned SIL, partitioning on a core type
that does not offer it, promotion where the safety specification forbids it)
raises :class:`DesignMismatch`. Such a design is malformed, not merely
infeasible: the decoder never produces one.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from safesadf.design import CoreConfig
from safesadf.model.catalogue import Catalogue
from safesadf.model.cost import CostProfile
from safesadf.model.platform import CoreType, Platform
from safesadf.model.problem import Problem

NO_PATTERN = "none"


class DesignMismatch(ValueError):
    """The design does not fit the problem it is evaluated against."""


@dataclass(frozen=True)
class NodeDemand:
    """What a node that fires asks of the core it is bound to.

    ``node`` is ``<application>.<node>``; ``required`` the SIL its actor
    requires (a pattern component carries its owner's); ``baseline`` its
    development cost at multiplier 100 (the cost model's baseline of its
    task type).
    """
    node: str
    slot: int
    required: int
    baseline: int


@dataclass(frozen=True)
class Costs:
    """The cost terms of a design, in the units of the input files."""
    hardware: int
    development: int
    partitioning: int
    patterns: int
    promotion: int

    @property
    def total(self) -> int:
        """Hardware, development, partitioning and patterns; promotion is
        part of development."""
        return self.hardware + self.development + self.partitioning + self.patterns


# ---------------------------------------------------------------------------
# Checks
# ---------------------------------------------------------------------------
def core_type(platform: Platform, slot: int) -> CoreType:
    if not 0 <= slot < len(platform.slots):
        raise DesignMismatch(f"slot {slot} does not exist: platform {platform.name!r} has "
                             f"slots 0 to {len(platform.slots) - 1}")
    return platform.slots[slot].core_type


def check_core(platform: Platform, slot: int, config: CoreConfig) -> CoreType:
    """The core type of ``slot``, after checking that ``config`` is possible
    on it: the mode exists, the SIL is within the type's ceiling, and
    partitioning is offered."""
    ct = core_type(platform, slot)
    if config.mode not in {m.name for m in ct.modes}:
        raise DesignMismatch(f"slot {slot} ({ct.model}): no mode {config.mode!r}; modes: "
                             f"{[m.name for m in ct.modes]}")
    if config.sil > ct.max_sil:
        raise DesignMismatch(f"slot {slot} ({ct.model}): provisioned to SIL {config.sil}, "
                             f"but the core type can be certified to SIL {ct.max_sil} at most")
    if config.partitioned and not ct.partitionable:
        raise DesignMismatch(f"slot {slot} ({ct.model}): partitioned, but the core type "
                             f"offers no certified partitioning")
    return ct


def implemented_sil(demand: NodeDemand, config: CoreConfig, allow_promotion: bool = True) -> int:
    """The SIL a node is developed to on a core with ``config`` (rule 2)."""
    if demand.required > config.sil:
        raise DesignMismatch(f"{demand.node} requires SIL {demand.required}, but slot "
                             f"{demand.slot} is provisioned to SIL {config.sil}")
    if config.partitioned:
        return demand.required
    if config.sil > demand.required and not allow_promotion:
        raise DesignMismatch(f"{demand.node} requires SIL {demand.required} and would be "
                             f"promoted to SIL {config.sil} on unpartitioned slot "
                             f"{demand.slot}, but the safety specification forbids promotion")
    return config.sil


# ---------------------------------------------------------------------------
# Terms
# ---------------------------------------------------------------------------
def hardware_cost(platform: Platform, cores: Mapping[int, CoreConfig]) -> int:
    """Cards that hold a used slot, plus every used core in its mode."""
    cards = {platform.slots[s].fcr for s in cores}
    return (sum(platform.fcrs[f].monetary for f in cards)
            + sum(check_core(platform, s, c).mode(c.mode).monetary for s, c in cores.items()))


def partitioning_cost(platform: Platform, cores: Mapping[int, CoreConfig]) -> int:
    return sum(check_core(platform, s, c).partition_cost
               for s, c in cores.items() if c.partitioned)


def development_cost(profile: CostProfile, demands: Iterable[NodeDemand],
                     cores: Mapping[int, CoreConfig],
                     allow_promotion: bool = True) -> tuple[int, int]:
    """Development and promotion cost. Both divide by 100 once, on the
    total, as SafeDSE does; per-node rounding would differ by up to one unit
    per node."""
    dev = promo = 0
    for d in demands:
        if d.slot not in cores:
            raise DesignMismatch(f"{d.node} is bound to slot {d.slot}, which has no core entry")
        sil = implemented_sil(d, cores[d.slot], allow_promotion)
        dev += d.baseline * profile.multiplier(sil)
        promo += d.baseline * (profile.multiplier(sil) - profile.multiplier(d.required))
    return dev // 100, promo // 100


def pattern_cost(catalogue: Catalogue | None, patterns: Mapping[str, str]) -> int:
    """The recurring cost of the pattern of every actor; ``patterns`` maps
    ``<application>.<actor>`` to a pattern id."""
    if catalogue is None:
        other = sorted(a for a, p in patterns.items() if p != NO_PATTERN)
        if other:
            raise DesignMismatch(f"the problem has no pattern catalogue, but {other} take a "
                                 f"pattern other than {NO_PATTERN!r}")
        return 0
    total = 0
    for actor, pid in patterns.items():
        if pid not in catalogue.ids:
            raise DesignMismatch(f"{actor}: pattern {pid!r} is not in the catalogue")
        total += catalogue.pattern(pid).recurring_cost_units
    return total


def costs(problem: Problem, cores: Mapping[int, CoreConfig],
          demands: Sequence[NodeDemand], patterns: Mapping[str, str]) -> Costs:
    """All cost terms of a design whose used slots are ``cores``, whose nodes
    that fire make ``demands``, and whose actors take ``patterns``."""
    profile = problem.cost_profile
    if profile is None:
        raise DesignMismatch("the problem has no cost model, so development cost cannot be "
                             "priced; add the key 'cost_model' to the problem file")
    for s, c in cores.items():
        check_core(problem.platform, s, c)
    dev, promo = development_cost(profile, demands, cores, problem.safety.allow_promotion)
    return Costs(hardware=hardware_cost(problem.platform, cores),
                 development=dev,
                 partitioning=partitioning_cost(problem.platform, cores),
                 patterns=pattern_cost(problem.catalogue, patterns),
                 promotion=promo)


# ---------------------------------------------------------------------------
# Provisioning
# ---------------------------------------------------------------------------
def provision(problem: Problem, slot: int, mode: str,
              demands: Sequence[NodeDemand]) -> CoreConfig:
    """The provisioning of a core in ``mode`` that hosts ``demands``.

    The core is provisioned to the highest SIL its nodes require (rule 2; a
    higher SIL would only add cost). It is partitioned when the nodes require
    different SILs, its type offers partitioning, and partitioning costs less
    than promoting the lower-SIL nodes; on a tie it is not partitioned. When
    the safety specification forbids promotion, a core with mixed SILs must
    be partitioned. Costs are compared before the division by 100, so that
    rounding cannot decide.
    """
    ct = core_type(problem.platform, slot)
    sil = max((d.required for d in demands), default=0)
    if sil > ct.max_sil:
        raise DesignMismatch(f"slot {slot} ({ct.model}) can be certified to SIL {ct.max_sil} "
                             f"at most; its nodes require SIL {sil}")
    if any(d.required < sil for d in demands):
        if not problem.safety.allow_promotion:
            if not ct.partitionable:
                raise DesignMismatch(f"slot {slot} ({ct.model}) hosts nodes of different SILs, "
                                     f"promotion is forbidden and the core type offers no "
                                     f"partitioning")
            return CoreConfig(mode, sil, partitioned=True)
        if ct.partitionable:
            profile = problem.cost_profile
            if profile is None:
                raise DesignMismatch("the problem has no cost model, so promotion and "
                                     "partitioning cannot be compared")
            promotion = sum(d.baseline * (profile.multiplier(sil) - profile.multiplier(d.required))
                            for d in demands)
            if 100 * ct.partition_cost < promotion:
                return CoreConfig(mode, sil, partitioned=True)
    return CoreConfig(mode, sil, partitioned=False)

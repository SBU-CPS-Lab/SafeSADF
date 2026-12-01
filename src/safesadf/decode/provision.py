"""SIL provisioning of a core: promotion versus partitioning.

The decoder takes this choice per core, so that the genome needs no genes for
it (docs/design.md#cost-terms-and-sil-provisioning). The rule follows
SafeDSE's cost terms (``lib/safety.mzn``, BSD-3-Clause, see NOTICE) and
Koopman's rule 2: software that shares a processor without a certified
isolation argument is developed to the highest SIL on that processor.
:mod:`safesadf.evaluate.cost` prices whatever choice a design records.
"""
from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from safesadf.design import CoreConfig, DesignMismatch
from safesadf.model.problem import Problem


class Demand(Protocol):
    """What a node asks of its core: the SIL its actor requires, and its
    development cost at multiplier 100 (the baseline of its task type).
    :class:`safesadf.evaluate.cost.NodeDemand` is one."""
    @property
    def required(self) -> int: ...

    @property
    def baseline(self) -> int: ...


def provision(problem: Problem, slot: int, mode: str, demands: Sequence[Demand]) -> CoreConfig:
    """The provisioning of a core in ``mode`` that hosts ``demands``.

    The core is provisioned to the highest SIL its nodes require (a higher
    SIL would only add cost). It is partitioned when the nodes require
    different SILs, its type offers partitioning, and partitioning costs less
    than promoting the lower-SIL nodes; on a tie it is not partitioned. When
    the safety specification forbids promotion, a core with mixed SILs must
    be partitioned. Costs are compared before the division by 100, so that
    rounding cannot decide.

    Raises :class:`~safesadf.design.DesignMismatch` when no provisioning is
    possible: the slot does not exist, its type cannot be certified to the
    SIL required, or promotion is forbidden and the type offers no
    partitioning for a core with mixed SILs.
    """
    slots = problem.platform.slots
    if not 0 <= slot < len(slots):
        raise DesignMismatch(f"slot {slot} does not exist: platform {problem.platform.name!r} "
                             f"has slots 0 to {len(slots) - 1}")
    ct = slots[slot].core_type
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

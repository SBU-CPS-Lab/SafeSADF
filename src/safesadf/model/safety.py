"""The safety specification: required SIL per actor, fault model, cost profile.

Derived from SafeDSE (``load_safety`` in ``tools/build_dzn.py``, BSD-3-Clause,
see NOTICE). The parser reads the file alone; the actors it names are checked
against the application graphs by :class:`~safesadf.model.problem.Problem`.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType

from ._xml import Reader
from .errors import InputError

FAULT_MODELS = ("random_hw", "systematic_sw", "both")
SIL_LEVELS = range(5)


@dataclass(frozen=True)
class SafetySpec:
    """``sil`` holds the actors that the file names, ``default_sil`` applies to
    every other actor. ``cost_profile`` is ``None`` when the file names none:
    the cost model's default profile applies. Without a file, every actor has
    SIL 0, the fault model is ``random_hw`` and SIL promotion is allowed."""
    fault_model: str = "random_hw"
    cost_profile: str | None = None
    allow_promotion: bool = True
    default_sil: int = 0
    sil: Mapping[str, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "sil", MappingProxyType(dict(self.sil)))
        if self.fault_model not in FAULT_MODELS:
            raise InputError(f"fault_model={self.fault_model!r} must be one of {list(FAULT_MODELS)}")
        for sil in (self.default_sil, *self.sil.values()):
            if sil not in SIL_LEVELS:
                raise InputError(f"SIL {sil} is outside 0 to 4")


def parse_safety(path: str | Path) -> SafetySpec:
    r = Reader(str(path), "safety")
    root = r.root
    fault_model = r.text(root, "fault_model", "random_hw")
    if fault_model not in FAULT_MODELS:
        raise r.error(root, f"fault_model={fault_model!r} must be one of {list(FAULT_MODELS)}")
    default = root.find("default")
    default_sil = r.integer(default, "sil", 0, minimum=0, maximum=4) if default is not None else 0
    sil: dict[str, int] = {}
    for a in root.findall("actor"):
        name = r.text(a, "name")
        if name in sil:
            raise r.error(a, "a second SIL for this actor")
        sil[name] = r.integer(a, "sil", minimum=0, maximum=4)
    return SafetySpec(fault_model, root.get("cost_profile"),
                      r.boolean(root, "allow_promotion", True), default_sil, sil)

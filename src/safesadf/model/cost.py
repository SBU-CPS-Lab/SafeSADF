"""The cost model: development-cost multipliers per SIL and baseline costs.

Derived from SafeDSE (``load_cost_model`` in ``tools/build_dzn.py``,
BSD-3-Clause, see NOTICE). Profiles are an experimental variable, not a
constant: the published profiles disagree by up to a factor of 3 at SIL 3
(docs/design.md#cost-profiles). The sources of each profile are in the
comments of ``data/cost_model.xml``.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType

from ._xml import Reader
from .errors import InputError

LEVELS = 5          # SIL 0 to 4


@dataclass(frozen=True)
class CostProfile:
    """``multipliers[sil]`` is the development-cost factor of SIL ``sil``,
    times 100 so that costs stay integral."""
    name: str
    multipliers: tuple[int, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "multipliers", tuple(self.multipliers))
        if len(self.multipliers) != LEVELS:
            raise InputError(f"profile {self.name!r} needs a multiplier for each SIL 0 to 4")

    def multiplier(self, sil: int) -> int:
        return self.multipliers[sil]


@dataclass(frozen=True)
class CostModel:
    """``default_profile`` is the profile marked ``default="true"`` (``None``
    if none is). ``baseline`` is the development cost of a task type at SIL 0;
    ``baseline_default`` applies to a task type that is not listed."""
    profiles: Mapping[str, CostProfile]
    default_profile: str | None = None
    baseline_default: int = 100
    baseline: Mapping[str, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "profiles", MappingProxyType(dict(self.profiles)))
        object.__setattr__(self, "baseline", MappingProxyType(dict(self.baseline)))
        if self.default_profile is not None and self.default_profile not in self.profiles:
            raise InputError(f"default profile {self.default_profile!r} is not defined")

    def profile(self, name: str) -> CostProfile:
        if name not in self.profiles:
            raise InputError(f"cost profile {name!r} is not defined; available: "
                             f"{sorted(self.profiles)}")
        return self.profiles[name]

    def baseline_cost(self, task_type: str) -> int:
        return self.baseline.get(task_type, self.baseline_default)


def parse_cost_model(path: str | Path) -> CostModel:
    r = Reader(str(path), "cost_model")
    profiles: dict[str, CostProfile] = {}
    default: str | None = None
    for p in r.root.findall("profile"):
        name = r.text(p, "name")
        if name in profiles:
            raise r.error(p, "a second profile with this name")
        levels: dict[int, int] = {}
        for s in p.findall("sil"):
            level = r.integer(s, "level", minimum=0, maximum=LEVELS - 1)
            if level in levels:
                raise r.error(s, "a second multiplier for this level")
            levels[level] = r.integer(s, "multiplier", minimum=1)
        missing = [lv for lv in range(LEVELS) if lv not in levels]
        if missing:
            raise r.error(p, f"no multiplier for SIL {missing}")
        profiles[name] = CostProfile(name, tuple(levels[lv] for lv in range(LEVELS)))
        if r.boolean(p, "default", False):
            if default is not None:
                raise r.error(p, f"{default!r} is already the default profile")
            default = name
    if not profiles:
        raise InputError("no <profile>", path=r.path)
    base = r.root.find("baseline")
    baseline_default = r.integer(base, "default", 100, minimum=0) if base is not None else 100
    baseline = {r.text(t, "task_type"): r.integer(t, "cost", minimum=0)
                for t in (base.findall("task") if base is not None else [])}
    return CostModel(profiles, default, baseline_default, baseline)
